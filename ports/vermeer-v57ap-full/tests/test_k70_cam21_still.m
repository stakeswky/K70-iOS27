// Host fixtures for the single-frame prewarm gate and exact-ID settings repair.
#import <AVFoundation/AVFoundation.h>
#import <objc/runtime.h>
#include <assert.h>
#define fuxi_cam_log(...) do{printf(__VA_ARGS__);puts("");}while(0)
#include "K70Movie21.inc"
@interface Capture : NSObject
@property int captureType;
@property int64_t settingsID;
@end
@implementation Capture
@end
@interface Request : NSObject
@property int64_t settingsID;
@end
@implementation Request
@end
@interface DemoStill21 : NSObject
@property(strong) Request *requestedSettings;
@property(strong) Capture *captureSettings;
@end
@implementation DemoStill21
-(instancetype)initWithRequestedSettings:(id)requested captureSettings:(id)capture processingSettings:(id)processing {
    self=[super init];
    if(self){ self.requestedSettings=requested; self.captureSettings=capture; }
    return self;
}
@end
@interface DemoEngine21 : NSObject
@property int calls;
@end
@implementation DemoEngine21
-(void)handleStillImagePrewarmWithSettings:(id)s resourceConfig:(id)c forInput:(id)i {
    ++self.calls;
}
@end
static int64_t k70_plain_sid21;
static BOOL gK70OrigPhotonicRender=YES;
static id cached;
static id k70_still_cache_lookup(int64_t sid){return sid>0 ? cached : nil;}
static void k70_hook_bool_pair(Class c,const char*a,const char*b){(void)c; (void)a; (void)b;}
static void k70_hook_int_zero_pair(Class c,const char*a,const char*b){(void)c; (void)a; (void)b;}
static Class k70_test_class(const char *name) {
    if (!strcmp(name,"BWStillImageSettings")) return [DemoStill21 class];
    if (!strcmp(name,"BWPhotonicEngineNode")) return [DemoEngine21 class];
    return Nil;
}
#define objc_lookUpClass(name) k70_test_class(name)
#include "K70Still21.inc"
#undef objc_lookUpClass
static DemoStill21 *assemble(id req,Capture *cap) {
    return [[DemoStill21 alloc] initWithRequestedSettings:req captureSettings:cap processingSettings:nil];
}
int main(void) {
    @autoreleasepool {
        k70_setup_still21();
        DemoEngine21 *node=[DemoEngine21 new];
        Request *r=[Request new];r.settingsID=15;
        Capture *cap=[Capture new];cap.settingsID=15;cap.captureType=1;
        k70_plain_sid21=15; cached=r;
        DemoStill21 *plain=assemble(nil,cap);
        assert(plain.requestedSettings==r);
        for(id v in @[cap,r,plain]) [node handleStillImagePrewarmWithSettings:v resourceConfig:nil forInput:nil];
        assert(node.calls==0);
        cap.settingsID=16;
        assert(assemble(nil,cap).requestedSettings==nil);
        Request *other=[Request new];other.settingsID=16;
        assert(assemble(other,cap).requestedSettings==other);
        cap.settingsID=15;cap.captureType=2;
        assert(assemble(nil,cap).requestedSettings==nil);
        for(id v in @[cap,other,plain,[NSObject new]]) [node handleStillImagePrewarmWithSettings:v resourceConfig:nil forInput:nil];
        assert(node.calls==4);
        [node handleStillImagePrewarmWithSettings:nil resourceConfig:nil forInput:nil];
        assert(node.calls==5);
        puts("PASS photo prewarm, wrong ID, non-photo, original request, missing request, unknown and nil input");
    }
}
