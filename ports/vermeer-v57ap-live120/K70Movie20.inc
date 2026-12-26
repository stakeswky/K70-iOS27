// SPDX-License-Identifier: GPL-3.0-or-later
// Apply bounds before CMCapture negotiates compressor input. Leave the sensor
// table and the still-photo dimensions alone. Do not mutate a caller's preset.
#import <AVFoundation/AVFoundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include "K70CameraHalPolicy.h"

static NSDictionary *k70_movie_profile20(NSDictionary *preset, unsigned depth) {
    if (depth>3 || ![preset isKindOfClass:NSDictionary.class]) return preset;
    NSNumber *w=preset[AVVideoWidthKey], *h=preset[AVVideoHeightKey];
    NSMutableDictionary *result=nil;
    if ([w isKindOfClass:NSNumber.class] && [h isKindOfClass:NSNumber.class] &&
        w.intValue>=160 && h.intValue>=160 && w.intValue<=16384 && h.intValue<=16384) {
        int32_t x=w.intValue, y=h.intValue;
        k70_cap_preview_dims(x,y,x>=y ? 1280 : 720,x>=y ? 720 : 1280,&x,&y);
        if (x!=w.intValue || y!=h.intValue) {
            id sub=preset[AVVideoCompressionPropertiesKey];
            if (sub && ![sub isKindOfClass:NSDictionary.class]) return preset;
            NSMutableDictionary *params=[sub mutableCopy] ?: [NSMutableDictionary dictionary];
            id bitrate=params[AVVideoAverageBitRateKey];
            if (!bitrate || ([bitrate isKindOfClass:NSNumber.class] && [bitrate longLongValue]>2500000LL))
                params[AVVideoAverageBitRateKey]=@2500000;
            [params removeObjectForKey:AVVideoAllowFrameReorderingKey];
            // The AVVideo dictionary rejects this VT-only key. Set the
            // compression node's typed property instead.
            [params removeObjectForKey:@"PrioritizeEncodingSpeedOverQuality"];
            for (NSString *k in @[@"AVVideoHEVCLookaheadFrames",@"AVVideoHEVCExtraRetainedBufferCount"])
                if (params[k]) params[k]=@0;
            result=[preset mutableCopy];
            result[AVVideoWidthKey]=@(x);
            result[AVVideoHeightKey]=@(y);
            result[AVVideoCompressionPropertiesKey]=[params copy];
            for (NSString *k in @[@"AVVideoHEVCLookaheadFrames",@"AVVideoHEVCExtraRetainedBufferCount"])
                if (result[k]) result[k]=@0;
            fuxi_cam_log("[k70-movie20] %dx%d -> %dx%d",w.intValue,h.intValue,x,y);
        }
    } else {
        for (id key in preset) {
            id v=preset[key];
            if (![v isKindOfClass:NSDictionary.class]) continue;
            NSDictionary *updated=k70_movie_profile20(v,depth+1);
            if (updated!=v) {
                if (!result) result=[preset mutableCopy];
                result[key]=updated;
            }
        }
    }
    return result ? [result copy] : preset;
}

typedef void *(*K70MovieInit20)(void *,SEL,id,BOOL,BOOL,float,BOOL,int,id);
static K70MovieInit20 k70_orig_movie20;
static char k70_capped20;
static void k70_set_movie_flag20(id obj,const char *name,BOOL value) {
    SEL sel=sel_registerName(name);
    Method m=class_getInstanceMethod(object_getClass(obj),sel);
    if (m && !strcmp(method_getTypeEncoding(m),"v20@0:8B16"))
        ((void (*)(id,SEL,BOOL))objc_msgSend)(obj,sel,value);
}
// Use opaque pointers for init's consumed self and +1 result. The original
// initializer owns self and can return nil or a replacement object.
static void *k70_movie_init20(void *owner,SEL sel,id settings,BOOL over,BOOL stereo,float rate,BOOL cleanup,int lossy,id info) {
    id bounded=stereo ? settings : k70_movie_profile20(settings,0);
    void *out=k70_orig_movie20(owner,sel,bounded,over,stereo,rate,cleanup,lossy,info);
    if (out && bounded!=settings) {
        id obj=(__bridge id)out;
        objc_setAssociatedObject(obj,&k70_capped20,@YES,OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        k70_set_movie_flag20(obj,"setCompressionDimensionsFromInputEnabled:",NO);
        k70_set_movie_flag20(obj,"setPrioritizeEncodingSpeedOverQuality:",YES);
    }
    return out;
}
static void k70_setup_movie20(void) {
    Class c=objc_lookUpClass("BWVideoCompressorNode");
    SEL s=sel_registerName("initWithCompressionSettings:overCaptureEnabled:stereoVideoCompressionEnabled:maxVideoFrameRate:delayedCompressorCleanupEnabled:maxLossyCompressionLevel:cameraInfoByPortType:");
    Method m=class_getInstanceMethod(c,s);
    if (k70_orig_movie20) return;
    if (!m || strcmp(method_getTypeEncoding(m),"@52@0:8@16B24B28f32B36i40@44")) {
        fuxi_cam_log("[k70-movie20] unsupported compressor ABI");
        return;
    }
    SEL flag=sel_registerName("setCompressionDimensionsFromInputEnabled:");
    Method fm=class_getInstanceMethod(c,flag);
    if (fm && !strcmp(method_getTypeEncoding(fm),"v20@0:8B16")) {
        void (*previous)(id,SEL,BOOL)=(void (*)(id,SEL,BOOL))method_getImplementation(fm);
        method_setImplementation(fm,imp_implementationWithBlock(^(id node,BOOL on) {
            previous(node,flag,objc_getAssociatedObject(node,&k70_capped20) ? NO : on);
        }));
    }
    k70_orig_movie20=(K70MovieInit20)method_getImplementation(m);
    method_setImplementation(m,(IMP)k70_movie_init20);
    fuxi_cam_log("[k70-movie20] 720p compressor bound installed");
}
