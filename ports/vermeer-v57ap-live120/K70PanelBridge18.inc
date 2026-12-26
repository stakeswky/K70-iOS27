// SPDX-License-Identifier: GPL-3.0-or-later
// Included once in NativeBridgeMetalFrontend.mm. The renderer is present in
// backboardd even on systems that have selected VMBLControl.
#include <dlfcn.h>
namespace K70Panel18 {
static std::atomic<unsigned> service{0};
static bool send(NSString *key, unsigned value) {
    using Match = CFMutableDictionaryRef (*)(const char *);
    using Get = unsigned (*)(unsigned, CFDictionaryRef);
    using Set = int (*)(unsigned, CFStringRef, CFTypeRef);
    using Drop = int (*)(unsigned);
    static void *kit = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY|RTLD_LOCAL);
    if (!kit) return false;
    static Match match = (Match)dlsym(kit, "IOServiceMatching");
    static Get get = (Get)dlsym(kit, "IOServiceGetMatchingService");
    static Set set = (Set)dlsym(kit, "IORegistryEntrySetCFProperty");
    static Drop drop = (Drop)dlsym(kit, "IOObjectRelease");
    if (!match || !get || !set || !drop) return false;
    unsigned svc = service.load();
    if (!svc) {
        auto dict = match("AppleARMBacklight");
        unsigned found = dict ? get(0, dict) : 0;
        if (!found) return false;
        if (!service.compare_exchange_strong(svc, found)) drop(found);
        else svc = found;
    }
    int rc = set(svc, (__bridge CFStringRef)key, (__bridge CFTypeRef)@(value));
    static std::atomic<unsigned> seq{0};
    if (seq.fetch_add(1)<6)
        os_log(OS_LOG_DEFAULT, "[k70-panel18] %{public}@=%u rc=%x",key,value,rc);
    return !rc;
}
static NSNumber *number(id value) {
    return [value isKindOfClass:NSNumber.class] ? (NSNumber *)value : nil;
}
static void observe(id key,id value) {
    if (![key isKindOfClass:NSString.class]) return;
    NSDictionary *d = [value isKindOfClass:NSDictionary.class] ? (NSDictionary *)value : nil;
    if ([key isEqual:@"DisplayAutoBrightnessStatus"] || [key isEqual:@"DisplayAutoBrightnessActive"]) {
        NSNumber *on = number(d[@"DisplayAutoBrightnessActive"] ?: value);
        if (on) send(@"k70-auto",on.boolValue ? 1u : 0u);
        return;
    }
    if (![key isEqual:@"DisplayBrightness"] && ![key isEqual:@"DisplayBrightness2"] &&
        ![key isEqual:@"DisplayBrightnessSliderPosition"] && ![key isEqual:@"DisplayBrightnessTarget"]) return;
    NSNumber *fraction = number(d[@"Brightness"] ?: d[@"DisplayBrightness"] ?: d[@"DisplayBrightnessSliderPosition"] ?: value);
    if (!fraction) return;
    double x = fraction.doubleValue;
    if (x>=0 && x<=1) send(@"fuxi-slider",(unsigned)(x*65535.0+0.5));
}
static bool compatible(Method m,unsigned n) {
    if (!m || method_getNumberOfArguments(m)!=n) return false;
    char t[32] = {};
    method_getReturnType(m,t,sizeof t);
    if (t[0]!='B' && t[0]!='c') return false;
    for (unsigned i=2;i<n;i++) {
        method_getArgumentType(m,i,t,sizeof t);
        if (t[0]!='@') return false;
    }
    return true;
}
static unsigned install(Class cls) {
    unsigned count = 0;
    SEL a = sel_registerName("setProperty:forKey:client:");
    Method ma = class_getInstanceMethod(cls,a);
    if (compatible(ma,5)) {
        auto orig=(BOOL (*)(id, SEL, id, id, id))method_getImplementation(ma);
        method_setImplementation(ma, imp_implementationWithBlock(^BOOL(id obj,id value,id key,id client) {
            BOOL ok=orig(obj,a,value,key,client);
            observe(key,value);
            return ok;
        }));
        ++count;
    }
    SEL b = sel_registerName("setProperty:forKey:");
    Method mb = class_getInstanceMethod(cls,b);
    if (compatible(mb,4)) {
        auto orig=(BOOL (*)(id, SEL, id, id))method_getImplementation(mb);
        method_setImplementation(mb, imp_implementationWithBlock(^BOOL(id obj,id value,id key) {
            BOOL ok=orig(obj,b,value,key);
            observe(key,value);
            return ok;
        }));
        ++count;
    }
    return count;
}
static void connect(unsigned attempt) {
    @autoreleasepool {
        Class bsi=objc_lookUpClass("BrightnessSystemInternal");
        if (!bsi && attempt<12) {
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW,500*NSEC_PER_MSEC),dispatch_get_main_queue(),^{ connect(attempt+1); });
            return;
        }
        unsigned n=bsi ? install(bsi) : 0;
        os_log(OS_LOG_DEFAULT, "[k70-panel18] CoreBrightness setters=%u",n);
        // Read the system's own preference at launch. User changes are observed above.
        Class cls=objc_lookUpClass("BrightnessSystemClient");
        SEL key=sel_registerName("copyPropertyForKey:");
        Method m=class_getInstanceMethod(cls,key);
        if (m && method_getNumberOfArguments(m)==3) {
            char t[16]={};
            method_getReturnType(m,t,sizeof t);
            if (t[0]=='@' || t[0]=='^') {
                id client=[[cls alloc] init];
                CFTypeRef result=((CFTypeRef (*)(id,SEL,id))objc_msgSend)(client,key,@"DisplayAutoBrightnessStatus");
                if (result) observe(@"DisplayAutoBrightnessStatus",CFBridgingRelease(result));
            }
        }
    }
}
__attribute__((constructor)) static void begin() {
    if (strcmp(getprogname(),"backboardd")) return;
    dispatch_async(dispatch_get_main_queue(),^{ connect(0); });
}
}
