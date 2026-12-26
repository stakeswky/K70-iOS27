// SPDX-License-Identifier: BSD-2-Clause-Patent
// Ultra-fast ARM64 NEON demosaic + optical barrel LDC undistortion + real digital zoom
// MIPI CSI-2 RAW10 -> NV12 / 10-bit NV12 / BGRA converter (DemosaicV7 for SM8550, lock-free safe).
//
// Key improvements over DemosaicV5:
// 1. Dynamic work-stealing 32-row strip scheduler across 4 big-core workers
//    (eliminates SM8550 Cortex-A510 fixed-band barrier tail-latency stalls!).
// 2. Dual-quality mode:
//    - Fast Preview (fastPreview==true && zoom<1.5): direct 2x2 quad-Bayer NEON demosaic
//      (3280x2464 -> 1640x1232 Y + 820x616 UV, 2.02 MP -> fits in SM8550 L2/L3 cache!)
//      + single-tap row-cached LDC warp into L1 stack rows + write-only memcpy to IOSurface
//      (4x fewer Stage 1 pixels, 4x fewer Stage 2 loads, 0 Stage 2 multiplies).
//    - High-Quality (still capture OR zoom>=1.5): full-res 3280x2464 3-line NEON bilinear
//      Bayer demosaic (active ROI only) + bilinear LDC warp + strict MSB-aligned 10-bit xf20.
// 3. Per-stage microsecond timing telemetry (stage1Us, stage2Us) for live profiling.
// 4. Frees intermediate YUV cache on stream stop via k70_demosaic_v6_release_cache().
// 5. Strict real-frame-only contract: never synthesizes mock/solid pixels; returns false on invalid input.
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>
#if defined(__APPLE__)
#include <os/lock.h>
#define K70_DM_LOCK_T os_unfair_lock
#define K70_DM_LOCK_INIT OS_UNFAIR_LOCK_INIT
#define K70_DM_LOCK(l) os_unfair_lock_lock(l)
#define K70_DM_UNLOCK(l) os_unfair_lock_unlock(l)
#else
#include <pthread.h>
#define K70_DM_LOCK_T pthread_mutex_t
#define K70_DM_LOCK_INIT PTHREAD_MUTEX_INITIALIZER
#define K70_DM_LOCK(l) pthread_mutex_lock(l)
#define K70_DM_UNLOCK(l) pthread_mutex_unlock(l)
#endif
#ifndef K70_DEMOSAIC_HAS_NEON
#if defined(__ARM_NEON) || defined(__ARM_NEON__)
#include <arm_neon.h>
#define K70_DEMOSAIC_HAS_NEON 1
#else
#define K70_DEMOSAIC_HAS_NEON 0
#endif
#elif K70_DEMOSAIC_HAS_NEON
#include <arm_neon.h>
#endif
#if defined(__APPLE__) && !defined(K70_DEMOSAIC_SINGLE_THREAD)
#include <dispatch/dispatch.h>
#define K70_DEMOSAIC_HAS_GCD 1
#else
#define K70_DEMOSAIC_HAS_GCD 0
#endif
#include "K70CameraShm.h"

#define K70_WARP_GX 64u
#define K70_WARP_GY 48u
#define K70_WORK_STRIP_ROWS 32u
#define K70_WORK_BIG_WORKERS 4u

typedef struct K70RawFrameDesc {
    const uint8_t *data;
    size_t   dataBytes;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t bayerOrder;   /* K70CamBayer */
    uint32_t blackLevel;   /* 10-bit black pedestal, typically 64 */
    uint8_t  quarterTurns; /* 0, 1 (90 CW), 2 (180), 3 (270 CW) */
    bool     mirrorX;
    float    zoomFactor;   /* >= 1.0f (<= 1.0f treated as 1.0f) */
    float    ldcK1;        /* radial barrel coeff (< 0 undistorts barrel, 0 = off) */
    float    ldcK2;        /* radial k2 coeff */
    bool     fastPreview;  /* true for live viewfinder; false for full-res still capture */
} K70RawFrameDesc;

typedef struct K70DemosaicTiming {
    int64_t  gainsUs;
    int64_t  stage1Us;
    int64_t  stage2Us;
    uint8_t  usedQuadPreview;
} K70DemosaicTiming;

typedef struct K70ToneGains {
    uint32_t gainR, gainG, gainB; /* Q12 fixed point */
    uint32_t black;
    uint32_t meanG;
    uint8_t  lutR[1024]; /* raw10 -> 8-bit sRGB R */
    uint8_t  lutG[1024]; /* raw10 -> 8-bit sRGB G */
    uint8_t  lutB[1024]; /* raw10 -> 8-bit sRGB B */
} K70ToneGains;

typedef struct K70AwbState {
    uint32_t initialized;
    uint32_t baseGain; /* Q12 */
    uint32_t wbR;      /* Q12 */
    uint32_t wbB;      /* Q12 */
} K70AwbState;

static K70_DM_LOCK_T gK70AwbLock = K70_DM_LOCK_INIT;
static K70_DM_LOCK_T gK70PreviewCacheLock = K70_DM_LOCK_INIT;
static K70_DM_LOCK_T gK70WarpGridLock = K70_DM_LOCK_INIT;
static K70AwbState gK70AwbState = { 0u, 4096u, 4096u, 4096u };
#if defined(K70_CAM22)
// Photo and preview use separate queues. A timing record belongs to the
// calling render thread, including the time spent joining its strip workers.
#define K70_RENDER_LOCAL __thread
#else
#define K70_RENDER_LOCAL
#endif
static K70_RENDER_LOCAL K70DemosaicTiming gK70LastDemosaicTiming = { 0, 0, 0, 0 };

static inline int64_t k70_now_us(void) {
    struct timespec ts = { 0, 0 };
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000LL + (int64_t)ts.tv_nsec / 1000LL;
}

static inline void k70_awb_reset(void) {
    K70_DM_LOCK(&gK70AwbLock);
    gK70AwbState.initialized = 0u;
    gK70AwbState.baseGain = 4096u;
    gK70AwbState.wbR = 4096u;
    gK70AwbState.wbB = 4096u;
    K70_DM_UNLOCK(&gK70AwbLock);
}

/* Reusable intermediate Y + half-res UV buffer (freed on k70_demosaic_v6_release_cache). */
typedef struct K70MidYuvCache {
    uint8_t *buf;
    size_t   capBytes;
    uint32_t w, h;
} K70MidYuvCache;

static K70MidYuvCache gK70MidYuv = { NULL, 0, 0, 0 };

#if defined(K70_CAM21)
static inline void k70_release_map21(void);
#endif
static inline void k70_demosaic_v6_release_cache(void) {
#if defined(K70_CAM21)
    k70_release_map21();
#endif
    K70_DM_LOCK(&gK70PreviewCacheLock);
    if (gK70MidYuv.buf) {
        free(gK70MidYuv.buf);
        gK70MidYuv.buf = NULL;
    }
    gK70MidYuv.capBytes = 0;
    gK70MidYuv.w = 0;
    gK70MidYuv.h = 0;
    K70_DM_UNLOCK(&gK70PreviewCacheLock);
}
static inline void k70_demosaic_v7_release_cache(void) { k70_demosaic_v6_release_cache(); }

/* Per-call intermediate YUV lease: fastPreview reuses compact (~3 MiB) preview cache;
 * full-res still allocates transient buffer and frees immediately on return (Jetsam-safe!). */
typedef struct K70MidYuvLease {
    uint8_t *y;
    uint8_t *uv;
    uint8_t *ownedHeap;
    bool     holdsPreviewLock;
} K70MidYuvLease;

static inline bool k70_mid_yuv_acquire(uint32_t midW, uint32_t midH, bool reusePreviewCache,
                                       K70MidYuvLease *lease) {
    if (!lease) return false;
    lease->y = NULL; lease->uv = NULL; lease->ownedHeap = NULL; lease->holdsPreviewLock = false;
    const size_t yBytes = (size_t)midW * (size_t)midH;
    const size_t uvW = (size_t)(midW >> 1) * 2u;
    const size_t uvH = (size_t)(midH >> 1);
    const size_t uvBytes = uvW * uvH;
    const size_t yAligned = (yBytes + 63u) & ~(size_t)63u;
    const size_t need = yAligned + uvBytes + 64u;
    if (reusePreviewCache && need <= (6u * 1024u * 1024u)) {
        K70_DM_LOCK(&gK70PreviewCacheLock);
        if (!gK70MidYuv.buf || gK70MidYuv.capBytes < need) {
            void *nb = NULL;
            if (posix_memalign(&nb, 64u, need) != 0 || !nb) {
                K70_DM_UNLOCK(&gK70PreviewCacheLock);
                return false;
            }
            free(gK70MidYuv.buf);
            gK70MidYuv.buf = (uint8_t *)nb;
            gK70MidYuv.capBytes = need;
        }
        gK70MidYuv.w = midW;
        gK70MidYuv.h = midH;
        lease->y = gK70MidYuv.buf;
        lease->uv = gK70MidYuv.buf + yAligned;
        lease->holdsPreviewLock = true;
        return true;
    }
    void *nb = NULL;
    if (posix_memalign(&nb, 64u, need) != 0 || !nb) return false;
    lease->ownedHeap = (uint8_t *)nb;
    lease->y = lease->ownedHeap;
    lease->uv = lease->ownedHeap + yAligned;
    return true;
}

static inline void k70_mid_yuv_release(K70MidYuvLease *lease) {
    if (!lease) return;
    if (lease->ownedHeap) {
        free(lease->ownedHeap);
        lease->ownedHeap = NULL;
    }
    if (lease->holdsPreviewLock) {
        lease->holdsPreviewLock = false;
        K70_DM_UNLOCK(&gK70PreviewCacheLock);
    }
    lease->y = NULL;
    lease->uv = NULL;
}

static inline const uint8_t *k70_srgb_lut_ptr(void) {
    static uint8_t cached[1024];
    static int ready = 0;
    if (!__atomic_load_n(&ready, __ATOMIC_ACQUIRE)) {
        for (uint32_t i = 0; i < 1024u; i++) {
            double x = (double)i / 1023.0;
            double y = (x <= 0.0031308) ? (12.92 * x) : (1.055 * pow(x, 1.0 / 2.4) - 0.055);
            int v = (int)(y * 255.0 + 0.5);
            if (v < 0) v = 0;
            if (v > 255) v = 255;
            cached[i] = (uint8_t)v;
        }
        __atomic_store_n(&ready, 1, __ATOMIC_RELEASE);
    }
    return cached;
}

static inline void k70_raw10_quad(const uint8_t *raw, uint32_t stride, uint32_t qx, uint32_t qy,
                                  uint32_t bayer, uint16_t *r, uint16_t *g, uint16_t *b) {
    const uint32_t x = qx << 1;
    const uint8_t *r0 = raw + (size_t)(qy << 1) * stride;
    const uint8_t *r1 = r0 + stride;
    const uint32_t grp = (x >> 2) * 5u;
    const uint32_t k = x & 2u;
    const uint8_t lo0 = r0[grp + 4];
    const uint8_t lo1 = r1[grp + 4];
    const uint16_t p00 = (uint16_t)(((uint32_t)r0[grp + k] << 2) | ((lo0 >> (2u * k)) & 3u));
    const uint16_t p01 = (uint16_t)(((uint32_t)r0[grp + k + 1] << 2) | ((lo0 >> (2u * k + 2u)) & 3u));
    const uint16_t p10 = (uint16_t)(((uint32_t)r1[grp + k] << 2) | ((lo1 >> (2u * k)) & 3u));
    const uint16_t p11 = (uint16_t)(((uint32_t)r1[grp + k + 1] << 2) | ((lo1 >> (2u * k + 2u)) & 3u));
    switch (bayer & 3u) {
        case K70_CAM_BAYER_RGGB: *r = p00; *g = (uint16_t)((p01 + p10 + 1u) >> 1); *b = p11; break;
        case K70_CAM_BAYER_GRBG: *r = p01; *g = (uint16_t)((p00 + p11 + 1u) >> 1); *b = p10; break;
        case K70_CAM_BAYER_GBRG: *r = p10; *g = (uint16_t)((p00 + p11 + 1u) >> 1); *b = p01; break;
        default:                 *r = p11; *g = (uint16_t)((p01 + p10 + 1u) >> 1); *b = p00; break;
    }
}

static inline void k70_build_channel_lut(uint8_t out[1024], const uint8_t srgb[1024],
                                         uint32_t black, uint32_t gainQ12) {
    for (uint32_t v = 0; v < 1024u; v++) {
        uint32_t lin = (v > black) ? (v - black) : 0u;
        uint32_t scaled = (lin * gainQ12) >> 12;
        if (scaled > 1023u) scaled = 1023u;
        out[v] = srgb[scaled];
    }
}

static inline void k70_estimate_gains(const K70RawFrameDesc *src, K70ToneGains *tg) {
    const uint32_t qw = src->width >> 1;
    const uint32_t qh = src->height >> 1;
    const uint32_t blk = src->blackLevel < 512u ? src->blackLevel : 64u;
    const uint32_t sx = qw > 32u ? qw / 32u : 1u;
    const uint32_t sy = qh > 24u ? qh / 24u : 1u;
    uint64_t sr = 0, sg = 0, sb = 0, cnt = 0;
    uint64_t usr = 0, usg = 0, usb = 0, ucnt = 0;
    for (uint32_t y = sy / 2u; y < qh; y += sy) {
        for (uint32_t x = sx / 2u; x < qw; x += sx) {
            uint16_t r, g, b;
            k70_raw10_quad(src->data, src->stride, x, y, src->bayerOrder, &r, &g, &b);
            uint32_t lr = r > blk ? (uint32_t)(r - blk) : 0u;
            uint32_t lg = g > blk ? (uint32_t)(g - blk) : 0u;
            uint32_t lb = b > blk ? (uint32_t)(b - blk) : 0u;
            sr += lr; sg += lg; sb += lb; ++cnt;
            if (r < 990u && g < 990u && b < 990u) {
                usr += lr; usg += lg; usb += lb; ++ucnt;
            }
        }
    }
    if (!cnt) cnt = 1u;
    const uint32_t mgAll = (uint32_t)(sg / cnt);
    const uint32_t mr = (uint32_t)(ucnt >= 16u ? (usr / ucnt) : (sr / cnt));
    const uint32_t mg = (uint32_t)(ucnt >= 16u ? (usg / ucnt) : mgAll);
    const uint32_t mb = (uint32_t)(ucnt >= 16u ? (usb / ucnt) : (sb / cnt));
    tg->black = blk;
    tg->meanG = mgAll;

    uint32_t baseGain = 4096u;
    if (mgAll >= 6u && mgAll < 190u) {
        baseGain = (190u * 4096u) / mgAll;
        if (baseGain > 12288u) baseGain = 12288u;
    }
    uint32_t wbR = 4096u, wbB = 4096u;
    if (mg >= 8u && mr >= 4u && mb >= 4u) {
        wbR = (mg * 4096u) / mr;
        wbB = (mg * 4096u) / mb;
        if (wbR < 3072u) wbR = 3072u;
        if (wbR > 9216u) wbR = 9216u;
        if (wbB < 3072u) wbB = 3072u;
        if (wbB > 9216u) wbB = 9216u;
    }

    K70_DM_LOCK(&gK70AwbLock);
    if (!gK70AwbState.initialized) {
        gK70AwbState.initialized = 1u;
        gK70AwbState.baseGain = baseGain;
        gK70AwbState.wbR = wbR;
        gK70AwbState.wbB = wbB;
    } else {
        gK70AwbState.baseGain = (gK70AwbState.baseGain * 3u + baseGain + 2u) >> 2;
        gK70AwbState.wbR      = (gK70AwbState.wbR * 3u + wbR + 2u) >> 2;
        gK70AwbState.wbB      = (gK70AwbState.wbB * 3u + wbB + 2u) >> 2;
    }
    tg->gainG = gK70AwbState.baseGain;
    tg->gainR = (uint32_t)(((uint64_t)tg->gainG * gK70AwbState.wbR) >> 12);
    tg->gainB = (uint32_t)(((uint64_t)tg->gainG * gK70AwbState.wbB) >> 12);
    K70_DM_UNLOCK(&gK70AwbLock);

    const uint8_t *srgb = k70_srgb_lut_ptr();
    k70_build_channel_lut(tg->lutR, srgb, blk, tg->gainR);
    k70_build_channel_lut(tg->lutG, srgb, blk, tg->gainG);
    k70_build_channel_lut(tg->lutB, srgb, blk, tg->gainB);
}

static inline bool k70_valid_raw(const K70RawFrameDesc *s) {
    if (!s || !s->data || s->width < 64u || s->height < 64u || s->width > 8192u ||
        s->height > 8192u || (s->width & 3u) || (s->height & 3u))
        return false;
    const size_t minRow = ((size_t)s->width * 10u) / 8u;
    if (s->stride < minRow || (size_t)s->stride * s->height > s->dataBytes)
        return false;
    return true;
}

static inline uint8_t k70_clamp8(int v) {
    return (uint8_t)(v < 0 ? 0 : (v > 255 ? 255 : v));
}

/* Fast MIPI CSI-2 RAW10 row unpacker (4 pixels per 5 bytes) -> uint16_t[width] in L1 cache. */
static inline void k70_unpack_raw10_row_v6(const uint8_t *srcRow, uint32_t width, uint16_t *dst) {
    const uint8_t *p = srcRow;
    uint16_t *o = dst;
    uint32_t g = width >> 2;
#if K70_DEMOSAIC_HAS_NEON
    while (g >= 4u) {
        const uint8_t lo0 = p[4], lo1 = p[9], lo2 = p[14], lo3 = p[19];
        const uint8_t tmp[16] = {
            p[0], p[1], p[2], p[3],
            p[5], p[6], p[7], p[8],
            p[10], p[11], p[12], p[13],
            p[15], p[16], p[17], p[18]
        };
        const uint8_t ltmp[16] = {
            (uint8_t)(lo0 & 3u), (uint8_t)((lo0 >> 2) & 3u), (uint8_t)((lo0 >> 4) & 3u), (uint8_t)((lo0 >> 6) & 3u),
            (uint8_t)(lo1 & 3u), (uint8_t)((lo1 >> 2) & 3u), (uint8_t)((lo1 >> 4) & 3u), (uint8_t)((lo1 >> 6) & 3u),
            (uint8_t)(lo2 & 3u), (uint8_t)((lo2 >> 2) & 3u), (uint8_t)((lo2 >> 4) & 3u), (uint8_t)((lo2 >> 6) & 3u),
            (uint8_t)(lo3 & 3u), (uint8_t)((lo3 >> 2) & 3u), (uint8_t)((lo3 >> 4) & 3u), (uint8_t)((lo3 >> 6) & 3u),
        };
        uint8x16_t hi = vld1q_u8(tmp);
        uint8x16_t lo = vld1q_u8(ltmp);
        vst1q_u16(o,     vorrq_u16(vshll_n_u8(vget_low_u8(hi),  2), vmovl_u8(vget_low_u8(lo))));
        vst1q_u16(o + 8, vorrq_u16(vshll_n_u8(vget_high_u8(hi), 2), vmovl_u8(vget_high_u8(lo))));
        p += 20;
        o += 16;
        g -= 4u;
    }
#endif
    while (g--) {
        const uint32_t lo = p[4];
        o[0] = (uint16_t)(((uint32_t)p[0] << 2) | (lo & 3u));
        o[1] = (uint16_t)(((uint32_t)p[1] << 2) | ((lo >> 2) & 3u));
        o[2] = (uint16_t)(((uint32_t)p[2] << 2) | ((lo >> 4) & 3u));
        o[3] = (uint16_t)(((uint32_t)p[3] << 2) | ((lo >> 6) & 3u));
        p += 5;
        o += 4;
    }
}

static inline void k70_rgb_pair_to_yuv_scalar(
    uint8_t r0, uint8_t g0, uint8_t b0,
    uint8_t r1, uint8_t g1, uint8_t b1,
    bool fullRange, bool wantChroma,
    uint8_t *dstY, uint8_t *dstUV)
{
    if (fullRange) {
        dstY[0] = k70_clamp8((77 * (int)r0 + 150 * (int)g0 + 29 * (int)b0 + 128) >> 8);
        dstY[1] = k70_clamp8((77 * (int)r1 + 150 * (int)g1 + 29 * (int)b1 + 128) >> 8);
        if (wantChroma) {
            const int rm = ((int)r0 + (int)r1 + 1) >> 1;
            const int gm = ((int)g0 + (int)g1 + 1) >> 1;
            const int bm = ((int)b0 + (int)b1 + 1) >> 1;
            dstUV[0] = k70_clamp8(((-43 * rm - 85 * gm + 128 * bm + 128) >> 8) + 128);
            dstUV[1] = k70_clamp8(((128 * rm - 107 * gm - 21 * bm + 128) >> 8) + 128);
        }
    } else {
        dstY[0] = k70_clamp8(16 + ((47 * (int)r0 + 157 * (int)g0 + 16 * (int)b0 + 128) >> 8));
        dstY[1] = k70_clamp8(16 + ((47 * (int)r1 + 157 * (int)g1 + 16 * (int)b1 + 128) >> 8));
        if (wantChroma) {
            const int rm = ((int)r0 + (int)r1 + 1) >> 1;
            const int gm = ((int)g0 + (int)g1 + 1) >> 1;
            const int bm = ((int)b0 + (int)b1 + 1) >> 1;
            dstUV[0] = k70_clamp8(((-26 * rm - 87 * gm + 112 * bm + 128) >> 8) + 128);
            dstUV[1] = k70_clamp8(((112 * rm - 102 * gm - 10 * bm + 128) >> 8) + 128);
        }
    }
}

#if K70_DEMOSAIC_HAS_NEON
static inline void k70_neon_rgb8x2_to_yuv(
    uint8x8_t vr0, uint8x8_t vg0, uint8x8_t vb0,
    uint8x8_t vr1, uint8x8_t vg1, uint8x8_t vb1,
    bool fullRange, bool wantChroma,
    uint8_t *dstY, uint8_t *dstUV)
{
    uint8x8_t vy0, vy1;
    if (fullRange) {
        const uint8x8_t cR = vdup_n_u8(77), cG = vdup_n_u8(150), cB = vdup_n_u8(29);
        vy0 = vrshrn_n_u16(vmlal_u8(vmlal_u8(vmull_u8(vr0, cR), vg0, cG), vb0, cB), 8);
        vy1 = vrshrn_n_u16(vmlal_u8(vmlal_u8(vmull_u8(vr1, cR), vg1, cG), vb1, cB), 8);
    } else {
        const uint8x8_t cR = vdup_n_u8(47), cG = vdup_n_u8(157), cB = vdup_n_u8(16), c16 = vdup_n_u8(16);
        vy0 = vadd_u8(c16, vrshrn_n_u16(vmlal_u8(vmlal_u8(vmull_u8(vr0, cR), vg0, cG), vb0, cB), 8));
        vy1 = vadd_u8(c16, vrshrn_n_u16(vmlal_u8(vmlal_u8(vmull_u8(vr1, cR), vg1, cG), vb1, cB), 8));
    }
    uint8x8x2_t yPair = { { vy0, vy1 } };
    vst2_u8(dstY, yPair);

    if (wantChroma) {
        int16x8_t rm = vreinterpretq_s16_u16(vmovl_u8(vrhadd_u8(vr0, vr1)));
        int16x8_t gm = vreinterpretq_s16_u16(vmovl_u8(vrhadd_u8(vg0, vg1)));
        int16x8_t bm = vreinterpretq_s16_u16(vmovl_u8(vrhadd_u8(vb0, vb1)));
        int16x8_t uAcc, vAcc;
        if (fullRange) {
            uAcc = vmlsq_n_s16(vmlsq_n_s16(vshlq_n_s16(bm, 7), rm, 43), gm, 85);
            vAcc = vmlsq_n_s16(vmlsq_n_s16(vshlq_n_s16(rm, 7), gm, 107), bm, 21);
        } else {
            uAcc = vmlsq_n_s16(vmlsq_n_s16(vmulq_n_s16(bm, 112), rm, 26), gm, 87);
            vAcc = vmlsq_n_s16(vmlsq_n_s16(vmulq_n_s16(rm, 112), gm, 102), bm, 10);
        }
        uint8x8_t vu = vqmovun_s16(vaddq_s16(vrshrq_n_s16(uAcc, 8), vdupq_n_s16(128)));
        uint8x8_t vv = vqmovun_s16(vaddq_s16(vrshrq_n_s16(vAcc, 8), vdupq_n_s16(128)));
        uint8x8x2_t uvPair = { { vu, vv } };
        vst2_u8(dstUV, uvPair);
    }
}

static inline uint16x8_t k70_avg4_u16(uint16x8_t a, uint16x8_t b, uint16x8_t c, uint16x8_t d) {
    uint16x8_t s0 = vaddq_u16(a, b);
    uint16x8_t s1 = vaddq_u16(c, d);
    return vshrq_n_u16(vaddq_u16(vaddq_u16(s0, s1), vdupq_n_u16(2)), 2);
}

static inline void k70_neon_emit_16_yuv(
    uint16x8_t r0v, uint16x8_t g0v, uint16x8_t b0v,
    uint16x8_t r1v, uint16x8_t g1v, uint16x8_t b1v,
    const uint8_t *lR, const uint8_t *lG, const uint8_t *lB,
    bool fullRange, bool wantChroma,
    uint8_t *dstY, uint8_t *dstUV)
{
    uint16_t rr0[8], gg0[8], bb0[8], rr1[8], gg1[8], bb1[8];
    vst1q_u16(rr0, r0v); vst1q_u16(gg0, g0v); vst1q_u16(bb0, b0v);
    vst1q_u16(rr1, r1v); vst1q_u16(gg1, g1v); vst1q_u16(bb1, b1v);

    uint8_t r0b[8], g0b[8], b0b[8], r1b[8], g1b[8], b1b[8];
    for (int i = 0; i < 8; i++) {
        r0b[i] = lR[rr0[i]]; g0b[i] = lG[gg0[i]]; b0b[i] = lB[bb0[i]];
        r1b[i] = lR[rr1[i]]; g1b[i] = lG[gg1[i]]; b1b[i] = lB[bb1[i]];
    }
    k70_neon_rgb8x2_to_yuv(vld1_u8(r0b), vld1_u8(g0b), vld1_u8(b0b),
                           vld1_u8(r1b), vld1_u8(g1b), vld1_u8(b1b),
                           fullRange, wantChroma, dstY, dstUV);
}
#endif

/* ============================================================================
 * Stage 1A (FAST PREVIEW): Direct 2x2 Quad-Bayer -> midY[srcW/2 x srcH/2] + midUV
 * Each 5 bytes of RAW10 row0 + row1 gives 2 complete quads (2 output Y pixels,
 * 1 UV pair on even quad rows). 4x fewer pixels & fits SM8550 L2/L3 cache!
 * ============================================================================ */
static inline void k70_demosaic_quad_row_v6(
    const uint8_t *r0, const uint8_t *r1,
    uint32_t quadW, uint32_t bayer,
    const K70ToneGains *tg, bool fullRange, bool wantChroma,
    uint8_t *dstY, uint8_t *dstUV)
{
    const uint8_t *lR = tg->lutR;
    const uint8_t *lG = tg->lutG;
    const uint8_t *lB = tg->lutB;
    const uint8_t *p0 = r0;
    const uint8_t *p1 = r1;
    uint32_t qx = 0u;

#if K70_DEMOSAIC_HAS_NEON
    /* Process 16 quads (= 32 raw pixels = 40 raw bytes/row) per iteration! */
    for (; qx + 16u <= quadW; qx += 16u) {
        uint8_t r0b[8], g0b[8], b0b[8], r1b[8], g1b[8], b1b[8];
        for (int i = 0; i < 8; i++) {
            const uint32_t lo0 = p0[4];
            const uint32_t lo1 = p1[4];
            /* Even quad (qx + 2*i) */
            const uint32_t a00 = ((uint32_t)p0[0] << 2) | (lo0 & 3u);
            const uint32_t a01 = ((uint32_t)p0[1] << 2) | ((lo0 >> 2) & 3u);
            const uint32_t a10 = ((uint32_t)p1[0] << 2) | (lo1 & 3u);
            const uint32_t a11 = ((uint32_t)p1[1] << 2) | ((lo1 >> 2) & 3u);
            /* Odd quad (qx + 2*i + 1) */
            const uint32_t b00 = ((uint32_t)p0[2] << 2) | ((lo0 >> 4) & 3u);
            const uint32_t b01 = ((uint32_t)p0[3] << 2) | ((lo0 >> 6) & 3u);
            const uint32_t b10 = ((uint32_t)p1[2] << 2) | ((lo1 >> 4) & 3u);
            const uint32_t b11 = ((uint32_t)p1[3] << 2) | ((lo1 >> 6) & 3u);
            p0 += 5; p1 += 5;

            switch (bayer & 3u) {
                case K70_CAM_BAYER_RGGB:
                    r0b[i] = lR[a00]; g0b[i] = lG[(a01 + a10 + 1u) >> 1]; b0b[i] = lB[a11];
                    r1b[i] = lR[b00]; g1b[i] = lG[(b01 + b10 + 1u) >> 1]; b1b[i] = lB[b11];
                    break;
                case K70_CAM_BAYER_GRBG:
                    r0b[i] = lR[a01]; g0b[i] = lG[(a00 + a11 + 1u) >> 1]; b0b[i] = lB[a10];
                    r1b[i] = lR[b01]; g1b[i] = lG[(b00 + b11 + 1u) >> 1]; b1b[i] = lB[b10];
                    break;
                case K70_CAM_BAYER_GBRG:
                    r0b[i] = lR[a10]; g0b[i] = lG[(a00 + a11 + 1u) >> 1]; b0b[i] = lB[a01];
                    r1b[i] = lR[b10]; g1b[i] = lG[(b00 + b11 + 1u) >> 1]; b1b[i] = lB[b01];
                    break;
                default:
                    r0b[i] = lR[a11]; g0b[i] = lG[(a01 + a10 + 1u) >> 1]; b0b[i] = lB[a00];
                    r1b[i] = lR[b11]; g1b[i] = lG[(b01 + b10 + 1u) >> 1]; b1b[i] = lB[b00];
                    break;
            }
        }
        k70_neon_rgb8x2_to_yuv(vld1_u8(r0b), vld1_u8(g0b), vld1_u8(b0b),
                               vld1_u8(r1b), vld1_u8(g1b), vld1_u8(b1b),
                               fullRange, wantChroma, dstY + qx, dstUV ? (dstUV + qx) : NULL);
    }
#endif
    /* Tail pairs (2 quads = 5 raw bytes) */
    for (; qx + 2u <= quadW; qx += 2u) {
        const uint32_t lo0 = p0[4];
        const uint32_t lo1 = p1[4];
        const uint32_t a00 = ((uint32_t)p0[0] << 2) | (lo0 & 3u);
        const uint32_t a01 = ((uint32_t)p0[1] << 2) | ((lo0 >> 2) & 3u);
        const uint32_t a10 = ((uint32_t)p1[0] << 2) | (lo1 & 3u);
        const uint32_t a11 = ((uint32_t)p1[1] << 2) | ((lo1 >> 2) & 3u);
        const uint32_t b00 = ((uint32_t)p0[2] << 2) | ((lo0 >> 4) & 3u);
        const uint32_t b01 = ((uint32_t)p0[3] << 2) | ((lo0 >> 6) & 3u);
        const uint32_t b10 = ((uint32_t)p1[2] << 2) | ((lo1 >> 4) & 3u);
        const uint32_t b11 = ((uint32_t)p1[3] << 2) | ((lo1 >> 6) & 3u);
        p0 += 5; p1 += 5;

        uint8_t r0v, g0v, b0v, r1v, g1v, b1v;
        switch (bayer & 3u) {
            case K70_CAM_BAYER_RGGB:
                r0v = lR[a00]; g0v = lG[(a01 + a10 + 1u) >> 1]; b0v = lB[a11];
                r1v = lR[b00]; g1v = lG[(b01 + b10 + 1u) >> 1]; b1v = lB[b11];
                break;
            case K70_CAM_BAYER_GRBG:
                r0v = lR[a01]; g0v = lG[(a00 + a11 + 1u) >> 1]; b0v = lB[a10];
                r1v = lR[b01]; g1v = lG[(b00 + b11 + 1u) >> 1]; b1v = lB[b10];
                break;
            case K70_CAM_BAYER_GBRG:
                r0v = lR[a10]; g0v = lG[(a00 + a11 + 1u) >> 1]; b0v = lB[a01];
                r1v = lR[b10]; g1v = lG[(b00 + b11 + 1u) >> 1]; b1v = lB[b01];
                break;
            default:
                r0v = lR[a11]; g0v = lG[(a01 + a10 + 1u) >> 1]; b0v = lB[a00];
                r1v = lR[b11]; g1v = lG[(b01 + b10 + 1u) >> 1]; b1v = lB[b00];
                break;
        }
        k70_rgb_pair_to_yuv_scalar(r0v, g0v, b0v, r1v, g1v, b1v, fullRange, wantChroma,
                                   dstY + qx, dstUV ? (dstUV + qx) : NULL);
    }
}

/* ============================================================================
 * Stage 1B (HIGH QUALITY / FULL-RES): 3-line NEON bilinear Bayer demosaic
 * ============================================================================ */
static inline void k70_demosaic_px_scalar(
    const uint16_t *prev, const uint16_t *cur, const uint16_t *next,
    uint32_t x, uint32_t width, bool isRedRow, uint32_t rCol,
    const K70ToneGains *tg, uint8_t *outR, uint8_t *outG, uint8_t *outB)
{
    const uint32_t xl = (x > 0u) ? (x - 1u) : 1u;
    const uint32_t xr = (x + 1u < width) ? (x + 1u) : (width - 2u);
    const bool isRCol = ((x & 1u) == rCol);
    uint32_t rr, gg, bb;
    if (isRedRow) {
        if (isRCol) {
            rr = cur[x];
            gg = ((uint32_t)cur[xl] + cur[xr] + prev[x] + next[x] + 2u) >> 2;
            bb = ((uint32_t)prev[xl] + prev[xr] + next[xl] + next[xr] + 2u) >> 2;
        } else {
            gg = cur[x];
            rr = ((uint32_t)cur[xl] + cur[xr] + 1u) >> 1;
            bb = ((uint32_t)prev[x] + next[x] + 1u) >> 1;
        }
    } else {
        if (isRCol) {
            gg = cur[x];
            rr = ((uint32_t)prev[x] + next[x] + 1u) >> 1;
            bb = ((uint32_t)cur[xl] + cur[xr] + 1u) >> 1;
        } else {
            bb = cur[x];
            gg = ((uint32_t)cur[xl] + cur[xr] + prev[x] + next[x] + 2u) >> 2;
            rr = ((uint32_t)prev[xl] + prev[xr] + next[xl] + next[xr] + 2u) >> 2;
        }
    }
    *outR = tg->lutR[rr];
    *outG = tg->lutG[gg];
    *outB = tg->lutB[bb];
}

static inline void k70_demosaic_row_fullres_yuv_v6(
    const uint16_t *prev, const uint16_t *cur, const uint16_t *next,
    uint32_t width, uint32_t sy, uint32_t bayer,
    const K70ToneGains *tg, bool fullRange, bool wantChroma,
    uint8_t *dstY, uint8_t *dstUV)
{
    const uint32_t rRow = (bayer >> 1) & 1u;
    const uint32_t rCol = bayer & 1u;
    const bool isRedRow = ((sy & 1u) == rRow);

    {
        uint8_t r0, g0, b0, r1, g1, b1;
        k70_demosaic_px_scalar(prev, cur, next, 0u, width, isRedRow, rCol, tg, &r0, &g0, &b0);
        k70_demosaic_px_scalar(prev, cur, next, 1u, width, isRedRow, rCol, tg, &r1, &g1, &b1);
        k70_rgb_pair_to_yuv_scalar(r0, g0, b0, r1, g1, b1, fullRange, wantChroma, dstY, dstUV);
    }

    uint32_t x = 2u;
#if K70_DEMOSAIC_HAS_NEON
    const uint8_t *lR = tg->lutR;
    const uint8_t *lG = tg->lutG;
    const uint8_t *lB = tg->lutB;
    if (isRedRow) {
        if (rCol == 0u) {
            for (; x + 16u <= width - 2u; x += 16u) {
                uint16x8x2_t c  = vld2q_u16(cur + x);
                uint16x8x2_t cL = vld2q_u16(cur + x - 2u);
                uint16x8x2_t cR = vld2q_u16(cur + x + 2u);
                uint16x8x2_t p  = vld2q_u16(prev + x);
                uint16x8x2_t pL = vld2q_u16(prev + x - 2u);
                uint16x8x2_t n  = vld2q_u16(next + x);
                uint16x8x2_t nL = vld2q_u16(next + x - 2u);
                k70_neon_emit_16_yuv(
                    c.val[0],
                    k70_avg4_u16(cL.val[1], c.val[1], p.val[0], n.val[0]),
                    k70_avg4_u16(pL.val[1], p.val[1], nL.val[1], n.val[1]),
                    vrhaddq_u16(c.val[0], cR.val[0]),
                    c.val[1],
                    vrhaddq_u16(p.val[1], n.val[1]),
                    lR, lG, lB, fullRange, wantChroma, dstY + x, dstUV ? (dstUV + x) : NULL);
            }
        } else {
            for (; x + 16u <= width - 2u; x += 16u) {
                uint16x8x2_t c  = vld2q_u16(cur + x);
                uint16x8x2_t cL = vld2q_u16(cur + x - 2u);
                uint16x8x2_t cR = vld2q_u16(cur + x + 2u);
                uint16x8x2_t p  = vld2q_u16(prev + x);
                uint16x8x2_t pR = vld2q_u16(prev + x + 2u);
                uint16x8x2_t n  = vld2q_u16(next + x);
                uint16x8x2_t nR = vld2q_u16(next + x + 2u);
                k70_neon_emit_16_yuv(
                    vrhaddq_u16(cL.val[1], c.val[1]),
                    c.val[0],
                    vrhaddq_u16(p.val[0], n.val[0]),
                    c.val[1],
                    k70_avg4_u16(c.val[0], cR.val[0], p.val[1], n.val[1]),
                    k70_avg4_u16(p.val[0], pR.val[0], n.val[0], nR.val[0]),
                    lR, lG, lB, fullRange, wantChroma, dstY + x, dstUV ? (dstUV + x) : NULL);
            }
        }
    } else {
        if (rCol == 0u) {
            for (; x + 16u <= width - 2u; x += 16u) {
                uint16x8x2_t c  = vld2q_u16(cur + x);
                uint16x8x2_t cL = vld2q_u16(cur + x - 2u);
                uint16x8x2_t cR = vld2q_u16(cur + x + 2u);
                uint16x8x2_t p  = vld2q_u16(prev + x);
                uint16x8x2_t pR = vld2q_u16(prev + x + 2u);
                uint16x8x2_t n  = vld2q_u16(next + x);
                uint16x8x2_t nR = vld2q_u16(next + x + 2u);
                k70_neon_emit_16_yuv(
                    vrhaddq_u16(p.val[0], n.val[0]),
                    c.val[0],
                    vrhaddq_u16(cL.val[1], c.val[1]),
                    k70_avg4_u16(p.val[0], pR.val[0], n.val[0], nR.val[0]),
                    k70_avg4_u16(c.val[0], cR.val[0], p.val[1], n.val[1]),
                    c.val[1],
                    lR, lG, lB, fullRange, wantChroma, dstY + x, dstUV ? (dstUV + x) : NULL);
            }
        } else {
            for (; x + 16u <= width - 2u; x += 16u) {
                uint16x8x2_t c  = vld2q_u16(cur + x);
                uint16x8x2_t cL = vld2q_u16(cur + x - 2u);
                uint16x8x2_t cR = vld2q_u16(cur + x + 2u);
                uint16x8x2_t p  = vld2q_u16(prev + x);
                uint16x8x2_t pL = vld2q_u16(prev + x - 2u);
                uint16x8x2_t n  = vld2q_u16(next + x);
                uint16x8x2_t nL = vld2q_u16(next + x - 2u);
                k70_neon_emit_16_yuv(
                    k70_avg4_u16(pL.val[1], p.val[1], nL.val[1], n.val[1]),
                    k70_avg4_u16(cL.val[1], c.val[1], p.val[0], n.val[0]),
                    c.val[0],
                    vrhaddq_u16(p.val[1], n.val[1]),
                    c.val[1],
                    vrhaddq_u16(c.val[0], cR.val[0]),
                    lR, lG, lB, fullRange, wantChroma, dstY + x, dstUV ? (dstUV + x) : NULL);
            }
        }
    }
#endif

    for (; x < width; x += 2u) {
        uint8_t r0, g0, b0, r1, g1, b1;
        k70_demosaic_px_scalar(prev, cur, next, x, width, isRedRow, rCol, tg, &r0, &g0, &b0);
        k70_demosaic_px_scalar(prev, cur, next, x + 1u, width, isRedRow, rCol, tg, &r1, &g1, &b1);
        k70_rgb_pair_to_yuv_scalar(r0, g0, b0, r1, g1, b1, fullRange, wantChroma,
                                   dstY + x, dstUV ? (dstUV + x) : NULL);
    }
}

typedef struct K70RowWindowV6 {
    uint16_t *slot[3];
    uint32_t  rowIdx[3];
} K70RowWindowV6;

static inline void k70_row_window_get3_v6(
    K70RowWindowV6 *w, const uint8_t *raw, size_t rawStride,
    uint32_t srcW, uint32_t srcH, uint32_t sy,
    const uint16_t **outPrev, const uint16_t **outCur, const uint16_t **outNext)
{
    const uint32_t want[3] = {
        (sy > 0u) ? (sy - 1u) : 1u,
        sy,
        (sy + 1u < srcH) ? (sy + 1u) : (srcH - 2u),
    };
    const uint16_t *ptrs[3] = { NULL, NULL, NULL };
    bool used[3] = { false, false, false };
    for (int k = 0; k < 3; k++) {
        for (int s = 0; s < 3; s++) {
            if (w->rowIdx[s] == want[k]) {
                ptrs[k] = w->slot[s];
                used[s] = true;
                break;
            }
        }
    }
    for (int k = 0; k < 3; k++) {
        if (ptrs[k]) continue;
        int pick = 0;
        for (int s = 0; s < 3; s++) {
            if (!used[s]) { pick = s; break; }
        }
        k70_unpack_raw10_row_v6(raw + (size_t)want[k] * rawStride, srcW, w->slot[pick]);
        w->rowIdx[pick] = want[k];
        used[pick] = true;
        ptrs[k] = w->slot[pick];
    }
    *outPrev = ptrs[0];
    *outCur  = ptrs[1];
    *outNext = ptrs[2];
}

/* Cached 65x49 Q16 fixed-point warp grid (targets midW x midH directly!). */
typedef struct K70WarpGridCacheV6 {
    uint32_t midW, midH, dstW, dstH;
    uint8_t  turns;
    bool     mirrorX;
    int32_t  zoomQ8;
    int32_t  k1Q12;
    int32_t  k2Q12;
    uint32_t minMidY;
    uint32_t maxMidY; /* inclusive */
    int32_t  gxX[K70_WARP_GY + 1u][K70_WARP_GX + 1u];
    int32_t  gxY[K70_WARP_GY + 1u][K70_WARP_GX + 1u];
    uint32_t cellX[K70_WARP_GX + 1u];
    uint32_t cellY[K70_WARP_GY + 1u];
} K70WarpGridCacheV6;

static K70WarpGridCacheV6 gK70WarpGridV6;

static inline void k70_get_warp_grid_v7(
    uint32_t midW, uint32_t midH, uint32_t dw, uint32_t dh,
    uint8_t quarterTurns, bool mirrorX, float zoomFactor, float ldcK1, float ldcK2,
    K70WarpGridCacheV6 *outGrid)
{
    K70_DM_LOCK(&gK70WarpGridLock);
    const uint8_t turns = quarterTurns & 3u;
    float z = zoomFactor;
    if (!(z >= 1.0f)) z = 1.0f;
    if (z > 16.0f) z = 16.0f;
    float k1 = ldcK1;
    float k2 = ldcK2;
    if (k1 < -0.45f) k1 = -0.45f;
    if (k1 >  0.25f) k1 =  0.25f;
    if (k2 < -0.20f) k2 = -0.20f;
    if (k2 >  0.20f) k2 =  0.20f;

    const int32_t zoomQ8 = (int32_t)(z * 256.0f + 0.5f);
    const int32_t k1Q12  = (int32_t)(k1 * 4096.0f + (k1 >= 0.0f ? 0.5f : -0.5f));
    const int32_t k2Q12  = (int32_t)(k2 * 4096.0f + (k2 >= 0.0f ? 0.5f : -0.5f));

    if (gK70WarpGridV6.midW == midW && gK70WarpGridV6.midH == midH &&
        gK70WarpGridV6.dstW == dw && gK70WarpGridV6.dstH == dh &&
        gK70WarpGridV6.turns == turns && gK70WarpGridV6.mirrorX == mirrorX &&
        gK70WarpGridV6.zoomQ8 == zoomQ8 && gK70WarpGridV6.k1Q12 == k1Q12 &&
        gK70WarpGridV6.k2Q12 == k2Q12) {
        *outGrid = gK70WarpGridV6;
        K70_DM_UNLOCK(&gK70WarpGridLock);
        return;
    }

    const double ow = (double)((turns & 1u) ? midH : midW);
    const double oh = (double)((turns & 1u) ? midW : midH);
    double cropW = ow, cropH = oh;
    if (ow * (double)dh > (double)dw * oh) {
        cropW = (oh * (double)dw) / (double)dh;
        if (cropW < 2.0) cropW = 2.0;
    } else if (ow * (double)dh < (double)dw * oh) {
        cropH = (ow * (double)dh) / (double)dw;
        if (cropH < 2.0) cropH = 2.0;
    }

    const double hw = (cropW - 1.0) * 0.5;
    const double hh = (cropH - 1.0) * 0.5;
    const double rDiag = hypot(hw, hh);
    const double invRDiag = (rDiag > 1e-6) ? (1.0 / rDiag) : 1.0;
    const double ax = hw * invRDiag;
    const double ay = hh * invRDiag;
    const double dk1 = (double)k1Q12 / 4096.0;
    const double dk2 = (double)k2Q12 / 4096.0;
    const double dz  = (double)zoomQ8 / 256.0;

    double maxEdge = 0.01;
    for (int i = 0; i <= 64; i++) {
        const double t = (double)i / 64.0;
        {
            const double u = t * ax, v = ay;
            const double r2 = u * u + v * v;
            const double f = 1.0 + dk1 * r2 + dk2 * r2 * r2;
            const double fx = fabs(t * f), fy = fabs(f);
            if (fx > maxEdge) maxEdge = fx;
            if (fy > maxEdge) maxEdge = fy;
        }
        {
            const double u = ax, v = t * ay;
            const double r2 = u * u + v * v;
            const double f = 1.0 + dk1 * r2 + dk2 * r2 * r2;
            const double fx = fabs(f), fy = fabs(t * f);
            if (fx > maxEdge) maxEdge = fx;
            if (fy > maxEdge) maxEdge = fy;
        }
    }
    const double invEdge = 1.0 / maxEdge;

    for (uint32_t gx = 0; gx <= K70_WARP_GX; gx++) {
        gK70WarpGridV6.cellX[gx] = (gx == K70_WARP_GX) ? dw : (uint32_t)(((uint64_t)gx * dw) / K70_WARP_GX);
    }
    for (uint32_t gy = 0; gy <= K70_WARP_GY; gy++) {
        gK70WarpGridV6.cellY[gy] = (gy == K70_WARP_GY) ? dh : (uint32_t)(((uint64_t)gy * dh) / K70_WARP_GY);
    }

    const double cxMid = (double)(midW - 1u) * 0.5;
    const double cyMid = (double)(midH - 1u) * 0.5;
    const double maxXQ = (double)(midW - 1u) * 65536.0;
    const double maxYQ = (double)(midH - 1u) * 65536.0;

    uint32_t minY = midH - 1u;
    uint32_t maxY = 0u;

    for (uint32_t gy = 0; gy <= K70_WARP_GY; gy++) {
        const double dyPos = (gy == K70_WARP_GY) ? (double)(dh - 1u) : (double)gK70WarpGridV6.cellY[gy];
        const double ny = (dh > 1u) ? ((2.0 * dyPos / (double)(dh - 1u)) - 1.0) : 0.0;
        for (uint32_t gx = 0; gx <= K70_WARP_GX; gx++) {
            const double dxPos = (gx == K70_WARP_GX) ? (double)(dw - 1u) : (double)gK70WarpGridV6.cellX[gx];
            double nx = (dw > 1u) ? ((2.0 * dxPos / (double)(dw - 1u)) - 1.0) : 0.0;
            if (mirrorX) nx = -nx;

            const double u = (nx / dz) * ax;
            const double v = (ny / dz) * ay;
            const double r2 = u * u + v * v;
            const double f = (1.0 + dk1 * r2 + dk2 * r2 * r2) * invEdge;
            const double ox = u * rDiag * f;
            const double oy = v * rDiag * f;

            double sx, sy;
            switch (turns) {
                case 1u: sx = cxMid - oy; sy = cyMid + ox; break;
                case 2u: sx = cxMid - ox; sy = cyMid - oy; break;
                case 3u: sx = cxMid + oy; sy = cyMid - ox; break;
                default: sx = cxMid + ox; sy = cyMid + oy; break;
            }
            double qx = sx * 65536.0;
            double qy = sy * 65536.0;
            if (qx < 0.0) qx = 0.0;
            if (qx > maxXQ) qx = maxXQ;
            if (qy < 0.0) qy = 0.0;
            if (qy > maxYQ) qy = maxYQ;
            gK70WarpGridV6.gxX[gy][gx] = (int32_t)(qx + 0.5);
            gK70WarpGridV6.gxY[gy][gx] = (int32_t)(qy + 0.5);

            const uint32_t iy = (uint32_t)(gK70WarpGridV6.gxY[gy][gx] >> 16);
            if (iy < minY) minY = iy;
            if (iy + 1u > maxY) maxY = iy + 1u;
        }
    }
    minY = (minY >= 2u) ? ((minY - 2u) & ~1u) : 0u;
    maxY = (maxY + 2u < midH) ? ((maxY + 2u) | 1u) : (midH - 1u);
    if (maxY >= midH) maxY = midH - 1u;

    gK70WarpGridV6.midW = midW;
    gK70WarpGridV6.midH = midH;
    gK70WarpGridV6.dstW = dw;
    gK70WarpGridV6.dstH = dh;
    gK70WarpGridV6.turns = turns;
    gK70WarpGridV6.mirrorX = mirrorX;
    gK70WarpGridV6.zoomQ8 = zoomQ8;
    gK70WarpGridV6.k1Q12 = k1Q12;
    gK70WarpGridV6.k2Q12 = k2Q12;
    gK70WarpGridV6.minMidY = minY;
    gK70WarpGridV6.maxMidY = maxY;
    *outGrid = gK70WarpGridV6;
    K70_DM_UNLOCK(&gK70WarpGridLock);
}

/* ============================================================================
 * Stage 1 Runners (Dynamic Work-Stealing over 32-row strips on 4 big cores)
 * ============================================================================ */
static inline void k70_stage1_quad_strip(
    const K70RawFrameDesc *src, const K70ToneGains *tg, bool fullRange,
    uint8_t *midY, uint8_t *midUV, uint32_t qy0, uint32_t qy1)
{
    const uint32_t quadW = src->width >> 1;
    const uint32_t quadH = src->height >> 1;
    const uint32_t bayer = src->bayerOrder & 3u;
    const uint8_t *raw = src->data;
    const size_t rawStride = (size_t)src->stride;
    const size_t uvRowStride = (size_t)(quadW >> 1) * 2u;

    for (uint32_t qy = qy0; qy < qy1; qy++) {
        const uint8_t *r0 = raw + (size_t)(qy << 1) * rawStride;
        const uint8_t *r1 = r0 + rawStride;
        const bool wantChroma = ((qy & 1u) == 0u) && ((qy >> 1) < (quadH >> 1));
        uint8_t *dstY = midY + (size_t)qy * quadW;
        uint8_t *dstUV = wantChroma ? (midUV + (size_t)(qy >> 1) * uvRowStride) : NULL;
        k70_demosaic_quad_row_v6(r0, r1, quadW, bayer, tg, fullRange, wantChroma, dstY, dstUV);
    }
}

static inline void k70_stage1_fullres_strip(
    const K70RawFrameDesc *src, const K70ToneGains *tg, bool fullRange,
    uint8_t *midY, uint8_t *midUV, uint32_t sy0, uint32_t sy1)
{
    const uint32_t srcW = src->width;
    const uint32_t srcH = src->height;
    const uint32_t bayer = src->bayerOrder & 3u;
    const uint8_t *raw = src->data;
    const size_t rawStride = (size_t)src->stride;
    const size_t uvRowStride = (size_t)(srcW >> 1) * 2u;

    uint16_t rawStk[3][4096];
    uint16_t *rawHeap = NULL;
    uint16_t *s0 = rawStk[0], *s1 = rawStk[1], *s2 = rawStk[2];
    if (srcW > 4096u) {
        rawHeap = (uint16_t *)malloc((size_t)srcW * 3u * sizeof(uint16_t));
        if (!rawHeap) return;
        s0 = rawHeap; s1 = rawHeap + srcW; s2 = rawHeap + (size_t)srcW * 2u;
    }

    K70RowWindowV6 rw = { { s0, s1, s2 }, { UINT32_MAX, UINT32_MAX, UINT32_MAX } };
    for (uint32_t sy = sy0; sy < sy1; sy++) {
        const uint16_t *pRow, *cRow, *nRow;
        k70_row_window_get3_v6(&rw, raw, rawStride, srcW, srcH, sy, &pRow, &cRow, &nRow);
        const bool wantChroma = ((sy & 1u) == 0u) && ((sy >> 1) < (srcH >> 1));
        uint8_t *dstY = midY + (size_t)sy * srcW;
        uint8_t *dstUV = wantChroma ? (midUV + (size_t)(sy >> 1) * uvRowStride) : NULL;
        k70_demosaic_row_fullres_yuv_v6(pRow, cRow, nRow, srcW, sy, bayer, tg,
                                        fullRange, wantChroma, dstY, dstUV);
    }

    if (rawHeap) free(rawHeap);
}

static inline void k70_run_stage1_v6(
    const K70RawFrameDesc *src, const K70ToneGains *tg, bool fullRange, bool quadMode,
    const K70WarpGridCacheV6 *grid, uint8_t *midY, uint8_t *midUV)
{
    const uint32_t yStart = grid->minMidY;
    const uint32_t yEnd = grid->maxMidY + 1u;
    const uint32_t nRows = (yEnd > yStart) ? (yEnd - yStart) : 0u;
    if (!nRows) return;

#if K70_DEMOSAIC_HAS_GCD
    if (nRows >= 64u) {
        __block uint32_t cursor = yStart;
        uint32_t *cursorPtr = &cursor;
        dispatch_queue_t q = dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0);
        dispatch_apply(K70_WORK_BIG_WORKERS, q, ^(size_t w) {
            (void)w;
            for (;;) {
                uint32_t r0 = __atomic_fetch_add(cursorPtr, K70_WORK_STRIP_ROWS, __ATOMIC_RELAXED);
                if (r0 >= yEnd) break;
                uint32_t r1 = r0 + K70_WORK_STRIP_ROWS;
                if (r1 > yEnd) r1 = yEnd;
                if (quadMode) {
                    k70_stage1_quad_strip(src, tg, fullRange, midY, midUV, r0, r1);
                } else {
                    k70_stage1_fullres_strip(src, tg, fullRange, midY, midUV, r0, r1);
                }
            }
        });
        return;
    }
#endif
    if (quadMode) {
        k70_stage1_quad_strip(src, tg, fullRange, midY, midUV, yStart, yEnd);
    } else {
        k70_stage1_fullres_strip(src, tg, fullRange, midY, midUV, yStart, yEnd);
    }
}

/* ============================================================================
 * Stage 2A (FAST PREVIEW 8-bit NV12): Single-tap row-cached LDC warp (1 load/px, 0 muls!)
 * ============================================================================ */
static inline void k70_stage2_warp_nv12_8bit_fast_strip(
    const uint8_t *midY, const uint8_t *midUV, uint32_t midW, uint32_t midH,
    const K70WarpGridCacheV6 *grid,
    uint8_t *yPlane, size_t yStride, uint8_t *uvPlane, size_t uvStride,
    uint32_t dstW, uint32_t dstH, uint32_t yStart, uint32_t yEnd)
{
    const uint32_t uvW = dstW & ~1u;
    const uint32_t maxMidX = midW - 1u;
    const uint32_t maxMidY = midH - 1u;
    const uint32_t maxUvX  = (midW >> 1) - 1u;
    const uint32_t maxUvY  = (midH >> 1) - 1u;
    const size_t   uvSrcStride = (size_t)(midW >> 1) * 2u;

    uint8_t outYStk[4096], outUVStk[4096];
    uint8_t *heap = NULL;
    uint8_t *outY = outYStk, *outUV = outUVStk;
    if (dstW > 4096u) {
        heap = (uint8_t *)malloc((size_t)dstW * 2u);
        if (!heap) return;
        outY = heap;
        outUV = heap + dstW;
    }

    uint32_t gy = 0u;
    while (gy + 1u < K70_WARP_GY && grid->cellY[gy + 1u] <= yStart) gy++;

    for (uint32_t dy = yStart; dy < yEnd; dy++) {
        while (gy + 1u < K70_WARP_GY && dy >= grid->cellY[gy + 1u]) gy++;
        const uint32_t cy0 = grid->cellY[gy];
        const uint32_t cy1 = grid->cellY[gy + 1u];
        const uint32_t ch = (cy1 > cy0) ? (cy1 - cy0) : 1u;
        const int64_t wy = (int64_t)(((uint64_t)(dy - cy0) << 16) / ch);
        const bool needUV = ((dy & 1u) == 0u) && ((dy >> 1) < (dstH >> 1));

        uint32_t cachedSy = UINT32_MAX;
        const uint8_t *cachedRowY = midY;

        for (uint32_t gx = 0u; gx < K70_WARP_GX; gx++) {
            const uint32_t x0 = grid->cellX[gx];
            const uint32_t x1 = grid->cellX[gx + 1u];
            if (x1 <= x0) continue;
            const int32_t cw = (int32_t)(x1 - x0);

            int32_t uL = grid->gxX[gy][gx] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx] - grid->gxX[gy][gx]) * wy) >> 16);
            int32_t uR = grid->gxX[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx + 1u] - grid->gxX[gy][gx + 1u]) * wy) >> 16);
            int32_t vL = grid->gxY[gy][gx] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx] - grid->gxY[gy][gx]) * wy) >> 16);
            int32_t vR = grid->gxY[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx + 1u] - grid->gxY[gy][gx + 1u]) * wy) >> 16);

            const int32_t du = (uR - uL) / cw;
            const int32_t dv = (vR - vL) / cw;
            int32_t u = uL + 32768;
            int32_t v = vL + 32768;
            const int32_t uEndEst = u + du * (cw - 1);
            const int32_t vEndEst = v + dv * (cw - 1);
            const int32_t maxUClamped = (int32_t)(maxMidX << 16) + 65535;
            const bool uSafe = (u >= 0 && u <= maxUClamped && uEndEst >= 0 && uEndEst <= maxUClamped);
            const uint32_t syStart = (v > 0) ? ((uint32_t)(v >> 16) <= maxMidY ? (uint32_t)(v >> 16) : maxMidY) : 0u;
            const uint32_t syEnd   = (vEndEst > 0) ? ((uint32_t)(vEndEst >> 16) <= maxMidY ? (uint32_t)(vEndEst >> 16) : maxMidY) : 0u;

            if (!needUV) {
                /* Odd output rows: Y only */
                if (uSafe && syStart == syEnd && v >= 0 && vEndEst >= 0) {
                    const uint8_t *rowY = midY + (size_t)syStart * midW;
                    uint32_t dx = x0;
                    for (; dx + 4u <= x1; dx += 4u) {
                        outY[dx]     = rowY[(uint32_t)u >> 16]; u += du;
                        outY[dx + 1] = rowY[(uint32_t)u >> 16]; u += du;
                        outY[dx + 2] = rowY[(uint32_t)u >> 16]; u += du;
                        outY[dx + 3] = rowY[(uint32_t)u >> 16]; u += du;
                    }
                    for (; dx < x1; dx++, u += du) {
                        outY[dx] = rowY[(uint32_t)u >> 16];
                    }
                } else {
                    for (uint32_t dx = x0; dx < x1; dx++, u += du, v += dv) {
                        uint32_t sx = (u > 0) ? (uint32_t)(u >> 16) : 0u;
                        uint32_t sy = (v > 0) ? (uint32_t)(v >> 16) : 0u;
                        if (sx > maxMidX) sx = maxMidX;
                        if (sy > maxMidY) sy = maxMidY;
                        if (sy != cachedSy) {
                            cachedSy = sy;
                            cachedRowY = midY + (size_t)sy * midW;
                        }
                        outY[dx] = cachedRowY[sx];
                    }
                }
            } else {
                /* Even output rows: Y + half-rate UV */
                if (uSafe && syStart == syEnd && v >= 0 && vEndEst >= 0 && (x0 & 1u) == 0u) {
                    const uint8_t *rowY = midY + (size_t)syStart * midW;
                    uint32_t uy = syStart >> 1;
                    if (uy > maxUvY) uy = maxUvY;
                    const uint8_t *rowUV = midUV + (size_t)uy * uvSrcStride;
                    uint32_t dx = x0;
                    for (; dx + 2u <= x1 && dx < uvW; dx += 2u) {
                        const uint32_t sx0 = (uint32_t)u >> 16; u += du;
                        const uint32_t sx1 = (uint32_t)u >> 16; u += du;
                        outY[dx]     = rowY[sx0];
                        outY[dx + 1] = rowY[sx1];
                        const uint32_t ux = sx0 >> 1;
                        outUV[dx]     = rowUV[ux * 2u];
                        outUV[dx + 1] = rowUV[ux * 2u + 1u];
                    }
                    for (; dx < x1; dx++, u += du) {
                        const uint32_t sx = (uint32_t)u >> 16;
                        outY[dx] = rowY[sx];
                        if ((dx & 1u) == 0u && dx < uvW) {
                            const uint32_t ux = sx >> 1;
                            outUV[dx]     = rowUV[ux * 2u];
                            outUV[dx + 1] = rowUV[ux * 2u + 1u];
                        }
                    }
                } else {
                    for (uint32_t dx = x0; dx < x1; dx++, u += du, v += dv) {
                        uint32_t sx = (u > 0) ? (uint32_t)(u >> 16) : 0u;
                        uint32_t sy = (v > 0) ? (uint32_t)(v >> 16) : 0u;
                        if (sx > maxMidX) sx = maxMidX;
                        if (sy > maxMidY) sy = maxMidY;
                        if (sy != cachedSy) {
                            cachedSy = sy;
                            cachedRowY = midY + (size_t)sy * midW;
                        }
                        outY[dx] = cachedRowY[sx];
                        if ((dx & 1u) == 0u && dx < uvW) {
                            uint32_t ux = sx >> 1;
                            uint32_t uy = sy >> 1;
                            if (ux > maxUvX) ux = maxUvX;
                            if (uy > maxUvY) uy = maxUvY;
                            const uint8_t *uvp = midUV + (size_t)uy * uvSrcStride + (size_t)ux * 2u;
                            outUV[dx]      = uvp[0];
                            outUV[dx + 1u] = uvp[1];
                        }
                    }
                }
            }
        }
        memcpy(yPlane + (size_t)dy * yStride, outY, dstW);
        if (needUV) {
            memcpy(uvPlane + (size_t)(dy >> 1) * uvStride, outUV, uvW);
        }
    }

    if (heap) free(heap);
}

/* ============================================================================
 * Stage 2B (HIGH QUALITY 8-bit NV12): Full bilinear LDC warp (for zoom>=1.5 / stills)
 * ============================================================================ */
static inline void k70_stage2_warp_nv12_8bit_hq_strip(
    const uint8_t *midY, const uint8_t *midUV, uint32_t midW, uint32_t midH,
    const K70WarpGridCacheV6 *grid,
    uint8_t *yPlane, size_t yStride, uint8_t *uvPlane, size_t uvStride,
    uint32_t dstW, uint32_t dstH, uint32_t yStart, uint32_t yEnd)
{
    const uint32_t uvW = dstW & ~1u;
    const uint32_t maxMidX = midW - 1u;
    const uint32_t maxMidY = midH - 1u;
    const uint32_t maxUvX  = (midW >> 1) - 1u;
    const uint32_t maxUvY  = (midH >> 1) - 1u;
    const size_t   uvSrcStride = (size_t)(midW >> 1) * 2u;

    uint8_t outYStk[4096], outUVStk[4096];
    uint8_t *heap = NULL;
    uint8_t *outY = outYStk, *outUV = outUVStk;
    if (dstW > 4096u) {
        heap = (uint8_t *)malloc((size_t)dstW * 2u);
        if (!heap) return;
        outY = heap;
        outUV = heap + dstW;
    }

    uint32_t gy = 0u;
    while (gy + 1u < K70_WARP_GY && grid->cellY[gy + 1u] <= yStart) gy++;

    for (uint32_t dy = yStart; dy < yEnd; dy++) {
        while (gy + 1u < K70_WARP_GY && dy >= grid->cellY[gy + 1u]) gy++;
        const uint32_t cy0 = grid->cellY[gy];
        const uint32_t cy1 = grid->cellY[gy + 1u];
        const uint32_t ch = (cy1 > cy0) ? (cy1 - cy0) : 1u;
        const int64_t wy = (int64_t)(((uint64_t)(dy - cy0) << 16) / ch);
        const bool needUV = ((dy & 1u) == 0u) && ((dy >> 1) < (dstH >> 1));

        for (uint32_t gx = 0u; gx < K70_WARP_GX; gx++) {
            const uint32_t x0 = grid->cellX[gx];
            const uint32_t x1 = grid->cellX[gx + 1u];
            if (x1 <= x0) continue;
            const int32_t cw = (int32_t)(x1 - x0);

            int32_t uL = grid->gxX[gy][gx] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx] - grid->gxX[gy][gx]) * wy) >> 16);
            int32_t uR = grid->gxX[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx + 1u] - grid->gxX[gy][gx + 1u]) * wy) >> 16);
            int32_t vL = grid->gxY[gy][gx] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx] - grid->gxY[gy][gx]) * wy) >> 16);
            int32_t vR = grid->gxY[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx + 1u] - grid->gxY[gy][gx + 1u]) * wy) >> 16);

            const int32_t du = (uR - uL) / cw;
            const int32_t dv = (vR - vL) / cw;
            int32_t u = uL, v = vL;
            for (uint32_t dx = x0; dx < x1; dx++, u += du, v += dv) {
                uint32_t sx = (u > 0) ? (uint32_t)(u >> 16) : 0u;
                uint32_t sy = (v > 0) ? (uint32_t)(v >> 16) : 0u;
                uint32_t fx = (u > 0) ? (uint32_t)((u >> 8) & 255) : 0u;
                uint32_t fy = (v > 0) ? (uint32_t)((v >> 8) & 255) : 0u;
                if (sx >= maxMidX) { sx = maxMidX; fx = 0u; }
                if (sy >= maxMidY) { sy = maxMidY; fy = 0u; }
                const uint32_t sx1 = (sx < maxMidX) ? (sx + 1u) : maxMidX;
                const uint32_t sy1 = (sy < maxMidY) ? (sy + 1u) : maxMidY;

                const uint8_t *r0 = midY + (size_t)sy * midW;
                const uint8_t *r1 = midY + (size_t)sy1 * midW;
                const uint32_t top = (uint32_t)r0[sx] * (256u - fx) + (uint32_t)r0[sx1] * fx;
                const uint32_t bot = (uint32_t)r1[sx] * (256u - fx) + (uint32_t)r1[sx1] * fx;
                outY[dx] = (uint8_t)((top * (256u - fy) + bot * fy + 32768u) >> 16);

                if (needUV && (dx & 1u) == 0u && dx < uvW) {
                    uint32_t ux = sx >> 1;
                    uint32_t uy = sy >> 1;
                    if (ux > maxUvX) ux = maxUvX;
                    if (uy > maxUvY) uy = maxUvY;
                    const uint8_t *uvp = midUV + (size_t)uy * uvSrcStride + (size_t)ux * 2u;
                    outUV[dx]      = uvp[0];
                    outUV[dx + 1u] = uvp[1];
                }
            }
        }
        memcpy(yPlane + (size_t)dy * yStride, outY, dstW);
        if (needUV) {
            memcpy(uvPlane + (size_t)(dy >> 1) * uvStride, outUV, uvW);
        }
    }

    if (heap) free(heap);
}

/* ============================================================================
 * Stage 2C (10-bit NV12 xf20/x420/x422): Strict MSB-aligned 10-bit (bits [15:6])
 * ============================================================================ */
static inline void k70_stage2_warp_nv12_10bit_strip(
    const uint8_t *midY, const uint8_t *midUV, uint32_t midW, uint32_t midH,
    const K70WarpGridCacheV6 *grid,
    uint8_t *yPlane, size_t yStride, uint8_t *uvPlane, size_t uvStride,
    uint32_t dstW, uint32_t dstH, bool is422, bool fastTap,
    uint32_t yStart, uint32_t yEnd)
{
    const uint32_t uvW = dstW & ~1u;
    const uint32_t maxMidX = midW - 1u;
    const uint32_t maxMidY = midH - 1u;
    const uint32_t maxUvX  = (midW >> 1) - 1u;
    const uint32_t maxUvY  = (midH >> 1) - 1u;
    const size_t   uvSrcStride = (size_t)(midW >> 1) * 2u;

    uint16_t outYStk[4096], outUVStk[4096];
    uint16_t *heap = NULL;
    uint16_t *outY = outYStk, *outUV = outUVStk;
    if (dstW > 4096u) {
        heap = (uint16_t *)malloc((size_t)dstW * 2u * sizeof(uint16_t));
        if (!heap) return;
        outY = heap;
        outUV = heap + dstW;
    }

    uint32_t gy = 0u;
    while (gy + 1u < K70_WARP_GY && grid->cellY[gy + 1u] <= yStart) gy++;

    for (uint32_t dy = yStart; dy < yEnd; dy++) {
        while (gy + 1u < K70_WARP_GY && dy >= grid->cellY[gy + 1u]) gy++;
        const uint32_t cy0 = grid->cellY[gy];
        const uint32_t cy1 = grid->cellY[gy + 1u];
        const uint32_t ch = (cy1 > cy0) ? (cy1 - cy0) : 1u;
        const int64_t wy = (int64_t)(((uint64_t)(dy - cy0) << 16) / ch);
        const bool needUV = is422 || (((dy & 1u) == 0u) && ((dy >> 1) < (dstH >> 1)));

        uint32_t cachedSy = UINT32_MAX;
        const uint8_t *cachedRowY = midY;

        for (uint32_t gx = 0u; gx < K70_WARP_GX; gx++) {
            const uint32_t x0 = grid->cellX[gx];
            const uint32_t x1 = grid->cellX[gx + 1u];
            if (x1 <= x0) continue;
            const int32_t cw = (int32_t)(x1 - x0);

            int32_t uL = grid->gxX[gy][gx] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx] - grid->gxX[gy][gx]) * wy) >> 16);
            int32_t uR = grid->gxX[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx + 1u] - grid->gxX[gy][gx + 1u]) * wy) >> 16);
            int32_t vL = grid->gxY[gy][gx] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx] - grid->gxY[gy][gx]) * wy) >> 16);
            int32_t vR = grid->gxY[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx + 1u] - grid->gxY[gy][gx + 1u]) * wy) >> 16);

            const int32_t du = (uR - uL) / cw;
            const int32_t dv = (vR - vL) / cw;
            int32_t u = fastTap ? (uL + 32768) : uL;
            int32_t v = fastTap ? (vL + 32768) : vL;
            for (uint32_t dx = x0; dx < x1; dx++, u += du, v += dv) {
                uint32_t sx = (u > 0) ? (uint32_t)(u >> 16) : 0u;
                uint32_t sy = (v > 0) ? (uint32_t)(v >> 16) : 0u;
                uint32_t y8;
                if (fastTap) {
                    if (sx > maxMidX) sx = maxMidX;
                    if (sy > maxMidY) sy = maxMidY;
                    if (sy != cachedSy) {
                        cachedSy = sy;
                        cachedRowY = midY + (size_t)sy * midW;
                    }
                    y8 = cachedRowY[sx];
                } else {
                    uint32_t fx = (u > 0) ? (uint32_t)((u >> 8) & 255) : 0u;
                    uint32_t fy = (v > 0) ? (uint32_t)((v >> 8) & 255) : 0u;
                    if (sx >= maxMidX) { sx = maxMidX; fx = 0u; }
                    if (sy >= maxMidY) { sy = maxMidY; fy = 0u; }
                    const uint32_t sx1 = (sx < maxMidX) ? (sx + 1u) : maxMidX;
                    const uint32_t sy1 = (sy < maxMidY) ? (sy + 1u) : maxMidY;
                    const uint8_t *r0 = midY + (size_t)sy * midW;
                    const uint8_t *r1 = midY + (size_t)sy1 * midW;
                    const uint32_t top = (uint32_t)r0[sx] * (256u - fx) + (uint32_t)r0[sx1] * fx;
                    const uint32_t bot = (uint32_t)r1[sx] * (256u - fx) + (uint32_t)r1[sx1] * fx;
                    y8 = (top * (256u - fy) + bot * fy + 32768u) >> 16;
                }
                /* CoreVideo 10-bit MSB-aligned: top 10 bits [15:6], low 6 bits 0. */
                outY[dx] = (uint16_t)(((y8 << 8) | (y8 & 0xC0u)) & 0xFFC0u);

                if (needUV && (dx & 1u) == 0u && dx < uvW) {
                    uint32_t ux = sx >> 1;
                    uint32_t uy = sy >> 1;
                    if (ux > maxUvX) ux = maxUvX;
                    if (uy > maxUvY) uy = maxUvY;
                    const uint8_t *uvp = midUV + (size_t)uy * uvSrcStride + (size_t)ux * 2u;
                    const uint32_t u8 = uvp[0], v8 = uvp[1];
                    outUV[dx]      = (uint16_t)(((u8 << 8) | (u8 & 0xC0u)) & 0xFFC0u);
                    outUV[dx + 1u] = (uint16_t)(((v8 << 8) | (v8 & 0xC0u)) & 0xFFC0u);
                }
            }
        }
        memcpy(yPlane + (size_t)dy * yStride, outY, (size_t)dstW * sizeof(uint16_t));
        if (needUV) {
            const uint32_t uvRow = is422 ? dy : (dy >> 1);
            memcpy(uvPlane + (size_t)uvRow * uvStride, outUV, (size_t)uvW * sizeof(uint16_t));
        }
    }

    if (heap) free(heap);
}

static inline bool k70_should_use_quad_preview(const K70RawFrameDesc *src) {
    /* Use fast 2x2 quad-Bayer (1640x1232 = 2.02 MP) only for live preview at < 1.5x zoom.
     * For still photos (fastPreview==false) or >= 1.5x digital zoom, use full-res 3280x2464! */
    return src->fastPreview && !(src->zoomFactor >= 1.5f) && (src->width >= 1024u) && (src->height >= 768u);
}

#if defined(K70_CAM21)
#include "K70Preview21.h"
#endif
static inline bool k70_raw10_to_nv12_ex(const K70RawFrameDesc *src,
                                        uint8_t *yPlane, size_t yStride,
                                        uint8_t *uvPlane, size_t uvStride,
                                        uint32_t dstW, uint32_t dstH,
                                        bool fullRange) {
    if (!k70_valid_raw(src) || !yPlane || !uvPlane || dstW < 2u || dstH < 2u ||
        dstW > 8192u || dstH > 8192u || yStride < dstW || uvStride < (dstW & ~1u))
        return false;

    const bool useQuad = k70_should_use_quad_preview(src);
    const uint32_t midW = useQuad ? (src->width >> 1) : src->width;
    const uint32_t midH = useQuad ? (src->height >> 1) : src->height;

#if defined(K70_CAM21)
    if (useQuad && (uint64_t)src->stride*src->height<=UINT32_MAX && !(src->width&3u) && !(src->height&1u) && !(dstW&1u) && !(dstH&1u) &&
        dstW<=1280 && dstH<=720 && dstW>=160 && dstH>=120)
        return k70_preview21(src,yPlane,yStride,uvPlane,uvStride,dstW,dstH,fullRange);
#endif
    K70MidYuvLease lease;
    if (!k70_mid_yuv_acquire(midW, midH, useQuad, &lease)) return false;
    uint8_t *midY = lease.y, *midUV = lease.uv;

    const int64_t t0 = k70_now_us();
    K70ToneGains tg;
    k70_estimate_gains(src, &tg);
    K70WarpGridCacheV6 localGrid;
    k70_get_warp_grid_v7(midW, midH, dstW, dstH, src->quarterTurns, src->mirrorX,
                         src->zoomFactor, src->ldcK1, src->ldcK2, &localGrid);
    const K70WarpGridCacheV6 *grid = &localGrid;
    const int64_t t1 = k70_now_us();

    k70_run_stage1_v6(src, &tg, fullRange, useQuad, grid, midY, midUV);
    const int64_t t2 = k70_now_us();

#if K70_DEMOSAIC_HAS_GCD
    if (dstH >= 64u) {
        __block uint32_t cursor = 0u;
        uint32_t *cursorPtr = &cursor;
        // Preserve full sensor demosaic for stills. No second bilinear pass when
        // enlarging beyond the physical sensor dimensions on the cam21 profile.
        const bool fastStage2 = src->fastPreview
#if defined(K70_CAM21)
            || (dstW>midW && dstH>midH)
#endif
            ;
        dispatch_queue_t q = dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0);
        dispatch_apply(K70_WORK_BIG_WORKERS, q, ^(size_t w) {
            (void)w;
            for (;;) {
                uint32_t r0 = __atomic_fetch_add(cursorPtr, K70_WORK_STRIP_ROWS, __ATOMIC_RELAXED);
                if (r0 >= dstH) break;
                uint32_t r1 = r0 + K70_WORK_STRIP_ROWS;
                if (r1 > dstH) r1 = dstH;
                if (fastStage2) {
                    k70_stage2_warp_nv12_8bit_fast_strip(midY, midUV, midW, midH, grid,
                                                         yPlane, yStride, uvPlane, uvStride,
                                                         dstW, dstH, r0, r1);
                } else {
                    k70_stage2_warp_nv12_8bit_hq_strip(midY, midUV, midW, midH, grid,
                                                       yPlane, yStride, uvPlane, uvStride,
                                                       dstW, dstH, r0, r1);
                }
            }
        });
        k70_mid_yuv_release(&lease);
        const int64_t t3 = k70_now_us();
        gK70LastDemosaicTiming.gainsUs = t1 - t0;
        gK70LastDemosaicTiming.stage1Us = t2 - t1;
        gK70LastDemosaicTiming.stage2Us = t3 - t2;
        gK70LastDemosaicTiming.usedQuadPreview = useQuad ? 1u : 0u;
        return true;
    }
#endif
    if (src->fastPreview) {
        k70_stage2_warp_nv12_8bit_fast_strip(midY, midUV, midW, midH, grid,
                                             yPlane, yStride, uvPlane, uvStride,
                                             dstW, dstH, 0u, dstH);
    } else {
        k70_stage2_warp_nv12_8bit_hq_strip(midY, midUV, midW, midH, grid,
                                           yPlane, yStride, uvPlane, uvStride,
                                           dstW, dstH, 0u, dstH);
    }
    k70_mid_yuv_release(&lease);
    const int64_t t3 = k70_now_us();
    gK70LastDemosaicTiming.gainsUs = t1 - t0;
    gK70LastDemosaicTiming.stage1Us = t2 - t1;
    gK70LastDemosaicTiming.stage2Us = t3 - t2;
    gK70LastDemosaicTiming.usedQuadPreview = useQuad ? 1u : 0u;
    return true;
}

static inline bool k70_raw10_to_nv12_10bit_ex(const K70RawFrameDesc *src,
                                              uint8_t *yPlane, size_t yStride,
                                              uint8_t *uvPlane, size_t uvStride,
                                              uint32_t dstW, uint32_t dstH,
                                              bool is422, bool fullRange) {
    if (!k70_valid_raw(src) || !yPlane || !uvPlane || dstW < 2u || dstH < 2u ||
        dstW > 8192u || dstH > 8192u || yStride < (size_t)dstW * 2u ||
        uvStride < (size_t)(dstW & ~1u) * 2u)
        return false;

    const bool useQuad = k70_should_use_quad_preview(src);
    const uint32_t midW = useQuad ? (src->width >> 1) : src->width;
    const uint32_t midH = useQuad ? (src->height >> 1) : src->height;

    K70MidYuvLease lease;
    if (!k70_mid_yuv_acquire(midW, midH, useQuad, &lease)) return false;
    uint8_t *midY = lease.y, *midUV = lease.uv;

    const int64_t t0 = k70_now_us();
    K70ToneGains tg;
    k70_estimate_gains(src, &tg);
    K70WarpGridCacheV6 localGrid;
    k70_get_warp_grid_v7(midW, midH, dstW, dstH, src->quarterTurns, src->mirrorX,
                         src->zoomFactor, src->ldcK1, src->ldcK2, &localGrid);
    const K70WarpGridCacheV6 *grid = &localGrid;
    const int64_t t1 = k70_now_us();

    k70_run_stage1_v6(src, &tg, fullRange, useQuad, grid, midY, midUV);
    const int64_t t2 = k70_now_us();

#if K70_DEMOSAIC_HAS_GCD
    if (dstH >= 64u) {
        __block uint32_t cursor = 0u;
        uint32_t *cursorPtr = &cursor;
        const bool fastStage2 = src->fastPreview;
        dispatch_queue_t q = dispatch_get_global_queue(QOS_CLASS_USER_INTERACTIVE, 0);
        dispatch_apply(K70_WORK_BIG_WORKERS, q, ^(size_t w) {
            (void)w;
            for (;;) {
                uint32_t r0 = __atomic_fetch_add(cursorPtr, K70_WORK_STRIP_ROWS, __ATOMIC_RELAXED);
                if (r0 >= dstH) break;
                uint32_t r1 = r0 + K70_WORK_STRIP_ROWS;
                if (r1 > dstH) r1 = dstH;
                k70_stage2_warp_nv12_10bit_strip(midY, midUV, midW, midH, grid,
                                                 yPlane, yStride, uvPlane, uvStride,
                                                 dstW, dstH, is422, fastStage2, r0, r1);
            }
        });
        k70_mid_yuv_release(&lease);
        const int64_t t3 = k70_now_us();
        gK70LastDemosaicTiming.gainsUs = t1 - t0;
        gK70LastDemosaicTiming.stage1Us = t2 - t1;
        gK70LastDemosaicTiming.stage2Us = t3 - t2;
        gK70LastDemosaicTiming.usedQuadPreview = useQuad ? 1u : 0u;
        return true;
    }
#endif
    k70_stage2_warp_nv12_10bit_strip(midY, midUV, midW, midH, grid,
                                     yPlane, yStride, uvPlane, uvStride,
                                     dstW, dstH, is422, src->fastPreview, 0u, dstH);
    k70_mid_yuv_release(&lease);
    const int64_t t3 = k70_now_us();
    gK70LastDemosaicTiming.gainsUs = t1 - t0;
    gK70LastDemosaicTiming.stage1Us = t2 - t1;
    gK70LastDemosaicTiming.stage2Us = t3 - t2;
    gK70LastDemosaicTiming.usedQuadPreview = useQuad ? 1u : 0u;
    return true;
}

static inline bool k70_raw10_to_bgra(const K70RawFrameDesc *src, uint8_t *bgra, size_t stride,
                                     uint32_t dstW, uint32_t dstH) {
    if (!k70_valid_raw(src) || !bgra || dstW < 2u || dstH < 2u || dstW > 8192u || dstH > 8192u ||
        stride < (size_t)dstW * 4u)
        return false;

    const bool useQuad = k70_should_use_quad_preview(src);
    const uint32_t midW = useQuad ? (src->width >> 1) : src->width;
    const uint32_t midH = useQuad ? (src->height >> 1) : src->height;

    K70MidYuvLease lease;
    if (!k70_mid_yuv_acquire(midW, midH, useQuad, &lease)) return false;
    uint8_t *midY = lease.y, *midUV = lease.uv;

    K70ToneGains tg;
    k70_estimate_gains(src, &tg);
    K70WarpGridCacheV6 localGrid;
    k70_get_warp_grid_v7(midW, midH, dstW, dstH, src->quarterTurns, src->mirrorX,
                         src->zoomFactor, src->ldcK1, src->ldcK2, &localGrid);
    const K70WarpGridCacheV6 *grid = &localGrid;
    k70_run_stage1_v6(src, &tg, true, useQuad, grid, midY, midUV);

    const uint32_t maxMidX = midW - 1u, maxMidY = midH - 1u;
    const uint32_t maxUvX = (midW >> 1) - 1u, maxUvY = (midH >> 1) - 1u;
    const size_t uvSrcStride = (size_t)(midW >> 1) * 2u;

    uint8_t *outRow = (uint8_t *)malloc((size_t)dstW * 4u);
    if (!outRow) { k70_mid_yuv_release(&lease); return false; }

    uint32_t gy = 0u;
    for (uint32_t dy = 0; dy < dstH; dy++) {
        while (gy + 1u < K70_WARP_GY && dy >= grid->cellY[gy + 1u]) gy++;
        const uint32_t cy0 = grid->cellY[gy], cy1 = grid->cellY[gy + 1u];
        const uint32_t ch = (cy1 > cy0) ? (cy1 - cy0) : 1u;
        const int64_t wy = (int64_t)(((uint64_t)(dy - cy0) << 16) / ch);

        for (uint32_t gx = 0u; gx < K70_WARP_GX; gx++) {
            const uint32_t x0 = grid->cellX[gx], x1 = grid->cellX[gx + 1u];
            if (x1 <= x0) continue;
            const int32_t cw = (int32_t)(x1 - x0);
            int32_t uL = grid->gxX[gy][gx] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx] - grid->gxX[gy][gx]) * wy) >> 16);
            int32_t uR = grid->gxX[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxX[gy + 1u][gx + 1u] - grid->gxX[gy][gx + 1u]) * wy) >> 16);
            int32_t vL = grid->gxY[gy][gx] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx] - grid->gxY[gy][gx]) * wy) >> 16);
            int32_t vR = grid->gxY[gy][gx + 1u] + (int32_t)(((int64_t)(grid->gxY[gy + 1u][gx + 1u] - grid->gxY[gy][gx + 1u]) * wy) >> 16);
            const int32_t du = (uR - uL) / cw, dv = (vR - vL) / cw;
            int32_t u = uL + 32768, v = vL + 32768;
            for (uint32_t dx = x0; dx < x1; dx++, u += du, v += dv) {
                uint32_t sx = (u > 0) ? (uint32_t)(u >> 16) : 0u;
                uint32_t sy = (v > 0) ? (uint32_t)(v >> 16) : 0u;
                if (sx > maxMidX) sx = maxMidX;
                if (sy > maxMidY) sy = maxMidY;
                const int Y = (int)midY[(size_t)sy * midW + sx];
                uint32_t ux = sx >> 1, uy = sy >> 1;
                if (ux > maxUvX) ux = maxUvX;
                if (uy > maxUvY) uy = maxUvY;
                const uint8_t *uvp = midUV + (size_t)uy * uvSrcStride + (size_t)ux * 2u;
                const int U = (int)uvp[0] - 128;
                const int V = (int)uvp[1] - 128;
                outRow[dx * 4u + 0u] = k70_clamp8(Y + ((454 * U + 128) >> 8));
                outRow[dx * 4u + 1u] = k70_clamp8(Y - ((88 * U + 183 * V + 128) >> 8));
                outRow[dx * 4u + 2u] = k70_clamp8(Y + ((359 * V + 128) >> 8));
                outRow[dx * 4u + 3u] = 0xFFu;
            }
        }
        memcpy(bgra + (size_t)dy * stride, outRow, (size_t)dstW * 4u);
    }
    free(outRow);
    k70_mid_yuv_release(&lease);
    return true;
}
