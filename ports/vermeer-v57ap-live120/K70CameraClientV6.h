// SPDX-License-Identifier: BSD-2-Clause-Patent
// Hardened userspace IOKit client for AppleCameraUserClient (real frames only, DemosaicV6 work-stealing NEON).
#pragma once
#include <IOKit/IOKitLib.h>
#include <os/lock.h>
#include <stdint.h>
#include <stdbool.h>
#include "K70CameraShm.h"
#include "K70CameraDemosaicV6.h"

static os_unfair_lock gK70CamLock = OS_UNFAIR_LOCK_INIT;
static io_connect_t gK70CamConn = IO_OBJECT_NULL;
static const volatile struct K70CamShmHeader *gK70CamHdr = NULL;
static const uint8_t *gK70CamBuf = NULL;
static uint64_t gK70CamBufLen = 0;
static uint32_t gK70CamActiveSlot = 0xFFFFFFFFu;
static uint64_t gK70CamLastSeq = 0;
static uint32_t gK70CamLastW = 0, gK70CamLastH = 0, gK70CamLastStride = 0;
static uint32_t gK70CamLastBayer = 0, gK70CamLastBlack = 64, gK70CamLastCrc = 0;
static uint64_t gK70CamLastSof = 0;
static int64_t  gK70CamLastAcquireUs = 0;
static bool     gK70CamLastFrameWasNew = false;
static kern_return_t gK70CamLastOpenErr = KERN_SUCCESS;
static kern_return_t gK70CamLastMapErr = KERN_SUCCESS;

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
    gK70CamLastSeq = 0;
    gK70CamLastFrameWasNew = false;
    k70_demosaic_v6_release_cache();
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
        gK70CamLastSeq = 0;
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
        gK70CamLastSeq = 0;
        gK70CamLastFrameWasNew = false;
    }
    k70_demosaic_v6_release_cache();
    os_unfair_lock_unlock(&gK70CamLock);
}

static bool k70_cam_with_real_frame_v7(bool isFront, bool requireNew, bool fastPreview,
                                       float zoomFactor, float ldcK1, float ldcK2,
                                       uint64_t *outSeq, uint32_t *outCrc, uint64_t *outSof,
                                       bool *outIsNew,
                                       bool (*renderFn)(const K70RawFrameDesc *desc, void *ctx),
                                       void *ctx) {
    const uint32_t wantSlot = isFront ? 1u : 2u;
    os_unfair_lock_lock(&gK70CamLock);
    if (gK70CamConn == IO_OBJECT_NULL || !gK70CamBuf || gK70CamActiveSlot != wantSlot) {
        os_unfair_lock_unlock(&gK70CamLock);
        return false;
    }
    const int64_t acq0 = k70_now_us();
    uint64_t in[1] = { gK70CamLastSeq };
    uint64_t out[9] = { 0 };
    uint32_t outCnt = 9;
    kern_return_t kr = IOConnectCallScalarMethod(gK70CamConn, K70_CAM_SEL_ACQUIRE_FRAME,
                                                 in, 1, out, &outCnt);
    gK70CamLastAcquireUs = k70_now_us() - acq0;
    bool isNewFrame = false;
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
    } else if (kr == kIOReturnStillOpen) {
        if (requireNew) {
            os_unfair_lock_unlock(&gK70CamLock);
            return false;
        }
    } else {
        os_unfair_lock_unlock(&gK70CamLock);
        return false;
    }
    if (gK70CamLastSeq == 0 || gK70CamLastW < 64u || gK70CamLastH < 64u) {
        os_unfair_lock_unlock(&gK70CamLock);
        return false;
    }
    gK70CamLastFrameWasNew = isNewFrame;
    K70RawFrameDesc desc = {
        .data         = gK70CamBuf,
        .dataBytes    = (size_t)gK70CamBufLen,
        .width        = gK70CamLastW,
        .height       = gK70CamLastH,
        .stride       = gK70CamLastStride,
        .bayerOrder   = gK70CamLastBayer,
        .blackLevel   = gK70CamLastBlack,
        .quarterTurns = 0,
        .mirrorX      = false,
        .zoomFactor   = zoomFactor,
        .ldcK1        = ldcK1,
        .ldcK2        = ldcK2,
        .fastPreview  = fastPreview,
    };
    bool ok = renderFn(&desc, ctx);
    if (ok) {
        if (outSeq) *outSeq = gK70CamLastSeq;
        if (outCrc) *outCrc = gK70CamLastCrc;
        if (outSof) *outSof = gK70CamLastSof;
        if (outIsNew) *outIsNew = isNewFrame;
    }
    os_unfair_lock_unlock(&gK70CamLock);
    return ok;
}

static bool k70_cam_with_real_frame_v6(bool isFront, bool requireNew, bool fastPreview,
                                       float zoomFactor, float ldcK1, float ldcK2,
                                       uint64_t *outSeq, uint32_t *outCrc, uint64_t *outSof,
                                       bool (*renderFn)(const K70RawFrameDesc *desc, void *ctx),
                                       void *ctx) {
    return k70_cam_with_real_frame_v7(isFront, requireNew, fastPreview, zoomFactor, ldcK1, ldcK2,
                                      outSeq, outCrc, outSof, NULL, renderFn, ctx);
}

static bool k70_cam_with_real_frame_ex(bool isFront, bool requireNew,
                                       float zoomFactor, float ldcK1, float ldcK2,
                                       uint64_t *outSeq, uint32_t *outCrc, uint64_t *outSof,
                                       bool (*renderFn)(const K70RawFrameDesc *desc, void *ctx),
                                       void *ctx) {
    return k70_cam_with_real_frame_v6(isFront, requireNew, true, zoomFactor, ldcK1, ldcK2,
                                      outSeq, outCrc, outSof, renderFn, ctx);
}

static bool k70_cam_with_real_frame(bool isFront, bool requireNew,
                                    uint64_t *outSeq, uint32_t *outCrc, uint64_t *outSof,
                                    bool (*renderFn)(const K70RawFrameDesc *desc, void *ctx),
                                    void *ctx) {
    const float k1 = isFront ? 0.0f : -0.18f;
    const float k2 = isFront ? 0.0f :  0.02f;
    return k70_cam_with_real_frame_v6(isFront, requireNew, true, 1.0f, k1, k2,
                                      outSeq, outCrc, outSof, renderFn, ctx);
}
