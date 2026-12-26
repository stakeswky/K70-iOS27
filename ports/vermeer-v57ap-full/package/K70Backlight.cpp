// SPDX-License-Identifier: BSD-2-Clause-Patent
// Redmi K70 (vermeer / SM8550) OLED panel brightness service (boot-arg backlight=1).
// Verified M0 facts (reports/full-m0-k70-hw-inventory.md):
//   - Panel: mdss_dsi_n11_42_02_0a_dsc_cmd (1440x3200 cmd-mode DSC) on mdss_dsi_ctrl0@ae94000
//   - Control: bl_ctrl_dcs, qcom,mdss-dsi-bl-inverted-dbv -> big-endian MIPI DCS 0x51 <hi> <lo>
//   - Range: min=25 (0x19), normal HBM max=2047, factory max=2866 (0xb32), absolute max=4095.
//     Clamp normal awake slider to [25..2866] for crisp dim control and safe peak luminance.
#include <IOKit/IOService.h>
#include <IOKit/IOLib.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IOMemoryDescriptor.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/IOPlatformExpert.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSData.h>
#include <libkern/c++/OSString.h>
#include <libkern/c++/OSCollectionIterator.h>
#include <libkern/c++/OSSymbol.h>
#include <string.h>
#include <kern/clock.h>
#include <pexpert/pexpert.h>
#include "K70BacklightPolicy.h"
#include "K70AmbientPolicy.h"

extern "C" uint64_t mach_continuous_time(void);
extern "C" void fuxi_cpufreq_display_power(bool on);
extern "C" void fuxi_gpu_display_power(bool on);
extern "C" void fuxi_wifi_display_power(bool on);
extern "C" volatile uint32_t k70_dpu_tx_busy;
extern "C" void k70_dpu_wait_tx_idle(uint32_t max_us) __attribute__((weak_import));

static volatile uint32_t gLastLit = 1400u;
static volatile bool gDisplayPowered = true;
static volatile bool gReqScheduled = false;
static volatile bool gForceSend = false;
static uint32_t gLastSentLevel = 0xffffffffu;
static IOLock *gPolicyLock = nullptr;
static K70BacklightPolicy::State gPolicy{};
static K70Ambient::State gAmbient{};

static uint64_t continuousNs(void) {
    uint64_t ns = 0;
    absolutetime_to_nanoseconds(mach_continuous_time(), &ns);
    return ns;
}

// [0] stage (1 mapped, 2 DSI host checked, 3 published, 4 AppleARMBacklight impersonated, <0 failed step),
// [1] brightness requests, [2] last level written, [3] DSI version, [4] DSI CTRL, [5] TRIG_CTRL,
// [6] DMA base, [7] commands sent, [8] command timeouts/errors, [9] last error, [10] longest command (us)
extern "C" { volatile int32_t native_backlight_stats[16]; }

#if defined(K70_DIAGNOSTIC_SNAPSHOT) && K70_DIAGNOSTIC_SNAPSHOT
#include <libkern/c++/OSSerialize.h>
#include "K70DiagnosticSnapshot.inc"
#endif

namespace {
constexpr uint64_t kDsi0 = 0xae94000;
constexpr uint32_t kCtrl = 0x04, kStatus = 0x08, kDmaCtrl = 0x3c, kDmaLen = 0x4c, kDmaTrigger = 0x90,
                   kIntCtrl = 0x110, kTpgCtrl = 0x15c, kTpgFifo = 0x17c, kTpgFifoReset = 0x1ec, kDmaSchedule = 0x390;
constexpr uint32_t kIntError = 1u << 24, kIntDmaDone = 1u << 0;
constexpr uint32_t kIntStatusBits = 0x55115501u;
// K70 panel verified range: min=25, safe max=2866 (mi,mdss-dsi-fac-bl-max-level).
constexpr uint32_t kMinLevel = 25u, kMaxLevel = 2866u, kStepMs = 16u;
constexpr uint32_t kMinNits = 2u, kMidNits = 140u, kMaxNits = 500u;

static uint32_t curveLevel(uint32_t t) {
    if (t > 65536u) t = 65536u;
    const uint64_t t2 = ((uint64_t)t * t + 32768ull) >> 16;
    const uint64_t t3 = (t2 * t + 32768ull) >> 16;
    const uint32_t level = kMinLevel + (uint32_t)((t3 * (kMaxLevel - kMinLevel) + 32768ull) >> 16);
    return level < kMinLevel ? kMinLevel : level > kMaxLevel ? kMaxLevel : level;
}

IOMemoryMap *gDsiMap;
volatile uint32_t *gDsi;
volatile uint64_t gRequest;
uint64_t gQuietUntil;

uint32_t rd(uint32_t reg) { return gDsi[reg / 4]; }
void wr(uint32_t reg, uint32_t value) { gDsi[reg / 4] = value; __asm__ volatile("dsb sy" ::: "memory"); }
void fail(int step, int error) {
    native_backlight_stats[9] = error;
    native_backlight_stats[0] = -step;
    printf("[k70-backlight] setup failed step=%d error=%d\n", step, error);
}

int dsiSend(uint32_t w0, uint32_t w1, unsigned count) {
    if (!gDsi) return 1;
    // Never poke DSI0 CMD DMA/TPG while SM8550 DPU cmd-mode is transmitting a frame over DSI0.
    if (&k70_dpu_wait_tx_idle) {
        k70_dpu_wait_tx_idle(25000u);
    } else {
        for (unsigned wait = 0; wait < 20000 && __atomic_load_n(&k70_dpu_tx_busy, __ATOMIC_ACQUIRE); wait += 50)
            IODelay(50);
    }
    if (__atomic_load_n(&k70_dpu_tx_busy, __ATOMIC_ACQUIRE)) return 2;
    if ((rd(kCtrl) & 5u) != 5u) return 1;
    if (rd(kStatus) & 2u) return 2;
    if (rd(kTpgCtrl)) return 3;
    if (rd(kIntCtrl) & kIntError) return 4;
    const uint32_t dma = rd(kDmaCtrl), schedule = rd(kDmaSchedule), length = rd(kDmaLen);
    wr(kIntCtrl, (rd(kIntCtrl) & ~kIntStatusBits) | kIntDmaDone);
    if (rd(kIntCtrl) & kIntDmaDone) return 3;
    wr(kTpgCtrl, 0x30006);
    wr(kTpgFifo, w0);
    wr(kTpgFifo, count == 2 ? w1 : 0);
    wr(kDmaCtrl, (dma & 0x2bffffffu) | 0x10000000u);
    wr(kDmaSchedule, schedule & ~2u);
    wr(kDmaLen, count * 4);
    wr(kDmaTrigger, 1);
    int rc = 6;
    uint32_t status = 0;
    IODelay(10);
    unsigned us = 10;
    for (; us < 50000; us += 10) {
        status = rd(kIntCtrl);
        if (status & kIntError) { rc = 5; break; }
        if (status & kIntDmaDone) { rc = 0; break; }
        IODelay(10);
    }
    wr(kIntCtrl, (status & ~kIntStatusBits) | kIntDmaDone);
    wr(kTpgCtrl, 0);
    wr(kTpgFifoReset, 1);
    wr(kTpgFifoReset, 0);
    wr(kDmaCtrl, dma);
    wr(kDmaSchedule, schedule);
    wr(kDmaLen, length);
    if ((int32_t)us > native_backlight_stats[10]) native_backlight_stats[10] = (int32_t)us;
    return rc;
}

int sendLevel(uint32_t level) {
    if (gQuietUntil && mach_absolute_time() < gQuietUntil) return -1;
    // Big-endian DCS long write 0x51 <hi> <lo> (qcom,mdss-dsi-bl-inverted-dbv)
    // n11_42_02_0a_dsc_cmd uses a long write for 53 20. Enable normal
    // display brightness control once on wake, then write the 12-bit DBV.
    static bool controlReady = false;
    int rc = 0;
    if (level && !controlReady) {
        rc = dsiSend(0xc0390002u, 0x00002053u, 2);
        controlReady = !rc;
    }
    if (!level) controlReady = false;
    if (!rc) rc = dsiSend(0xc0390003u, 0x00000051u | ((level & 0xffu) << 16) | (((level >> 8) & 0xffu) << 8), 2);
    if (rc) {
        native_backlight_stats[8] = native_backlight_stats[8] + 1;
        native_backlight_stats[9] = rc;
        printf("[k70-backlight] level 0x%x not sent: %d (ctrl=0x%x status=0x%x int=0x%x)\n",
               level, rc, rd(kCtrl), rd(kStatus), rd(kIntCtrl));
        if (rc >= 5) {
            uint64_t delta = 0;
            nanoseconds_to_absolutetime(NSEC_PER_SEC, &delta);
            gQuietUntil = mach_absolute_time() + delta;
        }
        return rc;
    }
    native_backlight_stats[7] = native_backlight_stats[7] + 1;
    native_backlight_stats[2] = (int32_t)level;
    return 0;
}
}  // namespace

class FuxiBacklight : public IOService {
    OSDeclareDefaultStructors(FuxiBacklight)
    IOWorkLoop *loop = nullptr;
    IOTimerEventSource *fade = nullptr, *request = nullptr, *retry = nullptr, *sleepPower = nullptr;
    unsigned retries = 0;
    uint32_t level = 0, from = 0, to = 0;
    uint64_t start = 0, period = 0;

    static uint64_t now() { return mach_absolute_time(); }
    void setLevel(uint32_t value) {
        const bool powered = __atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE);
        const uint32_t clamped = (!value && !powered) ? 0u : (value < kMinLevel ? kMinLevel : value > kMaxLevel ? kMaxLevel : value);
        const bool force = __atomic_exchange_n(&gForceSend, false, __ATOMIC_ACQ_REL);
        if (!force && clamped == gLastSentLevel) {
            retries = 0;
            retry->cancelTimeout();
            return;
        }
        if (sendLevel(clamped)) {
            if (retries++ < 50) retry->setTimeoutMS(200);
            else printf("[k70-backlight] level 0x%x given up after %u retries\n", clamped, retries);
        } else {
            gLastSentLevel = clamped;
            retries = 0;
            retry->cancelTimeout();
        }
    }
    static void retryFired(OSObject *owner, IOTimerEventSource *) {
        if (FuxiBacklight *self = static_cast<FuxiBacklight *>(owner)) self->setLevel(self->level);
    }
    static void fadeStep(OSObject *owner, IOTimerEventSource *sender) {
        FuxiBacklight *self = static_cast<FuxiBacklight *>(owner);
        if (!self) return;
        const uint64_t elapsed = now() - self->start;
        uint32_t next = self->to;
        if (elapsed < self->period)
            next = (uint32_t)((int64_t)self->from + ((int64_t)self->to - (int64_t)self->from) * (int64_t)elapsed / (int64_t)self->period);
        if (next != self->level || __atomic_load_n(&gForceSend, __ATOMIC_ACQUIRE)) {
            self->level = next; self->retries = 0; self->setLevel(next);
        }
        if (next != self->to) sender->setTimeoutMS(kStepMs);
    }
    void beginFade(uint32_t goal, uint32_t milliseconds) {
        fade->cancelTimeout();
        from = level; to = goal; start = now();
        nanoseconds_to_absolutetime((uint64_t)milliseconds * NSEC_PER_MSEC, &period);
        fadeStep(this, fade);
    }
    static void requestFired(OSObject *owner, IOTimerEventSource *) {
        FuxiBacklight *self = static_cast<FuxiBacklight *>(owner);
        if (!self) return;
        __atomic_store_n(&gReqScheduled, false, __ATOMIC_RELEASE);
        const uint64_t req = __atomic_exchange_n(&gRequest, 0ull, __ATOMIC_ACQUIRE);
        if (req >> 63) self->beginFade((uint32_t)(req >> 16) & 0xffff, (uint32_t)req & 0xffff);
    }
    static void sleepPowerFired(OSObject *, IOTimerEventSource *) {
        if (!__atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE)) {
            fuxi_cpufreq_display_power(false);
            fuxi_gpu_display_power(false);
            fuxi_wifi_display_power(false);
        }
    }
    void publish(uint32_t value) {
        OSDictionary *brightness = OSDictionary::withCapacity(3), *milliNits = OSDictionary::withCapacity(3), *parameters = OSDictionary::withCapacity(2);
        OSNumber *min = OSNumber::withNumber(0ULL, 32), *max = OSNumber::withNumber(kMaxLevel, 32), *current = OSNumber::withNumber(value, 32);
        OSNumber *minMilli = OSNumber::withNumber(kMinNits * 1000ULL, 32), *maxMilli = OSNumber::withNumber(kMaxNits * 1000ULL, 32);
        OSNumber *currentMilli = OSNumber::withNumber((uint64_t)value * kMaxNits * 1000 / kMaxLevel, 32);
        if (brightness && milliNits && parameters && min && max && current && minMilli && maxMilli && currentMilli) {
            brightness->setObject("min", min); brightness->setObject("max", max); brightness->setObject("value", current);
            milliNits->setObject("min", minMilli); milliNits->setObject("max", maxMilli); milliNits->setObject("value", currentMilli);
            parameters->setObject("brightness", brightness);
            parameters->setObject("BrightnessMilliNits", milliNits);
            setProperty("IODisplayParameters", parameters);
        }
        OSSafeReleaseNULL(min); OSSafeReleaseNULL(max); OSSafeReleaseNULL(current); OSSafeReleaseNULL(minMilli); OSSafeReleaseNULL(maxMilli);
        OSSafeReleaseNULL(currentMilli); OSSafeReleaseNULL(brightness); OSSafeReleaseNULL(milliNits); OSSafeReleaseNULL(parameters);
    }
    void publishCalibration() {
        const int32_t table[] = {(int32_t)(kMinNits << 16), (int32_t)(kMidNits << 16), (int32_t)(kMaxNits << 16)};
        if (OSData *marketing = OSData::withBytes(table, sizeof table)) { setProperty("backlight-marketing-table", marketing); marketing->release(); }
        if (OSData *value = OSData::withBytes(&table[2], sizeof table[2])) { setProperty("LmaxProduct", value); value->release(); }
        const struct { const char *key; uint32_t nits; } products[] = {{"LminProduct", kMinNits}, {"LmidProduct", kMidNits}};
        for (const auto &product : products)
            if (OSNumber *value = OSNumber::withNumber(product.nits, 32)) { setProperty(product.key, value); value->release(); }
        OSDictionary *calibration = OSDictionary::withCapacity(6);
        if (!calibration) return;
        const struct { const char *key; uint32_t nits; } fields[] = {
            {"lMinProduct", kMinNits}, {"lMidProduct", kMidNits}, {"lMaxProduct", kMaxNits},
            {"lMinPanel", kMinNits}, {"lMidPanel", kMidNits}, {"lMaxPanel", kMaxNits}
        };
        for (const auto &field : fields)
            if (OSNumber *number = OSNumber::withNumber((uint64_t)field.nits << 16, 32)) { calibration->setObject(field.key, number); number->release(); }
        setProperty("backlight-calibration-parameters", calibration);
        calibration->release();
    }
public:
    static inline const OSMetaClass *gAppleClass = nullptr;
    static inline bool gImpersonating = false;
    static inline FuxiBacklight *volatile gInstance = nullptr;
    bool impersonate() {
        const OSSymbol *name = OSSymbol::withCString("AppleARMBacklight");
        gAppleClass = name ? OSMetaClass::getMetaClassWithName(name) : nullptr;
        OSSafeReleaseNULL(name);
        if (!gAppleClass) return false;
        __atomic_store_n(&gImpersonating, true, __ATOMIC_RELEASE);
        return true;
    }
    bool startBacklight() {
        gPolicyLock = IOLockAlloc();
        loop = IOWorkLoop::workLoop();
        fade = IOTimerEventSource::timerEventSource(this, &FuxiBacklight::fadeStep);
        request = IOTimerEventSource::timerEventSource(this, &FuxiBacklight::requestFired);
        retry = IOTimerEventSource::timerEventSource(this, &FuxiBacklight::retryFired);
        sleepPower = IOTimerEventSource::timerEventSource(this, &FuxiBacklight::sleepPowerFired);
        if (!gPolicyLock || !loop || !fade || !request || !retry || !sleepPower || loop->addEventSource(fade) ||
            loop->addEventSource(request) || loop->addEventSource(retry) || loop->addEventSource(sleepPower)) return false;
        gPolicy = K70BacklightPolicy::State{};
        gPolicy.minLevel = kMinLevel;
        gPolicy.maxLevel = kMaxLevel;
        gPolicy.lastLit = 1400u;
        level = to = 1400u;
        uint32_t control = 1;
        PE_parse_boot_argn("backlight-control", &control, sizeof control);
        const bool impersonated = control == 1 && impersonate();
        if (impersonated) {
            setProperty("NativeSandboxGrantProcess", "backboardd");
            setProperty("backlight-control", true);
            const uint8_t force = 1;
            if (OSData *data = OSData::withBytes(&force, sizeof force)) {
                setProperty("force-brightness-control", data);
                data->release();
            }
        }
        publishCalibration();
        publish(level);
#if defined(K70_DIAGNOSTIC_SNAPSHOT) && K70_DIAGNOSTIC_SNAPSHOT
        // Only the diagnostic image publishes this computed read-only property.
        if (OSSerializer *s = OSSerializer::forTarget(this, k70SerializeHealth)) {
            setProperty("K70HealthV1", s);
            s->release();
        }
#endif
        setProperty("displayOnContinuousTimestamp", (unsigned long long)mach_continuous_time(), 64);
        __atomic_store_n(&gInstance, this, __ATOMIC_RELEASE);
        registerService();
        native_backlight_stats[0] = impersonated ? 4 : 3;
        printf("[k70-backlight] published (stage=%d range=%u..%u AppleARMBacklight=%s)\n",
               native_backlight_stats[0], kMinLevel, kMaxLevel, impersonated ? "yes" : "no");
        return true;
    }
    void scheduleAmbient(uint32_t target, int32_t mlux) {
        if (!__atomic_exchange_n(&gReqScheduled, true, __ATOMIC_ACQ_REL)) request->setTimeoutMS(kStepMs);
        if (__atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE))
            publish(__atomic_load_n(&gLastLit, __ATOMIC_ACQUIRE));
        printf("[k70-backlight] als mlux=%d level=%u\n", mlux, target);
    }
    void queueDirectLevel(uint32_t target) {
        if (target < kMinLevel) target = kMinLevel;
        if (target > kMaxLevel) target = kMaxLevel;
        __atomic_store_n(&gLastLit, target, __ATOMIC_RELEASE);
        __atomic_store_n(&gForceSend, true, __ATOMIC_RELEASE);
        __atomic_store_n(&gRequest, (1ull << 63) | ((uint64_t)target << 16), __ATOMIC_RELEASE);
        __atomic_store_n(&gReqScheduled, true, __ATOMIC_RELEASE);
        request->setTimeoutUS(1);
        publish(target);
    }
    void onDisplayPower(bool on) {
        const bool wasOn = __atomic_exchange_n(&gDisplayPowered, on, __ATOMIC_ACQ_REL);
        if (gPolicyLock) {
            IOLockLock(gPolicyLock);
            if (wasOn != on) gAmbient.reset(gAmbient.enabled);
            if (wasOn != on) gPolicy.onDisplayPower(on);
            IOLockUnlock(gPolicyLock);
        }
        if (on) {
            if (sleepPower) sleepPower->cancelTimeout();
            fuxi_cpufreq_display_power(true);
            fuxi_gpu_display_power(true);
            fuxi_wifi_display_power(true);
            uint32_t restore = __atomic_load_n(&gLastLit, __ATOMIC_ACQUIRE);
            if (restore < kMinLevel) restore = 1400u;
            setProperty("displayOnContinuousTimestamp", (unsigned long long)mach_continuous_time(), 64);
            publish(restore);
            __atomic_store_n(&gForceSend, true, __ATOMIC_RELEASE);
            __atomic_store_n(&gRequest, 1ull << 63 | (uint64_t)restore << 16, __ATOMIC_RELEASE);
            __atomic_store_n(&gReqScheduled, true, __ATOMIC_RELEASE);
            request->setTimeoutUS(1);
        } else {
            if (sleepPower) sleepPower->setTimeoutMS(1500);
            const uint32_t fadeMs = wasOn ? 185u : 0u;
            __atomic_store_n(&gForceSend, true, __ATOMIC_RELEASE);
            __atomic_store_n(&gRequest, 1ull << 63 | (uint64_t)fadeMs, __ATOMIC_RELEASE);
            __atomic_store_n(&gReqScheduled, true, __ATOMIC_RELEASE);
            request->setTimeoutUS(1);
        }
    }
    using IOService::copyProperty;
    OSObject *copyDisplayTimestamp() const {
        if (!__atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE)) {
            const_cast<FuxiBacklight *>(this)->onDisplayPower(true);
        }
        return OSNumber::withNumber((unsigned long long)mach_continuous_time(), 64);
    }
    OSObject *copyProperty(const char *aKey) const override {
        if (aKey && !strcmp(aKey, "displayOnContinuousTimestamp")) return copyDisplayTimestamp();
        return IOService::copyProperty(aKey);
    }
    OSObject *copyProperty(const OSSymbol *aKey) const override {
        if (aKey && !strcmp(aKey->getCStringNoCopy(), "displayOnContinuousTimestamp")) return copyDisplayTimestamp();
        return IOService::copyProperty(aKey);
    }
    static uint32_t levelForNits(int32_t fixed) {
        if (fixed <= 0) return 0;
        const int64_t minFixed = (int64_t)kMinNits << 16;
        const int64_t maxFixed = (int64_t)kMaxNits << 16;
        if (fixed <= minFixed) return kMinLevel;
        if (fixed >= maxFixed) return kMaxLevel;
        const uint32_t t = (uint32_t)(((uint64_t)(fixed - minFixed) << 16) / (uint64_t)(maxFixed - minFixed));
        return curveLevel(t);
    }
    static uint32_t levelForSlider(uint32_t pos) {
        const uint32_t clamped = pos > 0xffffu ? 0xffffu : pos;
        const uint32_t t = (uint32_t)(((uint64_t)clamped * 65536ull + 0x7fffu) / 0xffffu);
        return curveLevel(t);
    }
    IOReturn setProperties(OSObject *properties) override {
        OSDictionary *dictionary = OSDynamicCast(OSDictionary, properties);
        if (!dictionary) return kIOReturnBadArgument;
        if (OSNumber *automatic = OSDynamicCast(OSNumber, dictionary->getObject("k70-auto"))) {
            const bool on = automatic->unsigned32BitValue() != 0;
            IOLockLock(gPolicyLock);
            if (gAmbient.enabled != on) gAmbient.reset(on);
            IOLockUnlock(gPolicyLock);
            printf("[k70-backlight] automatic=%u\n", (unsigned)on);
            return kIOReturnSuccess;
        }
        if (OSNumber *pwr = OSDynamicCast(OSNumber, dictionary->getObject("fuxi-display-power"))) {
            onDisplayPower(pwr->unsigned32BitValue() != 0);
            return kIOReturnSuccess;
        }
        uint32_t rawGoal = 0;
        uint64_t milliseconds = 0;
        K70BacklightPolicy::Source src = K70BacklightPolicy::Source::Brightness;
        if (OSNumber *fuxiSlider = OSDynamicCast(OSNumber, dictionary->getObject("fuxi-slider"))) {
            src = K70BacklightPolicy::Source::Slider;
            rawGoal = levelForSlider(fuxiSlider->unsigned32BitValue());
        } else if (OSNumber *nits = OSDynamicCast(OSNumber, dictionary->getObject("brightness-nits"))) {
            src = K70BacklightPolicy::Source::Nits;
            rawGoal = levelForNits((int32_t)nits->unsigned32BitValue());
        } else if (OSNumber *brightness = OSDynamicCast(OSNumber, dictionary->getObject("brightness"))) {
            src = K70BacklightPolicy::Source::Brightness;
            OSNumber *fadePeriod = OSDynamicCast(OSNumber, dictionary->getObject("FadePeriod"));
            const int32_t requested = (int32_t)brightness->unsigned32BitValue();
            rawGoal = requested < 0 ? 0 : (uint32_t)requested > kMaxLevel ? kMaxLevel : (uint32_t)requested;
            milliseconds = fadePeriod ? ((uint64_t)fadePeriod->unsigned32BitValue() * 1000) >> 16 : 0;
            if (milliseconds > 5000) milliseconds = 5000;
        } else {
            return kIOReturnSuccess;
        }
        K70BacklightPolicy::Decision dec{};
        const uint64_t nowNs = continuousNs();
        if (gPolicyLock) {
            IOLockLock(gPolicyLock);
            gPolicy.powered = __atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE);
            gPolicy.lastLit = __atomic_load_n(&gLastLit, __ATOMIC_ACQUIRE);
            // Only a real slider write establishes a preference. The ambient
            // worker below owns automatic changes; an echo from the old nits
            // curve must not replace it. Keep separate wake and sleep paths.
            if (src == K70BacklightPolicy::Source::Slider) {
                gAmbient.manual(rawGoal);
#if defined(K70_CAM22)
            } else if (gPolicy.ignoreEcho(src, rawGoal, gAmbient.selected)) {
#else
            } else if (gAmbient.selected && gPolicy.powered && rawGoal && !milliseconds) {
#endif
                IOLockUnlock(gPolicyLock);
                return kIOReturnSuccess;
            }
            dec = gPolicy.evaluate(src, rawGoal, nowNs);
            IOLockUnlock(gPolicyLock);
        } else {
            dec.apply = true;
            dec.effectiveGoal = rawGoal;
        }
        if (dec.ignoredByHoldoff) {
            // Keep attribution for manual holdoff without logging every slider event.
            static unsigned reports = 0;
            if (__atomic_fetch_add(&reports, 1u, __ATOMIC_RELAXED) < 4u)
                printf("[k70-backlight] holdoff ignored level=%u\n", rawGoal);
            return kIOReturnSuccess;
        }
        if (dec.wakeTriggered) {
            if (src == K70BacklightPolicy::Source::Slider) {
                __atomic_store_n(&gDisplayPowered, true, __ATOMIC_RELEASE);
                if (sleepPower) sleepPower->cancelTimeout();
                fuxi_cpufreq_display_power(true);
                fuxi_gpu_display_power(true);
                fuxi_wifi_display_power(true);
                setProperty("displayOnContinuousTimestamp", (unsigned long long)mach_continuous_time(), 64);
            } else {
                onDisplayPower(true);
            }
        }
        if (dec.clampedZeroWhileAwake) {
            setProperty("displayOnContinuousTimestamp", (unsigned long long)mach_continuous_time(), 64);
            publish(dec.effectiveGoal);
            return kIOReturnSuccess;
        }
        const uint32_t goal = dec.effectiveGoal;
        native_backlight_stats[1] = native_backlight_stats[1] + 1;
        if (goal) __atomic_store_n(&gLastLit, goal, __ATOMIC_RELEASE);
        __atomic_store_n(&gRequest, 1ull << 63 | (uint64_t)goal << 16 | milliseconds, __ATOMIC_RELEASE);
        if (!__atomic_exchange_n(&gReqScheduled, true, __ATOMIC_ACQ_REL)) {
            request->setTimeoutMS(goal == 0 ? 1 : kStepMs);
        }
        publish(goal ? goal : __atomic_load_n(&gLastLit, __ATOMIC_ACQUIRE));
        return kIOReturnSuccess;
    }
};
#if __has_feature(ptrauth_calls)
FuxiBacklight::MetaClass FuxiBacklight::gMetaClass;
const OSMetaClass * const FuxiBacklight::metaClass = &FuxiBacklight::gMetaClass;
const OSMetaClass * const FuxiBacklight::superClass = &IOService::gMetaClass;
FuxiBacklight::FuxiBacklight(const OSMetaClass *meta) : IOService(meta) {}
FuxiBacklight::~FuxiBacklight() {}
const OSMetaClass *FuxiBacklight::getMetaClass() const
{
    return __atomic_load_n(&gImpersonating, __ATOMIC_ACQUIRE) && gAppleClass ? gAppleClass : &gMetaClass;
}
OSMetaClassConstructorInit(FuxiBacklight, IOService, )
OSDefineDefaultStructors(FuxiBacklight, IOService)
#else
OSDefineMetaClassAndStructors(FuxiBacklight, IOService)
#endif

extern "C" void k70_backlight_ambient(int32_t mlux) {
    FuxiBacklight *bl = __atomic_load_n(&FuxiBacklight::gInstance, __ATOMIC_ACQUIRE);
    if (!bl || mlux < 0) return;
    const uint64_t ns = continuousNs();
    IOLockLock(gPolicyLock);
    uint32_t goal = gAmbient.update(ns, (uint32_t)mlux,
        __atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE), gPolicy.sliderHoldoffUntilNs);
    if (goal) {
        __atomic_store_n(&gLastLit, goal, __ATOMIC_RELEASE);
        __atomic_store_n(&gRequest, (1ull << 63) | ((uint64_t)goal << 16) | 480u, __ATOMIC_RELEASE);
        ++gPolicy.autoCount;
    }
    IOLockUnlock(gPolicyLock);
    if (goal) bl->scheduleAmbient(goal, mlux);
}

extern "C" void fuxi_backlight_display_power(bool on) {
    if (FuxiBacklight *instance = __atomic_load_n(&FuxiBacklight::gInstance, __ATOMIC_ACQUIRE))
        instance->onDisplayPower(on);
    else __atomic_store_n(&gDisplayPowered, on, __ATOMIC_RELEASE);
}

extern "C" void k70_backlight_wake_if_off(void) {
    if (!__atomic_load_n(&gDisplayPowered, __ATOMIC_ACQUIRE)) {
        fuxi_backlight_display_power(true);
    }
}

extern "C" int k70_backlight_test_level(uint32_t level) {
    FuxiBacklight *instance = __atomic_load_n(&FuxiBacklight::gInstance, __ATOMIC_ACQUIRE);
    if (!instance) return -19;
    instance->queueDirectLevel(level);
    return 0;
}

extern "C" void fuxi_backlight_start(void) {
    IODeviceMemory *memory = IODeviceMemory::withRange(kDsi0, 0x1000);
    gDsiMap = memory ? memory->map(kIOMapAnywhere | kIOMapInhibitCache) : nullptr;
    if (memory) memory->release();
    gDsi = gDsiMap ? reinterpret_cast<volatile uint32_t *>(gDsiMap->getVirtualAddress()) : nullptr;
    if (!gDsi) { fail(1, -12); return; }
    native_backlight_stats[0] = 1;
    const uint32_t ctrl = rd(kCtrl);
    native_backlight_stats[4] = (int32_t)ctrl;
    if ((ctrl & 5) != 5) { fail(3, (int)ctrl); return; }
    native_backlight_stats[0] = 2;
    FuxiBacklight *backlight = OSTypeAlloc(FuxiBacklight);
    if (!backlight || !backlight->init() || !backlight->attach(IOService::getPlatform()) || !backlight->startBacklight()) {
        if (backlight) backlight->release();
        fail(7, -19); return;
    }
    backlight->release();
}
