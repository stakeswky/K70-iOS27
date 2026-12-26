"""Apply the cam18 ISP changes to the cam17 on-device source."""
from build_live120cam17_addon import patch_source_v15


def patch_source_v16(raw):
    s = patch_source_v15(raw)

    def replace(old, new):
        nonlocal s
        assert s.count(old)==1, (old[:96],s.count(old))
        s=s.replace(old,new)

    def span(start,end,new):
        a=s.index(start)
        b=s.index(end,a+1)
        replace(s[a:b],new)

    replace('#include "K70CameraClientV7.h"', '''#include "K70CameraClientV7.h"
#include "K70CameraBudget18.h"
#include <mach/mach.h>''')
    replace('    CVPixelBufferRef pb;\n} K70PbRenderCtx;', '''    CVPixelBufferRef pb;
    unsigned limit;
} K70PbRenderCtx;''')
    span('    if (c->pool) cr = CVPixelBufferPoolCreatePixelBuffer(', '    const OSType actualFmt', '''    if (!c->pool) return false;
    NSDictionary *aux = @{(__bridge NSString *)kCVPixelBufferPoolAllocationThresholdKey: @(c->limit)};
    cr = CVPixelBufferPoolCreatePixelBufferWithAuxAttributes(NULL,c->pool,(__bridge CFDictionaryRef)aux,&pb);
    if (cr != kCVReturnSuccess || !pb) {
        static unsigned dropped;
        unsigned n=__atomic_add_fetch(&dropped,1u,__ATOMIC_RELAXED);
        if (n<=3 || !(n%120)) fuxi_cam_log("cam18 pool pressure drop=%u code=%d",n,(int)cr);
        return false;
    }
    if (CVPixelBufferGetWidth(pb)!=c->wantW || CVPixelBufferGetHeight(pb)!=c->wantH ||
        CVPixelBufferGetPixelFormatType(pb)!=c->wantFmt) { CFRelease(pb); return false; }
    CVBufferRemoveAllAttachments(pb);
''')
    replace('    K70StreamLifecycle lifecycle;\n} FuxiStreamStorage;', '''    K70StreamLifecycle lifecycle;
    CVPixelBufferPoolRef local18[kK70PoolCount];
    K70Output18 dims18[kK70PoolCount];
} FuxiStreamStorage;
#include "K70CameraPools18.inc"''')
    replace('    NSMutableDictionary *rawCapsMut =', '''    NSMutableDictionary *streamCaps = [outCaps mutableCopy];
    streamCaps[@"OutputWidthMaximum"]=@(prefPrevW);
    streamCaps[@"OutputHeightMaximum"]=@(prefPrevH);
    streamCaps[@"MaxOutputDimensions"]=@{@"Width":@(prefPrevW),@"Height":@(prefPrevH),
        @"width":@(prefPrevW),@"height":@(prefPrevH)};
    streamCaps[@"MinScaleFactor"]=@0.0625;
    NSMutableDictionary *rawCapsMut =''')
    for out in ['PrimaryScaler','SecondaryScaler','IntermediateTap']:
        replace(f'@"{out}": outCaps,', f'@"{out}": [streamCaps copy],')
    replace('            merged[outID] = [outDict copy];', '''            if ([outID isEqual:@"PrimaryScaler"] || [outID isEqual:@"SecondaryScaler"] ||
                [outID isEqual:@"IntermediateTap"] || [outID isEqual:@"StillImage"])
                k70_bound_cfg18(outID,outDict);
            merged[outID] = [outDict copy];''')
    replace('    K70PbRenderCtx rctx = { pool, width, height, k70_sanitize_sdr_pixfmt(pixfmt), NULL };','''    unsigned channel=k70_channel18(outputID);
    K70Output18 p=k70_output18(channel,width,height,pixfmt);
    pool=k70_pool18(st,channel,p);
    if (!pool) return NULL;
    K70PbRenderCtx rctx = { pool, p.w,p.h,p.fmt, NULL,p.limit };''')
    replace('    if (gotFrame) {\n        gK70LastDeliveredSeq', '    CFRelease(pool);\n    if (gotFrame) {\n        gK70LastDeliveredSeq')
    replace('k70_cam_with_real_frame_v8(st->isFront, false, true, curZoom', 'k70_cam_with_real_frame_v8(st->isFront, true, true, curZoom')
    replace('    NSDictionary *pools = nil;', '''    CVPixelBufferRef shared = NULL;
    uint64_t sampleSeq=0, sampleHost=0;
    uint64_t sampleID=0;
    CMTime samplePts=kCMTimeInvalid;''')
    replace('    pools = st->bufferPools ? [(__bridge NSDictionary *)st->bufferPools copy] : nil;', '')
    span('            CVPixelBufferPoolRef pool = NULL;','            /* Verify stream generation', '''            uint64_t realSeq=sampleSeq, realHostNs=sampleHost;
            CVPixelBufferRef pb=NULL;
            K70Output18 wanted=k70_output18(k70_channel18(outID),[cfg[@"Width"] unsignedIntValue],
                                [cfg[@"Height"] unsignedIntValue],[cfg[@"PixelFormat"] unsignedIntValue]);
            // One optical instant, one read-only image and one PTS for the two equal scalers.
            bool twin=shared && k70_match18(wanted,(uint32_t)CVPixelBufferGetWidth(shared),
                             (uint32_t)CVPixelBufferGetHeight(shared),CVPixelBufferGetPixelFormatType(shared));
            if (twin) pb=(CVPixelBufferRef)CFRetain(shared);
            else pb=fuxi_create_filled_pixel_buffer(st,outID,cfg,NULL,&realSeq,&realHostNs);
            if (!pb) continue;

''')
    replace('            if (genStillOk) {','            if (genStillOk && !twin) {')
    replace('            if (alignedPtsNs > 0) {', '''            if (twin) pts=samplePts;
            else if (alignedPtsNs > 0) {''')
    span('            uint64_t seq = __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;\n            float zNow', '            bool sentThisOut = false;', '''            uint64_t seq = twin ? sampleID : __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;
            NSDictionary *meta=nil;
            if (!twin) {
                float zNow=(float)__atomic_load_n(&st->zoomQ8,__ATOMIC_RELAXED)/256.0f;
                NSMutableDictionary *fresh=fuxi_make_frame_metadata_dims(st->isFront,fmtIdx,maxFps,pts,seq,
                    (uint32_t)CVPixelBufferGetWidth(pb),(uint32_t)CVPixelBufferGetHeight(pb),zNow);
                if (stillOnly) k70_apply_still_metadata(fresh,stillOpts);
                meta=fresh;
                CVBufferSetAttachment(pb,CFSTR("MetadataDictionary"),(__bridge CFDictionaryRef)meta,
                                      kCVAttachmentMode_ShouldPropagate);
                if (!stillOnly && !shared) {
                    shared=(CVPixelBufferRef)CFRetain(pb);
                    sampleSeq=realSeq; sampleHost=realHostNs; samplePts=pts; sampleID=seq;
                }
            } else {
                meta=CFBridgingRelease(CVBufferCopyAttachment(pb,CFSTR("MetadataDictionary"),NULL));
            }

''')
    replace('            if (sentThisOut) {\n                delivered = true;', '''            if (sentThisOut && !twin) {
                delivered = true;''')
    replace('                    K70CadenceReport rep;', '''                    k70_memory18(n);
                    K70CadenceReport rep;''')
    replace('    if (stillOnly && stillQ) {', '''    if (shared) CFRelease(shared);
    if (stillOnly && stillQ) {''')
    replace('    (void)k70_lifecycle_stop(&st->lifecycle);','''    k70_end_pools18(st);
    (void)k70_lifecycle_stop(&st->lifecycle);''')
    replace('    dispatch_source_set_event_handler(timer, ^{','''    // Cancellation is asynchronous. Keep storage alive through the last callback.
    CFRetain(obj);
    dispatch_source_set_cancel_handler(timer, ^{ CFRelease(obj); });
    dispatch_source_set_event_handler(timer, ^{''')
    return s.replace('v15-cam17-full-fix','v16-cam18-bounded')
