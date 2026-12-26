// SPDX-License-Identifier: BSD-2-Clause-Patent
// Transport for *accepted physical* sensor messages only. No periodic producer.
// HID sensor page and axis order follow IOHIDEventDriver::parse{Accel,Gyro,Compass}Element.
#pragma once
#include <stdint.h>
#include <string.h>
namespace K70Motion {
struct Payload {int32_t axis[3];};
// ReportInterval describes configured HID delivery in microseconds, not
// measured throughput. Only continuous IMU streams (slots 0 and 1) carry a
// ReportInterval; discrete Device Orientation (slot 5), ALS (2), and Proximity (3)
// are on-change streams.
inline uint32_t configuredInterval(unsigned slot, int32_t rateMilli) {
    if ((slot!=0 && slot!=1) || rateMilli<=0) return 0;
    const auto hzMilli=static_cast<uint32_t>(rateMilli);
    if (hzMilli>1000000000u) return 0;
    return (1000000000u+hzMilli/2)/hzMilli;
}
// Signed axis angle to the horizontal, in hundredths of a degree. The
// K70 accelerometer is +Z face up, +Y upright. Never infer a heading.
// Fixed point to avoid using floating point registers in the kernel.
inline int32_t inclination(int32_t value, uint64_t perpendicularSq) {
    if (!value) return 0;
    if (!perpendicularSq) return value < 0 ? -9000 : 9000;
    uint64_t root = 0;
    const uint64_t scaled = perpendicularSq << 24;
    for (uint64_t bit = 1ull << 26; bit; bit >>= 1) {
        uint64_t test = root | bit;
        if (test * test <= scaled) root = test;
    }
    // atan(2^-i) in millionths of a degree. Each step rotates the
    // measured vector towards the horizontal component.
    const int32_t angles[] = {45000000,26565051,14036243,7125016,3576334,
        1789911,895174,447614,223811,111906,55953,27976,13988,6994,
        3497,1749,874,437};
    int64_t x = (int64_t)root, y = (value < 0 ? -(int64_t)value : value) * 4096;
    int32_t a = 0;
    for (unsigned i=0; y && i<sizeof(angles)/sizeof(*angles); i++) {
        const int sign=y>0?1:-1;
        const int64_t old=x;
        x+=sign*(y>>i);
        y-=sign*(old>>i);
        a+=sign*angles[i];
    }
    int32_t result=(a+5000)/10000;
    if(result>9000)result=9000;
    return value < 0 ? -result : result;
}

inline bool deriveTilt(const int32_t *v,unsigned count,Payload &dst) {
    if(!v || count!=3)return false;
    uint64_t sum=0,squared[3];
    for(unsigned i=0;i<3;i++){
        if(v[i]<-10820 || v[i]>10820)return false;
        squared[i]=(uint64_t)((int64_t)v[i]*v[i]);sum+=squared[i];
    }
    // Limit linear acceleration contamination. This is inclination,
    // not an inertial attitude estimate or a CoreMotion response.
    if(sum<8880ull*8880 || sum>10820ull*10820)return false;
    for(unsigned i=0;i<3;i++)dst.axis[i]=inclination(v[i],sum-squared[i]);
    return true;
}
// Pure-integer discrete UIDeviceOrientation classifier derived from physical
// K70 LSM6DSV accelerometer (milli-m/s^2, +X right, +Y upright, +Z face-up).
// Matches AppleUserHIDEventService::handleDeviceOrientationReport (0xFF0C/0x64..0x6A)
// and CoreMotion (usage - 0x64 => UIDeviceOrientation 0..6).
// Emits ONLY on confirmed state transitions after gravity-norm filtering,
// angle hysteresis, and 150 ms QTimer dwell debounce (zero streaming spam).
struct OrientationTracker {
    static constexpr uint64_t kQtimerHz = 19200000ULL;
    static constexpr uint64_t kInitDwellTicks = 960000ULL;   // 50 ms initial settle
    static constexpr uint64_t kSwitchDwellTicks = 2880000ULL; // 150 ms transition debounce
    static constexpr uint64_t kMinNormSq = 7355ULL * 7355ULL;   // ~0.75g
    static constexpr uint64_t kMaxNormSq = 12259ULL * 12259ULL; // ~1.25g
    static constexpr int32_t  kMaxAxis = 15000;
    static constexpr int32_t  kFaceEnter = 7500;  // ~50 deg from vertical
    static constexpr int32_t  kFaceExit  = 6400;  // ~41 deg hysteresis band
    static constexpr int32_t  kEdgeMin   = 5200;  // ~32 deg minimum vertical projection

    uint8_t committed = 0;
    uint8_t pending = 0;
    uint64_t pendingSince = 0;

    void reset() {
        committed = 0;
        pending = 0;
        pendingSince = 0;
    }

    static int32_t abs32(int32_t v) { return v < 0 ? -v : v; }

    uint8_t classify(int32_t ax, int32_t ay, int32_t az) const {
        const int32_t x = abs32(ax), y = abs32(ay), z = abs32(az);
        if (committed == 0) {
            if (z >= kFaceEnter && z >= x && z >= y) return az >= 0 ? 5u : 6u;
            if (y >= x && y >= z) return ay >= 0 ? 1u : 2u;
            if (x >= y && x >= z) return ax >= 0 ? 3u : 4u;
            return az >= 0 ? 5u : 6u;
        }
        const bool isFace = (committed == 5u || committed == 6u);
        if (z >= kFaceEnter && z > x && z > y) return az >= 0 ? 5u : 6u;
        if (isFace && z >= kFaceExit) return committed;
        if (y >= kEdgeMin && (int64_t)y * 10 >= (int64_t)x * 13) return ay >= 0 ? 1u : 2u;
        if (x >= kEdgeMin && (int64_t)x * 10 >= (int64_t)y * 13) return ax >= 0 ? 3u : 4u;
        return committed;
    }

    bool update(uint64_t ticks, const int32_t *v, unsigned count, uint8_t &outState, int32_t &outMask) {
        if (!ticks || !v || count != 3) return false;
        if (abs32(v[0]) > kMaxAxis || abs32(v[1]) > kMaxAxis || abs32(v[2]) > kMaxAxis) return false;
        const uint64_t normSq = (uint64_t)((int64_t)v[0] * v[0]) +
                                (uint64_t)((int64_t)v[1] * v[1]) +
                                (uint64_t)((int64_t)v[2] * v[2]);
        if (normSq < kMinNormSq || normSq > kMaxNormSq) return false;
        const uint8_t cand = classify(v[0], v[1], v[2]);
        if (cand < 1u || cand > 6u) return false;
        if (cand == committed) {
            pending = 0;
            pendingSince = 0;
            return false;
        }
        if (cand != pending) {
            pending = cand;
            pendingSince = ticks;
            return false;
        }
        // React sooner to a clean quarter turn. Retain the longer dwell for
        // face-up/down, weak projections and direction changes near 45 degrees.
        const bool edgeTurn = committed >= 1 && committed <= 4 && cand <= 4 &&
                              ((committed <= 2) != (cand <= 2)) &&
                              abs32(v[cand <= 2 ? 1 : 0]) >= 8100;
        const uint64_t need = committed == 0 ? kInitDwellTicks :
                              (edgeTurn ? kQtimerHz * 65 / 1000 : kSwitchDwellTicks);
        if (ticks < pendingSince || (ticks - pendingSince) < need) return false;
        committed = cand;
        pending = 0;
        pendingSince = 0;
        outState = committed;
        outMask = int32_t(1u << committed);
        return true;
    }
};

// Pure-integer IEEE-754 float32 -> saturating int64 milli-unit conversion
// (safe under -mgeneral-regs-only; handles large RGBC / atime_us values).
inline bool floatBitsToMilli64(uint32_t bits, int64_t &out) {
    const unsigned expRaw = (bits >> 23) & 0xffu;
    if (expRaw == 0xffu) return false; // NaN or Inf
    const int e = int(expRaw) - 127;
    if (expRaw == 0u || e < -20) { out = 0; return true; }
    if (e > 30) { out = (bits >> 31) ? -2000000000000LL : 2000000000000LL; return true; }
    const uint64_t mant = 0x800000ULL | (bits & 0x7fffffULL);
    uint64_t val = 0;
    if (e <= 23) {
        val = (mant * 1000ULL) >> (23 - e);
    } else {
        val = (mant * 1000ULL) << (e - 23);
    }
    if (val > 2000000000000ULL) val = 2000000000000ULL;
    out = (bits >> 31) ? -int64_t(val) : int64_t(val);
    return true;
}

// Compute calibrated TCS3720 illuminance in millilux from ambient_light_cal_strm float[8].
// Factory coefficients from vermeer tcs3720_fb_platform.als.coefficient (ref gain=11, atime=20000 us):
//   lux = +0.023611*C - 0.018811*R + 0.029642*G - 0.036867*B
// Prefers f[0] (DSP lux) when > 0; otherwise computes from RGBC channels f[4..7] with gain/atime scaling.
inline bool decodeTcs3720Millilux(const int64_t fMilli[8], int32_t &outMillilux) {
    if (!fMilli) return false;
    constexpr int64_t kMaxMillilux = 200000000LL; // 200,000 lux upper clamp
    if (fMilli[0] > 0) {
        const int64_t v = fMilli[0] > kMaxMillilux ? kMaxMillilux : fMilli[0];
        outMillilux = int32_t(v);
        return true;
    }
    const int64_t gainIdx = (fMilli[2] + 500LL) / 1000LL;
    const int64_t atimeUs = fMilli[3] / 1000LL;
    if (gainIdx < 0 || gainIdx > 14 || atimeUs < 1000 || atimeUs > 1000000) return false;
    if (fMilli[4] < 0 || fMilli[5] < 0 || fMilli[6] < 0 || fMilli[7] < 0) return false;
    const int64_t sum = 23611LL * fMilli[4] - 18811LL * fMilli[5] +
                        29642LL * fMilli[6] - 36867LL * fMilli[7];
    if (sum <= 0) {
        outMillilux = 0;
        return true;
    }
    // sum is in 1e-6 millilux units (since fMilli is in 1e-3 raw counts and coeffs are x1e6).
    int64_t mlux = ((sum / 1000LL) * 20000LL) / (atimeUs * 1000LL);
    if (gainIdx < 11) {
        const unsigned sh = unsigned(11 - gainIdx);
        if (mlux > (kMaxMillilux >> sh)) mlux = kMaxMillilux;
        else mlux <<= sh;
    } else if (gainIdx > 11) {
        mlux >>= unsigned(gainIdx - 11);
    }
    if (mlux < 0) mlux = 0;
    if (mlux > kMaxMillilux) mlux = kMaxMillilux;
    outMillilux = int32_t(mlux);
    return true;
}

// On-change throttle for ALS HID updates (min 200 ms interval, >=5% and >=500 mlux change).
struct AlsThrottle {
    static constexpr uint64_t kMinIntervalTicks = 3840000ULL; // 200 ms @ 19.2 MHz
    bool published = false;
    uint64_t lastTicks = 0;
    int32_t lastMlux = -1;

    void reset() {
        published = false;
        lastTicks = 0;
        lastMlux = -1;
    }

    bool shouldPublish(uint64_t ticks, int32_t mlux) const {
        if (!ticks || mlux < 0) return false;
        if (!published) return true;
        if (ticks < lastTicks || (ticks - lastTicks) < kMinIntervalTicks) return false;
        const int64_t diff = mlux >= lastMlux ? int64_t(mlux) - lastMlux : int64_t(lastMlux) - mlux;
        const bool zeroToggle = (mlux == 0) != (lastMlux == 0);
        const bool significant = diff >= 500LL && (diff * 20LL >= int64_t(lastMlux));
        return zeroToggle || significant;
    }

    void record(uint64_t ticks, int32_t mlux) {
        published = true;
        lastTicks = ticks;
        lastMlux = mlux;
    }
};

struct __attribute__((packed)) OrientationReport {
    uint8_t mask;
    uint64_t timestamp;
};
static_assert(sizeof(OrientationReport) == 9, "9-byte orientation + child timestamp report");

inline uint64_t nextMonotonicTimestamp(uint64_t now, uint64_t prev) {
    uint64_t ts = now ? now : 1ULL;
    if (ts <= prev) ts = prev + 1ULL;
    return ts;
}

inline bool encodeOrientationReport(uint8_t mask, uint64_t now, uint64_t &lastTs, OrientationReport &dst) {
    if (!mask || mask > 0x7fu || (mask & (mask - 1u)) != 0u) return false;
    lastTs = nextMonotonicTimestamp(now, lastTs);
    dst.mask = mask;
    dst.timestamp = lastTs;
    return true;
}

struct Descriptor {
    uint8_t data[64];unsigned n;
    bool build(unsigned slot) {
        n=0;
        if(slot==5) {
            // Discrete Device Orientation matched by HID SensorEvent Driver (0x20/0x8A).
            // AppleUserHIDEventService::parseDeviceOrientationElement parses 7x1-bit
            // usages 0xFF0C/0x64..0x6A (Unknown..FaceDown) + 1 padding bit = byte 0.
            // Physical Collection (0xFF00/0x23) with 8-byte 0xFF15/0x02 (TimeSyncTimestamp)
            // is parsed as ChildVendorMessage by IOHIDEventDriver and appended as child[0]
            // of kIOHIDEventTypeOrientation, satisfying CoreMotion's child + timestamp check
            // (eliminates "Event has no children" and "Skipping stale orientation (... @ 0)").
            const uint8_t orient[]={
                0x05,0x20,0x09,0x8a,0xa1,0x01,
                0x06,0x0c,0xff,0x19,0x64,0x29,0x6a,
                0x15,0x00,0x25,0x01,0x75,0x01,0x95,0x07,0x81,0x02,
                0x75,0x01,0x95,0x01,0x81,0x03,
                0x06,0x00,0xff,0x09,0x23,0xa1,0x00,
                0x15,0x00,0x26,0xff,0x00,
                0x06,0x15,0xff,0x09,0x02,
                0x75,0x08,0x95,0x08,0x81,0x02,
                0xc0,
                0xc0};
            static_assert(sizeof orient==54,"orientation+timestamp report descriptor");
            static_assert(sizeof orient<=sizeof data,"orientation report descriptor");
            n=sizeof orient;memcpy(data,orient,n);return true;
        }
        if(slot==3) {
            // IOHIDEventDriver::parseProximityElement sees Consumer 0x109.
            // Linear field with exactly two values. Do not expose ADC units.
            const uint8_t nearField[]={5,0x0c,9,1,0xa1,1,0x15,0,0x25,1,
                0x75,8,0x95,1,0x0a,9,1,0x81,2,0xc0};
            static_assert(sizeof nearField<=sizeof data,"proximity report descriptor");
            n=sizeof nearField;memcpy(data,nearField,n);return true;
        }
        if(slot==2) {
            // HID sensor Ambient Light (0x20/0x41):
            //   - Input (4 B): Illuminance (0x20/0x04D1) in millilux (Unit Exponent -3).
            //   - Feature (1 B): Connection Type PC Integrated (0x20/0x0830 = 1) so
            //     AppleHIDALS.plugin (AppleUSBALS::getConnectionType) sets Built-In=true.
            const uint8_t lux[]={
                0x05,0x20,0x09,0x41,0xa1,0x01,
                0x15,0x00,0x27,0xff,0xff,0xff,0x7f,
                0x55,0x0d,0x75,0x20,0x95,0x01,0x0a,0xd1,0x04,0x81,0x02,
                0x15,0x00,0x25,0x01,0x55,0x00,0x75,0x08,0x95,0x01,0x0a,0x30,0x08,0xb1,0x02,
                0xc0};
            static_assert(sizeof lux==40,"ALS report descriptor");
            static_assert(sizeof lux<=sizeof data,"ALS report descriptor");
            n=sizeof lux;memcpy(data,lux,n);return true;
        }
        if(slot!=0 && slot!=1 && slot!=4)return false;
        unsigned top=slot==0?0x73u:slot==1?0x7au:0x8bu;
        uint8_t vendor=slot==0?0x03u:slot==1?0x09u:0x0au;
        unsigned first=slot==0?0x453u:slot==1?0x457u:0x485u;
        // Outer AppleVendor Application (0xFF00, 3/9/10) for CoreMotion PrimaryUsage matching;
        // inner Sensor Physical (0x20, 0x73/0x7a/0x8b) for HID SensorEvent Driver matching.
        const uint8_t desc[]={
            0x06,0x00,0xff,0x09,vendor,0xa1,0x01,
            0x05,0x20,0x09,(uint8_t)top,0xa1,0x00,
            0x17,0x80,0x69,0x67,0xff,0x27,0x80,0x96,0x98,0x00,0x55,0x0d,
            0x75,32,0x95,3,0x0a,(uint8_t)first,4,0x0a,(uint8_t)(first+1),4,
            0x0a,(uint8_t)(first+2),4,0x81,2,0xc0,0xc0};
        static_assert(sizeof desc<=sizeof data,"motion report size");
        n=sizeof desc;memcpy(data,desc,n);return true;
    }
};
struct Stream {
    uint32_t epoch;uint64_t ticks;
    bool encode(uint32_t gen,unsigned slot,uint64_t stamp,const int32_t *v,unsigned count,Payload &dst) {
        if(!gen || gen<epoch || !stamp || (epoch==gen && stamp<=ticks) || !v)return false;
        if(slot==5){
            // One-hot bitmask for usages 0xFF0C/0x64..0x6A (bits 0..6, exactly one bit set).
            if(count!=1 || v[0]<=0 || v[0]>0x7f || (v[0]&(v[0]-1))!=0)return false;
            dst={{v[0],0,0}};epoch=gen;ticks=stamp;return true;
        }
        if(slot==2 || slot==3){
            if(count!=1 || v[0]<0 || (slot==3 && v[0]>1))return false;
            dst={{v[0],0,0}};epoch=gen;ticks=stamp;return true;
        }
        if(count!=3 ||
           (slot!=0 && slot!=1 && slot!=4))return false;
        Payload next={};
        for(unsigned i=0;i<3;i++){
            // SSC milli-m/s² to milli-g. Radians/s and microtesla retain the x1000 scaling.
            const int64_t x=slot==0?-(int64_t)v[i]:(int64_t)v[i];
            const int64_t y=slot==0?(x*100000+(x<0?-490332:490332))/980665:x;
            if(y>10000000 || y< -10000000)return false;
            next.axis[i]=(int32_t)y;
        }
        dst=next;epoch=gen;ticks=stamp;return true;
    }
};
}
