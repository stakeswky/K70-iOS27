// SPDX-License-Identifier: GPL-3.0-or-later
// Build with run_cam23_checks.sh. Only substitute the physical frame source.
// Use CoreMedia queues, the generated delivery routine and actual buffer settings.
#import <Foundation/Foundation.h>
#import <CoreMedia/CoreMedia.h>
#import <CoreVideo/CoreVideo.h>
#import <os/lock.h>
#include <assert.h>
#include "K70CameraBudget18.h"
#include "K70Output23.inc"

typedef struct {
    os_unfair_lock lock;
    bool isFront;
    int32_t formatIndex;
    uint32_t zoomQ8;
    uint64_t framesSent;
    double maxFps;
    K70StreamLifecycle lifecycle;
    CFTypeRef outputsEnabled,outputConfigs,outputHandlers,stillBufferQueue;
} FuxiStreamStorage;
typedef void (^FuxiPixelBufferHandler)(CVPixelBufferRef, CMTime);
typedef void (^FuxiSampleBufferHandler)(CMSampleBufferRef);
static const OSStatus kFuxiErrInvalidated = -1;
static unsigned copied;
static unsigned k70_channel18(NSString *out) { assert([out isEqual:@"StillImage"]); return kK70Still; }
static void fuxi_cam_log(const char *fmt,...) { (void)fmt; }
static int64_t k70_now_us(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC)/1000; }
static void k70_memory18(uint64_t count) { (void)count; abort(); }
static CVPixelBufferPoolRef k70_pool18(FuxiStreamStorage *st, unsigned ch, K70Output18 d) {
    (void)st; (void)ch; (void)d; abort();
}
static CVPixelBufferRef k70_split20(CVPixelBufferRef pb,CVPixelBufferPoolRef p,K70Output18 d) {
    (void)pb; (void)p; (void)d; abort();
}
static CVPixelBufferRef fuxi_create_filled_pixel_buffer(FuxiStreamStorage *st, NSString *out, NSDictionary *cfg,
        CVPixelBufferPoolRef pool,uint64_t *seq,uint64_t *host) {
    (void)st; (void)pool;
    K70Output18 dims=k70_requested23(k70_channel18(out),cfg);
    CVPixelBufferRef pb = NULL;
    *seq=++copied;
    *host=clock_gettime_nsec_np(CLOCK_MONOTONIC);
    assert(CVPixelBufferCreate(NULL,dims.w,dims.h,dims.fmt,NULL,&pb)==0 && pb);
    return pb;
}
static NSMutableDictionary *fuxi_make_frame_metadata_dims(bool front,int idx,double fps,CMTime pts,uint64_t seq,
                                                          unsigned w,unsigned h,float zoom) {
    (void)front; (void)idx; (void)fps; (void)pts; (void)zoom;
    return [@{@"Sequence":@(seq),@"Width":@(w),@"Height":@(h)} mutableCopy];
}
static NSString *k70_sym_cfstring(const char *symbol, NSString *defaultName) { (void)symbol; return defaultName; }
#include "K70StillMetadata22.inc"
#include "K70GeneratedDelivery.inc"
static CMBufferQueueRef makeQueue(void) {
    CMBufferQueueRef q=NULL;
    assert(CMBufferQueueCreate(NULL,2,CMBufferQueueGetCallbacksForUnsortedSampleBuffers(),&q)==0 && q);
    return q;
}
int main(void) {
    @autoreleasepool {
        FuxiStreamStorage st={.maxFps=30,.zoomQ8=256};
        uint64_t gen=0;
        k70_lifecycle_init(&st.lifecycle);
        assert(k70_lifecycle_commit_start(&st.lifecycle,true,&gen));
        CMBufferQueueRef q=makeQueue(), other=makeQueue();
        st.stillBufferQueue=q;
        CMTime prev=kCMTimeInvalid;
        for (int i=1; i<=10; ++i) {
            NSDictionary *config=i%2 ? @{@"Width":@4032,@"Height":@3024,@"PixelFormat":@(K70_PIXFMT_420F)}
                : @{@"OutputWidth":@4032,@"OutputHeight":@3024,@"OutputPixelFormat":@(K70_PIXFMT_420F)};
            NSDictionary *cfg __attribute__((objc_precise_lifetime)) = @{@"StillImage":config};
            st.outputConfigs=(__bridge CFTypeRef)cfg;
            NSDictionary *opts=k70_snapshot_request22(@{@"CaptureID":@(i),@"SettingsID":@(i+100)},999);
#ifdef K70_CAM23
            fuxi_deliver_frame(&st,gen,true,opts,q);
#else
            fuxi_deliver_frame(&st,gen,true,opts);
#endif
            CMSampleBufferRef b=(CMSampleBufferRef)CMBufferQueueDequeueAndRetain(q);
            assert(b && CMBufferQueueIsEmpty(q));
            NSDictionary *meta=(__bridge NSDictionary *)CMGetAttachment(b,CFSTR("MetadataDictionary"),NULL);
            CVPixelBufferRef pb=CMSampleBufferGetImageBuffer(b);
            assert(pb && [meta[@"CaptureID"] intValue]==i && [meta[@"SettingsID"] intValue]==100+i);
            CMTime pts=CMSampleBufferGetPresentationTimeStamp(b);
            assert(CMTIME_IS_NUMERIC(pts) && (i==1 || CMTimeCompare(pts,prev)>0));
            prev=pts;
#ifdef K70_CAM23
            assert(CVPixelBufferGetWidth(pb)==4032 && CVPixelBufferGetHeight(pb)==3024);
            assert([meta[@"Sequence"] intValue]==i);
#else
            assert(CVPixelBufferGetWidth(pb)==1280 && CVPixelBufferGetHeight(pb)==720);
#endif
            if(i==10)printf("CoreMedia queue: %zu x %zu, sequence %d, 10 distinct IDs, increasing PTS\n",
                CVPixelBufferGetWidth(pb),CVPixelBufferGetHeight(pb),[meta[@"Sequence"] intValue]);
            CFRelease(b);
        }
        st.outputConfigs=NULL;
        assert(copied==10);
#ifdef K70_CAM23
        st.stillBufferQueue=other;
        fuxi_deliver_frame(&st,gen,true,@{},q);
        assert(k70_lifecycle_stop(&st.lifecycle));
        fuxi_deliver_frame(&st,gen,true,@{},other);
        assert(copied==10 && CMBufferQueueIsEmpty(q) && CMBufferQueueIsEmpty(other));
        puts("PASS replaced queue and stopped generation rejected");
#endif
        CFRelease(other);
        CFRelease(q);
    }
}
