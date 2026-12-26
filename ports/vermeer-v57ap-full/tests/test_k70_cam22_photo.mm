// Synthetic data only. Uses the cam22 demosaic code as well as a real Mac
// GPU and image codec. Does not open Camera, Photos or the media library.
#import <Foundation/Foundation.h>
#import <CoreImage/CoreImage.h>
#import <ImageIO/ImageIO.h>
#import <Metal/Metal.h>
#include <cassert>
#include <vector>
#include <set>
#define K70_CAM21 1
#define K70_CAM22 1
#include "K70CameraDemosaicV7.h"
static NSString *k70_sym_cfstring(const char *,NSString *fallback) { return fallback; }
#include "K70StillMetadata22.inc"
int main() { @autoreleasepool {
    assert(k70_snapshot_request22(nil,0).count==0);
    NSDictionary *ids=k70_snapshot_request22(@{@"CaptureID":@20,@"SettingsID":@21,
        @"CaptureSettingsID":@22,@"BracketedCaptureSequenceNumber":@0},99);
    assert([ids[@"CaptureID"] intValue]==20 && [ids[@"SettingsID"] intValue]==21);
    assert([ids[@"CaptureSettingsID"] intValue]==22 && ids[@"BracketedCaptureSequenceNumber"]);
    assert([k70_snapshot_request22(@{@"CaptureID":@0,@"SettingsID":@23},99)[@"CaptureID"] intValue]==23);
    NSMutableArray *requests=[NSMutableArray array];
    for(unsigned i=0;i<10;++i) [requests addObject:k70_snapshot_request22(nil,500+i)];
    id<MTLDevice> gpu=MTLCreateSystemDefaultDevice();
    assert(gpu);
    CIContext *ctx=[CIContext contextWithMTLDevice:gpu options:@{kCIContextCacheIntermediates:@NO}];
    CGColorSpaceRef cs=CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    constexpr unsigned w=3280,h=2464,pitch=4100,ow=4032,oh=3024;
    std::vector<uint8_t> raw(pitch*h);
    std::set<unsigned> seen;
    for(unsigned i=0;i<10;++i) @autoreleasepool {
        assert([requests[i][@"CaptureID"] intValue]==(int)(500+i));
        for(unsigned y=0;y<h;++y)for(unsigned x=0;x<w;x+=4) {
            uint8_t value=(x>=180+i*300 && x<340+i*300) ? 210 : (uint8_t)(36+y*42/h);
            memset(&raw[y*pitch+x/4*5],value,4);
        }
        K70RawFrameDesc s{};
        s.data=raw.data();s.dataBytes=raw.size();s.width=w;s.height=h;s.stride=pitch;
        s.blackLevel=64;s.zoomFactor=1;s.ldcK1=-0.18f;s.ldcK2=0.02f;
        CVPixelBufferRef p=nullptr;
        NSDictionary *attrs=@{(__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey:@{},
                              (__bridge NSString *)kCVPixelBufferMetalCompatibilityKey:@YES};
        assert(CVPixelBufferCreate(NULL,ow,oh,kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,(__bridge CFDictionaryRef)attrs,&p)==0);
        assert(!CVPixelBufferLockBaseAddress(p,0));
        assert(k70_raw10_to_nv12_ex(&s,(uint8_t*)CVPixelBufferGetBaseAddressOfPlane(p,0),
            CVPixelBufferGetBytesPerRowOfPlane(p,0),(uint8_t*)CVPixelBufferGetBaseAddressOfPlane(p,1),
            CVPixelBufferGetBytesPerRowOfPlane(p,1),ow,oh,true));
        assert(!CVPixelBufferUnlockBaseAddress(p,0));
        NSData *blob=[ctx HEIFRepresentationOfImage:[CIImage imageWithCVPixelBuffer:p]
                format:kCIFormatRGBA8 colorSpace:cs options:@{}];
        assert(blob.length>1024);
        NSURL *url=[NSURL fileURLWithPath:[NSTemporaryDirectory() stringByAppendingPathComponent:
                  [NSUUID.UUID.UUIDString stringByAppendingString:@".heic"]]];
        assert([blob writeToURL:url options:NSDataWritingWithoutOverwriting error:nil]);
        CGImageSourceRef src=CGImageSourceCreateWithURL((__bridge CFURLRef)url,NULL);
        assert(src);
        CGImageRef image=CGImageSourceCreateImageAtIndex(src,0,NULL);
        assert(image && CGImageGetWidth(image)==ow && CGImageGetHeight(image)==oh);
        std::vector<uint8_t> pixels(ow*oh*4);
        CGContextRef c=CGBitmapContextCreate(pixels.data(),ow,oh,8,ow*4,cs,kCGImageAlphaPremultipliedLast);
        assert(c);
        CGContextDrawImage(c,CGRectMake(0,0,ow,oh),image);
        size_t total=0,weight=0;
        for(unsigned x=0;x<ow;x++) {
            unsigned v=pixels[(ow*(oh/2)+x)*4];
            if(v>165) {total+=x; ++weight;}
        }
        assert(weight>30 && weight<1200);
        unsigned pos=(unsigned)(total/weight);
        assert(seen.empty() || pos>*seen.rbegin()+100);
        seen.insert(pos);
        printf("Photo ID %u, HEIC %lu bytes, decoded 4032x3024 stripe at %u\n",i+500,(unsigned long)blob.length,pos);
        CGContextRelease(c); CGImageRelease(image); CFRelease(src); CVPixelBufferRelease(p);
        assert([NSFileManager.defaultManager removeItemAtURL:url error:nil]);
    }
    assert(seen.size()==10);
    CGColorSpaceRelease(cs);
    puts("PASS 10 distinct HEIC round trips on Mac, 10 bound request IDs");
}}
