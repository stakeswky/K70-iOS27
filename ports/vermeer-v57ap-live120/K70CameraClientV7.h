// SPDX-License-Identifier: BSD-2-Clause-Patent
// Hardened userspace IOKit client for AppleCameraUserClient (live120cam17):
// 1. Strict short lock scope: gK70CamLock is held ONLY during ACQUIRE_FRAME + RAW snapshot copy
//    (~1-3 ms) and released BEFORE CPU demosaic (renderFn), eliminating the 50-712 ms global lock
//    contention between preview, StillImage, stop, and status queries.
// 2. Exclusive frame ownership: preview copies into a reusable preview snapshot buffer (freed on
//    stop/disconnect); full-res StillImage allocates a transient snapshot buffer and frees it
//    immediately after renderFn so zero extra 10 MB memory lingers under Jetsam pressure.
// 3. Multi-stripe RAW10 integrity check (all 5 stripes non-zero) before rendering; never fabricates
//    solid/mock frames.
// 4. Exposes real kernel frame hostNs alongside seq/crc/sof for PTS alignment.
#pragma once
#include <IOKit/IOKitLib.h>
#include <os/lock.h>
#include <stdint.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include "K70CameraShm.h"
#include "K70CameraHalPolicy.h"
#include "K70CameraDemosaicV7.h"

static os_unfair_lock gK70CamLock = OS_UNFAIR_LOCK_INIT;
static os_unfair_lock gK70CamPreviewSnapLock = OS_UNFAIR_LOCK_INIT;
static io_connect_t gK70CamConn = IO_OBJECT_NULL;
static const volatile struct K70CamShmHeader *gK70CamHdr = NULL;
static const uint8_t *gK70CamBuf = NULL;
static uint64_t gK70CamBufLen = 0;
static uint8_t *gK70CamPreviewSnap = NULL;
static size_t   gK70CamPreviewSnapCap = 0;
static uint32_t gK70CamActiveSlot = 0xFFFFFFFFu;
static uint64_t gK70CamLastSeq = 0;
#if defined(K70_CAM23)
// One kernel staging buffer, two consumers. Both cursors and the staging
// timestamp are protected by gK70CamLock, including the snapshot copy.
static uint64_t gK70TakenSeq[2];
static int64_t gK70StagedUs;
#endif
static inline void k70_reset_staging_locked(void) {
    gK70CamLastSeq = 0;
#if defined(K70_CAM23)
    gK70TakenSeq[0] = gK70TakenSeq[1] = 0;
    gK70StagedUs = 0;
#endif
}
static uint32_t gK70CamLastW = 0, gK70CamLastH = 0, gK70CamLastStride = 0;
static uint32_t gK70CamLastBayer = 0, gK70CamLastBlack = 64, gK70CamLastCrc = 0;
static uint64_t gK70CamLastSof = 0;
static uint64_t gK70CamLastHostNs = 0;
static K70_RENDER_LOCAL uint32_t gK70CamLastStripeDigest = 0;
static uint32_t gK70CamStripeDropCount = 0;
static K70_RENDER_LOCAL int64_t gK70CamLastAcquireUs = 0;
static bool     gK70CamLastFrameWasNew = false;
static kern_return_t gK70CamLastOpenErr = KERN_SUCCESS;
static kern_return_t gK70CamLastMapErr = KERN_SUCCESS;

static void k70_cam_release_preview_snap(void) {
    os_unfair_lock_lock(&gK70CamPreviewSnapLock);
    if (gK70CamPreviewSnap) {
        free(gK70CamPreviewSnap);
        gK70CamPreviewSnap = NULL;
    }
    gK70CamPreviewSnapCap = 0;
    os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
}

static void k70_cam_disconnect_locked(void) {
    if (gK70CamConn != IO_OBJECT_NULL) {
        if (gK70CamBuf) {
            IOConnectUnmapMemory64(gK70CamConn, K70_CAM_MEM_FRAME, mach_task_self(),
                                   (mach_vm_address_t)(uintptr_t)gK70CamBuf);
            gK70CamBuf = NULL;
            gK70CamBufLen = 0;
        }
        if (gK70CamHdr) {
            IOConnectUnmapMemory64(gK70CamConn, K70_CAM_MEM_HEADER, mach_task_self(),
                                   (mach_vm_address_t)(uintptr_t)gK70CamHdr);
            gK70CamHdr = NULL;
        }
        IOServiceClose(gK70CamConn);
        gK70CamConn = IO_OBJECT_NULL;
    }
    gK70CamActiveSlot = 0xFFFFFFFFu;
    k70_reset_staging_locked();
    gK70CamLastHostNs = 0;
    gK70CamLastFrameWasNew = false;
    k70_demosaic_v7_release_cache();
}

static bool k70_cam_connect_locked(void) {
    if (gK70CamConn != IO_OBJECT_NULL && gK70CamHdr && gK70CamBuf) return true;
    k70_cam_disconnect_locked();
    CFDictionaryRef match = IOServiceMatching("AppleCamera");
    if (!match) return false;
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, match);
    if (svc == IO_OBJECT_NULL) {
        gK70CamLastOpenErr = kIOReturnNotFound;
        return false;
    }
    io_connect_t conn = IO_OBJECT_NULL;
    kern_return_t kr = IOServiceOpen(svc, mach_task_self(), 0, &conn);
    IOObjectRelease(svc);
    gK70CamLastOpenErr = kr;
    if (kr != KERN_SUCCESS || conn == IO_OBJECT_NULL) return false;

    mach_vm_address_t hdrAddr = 0, bufAddr = 0;
    mach_vm_size_t hdrSize = 0, bufSize = 0;
    kr = IOConnectMapMemory64(conn, K70_CAM_MEM_HEADER, mach_task_self(), &hdrAddr, &hdrSize, kIOMapAnywhere);
    gK70CamLastMapErr = kr;
    if (kr != KERN_SUCCESS || hdrSize < K70_CAM_HDR_BYTES) {
        IOServiceClose(conn);
        return false;
    }
    kr = IOConnectMapMemory64(conn, K70_CAM_MEM_FRAME, mach_task_self(), &bufAddr, &bufSize, kIOMapAnywhere);
    gK70CamLastMapErr = kr;
    if (kr != KERN_SUCCESS || bufSize < K70_CAM_BUF_BYTES) {
        IOConnectUnmapMemory64(conn, K70_CAM_MEM_HEADER, mach_task_self(), hdrAddr);
        IOServiceClose(conn);
        return false;
    }
    const volatile struct K70CamShmHeader *hdr = (const volatile struct K70CamShmHeader *)(uintptr_t)hdrAddr;
    if (hdr->magic != K70_CAM_SHM_MAGIC || hdr->version != K70_CAM_SHM_VERSION) {
        IOConnectUnmapMemory64(conn, K70_CAM_MEM_FRAME, mach_task_self(), bufAddr);
        IOConnectUnmapMemory64(conn, K70_CAM_MEM_HEADER, mach_task_self(), hdrAddr);
        IOServiceClose(conn);
        gK70CamLastMapErr = kIOReturnBadMedia;
        return false;
    }
    gK70CamConn = conn;
    gK70CamHdr = hdr;
    gK70CamBuf = (const uint8_t *)(uintptr_t)bufAddr;
    gK70CamBufLen = bufSize;
    return true;
}

static bool k70_cam_start(bool isFront, uint32_t *outSlot) {
    const uint32_t slot = isFront ? 1u : 2u;
    if (outSlot) *outSlot = slot;
    os_unfair_lock_lock(&gK70CamLock);
    if (!k70_cam_connect_locked()) {
        os_unfair_lock_unlock(&gK70CamLock);
        return false;
    }
    uint64_t in[1] = { slot };
    kern_return_t kr = IOConnectCallScalarMethod(gK70CamConn, K70_CAM_SEL_START_STREAM, in, 1, NULL, NULL);
    if (kr == KERN_SUCCESS) {
        gK70CamActiveSlot = slot;
        k70_reset_staging_locked();
        gK70CamLastHostNs = 0;
        gK70CamLastFrameWasNew = false;
        k70_awb_reset();
    }
    os_unfair_lock_unlock(&gK70CamLock);
    return kr == KERN_SUCCESS;
}

static void k70_cam_stop(bool isFront) {
    const uint32_t slot = isFront ? 1u : 2u;
    os_unfair_lock_lock(&gK70CamLock);
    if (gK70CamConn != IO_OBJECT_NULL && gK70CamActiveSlot == slot) {
        (void)IOConnectCallScalarMethod(gK70CamConn, K70_CAM_SEL_STOP_STREAM, NULL, 0, NULL, NULL);
        gK70CamActiveSlot = 0xFFFFFFFFu;
        k70_reset_staging_locked();
        gK70CamLastHostNs = 0;
        gK70CamLastFrameWasNew = false;
    }
    os_unfair_lock_unlock(&gK70CamLock);
    k70_demosaic_v7_release_cache();
    k70_cam_release_preview_snap();
}

static bool k70_cam_with_real_frame_v8(bool isFront, bool requireNew, bool fastPreview,
                                       float zoomFactor, float ldcK1, float ldcK2,
                                       uint64_t *outSeq, uint32_t *outCrc, uint64_t *outSof,
                                       uint64_t *outHostNs, bool *outIsNew,
                                       bool (*renderFn)(const K70RawFrameDesc *desc, void *ctx),
                                       void *ctx) {
    const uint32_t wantSlot = isFront ? 1u : 2u;
    uint64_t snapSeq = 0, snapSof = 0, snapHostNs = 0;
    uint32_t snapW = 0, snapH = 0, snapStride = 0, snapBayer = 0, snapBlack = 64, snapCrc = 0;
    size_t snapBytes = 0;
    bool isNewFrame = false;

    uint8_t *snapBuf = NULL;
    bool holdsPreviewSnap = false;
    bool ownedStillSnap = false;

    if (fastPreview) {
        os_unfair_lock_lock(&gK70CamPreviewSnapLock);
        holdsPreviewSnap = true;
    }

    /* Phase 1 (SHORT LOCK): acquire frame metadata and snapshot RAW10 into an exclusively owned
     * buffer, then immediately drop gK70CamLock before CPU demosaic! */
    os_unfair_lock_lock(&gK70CamLock);
    if (gK70CamConn == IO_OBJECT_NULL || !gK70CamBuf || !gK70CamHdr || gK70CamActiveSlot != wantSlot) {
        os_unfair_lock_unlock(&gK70CamLock);
        if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
        return false;
    }
    const int64_t acq0 = k70_now_us();
    uint64_t in[1] = { gK70CamLastSeq };
    uint64_t out[9] = { 0 };
    uint32_t outCnt = 9;
    kern_return_t kr = IOConnectCallScalarMethod(gK70CamConn, K70_CAM_SEL_ACQUIRE_FRAME,
                                                 in, 1, out, &outCnt);
    if (kr == KERN_SUCCESS && outCnt >= 9 && out[0] > 0 && out[1] == wantSlot) {
        isNewFrame        = (out[0] != gK70CamLastSeq);
        gK70CamLastSeq    = out[0];
        gK70CamLastW      = (uint32_t)out[2];
        gK70CamLastH      = (uint32_t)out[3];
        gK70CamLastStride = (uint32_t)out[4];
        gK70CamLastBayer  = (uint32_t)out[5];
        gK70CamLastBlack  = (uint32_t)out[6];
        gK70CamLastCrc    = (uint32_t)out[7];
        gK70CamLastSof    = out[8];
        gK70CamLastHostNs = gK70CamHdr->hostNs;
#if defined(K70_CAM23)
        gK70StagedUs = acq0;
#endif
    } else if (kr == kIOReturnStillOpen) {
#if defined(K70_CAM23)
        // A stalled producer must not make an old exposure look fresh.
        isNewFrame = gK70CamLastSeq && gK70CamLastSeq != gK70TakenSeq[fastPreview]
                  && acq0 >= gK70StagedUs && acq0 - gK70StagedUs <= 40000;
        if (requireNew && !isNewFrame) {
#else
        if (requireNew) {
#endif
            os_unfair_lock_unlock(&gK70CamLock);
            if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
            return false;
        }
    } else {
        os_unfair_lock_unlock(&gK70CamLock);
        if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
        return false;
    }

    if (gK70CamLastSeq == 0 || gK70CamLastW < 64u || gK70CamLastH < 64u) {
        os_unfair_lock_unlock(&gK70CamLock);
        if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
        return false;
    }
    snapBytes = (size_t)gK70CamLastStride * (size_t)gK70CamLastH;
    if (snapBytes == 0 || snapBytes > (size_t)gK70CamBufLen) {
        os_unfair_lock_unlock(&gK70CamLock);
        if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
        return false;
    }

    if (holdsPreviewSnap) {
        if (!gK70CamPreviewSnap || gK70CamPreviewSnapCap < snapBytes) {
            void *nb = NULL;
            if (posix_memalign(&nb, 64u, snapBytes) != 0 || !nb) {
                os_unfair_lock_unlock(&gK70CamLock);
                os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
                return false;
            }
            free(gK70CamPreviewSnap);
            gK70CamPreviewSnap = (uint8_t *)nb;
            gK70CamPreviewSnapCap = snapBytes;
        }
        snapBuf = gK70CamPreviewSnap;
    } else {
        void *nb = NULL;
        if (posix_memalign(&nb, 64u, snapBytes) != 0 || !nb) {
            os_unfair_lock_unlock(&gK70CamLock);
            return false;
        }
        snapBuf = (uint8_t *)nb;
        ownedStillSnap = true;
    }

    memcpy(snapBuf, gK70CamBuf, snapBytes);
    snapSeq    = gK70CamLastSeq;
    snapW      = gK70CamLastW;
    snapH      = gK70CamLastH;
    snapStride = gK70CamLastStride;
    snapBayer  = gK70CamLastBayer;
    snapBlack  = gK70CamLastBlack;
    snapCrc    = gK70CamLastCrc;
    snapSof    = gK70CamLastSof;
    snapHostNs = gK70CamLastHostNs;
#if defined(K70_CAM23)
    gK70TakenSeq[fastPreview] = snapSeq;
#endif
    gK70CamLastFrameWasNew = isNewFrame;
    gK70CamLastAcquireUs = k70_now_us() - acq0;
    os_unfair_lock_unlock(&gK70CamLock);

    /* Phase 2 (LOCK-FREE OF gK70CamLock): multi-stripe RAW10 integrity validation + CPU demosaic. */
    if (!k70_raw10_stripes_valid(snapBuf, snapBytes, snapW, snapH, snapStride)) {
        __atomic_add_fetch(&gK70CamStripeDropCount, 1u, __ATOMIC_RELAXED);
        if (ownedStillSnap) free(snapBuf);
        if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);
        return false;
    }
    gK70CamLastStripeDigest = k70_raw10_stripe_digest(snapBuf, snapBytes, snapW, snapH, snapStride);

    K70RawFrameDesc desc = {
        .data         = snapBuf,
        .dataBytes    = snapBytes,
        .width        = snapW,
        .height       = snapH,
        .stride       = snapStride,
        .bayerOrder   = snapBayer,
        .blackLevel   = snapBlack,
        .quarterTurns = 0,
        .mirrorX      = false,
        .zoomFactor   = zoomFactor,
        .ldcK1        = ldcK1,
        .ldcK2        = ldcK2,
        .fastPreview  = fastPreview,
    };
    bool ok = renderFn(&desc, ctx);
    if (ownedStillSnap) free(snapBuf);
    if (holdsPreviewSnap) os_unfair_lock_unlock(&gK70CamPreviewSnapLock);

    if (ok) {
        if (outSeq) *outSeq = snapSeq;
        if (outCrc) *outCrc = snapCrc;
        if (outSof) *outSof = snapSof;
        if (outHostNs) *outHostNs = snapHostNs;
        if (outIsNew) *outIsNew = isNewFrame;
    }
    return ok;
}

static bool k70_cam_with_real_frame_v7(bool isFront, bool requireNew, bool fastPreview,
                                       float zoomFactor, float ldcK1, float ldcK2,
                                       uint64_t *outSeq, uint32_t *outCrc, uint64_t *outSof,
                                       bool *outIsNew,
                                       bool (*renderFn)(const K70RawFrameDesc *desc, void *ctx),
                                       void *ctx) {
    return k70_cam_with_real_frame_v8(isFront, requireNew, fastPreview, zoomFactor, ldcK1, ldcK2,
                                      outSeq, outCrc, outSof, NULL, outIsNew, renderFn, ctx);
}
