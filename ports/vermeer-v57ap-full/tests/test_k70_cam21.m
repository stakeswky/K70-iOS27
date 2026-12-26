// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only moving bars. No input device or media library is opened.
#import <AVFoundation/AVFoundation.h>
#import <VideoToolbox/VideoToolbox.h>
#include <assert.h>
#include <unistd.h>
#define K70_720P_SCALERS 1
#include "K70CameraBudget18.h"
#include "K70Preview20.h"
#define fuxi_cam_log(...) do {printf(__VA_ARGS__);puts("");} while(0)
#include "K70Movie21.inc"
#include "K70Scaler20.inc"
#ifdef K70_TEST_MONO22
#include "K70HostAudio22.inc"
#endif

static void checkRows(void) {
    uint8_t test[10][128];
    memset(test,65,sizeof test);
    memset(test[2],160,96);
    memset(test[4]+30,160,5);
    memset(test[6],160,96);
    memset(test[7],160,96);
    assert(k70_repair_rows20(test[0],128,96,10)==96);
    for (int i=0;i<96;i++) {assert(test[2][i]==65 && test[7][i]==160 && test[6][i]==160);}
    assert(test[4][31]==160 && test[2][110]==65);
    assert(!k70_repair_rows20(NULL,1024,960,720));
    assert(!k70_repair_rows20(test[0],64,96,10));
}
int main(int argc,const char **argv) {
 @autoreleasepool {
    assert(argc==2 || (argc==3 && (!strcmp(argv[2],"stress") || !strcmp(argv[2],"realtime"))));
    bool realtime=argc==2 || strcmp(argv[2],"stress")!=0;
    checkRows();
    NSDictionary *orig=@{AVVideoWidthKey:@4032, AVVideoHeightKey:@3024, AVVideoCodecKey:AVVideoCodecTypeHEVC,
        AVVideoCompressionPropertiesKey:@{AVVideoAverageBitRateKey:@24000000,AVVideoAllowFrameReorderingKey:@YES}};
    NSDictionary *bounded=k70_movie_profile21(orig,0);
    assert([orig[AVVideoWidthKey] intValue]==4032);
    assert([bounded[AVVideoWidthKey] intValue]==960 && [bounded[AVVideoHeightKey] intValue]==720);
    assert([bounded[AVVideoCompressionPropertiesKey][AVVideoAverageBitRateKey] intValue]==2500000);
    assert(k70_movie_profile21(bounded,0)==bounded);
    NSDictionary *wide=k70_movie_profile21(@{@"main":@{AVVideoWidthKey:@3840,AVVideoHeightKey:@2160}},0);
    assert([wide[@"main"][AVVideoWidthKey] intValue]==1280 && [wide[@"main"][AVVideoHeightKey] intValue]==720);
    assert(k70_output18(kK70Still,4032,3024,K70_PIXFMT_420F).w==4032);
    K70Output18 dims=k70_output18(kK70Secondary,4032,3024,K70_PIXFMT_420F);
    assert(dims.w==960 && dims.h==720);
    NSString *path=[NSString stringWithUTF8String:argv[1]];
    assert(![[NSFileManager defaultManager] fileExistsAtPath:path]);
    NSError *error=nil;
    AVAssetWriter *writer=[AVAssetWriter assetWriterWithURL:[NSURL fileURLWithPath:path] fileType:AVFileTypeQuickTimeMovie error:&error];
    assert(writer && !error);
    NSMutableDictionary *settings=[bounded mutableCopy];
    settings[AVVideoEncoderSpecificationKey]=@{(__bridge NSString *)kVTVideoEncoderSpecification_EnableHardwareAcceleratedVideoEncoder:@YES};
    assert([writer canApplyOutputSettings:settings forMediaType:AVMediaTypeVideo]);
    AVAssetWriterInput *video=[AVAssetWriterInput assetWriterInputWithMediaType:AVMediaTypeVideo outputSettings:settings];
    video.expectsMediaDataInRealTime=YES;
    NSDictionary *attrs=@{(__bridge NSString *)kCVPixelBufferPixelFormatTypeKey:@(dims.fmt),
           (__bridge NSString *)kCVPixelBufferWidthKey:@(dims.w),(__bridge NSString *)kCVPixelBufferHeightKey:@(dims.h),
           (__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey:@{}};
    AVAssetWriterInputPixelBufferAdaptor *ad=[AVAssetWriterInputPixelBufferAdaptor assetWriterInputPixelBufferAdaptorWithAssetWriterInput:video sourcePixelBufferAttributes:attrs];
    assert([writer canAddInput:video]);
    [writer addInput:video];
#ifdef K70_TEST_MONO22
    AVAssetWriterInput *audio=k70_audio22(writer);
#endif
    assert([writer startWriting]);
    [writer startSessionAtSourceTime:kCMTimeZero];
    CVPixelBufferPoolRef pool=NULL;
    assert(!CVPixelBufferPoolCreate(NULL,NULL,(__bridge CFDictionaryRef)attrs,&pool));
    CVPixelBufferRef raw=NULL;
    assert(!CVPixelBufferPoolCreatePixelBuffer(NULL,pool,&raw));
    // Model actual frame cadence. A continuously busy offline writer can hold
    // all surfaces for lookahead, unlike the real-time capture graph.
    const double begin=NSProcessInfo.processInfo.systemUptime;
    for (unsigned i=0;i<1830;++i) @autoreleasepool {
        double wait=begin+i/30.0-NSProcessInfo.processInfo.systemUptime;
        if(realtime && wait>0) usleep((unsigned)(wait*1000000.));
        if (i%300==0) { printf("host video frame %u\n",i); fflush(stdout); }
        for (unsigned j=0;!video.readyForMoreMediaData && j<10000;j++) usleep(1000);
        if (!video.readyForMoreMediaData) {NSLog(@"writer stalled at %u, %@",i,writer.error);return 2;}
        assert(!CVPixelBufferLockBaseAddress(raw,0));
        uint8_t *y=CVPixelBufferGetBaseAddressOfPlane(raw,0);
        size_t pitch=CVPixelBufferGetBytesPerRowOfPlane(raw,0);
        memset(CVPixelBufferGetBaseAddressOfPlane(raw,1),128,CVPixelBufferGetBytesPerRowOfPlane(raw,1)*360);
        for (unsigned row=0;row<720;row++) {
            uint8_t *line=y+row*pitch;
            memset(line,36+(row/90)*9,960);
            memset(line+(13*i+row/3)%880,215,80);
        }
        memset(y+403*pitch,246,960);
        assert(k70_repair_rows20(y,pitch,960,720)>720);
        assert(!CVPixelBufferUnlockBaseAddress(raw,0));
        CVPixelBufferRef pb=k70_split20(raw,ad.pixelBufferPool,dims);
        if (!pb) {NSLog(@"writer pool full at %u",i);return 3;}
        assert(pb!=raw);
        assert(!CVPixelBufferLockBaseAddress(raw,0));
        memset(y,0,960);
        assert(!CVPixelBufferUnlockBaseAddress(raw,0));
        assert(!CVPixelBufferLockBaseAddress(pb,kCVPixelBufferLock_ReadOnly));
        assert(*(const uint8_t*)CVPixelBufferGetBaseAddressOfPlane(pb,0)>0);
        assert(!CVPixelBufferUnlockBaseAddress(pb,kCVPixelBufferLock_ReadOnly));
        BOOL ok=[ad appendPixelBuffer:pb withPresentationTime:CMTimeMake(i,30)];
        CFRelease(pb);
        if(!ok){NSLog(@"writer failed at %u, %@",i,writer.error);return 4;}
#ifdef K70_TEST_MONO22
        k70_tone22(audio,i);
#endif
    }
    CFRelease(raw);
    CFRelease(pool);
    [video markAsFinished];
#ifdef K70_TEST_MONO22
    [audio markAsFinished];
#endif
    [writer endSessionAtSourceTime:CMTimeMake(1830,30)];
    dispatch_semaphore_t finished=dispatch_semaphore_create(0);
    [writer finishWritingWithCompletionHandler:^{dispatch_semaphore_signal(finished);}];
    assert(!dispatch_semaphore_wait(finished,dispatch_time(DISPATCH_TIME_NOW,30*NSEC_PER_SEC)));
    if (writer.status!=AVAssetWriterStatusCompleted) {NSLog(@"finish failed %@",writer.error);return 5;}
    puts("PASS 1830x NV12 split, row checks, HEVC, finishWriting");
 }
 return 0;
}
