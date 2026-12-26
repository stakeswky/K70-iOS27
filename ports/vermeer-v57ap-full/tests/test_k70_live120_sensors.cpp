// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host UBSan unit tests for live120cam17 CoreMotion HID orientation child timestamp
// (0xFF00/0x23 + 0xFF15/0x02), DiscreteCurrent resubscribe snapshots, ALS Connection Type
// Feature (0x20/0x0830), ReportPoolSize/FeatureDescriptor slot rules, and TCS3720 ALS math.
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <cstdint>
#include "K70MotionFeature.h"
#include "K70MotionCurrent.h"

using namespace K70Motion;

static uint32_t f32bits(float f) {
    uint32_t b = 0;
    std::memcpy(&b, &f, sizeof(b));
    return b;
}

static void testSlot5DescriptorChildTimestampAndFeatures() {
    Descriptor d{};
    assert(d.build(5));
    assert(d.n == 54u);
    // Usage Page (Sensor 0x20), Usage (Device Orientation 0x8A), Collection (App)
    assert(d.data[0] == 0x05 && d.data[1] == 0x20);
    assert(d.data[2] == 0x09 && d.data[3] == 0x8a);
    assert(d.data[4] == 0xa1 && d.data[5] == 0x01);
    // Usage Page (0xFF0C), Usage Min 0x64, Usage Max 0x6A, 7x1-bit Data + 1x1-bit Const pad
    assert(d.data[6] == 0x06 && d.data[7] == 0x0c && d.data[8] == 0xff);
    assert(d.data[9] == 0x19 && d.data[10] == 0x64);
    assert(d.data[11] == 0x29 && d.data[12] == 0x6a);
    assert(d.data[17] == 0x75 && d.data[18] == 0x01);
    assert(d.data[19] == 0x95 && d.data[20] == 0x07);
    assert(d.data[21] == 0x81 && d.data[22] == 0x02);
    assert(d.data[23] == 0x75 && d.data[24] == 0x01);
    assert(d.data[25] == 0x95 && d.data[26] == 0x01);
    assert(d.data[27] == 0x81 && d.data[28] == 0x03);
    // Child Physical Collection: Usage Page 0xFF00, Usage 0x23 (ChildVendorMessage)
    assert(d.data[29] == 0x06 && d.data[30] == 0x00 && d.data[31] == 0xff);
    assert(d.data[32] == 0x09 && d.data[33] == 0x23);
    assert(d.data[34] == 0xa1 && d.data[35] == 0x00);
    // Child VendorDefined timestamp: LogicalMin 0..255 + Usage Page 0xFF15, Usage 0x02, 8x8-bit uint64 LE
    assert(d.data[36] == 0x15 && d.data[37] == 0x00 && d.data[38] == 0x26 && d.data[39] == 0xff && d.data[40] == 0x00);
    assert(d.data[41] == 0x06 && d.data[42] == 0x15 && d.data[43] == 0xff);
    assert(d.data[44] == 0x09 && d.data[45] == 0x02);
    assert(d.data[46] == 0x75 && d.data[47] == 0x08);
    assert(d.data[48] == 0x95 && d.data[49] == 0x08);
    assert(d.data[50] == 0x81 && d.data[51] == 0x02);
    // Close Physical Collection + Application Collection
    assert(d.data[52] == 0xc0 && d.data[53] == 0xc0);

    // Packed 9-byte OrientationReport + strictly monotonic non-zero timestamp helper.
    static_assert(sizeof(OrientationReport) == 9u, "OrientationReport must be 9 bytes");
    uint64_t lastTs = 0;
    const uint64_t ts1 = nextMonotonicTimestamp(0ULL, lastTs);
    assert(ts1 == 1ULL);
    lastTs = ts1;
    const uint64_t ts2 = nextMonotonicTimestamp(9936961351ULL, lastTs);
    assert(ts2 == 9936961351ULL);
    lastTs = ts2;
    // Repeated or backward host tick must still advance strictly monotonically (>0).
    const uint64_t ts3 = nextMonotonicTimestamp(9936961351ULL, lastTs);
    assert(ts3 == 9936961352ULL);
    lastTs = ts3;
    const uint64_t ts4 = nextMonotonicTimestamp(100ULL, lastTs);
    assert(ts4 == 9936961353ULL);

    OrientationReport rep{};
    uint64_t encLast = 0;
    assert(!encodeOrientationReport(0x00u, ts2, encLast, rep));
    assert(!encodeOrientationReport(0x06u, ts2, encLast, rep)); // multi-bit rejected
    assert(!encodeOrientationReport(0x80u, ts2, encLast, rep)); // bit 7 out of range
    assert(encodeOrientationReport(0x08u, ts2, encLast, rep));
    assert(rep.mask == 0x08u);
    assert(rep.timestamp == ts2 && encLast == ts2);
    uint8_t wire[9]{};
    std::memcpy(wire, &rep, sizeof(wire));
    assert(wire[0] == 0x08u);
    uint64_t decodedTs = 0;
    std::memcpy(&decodedTs, wire + 1, 8);
    assert(decodedTs == 9936961351ULL);
    // Repeated tick on next report advances strictly monotonically.
    OrientationReport rep2{};
    assert(encodeOrientationReport(0x02u, ts2, encLast, rep2));
    assert(rep2.mask == 0x02u && rep2.timestamp == ts2 + 1ULL && encLast == ts2 + 1ULL);

    // Slot 2 ALS descriptor: 40 bytes with 0x20/0x04D1 Input + 0x20/0x0830 Feature (PC Integrated).
    Descriptor dAls{};
    assert(dAls.build(2));
    assert(dAls.n == 40u);
    assert(dAls.data[0] == 0x05 && dAls.data[1] == 0x20);
    assert(dAls.data[2] == 0x09 && dAls.data[3] == 0x41);
    // Feature (0x20/0x0830) starts at offset 24: LogMin 0, LogMax 1, Unit Exp 0 (55 00),
    // RepSize 8, RepCount 1, Usage 0x0830 (0A 30 08), Feature Data|Var|Abs (B1 02), End Coll (C0).
    assert(dAls.data[24] == 0x15 && dAls.data[25] == 0x00 && dAls.data[26] == 0x25 && dAls.data[27] == 0x01);
    assert(dAls.data[28] == 0x55 && dAls.data[29] == 0x00);
    assert(dAls.data[34] == 0x0a && dAls.data[35] == 0x30 && dAls.data[36] == 0x08);
    assert(dAls.data[37] == 0xb1 && dAls.data[38] == 0x02 && dAls.data[39] == 0xc0);

    // ReportInterval only applies to continuous IMU slots 0 and 1 (never slot 5!).
    assert(configuredInterval(0, 100000) == 10000u);
    assert(configuredInterval(1, 100000) == 10000u);
    assert(configuredInterval(2, 20000) == 0u);
    assert(configuredInterval(3, 20000) == 0u);
    assert(configuredInterval(4, 50000) == 0u);
    assert(configuredInterval(5, 100000) == 0u);

    assert(Period::slotEnabled(0));
    assert(Period::slotEnabled(1));
    assert(!Period::slotEnabled(2));
    assert(!Period::slotEnabled(3));
    assert(!Period::slotEnabled(4));
    assert(!Period::slotEnabled(5));

    FeatureDescriptor fd{};
    assert(fd.build(0, true) && !fd.build(0, false));
    assert(fd.build(1, true) && !fd.build(1, false));
    assert(!fd.build(2, true) && fd.build(2, false));
    assert(fd.n == dAls.n && std::memcmp(fd.data, dAls.data, dAls.n) == 0);
    assert(fd.build(3, false) && !fd.build(3, true));
    assert(fd.build(4, false) && !fd.build(4, true));
    assert(!fd.build(5, true) && fd.build(5, false));
    assert(fd.n == d.n && std::memcmp(fd.data, d.data, d.n) == 0);

    // DiscreteCurrent resubscribe getReport snapshots (slots 2, 3, 5).
    DiscreteCurrent dcOrient{};
    uint8_t outBuf[16]{};
    // Empty before first physical sample (no synthetic replay!)
    assert(!dcOrient.copy(5u, 1u, 0u, 9u, outBuf));
    assert(!dcOrient.publish(5u, 1u, wire, 4u)); // wrong length rejected
    assert(!dcOrient.publish(0u, 1u, wire, 9u)); // continuous slot rejected
    assert(dcOrient.publish(5u, 1u, wire, 9u));
    assert(dcOrient.copy(5u, 1u, 0u, 9u, outBuf));
    assert(std::memcmp(outBuf, wire, 9u) == 0);
    assert(!dcOrient.copy(5u, 1u, 0u, 4u, outBuf)); // wrong length rejected
    assert(!dcOrient.copy(5u, 2u, 0u, 9u, outBuf)); // mismatched epoch rejected
    assert(!dcOrient.copy(5u, 1u, 1u, 9u, outBuf)); // non-zero reportId rejected

    DiscreteCurrent dcAls{};
    uint32_t alsVal = 51185u;
    assert(dcAls.publish(2u, 1u, &alsVal, 4u));
    uint32_t alsOut = 0;
    assert(dcAls.copy(2u, 1u, 0u, 4u, &alsOut));
    assert(alsOut == alsVal);
    dcAls.close();
    assert(!dcAls.copy(2u, 1u, 0u, 4u, &alsOut)); // closed refuses reads

    // Stream::encode slot 5 accepts only single-bit one-hot masks in 0x01..0x7f.
    Stream st{};
    Payload p{};
    int32_t badZero = 0, badMulti = 0x06, badHi = 0x80, badNeg = -1;
    assert(!st.encode(1, 5, 1000, &badZero, 1, p));
    assert(!st.encode(1, 5, 1000, &badMulti, 1, p));
    assert(!st.encode(1, 5, 1000, &badHi, 1, p));
    assert(!st.encode(1, 5, 1000, &badNeg, 1, p));
    int32_t three[3] = {0, 0, 9807};
    assert(!st.encode(1, 5, 1000, three, 3, p));

    uint64_t t = 1000;
    for (unsigned state = 0; state <= 6; state++) {
        int32_t mask = int32_t(1u << state);
        assert(st.encode(1, 5, t, &mask, 1, p));
        assert(p.axis[0] == mask);
        assert(!st.encode(1, 5, t, &mask, 1, p));
        t += 1000;
    }
}

static void testOrientationTracker() {
    OrientationTracker tr{};
    uint8_t state = 0;
    int32_t mask = 0;
    uint64_t t = 19200000ULL; // 1.0 s

    const int32_t k70Table[3] = {-225, 115, 9864};
    assert(!tr.update(t, k70Table, 3, state, mask));
    t += 480000ULL;
    assert(!tr.update(t, k70Table, 3, state, mask));
    t += 480000ULL;
    assert(tr.update(t, k70Table, 3, state, mask));
    assert(state == 5u && mask == 0x20);

    for (int i = 0; i < 500; i++) {
        t += 192000ULL;
        assert(!tr.update(t, k70Table, 3, state, mask));
    }

    const int32_t tiltedFaceUp[3] = {0, 6800, 7000};
    for (int i = 0; i < 40; i++) {
        t += 192000ULL;
        assert(!tr.update(t, tiltedFaceUp, 3, state, mask));
    }
    assert(tr.committed == 5u);

    const int32_t shock[3] = {0, 14500, 0};
    const int32_t freefall[3] = {0, 2000, 1000};
    for (int i = 0; i < 30; i++) {
        t += 192000ULL;
        assert(!tr.update(t, shock, 3, state, mask));
        t += 192000ULL;
        assert(!tr.update(t, freefall, 3, state, mask));
    }
    assert(tr.committed == 5u);

    const int32_t portrait[3] = {0, 9807, 0};
    for (int i = 0; i < 10; i++) {
        t += 192000ULL;
        assert(!tr.update(t, portrait, 3, state, mask));
    }
    assert(tr.committed == 5u);
    t += 192000ULL;
    assert(!tr.update(t, k70Table, 3, state, mask));

    struct Case { int32_t v[3]; uint8_t expectState; int32_t expectMask; };
    const Case cases[] = {
        {{0,  9807,     0}, 1u, 0x02},
        {{9807,  0,     0}, 3u, 0x08},
        {{-9807, 0,     0}, 4u, 0x10},
        {{0, -9807,     0}, 2u, 0x04},
        {{0,     0, -9807}, 6u, 0x40},
    };
    for (const auto &c : cases) {
        bool fired = false;
        for (int i = 0; i < 20; i++) {
            t += 192000ULL;
            if (tr.update(t, c.v, 3, state, mask)) {
                assert(!fired);
                assert(state == c.expectState && mask == c.expectMask);
                fired = true;
            }
        }
        assert(fired);
    }

    const int32_t portraitStart[3] = {0, 9807, 0};
    for (int i = 0; i < 20; i++) { t += 192000ULL; tr.update(t, portraitStart, 3, state, mask); }
    assert(tr.committed == 1u);
    const int32_t diag45[3] = {6935, 6935, 0};
    for (int i = 0; i < 40; i++) {
        t += 192000ULL;
        assert(!tr.update(t, diag45, 3, state, mask));
    }
    assert(tr.committed == 1u);

    tr.reset();
    assert(tr.committed == 0u && tr.pending == 0u && tr.pendingSince == 0ULL);
}

static void testTcs3720AlsAndThrottle() {
    const float rawSample[8] = {0.0f, 0.0f, 11.0f, 20000.0f, 1829.75f, 540.73f, 1105.85f, 396.69f};
    int64_t fMilli[8] = {};
    for (int i = 0; i < 8; i++) assert(floatBitsToMilli64(f32bits(rawSample[i]), fMilli[i]));

    int32_t mlux = -1;
    assert(decodeTcs3720Millilux(fMilli, mlux));
    assert(mlux >= 51175 && mlux <= 51195);

    int64_t g10[8]; std::memcpy(g10, fMilli, sizeof(g10)); g10[2] = 10000;
    int32_t mluxG10 = 0;
    assert(decodeTcs3720Millilux(g10, mluxG10));
    assert(mluxG10 == mlux * 2);

    int64_t g12[8]; std::memcpy(g12, fMilli, sizeof(g12)); g12[2] = 12000;
    int32_t mluxG12 = 0;
    assert(decodeTcs3720Millilux(g12, mluxG12));
    assert(mluxG12 == mlux / 2);

    int64_t a10[8]; std::memcpy(a10, fMilli, sizeof(a10)); a10[3] = 10000000;
    int32_t mluxA10 = 0;
    assert(decodeTcs3720Millilux(a10, mluxA10));
    assert(mluxA10 >= mlux * 2 - 2 && mluxA10 <= mlux * 2 + 2);

    int64_t nativeLux[8] = {};
    assert(floatBitsToMilli64(f32bits(123.45f), nativeLux[0]));
    int32_t mluxNative = 0;
    assert(decodeTcs3720Millilux(nativeLux, mluxNative));
    assert(mluxNative >= 123449 && mluxNative <= 123451);

    int64_t dark[8] = {0, 0, 11000, 20000000, 10000, 50000, 0, 50000};
    int32_t mluxDark = -1;
    assert(decodeTcs3720Millilux(dark, mluxDark) && mluxDark == 0);

    int64_t sun[8] = {0, 0, 0, 20000000, 65535000, 0, 65535000, 0};
    int32_t mluxSun = 0;
    assert(decodeTcs3720Millilux(sun, mluxSun) && mluxSun == 200000000);

    int64_t dummy = 0;
    assert(!floatBitsToMilli64(0x7fc00000u, dummy));
    assert(!floatBitsToMilli64(0x7f800000u, dummy));
    int64_t badGain[8]; std::memcpy(badGain, fMilli, sizeof(badGain)); badGain[2] = 20000;
    assert(!decodeTcs3720Millilux(badGain, mlux));
    int64_t badAtime[8]; std::memcpy(badAtime, fMilli, sizeof(badAtime)); badAtime[3] = 0;
    assert(!decodeTcs3720Millilux(badAtime, mlux));

    AlsThrottle th{};
    uint64_t t = 19200000ULL;
    assert(th.shouldPublish(t, 50000));
    t += 960000ULL;
    assert(th.shouldPublish(t, 50000));
    th.record(t, 50000);

    assert(!th.shouldPublish(t + 1920000ULL, 100000));
    t += 3840000ULL;
    assert(!th.shouldPublish(t, 51000));
    assert(th.shouldPublish(t, 53000));
    th.record(t, 53000);
    t += 3840000ULL;
    assert(th.shouldPublish(t, 0));
    th.record(t, 0);
    t += 3840000ULL;
    assert(th.shouldPublish(t, 100));
}

int main() {
    testSlot5DescriptorChildTimestampAndFeatures();
    testOrientationTracker();
    testTcs3720AlsAndThrottle();
    std::printf("host live120cam17 sensors: 54B orient child ts + DiscreteCurrent + 40B ALS feature + TCS3720 ok\n");
    return 0;
}
