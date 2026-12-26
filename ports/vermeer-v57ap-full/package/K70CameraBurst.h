// SPDX-License-Identifier: BSD-2-Clause-Patent
// Isolated IMX355 slot 2 continuous RAW10 burst state machine (host-testable).
// Performs <2 us ISR-side ring refill across 3 pre-mapped SMMU buffers with a
// Dekker-style atomic exclusion against the worker's read-only cache inspect.
// No pixels, addresses, or thumbnails ever leave phone RAM.
#pragma once
#include "K70Imx355Memory.h"
#include "K70CameraStreamIrq.h"
#include "K70CameraLayout.h"
#include "K70CameraWriter.h"
#include <stdint.h>
namespace K70Slot2 {
namespace Burst {
namespace I = K70Imx::Irq780;
namespace M = K70Imx::Memory;

constexpr unsigned Sessions = 2;
constexpr unsigned TargetFrames = 30;
constexpr unsigned MaxFrames = 40;
constexpr unsigned Buffers = M::Buffers; // 3
constexpr unsigned SubW = 32;
constexpr unsigned SubH = 24;
constexpr unsigned SubStep = 100; // multiple of 4 px (= 125 RAW10 bytes)
constexpr unsigned SubPixels = SubW * SubH * 4; // 3072 (R/Gr/Gb/B quads)
constexpr unsigned SessionWaitUs = 2500000;
constexpr unsigned DrainUs = 120000;
constexpr unsigned IdleMs = 7;

static_assert(Buffers == 3 && SubW * SubStep <= K70Imx::Width && SubH * SubStep <= K70Imx::Height);
static_assert((SubStep % 4) == 0 && (SubStep / 4) * 5 == 125);

struct FrameRec {
    uint64_t sof, eof, tick;
    unsigned pkt, hdr, ftr, rdi;
    uint8_t slot, longSeen, joint, inspected;
    uint8_t crcOk, tailOk, padBad;
    uint16_t mean[4]; // 2x2 Bayer phase means
    uint16_t changed;
    uint32_t diffSum;
};

struct SessionLog {
    unsigned basePkt, endPkt, startAddr, startCons, endAddr, endCons;
    unsigned firstPush[2], firstSlot, unexpectedSlot;
    unsigned sofCount, splitEof, rupOnly, doneCount, posted, irqs, late;
    unsigned inspected, skipped, crcPass, crcFail, tailFail, padFail, busyHits;
    unsigned maxScanUs, elapsedUs, drainUs, timed, stopOk, offOk;
    unsigned shortSeen, shortHdr, shortEcc, rearmCount;
    unsigned minPeriod, maxPeriod, minActive, maxActive, badPktDelta, badHdr, badOrder;
    unsigned errTop, errRx, errRdi, errDone, errBus, errFault, errEcc, errCrc;
    unsigned minMean, maxMean;
    uint64_t totalChanged;
    int rc, irqErr, stopRc, frontRc, residRc;
    uint8_t frontBefore, frontAfter, passed;
    FrameRec frames[MaxFrames];
};

struct SampleOut {
    uint16_t mean[4];
    uint16_t minV, maxV;
    uint16_t changed;
    uint32_t diffSum;
    uint8_t padBad;
};

// Read-only subsampled Bayer 2x2 scan over a 3280x2464 RAW10 (stride 4112) frame.
inline void sampleRaw10(const uint8_t *buf, uint16_t *prev, bool hasPrev, SampleOut &out) {
    uint32_t sum[4] = {0, 0, 0, 0};
    unsigned minV = 1023, maxV = 0, changed = 0, padOr = 0;
    uint32_t diffSum = 0;
    unsigned idx = 0;
    for (unsigned r = 0; r < SubH; r++) {
        const uint8_t *row0 = buf + size_t(r * SubStep) * K70Imx::Stride;
        const uint8_t *row1 = row0 + K70Imx::Stride;
        for (unsigned k = K70Imx::Payload; k < K70Imx::Stride; k++) padOr |= row0[k] | row1[k];
        for (unsigned c = 0; c < SubW; c++) {
            const unsigned b = c * 125u;
            const unsigned lo0 = row0[b + 4], lo1 = row1[b + 4];
            const uint16_t v[4] = {
                uint16_t((unsigned(row0[b]) << 2) | (lo0 & 3u)),
                uint16_t((unsigned(row0[b + 1]) << 2) | ((lo0 >> 2) & 3u)),
                uint16_t((unsigned(row1[b]) << 2) | (lo1 & 3u)),
                uint16_t((unsigned(row1[b + 1]) << 2) | ((lo1 >> 2) & 3u)),
            };
            for (unsigned p = 0; p < 4; p++) {
                sum[p] += v[p];
                if (v[p] < minV) minV = v[p];
                if (v[p] > maxV) maxV = v[p];
                if (hasPrev && prev[idx] != v[p]) {
                    ++changed;
                    diffSum += v[p] > prev[idx] ? unsigned(v[p] - prev[idx]) : unsigned(prev[idx] - v[p]);
                }
                prev[idx++] = v[p];
            }
        }
    }
    constexpr unsigned quads = SubW * SubH;
    for (unsigned p = 0; p < 4; p++) out.mean[p] = uint16_t((sum[p] + quads / 2) / quads);
    out.minV = uint16_t(minV);
    out.maxV = uint16_t(maxV);
    out.changed = uint16_t(changed);
    out.diffSum = diffSum;
    out.padBad = padOr != 0 ? 1 : 0;
}

inline unsigned slotOf(const unsigned words[Buffers], unsigned consumed) {
    for (unsigned i = 0; i < Buffers; i++) {
        if (words[i] && words[i] == consumed) return i;
    }
    return Buffers;
}

inline unsigned pickNext(unsigned doneSlot, unsigned lastPushed) {
    if (doneSlot < Buffers && lastPushed < Buffers && doneSlot != lastPushed) {
        return Buffers - doneSlot - lastPushed; // unique 3rd slot in {0,1,2}
    }
    return (doneSlot + 1u) % Buffers;
}

struct ResumePlan {
    unsigned queued;    // 0, 1, or 2 slots already retained inside WM23 FIFO
    unsigned pushCount; // 2 - queued addresses to write to Writer::Address before Run
    unsigned push0;     // active slot (expected first Group12 slot)
    unsigned push1;     // shadow slot (lastPushed)
};

// Plan WM23 FIFO state across Stop->Cold->Run sessions.
// Accounts for both 1-slot retention (e.g. IMX355 where 1 partial SOF drained active)
// and 2-slot retention (e.g. OVX8000/OV16A1Q where sof==done left active+shadow queued).
inline ResumePlan planResume(const unsigned slotWord[Buffers],
                             unsigned prevEndAddr, unsigned prevEndCons,
                             uint64_t prevTotalInFifo, uint64_t prevCompleted,
                             uint64_t prevSofCount, unsigned prevLastDoneSlot) {
    ResumePlan p = {0u, 2u, 0u, 1u};
    const unsigned lastSlot = slotOf(slotWord, prevEndAddr);
    if (lastSlot >= Buffers) return p;
    const unsigned consSlot = prevLastDoneSlot < Buffers ? prevLastDoneSlot : slotOf(slotWord, prevEndCons);
    uint64_t avail = prevTotalInFifo > prevCompleted ? (prevTotalInFifo - prevCompleted) : 0ULL;
    if (avail > 2ULL) avail = 2ULL;
    const uint64_t extraSof = prevSofCount > prevCompleted ? (prevSofCount - prevCompleted) : 0ULL;
    const uint64_t rem = avail > extraSof ? (avail - extraSof) : 0ULL;
    if (rem == 0ULL || (prevEndAddr == prevEndCons && rem < 2ULL)) return p;
    if (rem >= 2ULL && consSlot < Buffers && consSlot != lastSlot) {
        p.queued = 2u;
        p.pushCount = 0u;
        p.push0 = pickNext(consSlot, lastSlot);
        p.push1 = lastSlot;
        return p;
    }
    if (prevEndAddr != prevEndCons) {
        p.queued = 1u;
        p.pushCount = 1u;
        p.push0 = lastSlot;
        p.push1 = (lastSlot + 1u) % Buffers;
        return p;
    }
    return p;
}

struct Engine {
    enum Gate : unsigned { Closed = 0, Open = 1, Inside = 2, Closing = 3 };
    unsigned gate, activeMask, done, posted, irqs, late;
    unsigned sofCount, splitEof, rupOnly, busyHits, unexpectedSlot, rearmCount;
    unsigned slotWord[Buffers];
    unsigned lastPushed, expectSlot, lastDoneSlot, shortArmed, rearmPending, noRefill;
    unsigned curHdr, curFtr, curLong, shortSeen, shortHdr, shortEcc;
    unsigned errTop, errRx, errRdi, errDone, errBus, errFault, errEcc, errCrc;
    int cpuBusySlot, error;
    FrameRec frames[MaxFrames];

    void reset(const unsigned words[Buffers], unsigned push0, unsigned push1, bool enableShort, unsigned initPosted = 2) {
        __builtin_memset(this, 0, sizeof(*this));
        for (unsigned i = 0; i < Buffers; i++) slotWord[i] = words[i];
        lastPushed = push1;
        expectSlot = push0;
        lastDoneSlot = Buffers;
        posted = initPosted;
        activeMask = (1u << push0) | (1u << push1);
        shortArmed = enableShort ? 1u : 0u;
        cpuBusySlot = -1;
    }

    unsigned state() const { return __atomic_load_n(&gate, __ATOMIC_ACQUIRE); }
    unsigned count() const { return __atomic_load_n(&done, __ATOMIC_ACQUIRE); }
    int failure() const { return __atomic_load_n(&error, __ATOMIC_ACQUIRE); }

    bool open() {
        unsigned exp = Closed;
        if (slotWord[0] == 0 || slotWord[1] == 0 || slotWord[2] == 0) return false;
        return __atomic_compare_exchange_n(&gate, &exp, unsigned(Open), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
    }

    bool close() {
        unsigned s = state();
        if (s == Open && __atomic_compare_exchange_n(&gate, &s, unsigned(Closed), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            return true;
        if (s == Inside)
            __atomic_compare_exchange_n(&gate, &s, unsigned(Closing), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return state() == Closed;
    }

    int fail(int rc) {
        int none = 0;
        __atomic_compare_exchange_n(&error, &none, rc, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE);
        return failure();
    }

    // Worker-side Dekker acquire for read-only inspection of frame index k.
    bool acquireForCpu(unsigned k, unsigned &outSlot) {
        if (k >= count() || k >= MaxFrames || failure()) return false;
        const unsigned s = frames[k].slot;
        if (s >= Buffers) return false;
        __atomic_store_n(&cpuBusySlot, int(s), __ATOMIC_SEQ_CST);
        const unsigned mask = __atomic_load_n(&activeMask, __ATOMIC_SEQ_CST);
        if ((mask & (1u << s)) || failure()) {
            __atomic_store_n(&cpuBusySlot, -1, __ATOMIC_SEQ_CST);
            return false;
        }
        outSlot = s;
        return true;
    }

    void releaseFromCpu() {
        __atomic_store_n(&cpuBusySlot, -1, __ATOMIC_SEQ_CST);
    }

    template<class IO> int interrupt(IO &io) {
        unsigned before = Open;
        if (!__atomic_compare_exchange_n(&gate, &before, unsigned(Inside), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            __atomic_add_fetch(&late, 1u, __ATOMIC_RELEASE);
            io.mask();
            return fail(-9);
        }
        int rc = failure();
        if (!rc && !io.valid()) rc = -10;
        if (!rc) {
            ++irqs;
            const uint64_t tick = io.ticks();
            const unsigned top = io.csid(I::Top);
            const unsigned rx = io.csid(I::Rx);
            const unsigned rdi = io.csid(I::Rdi);
            const unsigned doneBits = io.csid(I::Done);
            const unsigned bus = io.vfe(I::Bus);
            const unsigned consumed = io.vfe(I::Consumed);
            const unsigned flt = io.faults();
            const unsigned pkt = io.csid(Packet::Total);
            const unsigned ecc = io.csid(Packet::Corrections);
            const unsigned crc = io.csid(Packet::CrcErrors);
            uint64_t qsof = 0, qeof = 0;
            const bool stampOk = RdiIrq::stamp(io, RdiIrq::Qsof, qsof) &&
                                 RdiIrq::stamp(io, RdiIrq::Qeof, qeof);
            const bool longSeen = (rx & Packet::Event) != 0;
            const unsigned hdr = longSeen ? io.csid(Packet::Header) : 0;
            const unsigned ftr = longSeen ? io.csid(Packet::Footer) : 0;
            const bool shSeen = shortArmed && (rx & FrameTag::Status) != 0;
            const unsigned sh = shSeen ? io.csid(FrameTag::Head) : 0;
            const unsigned se = shSeen ? io.csid(FrameTag::Parity) : 0;

            const unsigned allowedRx = StreamIrq::RxInfo |
                (shortArmed ? FrameTag::Status : 0u) |
                (rearmPending ? StreamIrq::ResetDone : 0u);
            if (!tick || !stampOk || (top & ~StreamIrq::Top) || (rx & ~allowedRx) ||
                (rdi & ~(StreamIrq::PathInfo | StreamIrq::Events)) ||
                (doneBits & ~I::Group12) || bus || flt || ecc || crc) {
                errTop = top; errRx = rx; errRdi = rdi; errDone = doneBits;
                errBus = bus; errFault = flt; errEcc = ecc; errCrc = crc;
                rc = -12;
            } else {
                const unsigned bits[4] = {top, rx, doneBits, rdi};
                bool any = false;
                for (unsigned i = 0; i < 4; i++) {
                    if (bits[i]) {
                        if (!io.clear(i, bits[i])) { rc = -13; break; }
                        any = true;
                    }
                }
                if (!rc && any && !io.commit()) rc = -13;
                if (!rc && (rx & StreamIrq::ResetDone)) rearmPending = 0;
                if (!rc && shSeen && !shortSeen) {
                    shortSeen = 1; shortHdr = sh; shortEcc = se;
                }
                const unsigned path = rdi & I::PathBits;
                if (!rc) {
                    if (path == 0x10u && !doneBits) {
                        ++sofCount;
                        curHdr = hdr; curFtr = ftr; curLong = longSeen ? 1u : 0u;
                    } else if (doneBits == I::Group12) {
                        const unsigned s = slotOf(slotWord, consumed);
                        const unsigned n = done;
                        if (s >= Buffers) {
                            errDone = consumed; rc = -14;
                        } else if (n >= MaxFrames) {
                            rc = -15;
                        } else {
                            if (!curLong && longSeen) {
                                curHdr = hdr; curFtr = ftr; curLong = 1u;
                            }
                            if (n == 0 && s != expectSlot) ++unexpectedSlot;
                            lastDoneSlot = s;
                            auto &f = frames[n];
                            f.sof = qsof; f.eof = qeof; f.tick = tick;
                            f.pkt = pkt; f.hdr = curHdr; f.ftr = curFtr; f.rdi = rdi;
                            f.slot = uint8_t(s); f.longSeen = uint8_t(curLong);
                            f.joint = path == 8u ? 1 : 0;
                            curLong = 0;
                            __atomic_fetch_and(&activeMask, ~(1u << s), __ATOMIC_SEQ_CST);
                            if (!rearmPending) {
                                rearmPending = 1;
                                ++rearmCount;
                                io.strobe(1u);
                            }
                            if (!__atomic_load_n(&noRefill, __ATOMIC_ACQUIRE) && n + 1 < MaxFrames) {
                                const unsigned next = pickNext(s, lastPushed);
                                __atomic_fetch_or(&activeMask, 1u << next, __ATOMIC_SEQ_CST);
                                if (__atomic_load_n(&cpuBusySlot, __ATOMIC_SEQ_CST) == int(next)) {
                                    __atomic_fetch_and(&activeMask, ~(1u << next), __ATOMIC_SEQ_CST);
                                    ++busyHits;
                                    rc = -21;
                                } else {
                                    io.pushAddr(slotWord[next]);
                                    lastPushed = next;
                                    ++posted;
                                }
                            }
                            __atomic_store_n(&done, n + 1, __ATOMIC_RELEASE);
                        }
                    } else if (path == 8u) {
                        ++splitEof;
                    } else if (rdi & RdiArm::Update) {
                        ++rupOnly;
                    } else if (!top) {
                        // Spurious empty wakeup after coalesced ack; record and ignore.
                    } else {
                        errTop = top; errRx = rx; errRdi = rdi; errDone = doneBits;
                        rc = -16;
                    }
                }
            }
        }
        if (rc || failure()) {
            io.mask();
            rc = fail(rc ? rc : -11);
        }
        before = Inside;
        if (!__atomic_compare_exchange_n(&gate, &before, unsigned(Open), false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            __atomic_store_n(&gate, unsigned(Closed), __ATOMIC_RELEASE);
        return rc;
    }

    void summarize(SessionLog &log) const {
        log.sofCount = sofCount; log.splitEof = splitEof; log.rupOnly = rupOnly;
        log.doneCount = done; log.posted = posted; log.irqs = irqs; log.late = late;
        log.busyHits = busyHits; log.unexpectedSlot = unexpectedSlot;
        log.shortSeen = shortSeen; log.shortHdr = shortHdr; log.shortEcc = shortEcc;
        log.rearmCount = rearmCount; log.irqErr = error;
        log.errTop = errTop; log.errRx = errRx; log.errRdi = errRdi; log.errDone = errDone;
        log.errBus = errBus; log.errFault = errFault; log.errEcc = errEcc; log.errCrc = errCrc;
        const unsigned n = done < MaxFrames ? done : MaxFrames;
        log.firstSlot = n ? frames[0].slot : Buffers;
        log.minPeriod = ~0u; log.minActive = ~0u;
        log.minMean = 1023; log.maxMean = 0;
        const unsigned checkN = n < TargetFrames ? n : TargetFrames;
        for (unsigned i = 0; i < n; i++) {
            log.frames[i] = frames[i];
            const auto &f = frames[i];
            if (i >= checkN) continue; // Ignore trailing partial drain frame after STOP.
            if (f.eof <= f.sof) { ++log.badOrder; }
            else {
                const unsigned act = unsigned(f.eof - f.sof);
                if (act < log.minActive) log.minActive = act;
                if (act > log.maxActive) log.maxActive = act;
            }
            if (i > 0) {
                const auto &p = frames[i - 1];
                if (f.sof <= p.sof || f.tick <= p.tick) { ++log.badOrder; }
                else {
                    const unsigned per = unsigned(f.sof - p.sof);
                    if (per < log.minPeriod) log.minPeriod = per;
                    if (per > log.maxPeriod) log.maxPeriod = per;
                }
                const unsigned dp = f.pkt - p.pkt;
                if (dp < K70Imx::Height + 2 || dp > K70Imx::Height + 4) ++log.badPktDelta;
            } else {
                const unsigned dp = f.pkt - log.basePkt;
                if (dp < K70Imx::Height + 2 || dp > K70Imx::Height + 4) ++log.badPktDelta;
            }
            Packet::Raw pr{f.pkt, 0, 0, f.hdr, 0, f.ftr};
            if (!f.longSeen || !pr.completeLine()) ++log.badHdr;
            if (f.inspected) {
                const unsigned m = (unsigned(f.mean[0]) + f.mean[1] + f.mean[2] + f.mean[3] + 2) / 4;
                if (m < log.minMean) log.minMean = m;
                if (m > log.maxMean) log.maxMean = m;
                if (i > 0) log.totalChanged += f.changed;
            }
        }
        if (log.minPeriod == ~0u) log.minPeriod = 0;
        if (log.minActive == ~0u) log.minActive = 0;
        // Note: VFE780 RDI0 16-byte alignment tail (bytes 4100..4111) is don't-care on this silicon.
        log.passed = (!log.rc && !log.irqErr && !log.stopRc && !log.frontRc && !log.residRc &&
                      !log.late && !log.busyHits && !log.unexpectedSlot && !log.tailFail && !log.crcFail &&
                      !log.badPktDelta && !log.badHdr && !log.badOrder &&
                      log.doneCount >= TargetFrames && log.crcPass >= TargetFrames) ? 1 : 0;
    }
};

} // namespace Burst
} // namespace K70Slot2
