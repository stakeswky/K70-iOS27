// SPDX-License-Identifier: GPL-3.0-or-later
// Make the second NV12 surface *before* publishing to the first recipient.
// The movie branch may keep, annotate or change its output for an extended time.
#if defined(K70_CAM22)
#include "K70Pool22.h"
#endif
static CVPixelBufferRef k70_split20(CVPixelBufferRef src,CVPixelBufferPoolRef pool,K70Output18 dims) {
    if (!pool || !src || CVPixelBufferGetPlaneCount(src)!=2 ||
        (dims.fmt!=K70_PIXFMT_420F && dims.fmt!=K70_PIXFMT_420V) ||
        !k70_match18(dims,CVPixelBufferGetWidth(src),CVPixelBufferGetHeight(src),CVPixelBufferGetPixelFormatType(src))) return NULL;
    NSDictionary *aux=@{(__bridge NSString *)kCVPixelBufferPoolAllocationThresholdKey:@(dims.limit)};
    CVPixelBufferRef dst=NULL;
#if defined(K70_CAM22)
    if (k70_allocate22(pool,(__bridge CFDictionaryRef)aux,&dst,30000) || !dst)
#else
    if (CVPixelBufferPoolCreatePixelBufferWithAuxAttributes(NULL,pool,(__bridge CFDictionaryRef)aux,&dst) || !dst)
#endif
        return NULL;
    bool ok=false;
    if (CVPixelBufferGetPlaneCount(dst)==2 &&
        k70_match18(dims,CVPixelBufferGetWidth(dst),CVPixelBufferGetHeight(dst),CVPixelBufferGetPixelFormatType(dst)) &&
        !CVPixelBufferLockBaseAddress(src,kCVPixelBufferLock_ReadOnly)) {
        if (!CVPixelBufferLockBaseAddress(dst,0)) {
            ok=true;
            for (size_t i=0;i<2;++i) {
                size_t lines=CVPixelBufferGetHeightOfPlane(src,i);
                size_t a=CVPixelBufferGetBytesPerRowOfPlane(src,i),b=CVPixelBufferGetBytesPerRowOfPlane(dst,i);
                const uint8_t *s=CVPixelBufferGetBaseAddressOfPlane(src,i);
                uint8_t *d=CVPixelBufferGetBaseAddressOfPlane(dst,i);
                if (!s || !d || a<dims.w || b<dims.w || lines!=CVPixelBufferGetHeightOfPlane(dst,i)) {ok=false;break;}
                for (size_t y=0;y<lines;y++) memcpy(d+y*b,s+y*a,dims.w);
            }
            CVPixelBufferUnlockBaseAddress(dst,0);
        }
        CVPixelBufferUnlockBaseAddress(src,kCVPixelBufferLock_ReadOnly);
    }
    if (!ok) {CFRelease(dst);return NULL;}
    CVBufferRemoveAllAttachments(dst);
    CVBufferPropagateAttachments(src,dst);
    return dst;
}
