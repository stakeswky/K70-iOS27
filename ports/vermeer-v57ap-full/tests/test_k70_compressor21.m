// Exercise the exact 24A446 compressor initializer ABI with an in-process
// stand-in. No private frameworks, hardware or camera access.
#import <AVFoundation/AVFoundation.h>
#include <assert.h>
#include <string.h>
#define fuxi_cam_log(...) do {printf(__VA_ARGS__); puts("");} while(0)
#import <objc/runtime.h>
#define objc_lookUpClass(name) objc_getClass("TestCompressor21")
#include "K70Movie21.inc"
#undef objc_lookUpClass
@interface TestCompressor21 : NSObject
@property(copy) NSDictionary *settings;
@property BOOL prioritizeEncodingSpeedOverQuality;
@property BOOL compressionDimensionsFromInputEnabled;
@end
@implementation TestCompressor21
- (instancetype)initWithCompressionSettings:(id)settings overCaptureEnabled:(BOOL)over
              stereoVideoCompressionEnabled:(BOOL)stereo maxVideoFrameRate:(float)rate
              delayedCompressorCleanupEnabled:(BOOL)delay maxLossyCompressionLevel:(int)lossy
              cameraInfoByPortType:(id)infos {
    self=[super init];
    assert(!over && rate==30 && delay && lossy==1 && [infos isEqual:@1]);
    if (self) {
        self.settings=settings;
        self.compressionDimensionsFromInputEnabled=YES;
    }
    return self;
}
@end
int main(void) {
    @autoreleasepool {
        k70_setup_movie21();
        assert(k70_orig_movie21);
        k70_setup_movie21();
        NSDictionary *req=@{AVVideoWidthKey:@4032,AVVideoHeightKey:@3024};
        id nested=@{@"record":@[req]};
        id changed=k70_movie_profile21(nested,0);
        assert([changed[@"record"][0][AVVideoHeightKey] intValue]==720 && [req[AVVideoHeightKey] intValue]==3024);
        assert(k70_movie_profile21(changed,0)==changed);
        id bare=k70_movie_profile21(@{AVVideoCodecKey:AVVideoCodecTypeHEVC},0);
        assert([bare[AVVideoCompressionPropertiesKey][AVVideoAverageBitRateKey] intValue]==2500000);
        assert(k70_movie_dims21((CMVideoDimensions){3024,4032}).width==720);
        for(unsigned i=0;i<150;i++) @autoreleasepool {
            BOOL stereo=(i%2)==0;
            __weak TestCompressor21 *weak;
            @autoreleasepool {
                TestCompressor21 *node=[[TestCompressor21 alloc]
                     initWithCompressionSettings:req overCaptureEnabled:NO stereoVideoCompressionEnabled:stereo
                     maxVideoFrameRate:30 delayedCompressorCleanupEnabled:YES maxLossyCompressionLevel:1 cameraInfoByPortType:@1];
                weak=node;
                assert([node.settings[AVVideoWidthKey] intValue]==(stereo ? 4032 : 960));
                assert(node.prioritizeEncodingSpeedOverQuality==!stereo);
                node.compressionDimensionsFromInputEnabled=NO;
                assert(node.compressionDimensionsFromInputEnabled==!stereo);
            }
            assert(!weak);
        }
        puts("PASS 150 initializer calls, capped mono settings, stereo unchanged, reconfiguration and lifetime");
    }
}
