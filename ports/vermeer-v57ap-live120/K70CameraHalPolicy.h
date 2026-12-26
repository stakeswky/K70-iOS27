// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure C/C++ host-testable policy & state helpers for ISP.mediacapture v15 (live120cam17):
// 1. Stream start/stop lifecycle with strict hwOk==false rollback (never emits StreamStarted
//    or starts timer when kernel rejects slot) and monotonic generation tokens to reject
//    stale async/timer frames across stop/restart.
// 2. Per-stream deduplicated real-frame-only FPS cadence tracker (reset cleanly on every START).
// 3. Atomic single-in-flight preview gate so timer ticks never pile up during pans/load.
// 4. Aspect-preserving preview dimension cap (keeps StillImage full-res while slashing
//    preview render latency and cameracaptured IOSurface RAM footprint).
// 5. Strict 8-bit SDR pixel-format sanitizer (maps x420/x422 -> 420v, xf20 -> 420f).
// 6. Multi-stripe RAW10 frame integrity checker (detects partial/zeroed DMA buffers beyond line 0).
// 7. Monotonic host-time PTS helper aligned to real sensor frame capture time.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef K70_PIXFMT_420F
#define K70_PIXFMT_420F 0x34323066u /* '420f' */
#define K70_PIXFMT_420V 0x34323076u /* '420v' */
#define K70_PIXFMT_X420 0x78343230u /* 'x420' */
#define K70_PIXFMT_XF20 0x78663230u /* 'xf20' */
#define K70_PIXFMT_X422 0x78343232u /* 'x422' */
#endif

typedef struct K70CadenceReport {
    double   fps30;
    double   newFps;
    double   avgMs;
    double   maxMs;
    uint32_t newCnt;
    uint32_t dupCnt;
    uint64_t seq;
} K70CadenceReport;

typedef struct K70StreamCadence {
    int64_t  winStartUs;
    int64_t  lastFrameUs;
    int64_t  maxGapUs;
    uint64_t prevSeq;
    uint32_t winCnt;
    uint32_t newCnt;
    uint32_t dupCnt;
} K70StreamCadence;

typedef struct K70StreamLifecycle {
    bool             running;
    bool             invalidated;
    uint64_t         streamGen;
    uint32_t         previewInFlight;
    uint32_t         previewDrops;
    uint32_t         emptyTicks;
    int64_t          lastPtsNs;
    K70StreamCadence cadence;
} K70StreamLifecycle;

static inline void k70_cadence_reset(K70StreamCadence *c) {
    if (!c) return;
    c->winStartUs = 0;
    c->lastFrameUs = 0;
    c->maxGapUs = 0;
    c->prevSeq = 0;
    c->winCnt = 0;
    c->newCnt = 0;
    c->dupCnt = 0;
}

static inline void k70_lifecycle_init(K70StreamLifecycle *lc) {
    if (!lc) return;
    lc->running = false;
    lc->invalidated = false;
    lc->streamGen = 0;
    lc->previewInFlight = 0;
    lc->previewDrops = 0;
    lc->emptyTicks = 0;
    lc->lastPtsNs = 0;
    k70_cadence_reset(&lc->cadence);
}

/* Commit stream start ONLY when hardware start succeeded (hwOk == true).
 * Returns true if the stream transitioned into running and sets *outGen;
 * returns false without modifying running/timer state if invalidated or !hwOk. */
static inline bool k70_lifecycle_commit_start(K70StreamLifecycle *lc, bool hwOk, uint64_t *outGen) {
    if (!lc || lc->invalidated || !hwOk) return false;
    lc->running = true;
    lc->streamGen += 1ULL;
    __atomic_store_n(&lc->previewInFlight, 0u, __ATOMIC_RELEASE);
    lc->previewDrops = 0u;
    lc->emptyTicks = 0u;
    lc->lastPtsNs = 0;
    k70_cadence_reset(&lc->cadence);
    if (outGen) *outGen = lc->streamGen;
    return true;
}

/* Stop stream and advance generation so any in-flight block from the prior run is rejected.
 * Returns true if the stream was running before stop. */
static inline bool k70_lifecycle_stop(K70StreamLifecycle *lc) {
    if (!lc) return false;
    const bool wasRunning = lc->running;
    lc->running = false;
    lc->streamGen += 1ULL;
    __atomic_store_n(&lc->previewInFlight, 0u, __ATOMIC_RELEASE);
    k70_cadence_reset(&lc->cadence);
    return wasRunning;
}

static inline bool k70_lifecycle_invalidate(K70StreamLifecycle *lc) {
    if (!lc) return false;
    lc->invalidated = true;
    return k70_lifecycle_stop(lc);
}

/* Returns true only if the stream is active and matches the generation token captured at schedule time. */
static inline bool k70_lifecycle_gen_active(const K70StreamLifecycle *lc, uint64_t gen, bool stillOnly) {
    if (!lc || lc->invalidated) return false;
    if (!stillOnly && !lc->running) return false;
    return (gen != 0ULL) && (lc->streamGen == gen);
}

/* Atomic single-in-flight preview gate to prevent stale preview frames from piling up on serial queues. */
static inline bool k70_lifecycle_try_enter_preview(K70StreamLifecycle *lc) {
    if (!lc) return false;
    uint32_t expected = 0u;
    if (__atomic_compare_exchange_n(&lc->previewInFlight, &expected, 1u, false,
                                    __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return true;
    }
    __atomic_add_fetch(&lc->previewDrops, 1u, __ATOMIC_RELAXED);
    return false;
}

static inline void k70_lifecycle_leave_preview(K70StreamLifecycle *lc) {
    if (!lc) return;
    __atomic_store_n(&lc->previewInFlight, 0u, __ATOMIC_RELEASE);
}

/* Call under the stream lock. Old cancelled timer callbacks may finish after
 * stop/reopen and must never open the new timer's single-in-flight gate. */
static inline bool k70_enter_generation22(K70StreamLifecycle *lc, uint64_t gen, bool still) {
    return k70_lifecycle_gen_active(lc, gen, still) && (still || k70_lifecycle_try_enter_preview(lc));
}
static inline void k70_leave_generation22(K70StreamLifecycle *lc, uint64_t gen) {
    if (k70_lifecycle_gen_active(lc, gen, false)) k70_lifecycle_leave_preview(lc);
}

/* Per-stream deduplicated real-frame cadence tracker.
 * Returns true every 30 delivered preview frames and fills *outReport. */
static inline bool k70_cadence_record(K70StreamCadence *c, int64_t nowUs,
                                      uint64_t curSeq, K70CadenceReport *outReport) {
    if (!c) return false;
    if (c->winStartUs == 0) {
        c->winStartUs = nowUs;
        c->lastFrameUs = nowUs;
        c->maxGapUs = 0;
        c->winCnt = 0;
        c->newCnt = 0;
        c->dupCnt = 0;
        c->prevSeq = curSeq;
        return false;
    }
    const int64_t gap = (nowUs > c->lastFrameUs) ? (nowUs - c->lastFrameUs) : 0;
    if (gap > c->maxGapUs) c->maxGapUs = gap;
    c->lastFrameUs = nowUs;
    c->winCnt += 1u;
    if (curSeq != 0ULL && curSeq != c->prevSeq) {
        c->newCnt += 1u;
        c->prevSeq = curSeq;
    } else {
        c->dupCnt += 1u;
    }
    if (c->winCnt >= 30u) {
        const int64_t span = nowUs - c->winStartUs;
        if (outReport) {
            outReport->fps30 = (span > 0) ? ((double)c->winCnt * 1000000.0 / (double)span) : 0.0;
            outReport->newFps = (span > 0) ? ((double)c->newCnt * 1000000.0 / (double)span) : 0.0;
            outReport->avgMs = (span > 0) ? ((double)span / ((double)c->winCnt * 1000.0)) : 0.0;
            outReport->maxMs = (double)c->maxGapUs / 1000.0;
            outReport->newCnt = c->newCnt;
            outReport->dupCnt = c->dupCnt;
            outReport->seq = curSeq;
        }
        c->winStartUs = nowUs;
        c->maxGapUs = 0;
        c->winCnt = 0;
        c->newCnt = 0;
        c->dupCnt = 0;
        return true;
    }
    return false;
}

/* Strictly sanitize 10-bit HDR pixel formats to 8-bit SDR equivalents. */
static inline uint32_t k70_sanitize_sdr_pixfmt(uint32_t pixfmt) {
    if (pixfmt == K70_PIXFMT_X420 || pixfmt == K70_PIXFMT_X422) return K70_PIXFMT_420V;
    if (pixfmt == K70_PIXFMT_XF20) return K70_PIXFMT_420F;
    return pixfmt;
}

/* Aspect-preserving preview dimension cap (8-pixel aligned so standard 1080p
 * stays exact 1920x1080 / 1440x1080 / 1728x1080 and 4:2:0 chroma stays aligned)
 * while StillImage keeps full resolution. */
static inline void k70_cap_preview_dims(int32_t inW, int32_t inH,
                                        int32_t maxW, int32_t maxH,
                                        int32_t *outW, int32_t *outH) {
    if (inW <= 0 || inH <= 0) {
        if (outW) *outW = inW;
        if (outH) *outH = inH;
        return;
    }
    if (maxW < 160) maxW = 160;
    if (maxH < 120) maxH = 120;
    int32_t w = inW;
    int32_t h = inH;
    if (w > maxW || h > maxH) {
        /* Scale by the tighter constraint while preserving exact aspect ratio. */
        if ((int64_t)w * (int64_t)maxH >= (int64_t)h * (int64_t)maxW) {
            w = maxW;
            h = (int32_t)(((int64_t)inH * (int64_t)maxW + (inW / 2)) / inW);
        } else {
            h = maxH;
            w = (int32_t)(((int64_t)inW * (int64_t)maxH + (inH / 2)) / inH);
        }
        w = (w + 4) & ~7;
        h = (h + 4) & ~7;
        if (w > maxW) w = maxW & ~7;
        if (h > maxH) h = maxH & ~7;
        if (w < 160) w = 160;
        if (h < 120) h = 120;
    }
    if (outW) *outW = w;
    if (outH) *outH = h;
}

/* Compute strictly monotonic frame PTS in nanoseconds aligned to real frame acquisition time.
 * Clamps frameHostNs into [nowNs - 120ms, nowNs] to reject stale/zero timestamps safely,
 * then enforces ptsNs > lastPtsNs. */
static inline int64_t k70_align_monotonic_pts_ns(int64_t nowNs, uint64_t frameHostNs, int64_t *ioLastPtsNs) {
    int64_t pts = nowNs;
    if (frameHostNs > 0ULL && frameHostNs <= (uint64_t)nowNs) {
        const uint64_t ageNs = (uint64_t)nowNs - frameHostNs;
        if (ageNs <= 120000000ULL) {
            pts = (int64_t)frameHostNs;
        }
    }
    if (ioLastPtsNs) {
        if (*ioLastPtsNs > 0 && pts <= *ioLastPtsNs) {
            pts = *ioLastPtsNs + 1000LL; /* +1 us strictly monotonic */
        }
        *ioLastPtsNs = pts;
    }
    return pts;
}

/* Multi-stripe RAW10 integrity check (top, 25%, 50%, 75%, bottom stripes).
 * Detects truncated/zeroed/torn DMA writes that line-0 CRC16 alone cannot catch.
 * Returns bitmask of valid non-zero stripes (0x1F = all 5 stripes populated). */
static inline uint32_t k70_raw10_stripe_mask(const uint8_t *raw, size_t dataBytes,
                                             uint32_t width, uint32_t height, uint32_t stride) {
    if (!raw || width < 64u || height < 64u) return 0u;
    const size_t minRow = ((size_t)width * 10u) / 8u;
    if (stride < minRow || (size_t)stride * (size_t)height > dataBytes) return 0u;
    const uint32_t rows[5] = {
        0u,
        height / 4u,
        height / 2u,
        (height * 3u) / 4u,
        height - 1u,
    };
    uint32_t mask = 0u;
    const size_t step = (minRow > 64u) ? (minRow / 16u) : 4u;
    for (uint32_t s = 0u; s < 5u; s++) {
        const uint8_t *row = raw + (size_t)rows[s] * (size_t)stride;
        uint32_t nonZero = 0u;
        for (size_t x = 0u; x < minRow; x += step) {
            if (row[x] != 0u) {
                nonZero = 1u;
                break;
            }
        }
        if (nonZero) mask |= (1u << s);
    }
    return mask;
}

static inline bool k70_raw10_stripes_valid(const uint8_t *raw, size_t dataBytes,
                                           uint32_t width, uint32_t height, uint32_t stride) {
    return k70_raw10_stripe_mask(raw, dataBytes, width, height, stride) == 0x1Fu;
}

/* Lightweight 32-bit FNV-1a digest over 5 stripes (32 samples/stripe) for frame-integrity tracing. */
static inline uint32_t k70_raw10_stripe_digest(const uint8_t *raw, size_t dataBytes,
                                               uint32_t width, uint32_t height, uint32_t stride) {
    if (!raw || width < 64u || height < 64u) return 0u;
    const size_t minRow = ((size_t)width * 10u) / 8u;
    if (stride < minRow || (size_t)stride * (size_t)height > dataBytes) return 0u;
    const uint32_t rows[5] = { 0u, height / 4u, height / 2u, (height * 3u) / 4u, height - 1u };
    const size_t step = (minRow > 32u) ? (minRow / 32u) : 1u;
    uint32_t h = 2166136261u;
    for (uint32_t s = 0u; s < 5u; s++) {
        const uint8_t *row = raw + (size_t)rows[s] * (size_t)stride;
        for (size_t x = 0u; x < minRow; x += step) {
            h ^= (uint32_t)row[x];
            h *= 16777619u;
        }
    }
    return h;
}

/* StillImage capture-request metadata key merge policy (pure C helper for unit testing). */
typedef struct K70StillIdentity {
    int64_t captureID;
    int64_t settingsID;
    int32_t captureType;
    int32_t bracketSeqNum;
    bool    hasCaptureID;
    bool    hasSettingsID;
    bool    hasCaptureType;
    bool    hasBracketSeqNum;
} K70StillIdentity;

static inline int64_t k70_resolve_still_capture_id(const K70StillIdentity *fromOpts,
                                                   int64_t fallbackActiveID) {
    if (fromOpts && fromOpts->hasCaptureID && fromOpts->captureID > 0) return fromOpts->captureID;
    if (fromOpts && fromOpts->hasSettingsID && fromOpts->settingsID > 0) return fromOpts->settingsID;
    if (fallbackActiveID > 0) return fallbackActiveID;
    return 0;
}

#ifdef __cplusplus
}
#endif
