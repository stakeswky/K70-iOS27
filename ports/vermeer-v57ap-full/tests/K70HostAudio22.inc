// Test-only 48 kHz mono tone. No microphone, external devices or media library.
#import <AudioToolbox/AudioToolbox.h>
#include <math.h>
static AVAssetWriterInput *k70_audio22(AVAssetWriter *writer) {
    NSDictionary *settings=@{AVFormatIDKey:@(kAudioFormatMPEG4AAC), AVSampleRateKey:@48000,
                             AVNumberOfChannelsKey:@1, AVEncoderBitRateKey:@96000};
    AVAssetWriterInput *in=[AVAssetWriterInput assetWriterInputWithMediaType:AVMediaTypeAudio outputSettings:settings];
    in.expectsMediaDataInRealTime=YES;
    assert([writer canAddInput:in]);
    [writer addInput:in];
    return in;
}
static void k70_tone22(AVAssetWriterInput *in, unsigned frame) {
    enum {count=1600};
    int16_t samples[count];
    for (int i=0;i<count;++i)
        samples[i]=(int16_t)(4000*sin((frame*count+i)*(440.0*2*M_PI/48000.0)));
    AudioStreamBasicDescription asbd={.mSampleRate=48000,.mFormatID=kAudioFormatLinearPCM,
        .mFormatFlags=kAudioFormatFlagIsSignedInteger|kAudioFormatFlagIsPacked,
        .mBytesPerPacket=2,.mFramesPerPacket=1,.mBytesPerFrame=2,.mChannelsPerFrame=1,.mBitsPerChannel=16};
    CMAudioFormatDescriptionRef fmt=NULL;
    assert(CMAudioFormatDescriptionCreate(NULL,&asbd,0,NULL,0,NULL,NULL,&fmt)==noErr);
    CMBlockBufferRef block=NULL;
    assert(CMBlockBufferCreateWithMemoryBlock(NULL,NULL,sizeof samples,NULL,NULL,0,sizeof samples,0,&block)==noErr);
    assert(CMBlockBufferReplaceDataBytes(samples,block,0,sizeof samples)==noErr);
    CMSampleBufferRef buf=NULL;
    assert(CMAudioSampleBufferCreateReadyWithPacketDescriptions(NULL,block,fmt,count,CMTimeMake(frame*count,48000),NULL,&buf)==noErr);
    for (unsigned n=0;n<1000 && !in.readyForMoreMediaData;++n)usleep(1000);
    assert(in.readyForMoreMediaData && [in appendSampleBuffer:buf]);
    CFRelease(buf);CFRelease(block);CFRelease(fmt);
}
