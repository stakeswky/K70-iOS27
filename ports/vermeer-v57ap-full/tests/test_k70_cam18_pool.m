// macOS host check for the cam18 CoreVideo policy, no camera or audio access.
#import <Foundation/Foundation.h>
#import <CoreVideo/CoreVideo.h>
#include <mach/mach.h>
#include <os/lock.h>
#include "K70CameraBudget18.h"
#include <assert.h>
typedef struct {
    os_unfair_lock lock;
    bool running;
    CVPixelBufferPoolRef local18[kK70PoolCount];
    K70Output18 dims18[kK70PoolCount];
} FuxiStreamStorage;
#define fuxi_cam_log(...) printf(__VA_ARGS__),puts("")
#include "K70CameraPools18.inc"

static CVReturn take(CVPixelBufferPoolRef pool, unsigned count, CVPixelBufferRef *out) {
    NSDictionary *options=@{(__bridge NSString*)kCVPixelBufferPoolAllocationThresholdKey:@(count)};
    return CVPixelBufferPoolCreatePixelBufferWithAuxAttributes(NULL,pool,(__bridge CFDictionaryRef)options,out);
}
int main(void) {
    @autoreleasepool {
        FuxiStreamStorage st={.lock=OS_UNFAIR_LOCK_INIT,.running=true};
        for (NSString *name in @[@"PrimaryScaler",@"SecondaryScaler",@"IntermediateTap",@"StillImage"]) {
            unsigned idx=k70_channel18(name);
            NSMutableDictionary *cfg=[@{@"Width":@4032,@"Height":@3024,@"PixelFormat":@(K70_PIXFMT_XF20),@"BufferPool":@1} mutableCopy];
            k70_bound_cfg18(name,cfg);
            K70Output18 p=k70_output18(idx,4032,3024,K70_PIXFMT_XF20);
            assert([cfg[@"Width"] unsignedIntValue]==p.w && [cfg[@"Height"] unsignedIntValue]==p.h);
            assert(!cfg[@"BufferPool"]);
            CVPixelBufferPoolRef pool=k70_pool18(&st,idx,p);
            assert(pool);
            CVPixelBufferRef held[8]={0};
            for(unsigned i=0;i<p.limit;i++) {
                assert(take(pool,p.limit,&held[i])==kCVReturnSuccess);
                assert(CVPixelBufferGetWidth(held[i])==p.w && CVPixelBufferGetHeight(held[i])==p.h);
            }
            assert(take(pool,p.limit,&held[7])==kCVReturnWouldExceedAllocationThreshold);
            assert(!held[7]);
            for(unsigned i=0;i<p.limit;i++) CFRelease(held[i]);
            for(unsigned i=0;i<1800;i++) @autoreleasepool {
                CVPixelBufferRef frame=NULL;
                assert(take(pool,p.limit,&frame)==kCVReturnSuccess);
                assert(CVPixelBufferGetPixelFormatType(frame)==K70_PIXFMT_420F);
                CFRelease(frame);
            }
            CFRelease(pool);
        }
        CVPixelBufferPoolRef next=k70_pool18(&st,kK70Primary,k70_output18(0,3840,2160,K70_PIXFMT_420V));
        assert(next && st.dims18[0].w==1920 && st.dims18[0].h==1080);
        k70_memory18(1);
        st.running=false;
        k70_end_pools18(&st);
        assert(!k70_pool18(&st,kK70Primary,k70_output18(0,640,480,K70_PIXFMT_420V)));
        for (unsigned i=0;i<kK70PoolCount;i++) assert(!st.local18[i]);
        puts("PASS 7200 buffer leases, four pressure limits, reconfiguration and cleanup");
    }
    return 0;
}
