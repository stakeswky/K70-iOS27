// Exercise real CVPixelBufferPool pressure and recovery without device input.
#import <CoreVideo/CoreVideo.h>
#import <Foundation/Foundation.h>
#include <assert.h>
#define fuxi_cam_log(...) do { printf(__VA_ARGS__); puts(""); } while(0)
#include "K70Pool22.h"
int main(void) { @autoreleasepool {
    CVPixelBufferPoolRef pool=NULL;
    NSDictionary *attrs=@{(__bridge NSString *)kCVPixelBufferWidthKey:@960,
        (__bridge NSString *)kCVPixelBufferHeightKey:@720,
        (__bridge NSString *)kCVPixelBufferPixelFormatTypeKey:@(kCVPixelFormatType_420YpCbCr8BiPlanarFullRange),
        (__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey:@{}};
    assert(CVPixelBufferPoolCreate(NULL,NULL,(__bridge CFDictionaryRef)attrs,&pool)==0);
    NSDictionary *cfg=@{(__bridge NSString *)kCVPixelBufferPoolAllocationThresholdKey:@6};
    CFDictionaryRef options=(__bridge CFDictionaryRef)cfg;
    CVPixelBufferRef held[6]={0};
    for(int i=0;i<6;++i) assert(k70_allocate22(pool,options,&held[i],0)==0 && held[i]);
    CVPixelBufferRef pixel=NULL;
    assert(k70_allocate22(NULL,options,&pixel,8000)==kCVReturnInvalidArgument);
    uint64_t start=clock_gettime_nsec_np(CLOCK_MONOTONIC);
    assert(k70_allocate22(pool,options,&pixel,8000)==kCVReturnWouldExceedAllocationThreshold);
    uint64_t wait=(clock_gettime_nsec_np(CLOCK_MONOTONIC)-start)/1000;
    assert(!pixel && wait>=8000 && wait<200000);
    CVPixelBufferRef delayed=held[0];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,3*NSEC_PER_MSEC),
                   dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{CFRelease(delayed);});
    assert(k70_allocate22(pool,options,&pixel,30000)==0 && pixel);
    CFRelease(pixel);
    for(int i=1;i<6;++i) CFRelease(held[i]);
    CFRelease(pool);
    puts("PASS retained 6 surfaces, bounded timeout, delayed release, allocation resumed");
}}
