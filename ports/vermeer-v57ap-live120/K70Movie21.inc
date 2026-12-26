// SPDX-License-Identifier: GPL-3.0-or-later
// Match cam21's real non-stereo scaler at the three places where the movie
// graph may get dimensions. The capture device's native still table is intact.
#import <AVFoundation/AVFoundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include "K70CameraHalPolicy.h"

static BOOL k70_sig21(Method m,const char *sig) {
    return m && !strcmp(method_getTypeEncoding(m),sig);
}

static CMVideoDimensions k70_movie_dims21(CMVideoDimensions d) {
    if (d.width<160 || d.height<160 || d.width>16384 || d.height>16384) return d;
    BOOL land=d.width>=d.height;
    k70_cap_preview_dims(d.width,d.height,land?1280:720,land?720:1280,&d.width,&d.height);
    return d;
}

// Limit only compression dictionaries. In particular, don't resize arbitrary
// dictionaries of sensor metadata that happen to contain width and height.
static id k70_movie_profile21(id src,unsigned depth) {
    if (depth>5) return src;
    if ([src isKindOfClass:NSArray.class]) {
        NSMutableArray *a=nil;
        for (NSUInteger i=0;i<[src count];i++) {
            id v=[src objectAtIndex:i],u=k70_movie_profile21(v,depth+1);
            if (u!=v) { if (!a) a=[src mutableCopy]; a[i]=u; }
        }
        return a ? [a copy] : src;
    }
    if (![src isKindOfClass:NSDictionary.class]) return src;
    NSDictionary *d=src;
    NSMutableDictionary *out=nil;
    for (id key in d) {
        id v=d[key];
        if (![v isKindOfClass:NSDictionary.class] && ![v isKindOfClass:NSArray.class]) continue;
        id u=k70_movie_profile21(v,depth+1);
        if (u!=v) { if (!out) out=[d mutableCopy]; out[key]=u; }
    }
    BOOL av=(d[AVVideoWidthKey] && d[AVVideoHeightKey]) || d[AVVideoCodecKey];
    NSString *wk=av?AVVideoWidthKey:@"Width", *hk=av?AVVideoHeightKey:@"Height";
    NSNumber *w=d[wk],*h=d[hk];
    BOOL pair=[w isKindOfClass:NSNumber.class] && [h isKindOfClass:NSNumber.class] &&
        w.longLongValue>=160 && h.longLongValue>=160 && w.longLongValue<=16384 && h.longLongValue<=16384;
    if (pair && (av || !depth || d[@"CodecType"] || d[@"VideoCodecType"])) {
        CMVideoDimensions z=k70_movie_dims21((CMVideoDimensions){w.intValue,h.intValue});
        if (z.width!=w.intValue || z.height!=h.intValue) {
            if (!out) out=[d mutableCopy];
            out[wk]=@(z.width);out[hk]=@(z.height);
            fuxi_cam_log("[k70-movie21] %dx%d -> %dx%d",w.intValue,h.intValue,z.width,z.height);
        }
    }
    if (av || d[AVVideoCompressionPropertiesKey]) {
        id sub=d[AVVideoCompressionPropertiesKey];
        if (!sub || [sub isKindOfClass:NSDictionary.class]) {
            NSMutableDictionary *p=[sub mutableCopy] ?: [NSMutableDictionary dictionary];
            id rate=p[AVVideoAverageBitRateKey];
            if (!rate || ([rate isKindOfClass:NSNumber.class] && [rate longLongValue]>2500000))
                p[AVVideoAverageBitRateKey]=@2500000;
            for (NSString *key in @[AVVideoAllowFrameReorderingKey,@"PrioritizeEncodingSpeedOverQuality"])
                [p removeObjectForKey:key];
            for (NSString *key in @[@"AVVideoHEVCLookaheadFrames",@"AVVideoHEVCExtraRetainedBufferCount"])
                if (p[key]) p[key]=@0;
            if (![p isEqual:sub]) {
                if (!out) out=[d mutableCopy];
                out[AVVideoCompressionPropertiesKey]=[p copy];
            }
        }
    }
    for (NSString *key in @[@"AVVideoHEVCLookaheadFrames",@"AVVideoHEVCExtraRetainedBufferCount"])
        if ([d[key] isKindOfClass:NSNumber.class] && [d[key] longLongValue]) {
            if (!out) out=[d mutableCopy];
            out[key]=@0;
        }
    return out ? [out copy] : d;
}
typedef void *(*K70MovieInit21)(void *,SEL,id,BOOL,BOOL,float,BOOL,int,id);
static K70MovieInit21 k70_orig_movie21;
static char k70_mono21;
static void k70_flag21(id obj,const char *name,BOOL value) {
    SEL sel=sel_registerName(name);
    if (k70_sig21(class_getInstanceMethod(object_getClass(obj),sel),"v20@0:8B16"))
        ((void (*)(id,SEL,BOOL))objc_msgSend)(obj,sel,value);
}
static void *k70_movie_init21(void *owner,SEL sel,id settings,BOOL over,BOOL stereo,float rate,BOOL cleanup,int lossy,id info) {
    id bounded=stereo ? settings : k70_movie_profile21(settings,0);
    void *out=k70_orig_movie21(owner,sel,bounded,over,stereo,rate,cleanup,lossy,info);
    if (out && !stereo) {
        id obj=(__bridge id)out;
        objc_setAssociatedObject(obj,&k70_mono21,@YES,OBJC_ASSOCIATION_RETAIN_NONATOMIC);
        k70_flag21(obj,"setCompressionDimensionsFromInputEnabled:",YES);
        k70_flag21(obj,"setPrioritizeEncodingSpeedOverQuality:",YES);
        SEL lim=sel_registerName("setMaximumAllowedInFlightCompressedBytes:");
        if (k70_sig21(class_getInstanceMethod(object_getClass(obj),lim),"v24@0:8q16"))
            ((void(*)(id,SEL,int64_t))objc_msgSend)(obj,lim,16LL<<20);
        fuxi_cam_log("[k70-movie21] mono real input, presetChanged=%d",bounded!=settings);
    }
    return out;
}

static id k70_movie_format21(id format) {
    SEL dim=sel_registerName("dimensions");
    SEL scale=sel_registerName("formatWithUpdatedDimensions:dimensionAlignment:memoryPoolUseAllowed:");
    Class c=object_getClass(format);
    if (!c || !k70_sig21(class_getInstanceMethod(c,dim),"{?=ii}16@0:8") ||
        !k70_sig21(class_getInstanceMethod(c,scale),"@32@0:8{?=ii}16i24B28")) return format;
    CMVideoDimensions old=((CMVideoDimensions(*)(id,SEL))objc_msgSend)(format,dim);
    CMVideoDimensions z=k70_movie_dims21(old);
    if (old.width==z.width && old.height==z.height) return format;
    id bounded=((id(*)(id,SEL,CMVideoDimensions,int,BOOL))objc_msgSend)(format,scale,z,8,YES);
    if (bounded) fuxi_cam_log("[k70-movie21] input %dx%d -> %dx%d",old.width,old.height,z.width,z.height);
    return bounded ?: format;
}
static void k70_setup_movie21(void) {
    Class c=objc_lookUpClass("BWVideoCompressorNode");
    SEL s=sel_registerName("initWithCompressionSettings:overCaptureEnabled:stereoVideoCompressionEnabled:maxVideoFrameRate:delayedCompressorCleanupEnabled:maxLossyCompressionLevel:cameraInfoByPortType:");
    Method m=class_getInstanceMethod(c,s);
    if (k70_orig_movie21) return;
    if (!k70_sig21(m,"@52@0:8@16B24B28f32B36i40@44")) {
        fuxi_cam_log("[k70-movie21] unsupported compressor ABI");
        return;
    }
    SEL flag=sel_registerName("setCompressionDimensionsFromInputEnabled:");
    Method fm=class_getInstanceMethod(c,flag);
    if (k70_sig21(fm,"v20@0:8B16")) {
        void (*previous)(id,SEL,BOOL)=(void (*)(id,SEL,BOOL))method_getImplementation(fm);
        method_setImplementation(fm,imp_implementationWithBlock(^(id node,BOOL on) {
            previous(node,flag,objc_getAssociatedObject(node,&k70_mono21) ? YES : on);
        }));
    }
    SEL pick=sel_registerName("didSelectFormat:forInput:");
    Method select=class_getInstanceMethod(c,pick);
    if (k70_sig21(select,"v32@0:8@16@24")) {
        void (*prev)(id,SEL,id,id)=(void (*)(id,SEL,id,id))method_getImplementation(select);
        method_setImplementation(select,imp_implementationWithBlock(^(id node,id fmt,id input){
            prev(node,pick,objc_getAssociatedObject(node,&k70_mono21) ? k70_movie_format21(fmt) : fmt,input);
        }));
    }
    Class rec=objc_lookUpClass("FigCaptureMovieFileRecordingSettings");
    SEL get=sel_registerName("videoSettings"),set=sel_registerName("setVideoSettings:");
    Method read=class_getInstanceMethod(rec,get),write=class_getInstanceMethod(rec,set);
    if (k70_sig21(read,"@16@0:8") && k70_sig21(write,"v24@0:8@16")) {
        id (*orig)(id,SEL)=(id(*)(id,SEL))method_getImplementation(read);
        void (*store)(id,SEL,id)=(void(*)(id,SEL,id))method_getImplementation(write);
        method_setImplementation(read,imp_implementationWithBlock(^id(id o){return k70_movie_profile21(orig(o,get),0);}));
        method_setImplementation(write,imp_implementationWithBlock(^(id o,id v){store(o,set,k70_movie_profile21(v,0));}));
    }
    k70_orig_movie21=(K70MovieInit21)method_getImplementation(m);
    method_setImplementation(m,(IMP)k70_movie_init21);
    fuxi_cam_log("[k70-movie21] scaler input enabled");
}
