// Exercise the same callback that is compiled into the K70 diagnostic kernel.
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include "K70BacklightPolicy.h"
#include "K70AmbientPolicy.h"

static K70Ambient::State gAmbient{};
static K70BacklightPolicy::State gPolicy{};
static bool locked, failAllocation, failSerialize;
static bool *gPolicyLock = &locked;
static volatile bool gDisplayPowered = true;
static volatile uint32_t gLastLit = 610;
static volatile int32_t native_backlight_stats[16]{};
static uint64_t continuousNs() { return 9876000000ull; }
static void IOLockLock(bool *p) { assert(!*p); *p = true; }
static void IOLockUnlock(bool *p) { assert(*p); *p = false; }
static unsigned live;

struct OSSerialize { uint32_t words[32]; };
struct OSData {
    uint32_t words[32];
    static OSData *withBytes(const void *src, unsigned length) {
        assert(!locked && length == sizeof(words));
        if (failAllocation) return nullptr;
        auto *data = new OSData;
        ++live;
        std::memcpy(data->words, src, length);
        return data;
    }
    bool serialize(OSSerialize *s) {
        assert(!locked);
        std::memcpy(s->words, words, sizeof(words));
        return !failSerialize;
    }
    void release() { --live; delete this; }
};
extern "C" {
volatile int32_t native_video_stats[24]{};
volatile int32_t k70_sensor_stats[8]{};
volatile uint32_t native_adreno_submit_ibs[4]{};
volatile uint32_t native_adreno_fence_wait[8]{};
void k70_cam_live_status(uint64_t out[5]) {
    assert(!locked);
    out[0] = 2; out[1] = 2; out[2] = (1ull << 32) + 11;
    out[3] = (uint64_t)-22; out[4] = 0xff000104ull;
}
}
#include "K70DiagnosticSnapshot.inc"

int main(int argc, char **argv) {
    OSSerialize s{};
    native_backlight_stats[6] = 0x12345678; // unrelated DMA slot must not escape
    native_backlight_stats[2] = 609;
    native_backlight_stats[9] = -5;
    native_video_stats[0] = -1;
    native_video_stats[3] = 8;
    native_video_stats[17] = 9;
    k70_sensor_stats[6] = 1234;
    native_adreno_submit_ibs[0] = 45;
    native_adreno_fence_wait[0] = 10;
    native_adreno_fence_wait[1] = 2;
    gAmbient.initialized = true;
    gAmbient.filtered = 12345;
    gPolicy.sliderCount = 3;
    failAllocation = true;
    assert(!k70SerializeHealth(nullptr, nullptr, &s) && !locked && !live);
    failAllocation = false;
    failSerialize = true;
    assert(!k70SerializeHealth(nullptr, nullptr, &s) && !locked && !live);
    failSerialize = false;
    assert(k70SerializeHealth(nullptr, nullptr, &s) && !locked && !live);
    const uint32_t expected[] = {0x3144374b,128,9876,7,12345,0,0,3,0,0,610,609,0,0,
        (uint32_t)-5,0,0,1234,2,11,1,(uint32_t)-22,1,(uint32_t)-1,8,0,0,0,9,45,10,2};
    static_assert(sizeof(expected) == sizeof(s.words));
    assert(!std::memcmp(s.words, expected, sizeof(expected)));
    if (argc == 2 && !std::strcmp(argv[1], "--packet"))
        assert(std::fwrite(s.words, sizeof(s.words), 1, stdout) == 1);
    gDisplayPowered = false;
    gAmbient.filtered = 555;
    assert(k70SerializeHealth(nullptr, nullptr, &s));
    assert(!locked && !live && s.words[3] == 6 && s.words[4] == 555);
}
