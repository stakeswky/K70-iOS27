"""cam20 compressor negotiation, preview bounds and independent output surfaces."""
from cam18_isp import patch_source_v16


def patch_source_v17(raw):
    s=patch_source_v16(raw)
    def rep(a,b,count=1):
        nonlocal s
        assert s.count(a)==count,(a,s.count(a))
        s=s.replace(a,b)
    rep('#include "K70CameraClientV7.h"', '''#define K70_720P_SCALERS 1
#include "K70CameraClientV7.h"
#include "K70Preview20.h"
static void k70_setup_movie20(void);''')
    rep('    fuxi_cam_log("cam17 CMCapture hooks active', '    k70_setup_movie20();\n    fuxi_cam_log("cam17 CMCapture hooks active')
    rep('d.width > 1920 || d.height > 1080','d.width > 1280 || d.height > 720',2)
    rep('1920, 1080, &','1280, 720, &',3)
    rep('#include "K70CameraPools18.inc"', '''#include "K70CameraPools18.inc"
#include "K70Scaler20.inc"''')
    a='                ok = k70_raw10_to_nv12_ex(desc, yP, yS, uvP, uvS, actualW, actualH, fullRange);'
    rep(a,a+'''
                if (ok && desc->fastPreview) {
                    unsigned fixed=k70_repair_rows20(yP,yS,actualW,actualH);
                    if (fixed>128) {
                        static unsigned reports;
                        unsigned n=__atomic_add_fetch(&reports,1u,__ATOMIC_RELAXED);
                        if (n<4 || n%120==0) fuxi_cam_log("[k70-lines20] pixels=%u frames=%u",fixed,n);
                    }
                }''')
    rep('    CVPixelBufferRef shared = NULL;', '    CVPixelBufferRef shared = NULL;\n    NSString *peer20=nil;')
    rep('            // One optical instant, one read-only image and one PTS for the two equal scalers.\n            bool twin=shared &&', '''            // Transfer the private second image to its intended consumer only.
            bool twin=shared && [peer20 isEqual:outID] &&''')
    rep('            if (twin) pb=(CVPixelBufferRef)CFRetain(shared);',
        '            if (twin) { pb=shared; shared=NULL; }')
    rep('''                if (!stillOnly && !shared) {
                    shared=(CVPixelBufferRef)CFRetain(pb);
                    sampleSeq=realSeq; sampleHost=realHostNs; samplePts=pts; sampleID=seq;
                }''','''                if (!stillOnly && !peer20 && ![outID isEqual:@"IntermediateTap"]) {
                    peer20=[outID isEqual:@"PrimaryScaler"] ? @"SecondaryScaler" : @"PrimaryScaler";
                    NSDictionary *other=configs[peer20];
                    if (handlers[peer20] && (!enabled.count || [enabled[peer20] boolValue]) &&
                        [other isKindOfClass:NSDictionary.class]) {
                        unsigned ch=k70_channel18(peer20);
                        K70Output18 dims=k70_output18(ch,[other[@"Width"] unsignedIntValue],
                                        [other[@"Height"] unsignedIntValue],[other[@"PixelFormat"] unsignedIntValue]);
                        if (k70_match18(dims,CVPixelBufferGetWidth(pb),CVPixelBufferGetHeight(pb),CVPixelBufferGetPixelFormatType(pb))) {
                            CVPixelBufferPoolRef alt=k70_pool18(st,ch,dims);
                            shared=k70_split20(pb,alt,dims);
                            if (alt) CFRelease(alt);
                            if (shared) {
                                sampleSeq=realSeq; sampleHost=realHostNs; samplePts=pts; sampleID=seq;
                            }
                        }
                    }
                }''')
    return s.replace('v16-cam18-bounded','v17-cam20')+'\n#include "K70Movie20.inc"\n'
