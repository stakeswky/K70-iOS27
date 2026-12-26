// SPDX-License-Identifier: GPL-3.0-or-later
// Inside K70Panel18. The display client in 24A446 uses a uint64_t client
// token, not the object client in the two legacy selectors.
#include <math.h>
static NSNumber *level20() {
    using Read = CFTypeRef (*)(unsigned, CFStringRef, CFAllocatorRef, unsigned);
    static void *kit = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY|RTLD_LOCAL);
    static Read read = kit ? (Read)dlsym(kit, "IORegistryEntryCreateCFProperty") : nullptr;
    unsigned svc=read ? panelService() : 0;
    if (!svc) return nil;
    id p=CFBridgingRelease(read(svc,CFSTR("IODisplayParameters"),nullptr,0));
    if (![p isKindOfClass:NSDictionary.class]) return nil;
    id b=[p objectForKey:@"brightness"];
    if (![b isKindOfClass:NSDictionary.class]) return nil;
    NSNumber *v=number(b[@"value"]);
    if (!v || [number(b[@"max"]) intValue]!=2866 || v.intValue<0 || v.intValue>2866) return nil;
    return @(v.intValue<=25 ? 0.f : cbrtf((v.intValue-25)/2841.f));
}
static bool builtin20(id h) {
    if (!h) return true;
    if (number(h)) return [h isEqual:@1];
    NSString *name=[h description];
    return [name isEqualToString:@"Display(id: 1)"] || [name hasSuffix:@" Display(id: 1)>"];
}
static id read20(id key,id handle) {
    if (![key isKindOfClass:NSString.class] || !builtin20(handle)) return nil;
    if ([key isEqual:@"CBBrightnessControlAvailable"]) return level20() ? @YES : nil;
    if ([key isEqual:@"DisplayBrightness"] || [key isEqual:@"DisplayBrightness2"]) {
        NSNumber *v=level20();
        return v ? @{@"Brightness":v} : nil;
    }
    if ([key isEqual:@"DisplayBrightnessSliderPosition"]) return level20();
    return nil;
}
static NSNumber *fraction20(id key,id prop) {
    NSDictionary *d=[prop isKindOfClass:NSDictionary.class] ? prop : nil;
    if ([key isEqual:@"Transaction"] || [key isEqual:@"DisplayBrightnessTransaction"]) {
        key=d[@"key"] ?: d[@"Key"];
        prop=d[@"property"] ?: d[@"Property"];
        d=[prop isKindOfClass:NSDictionary.class] ? prop : nil;
    }
    if (![key isEqual:@"DisplayBrightness"] && ![key isEqual:@"DisplayBrightness2"] &&
        ![key isEqual:@"DisplayBrightnessSliderPosition"]) return nil;
    NSNumber *n=number(d[@"Brightness"] ?: d[@"DisplayBrightness"] ?: d[@"DisplayBrightnessSliderPosition"] ?: prop);
    return n && n.doubleValue>=0 && n.doubleValue<=1 ? n : nil;
}
static bool exact20(Method m,const char *expected) {
    return m && !strcmp(method_getTypeEncoding(m),expected);
}
using Err20 = NSError *__autoreleasing *;
static unsigned install20(Class cls) {
    unsigned n=0;
    SEL get=sel_registerName("copyPropertyForKey:client:handle:error:");
    Method rm=class_getInstanceMethod(cls,get);
    if (exact20(rm,"@48@0:8@16Q24@32^@40")) {
        auto orig=(CFTypeRef (*)(id,SEL,id,uint64_t,id,Err20))method_getImplementation(rm);
        method_setImplementation(rm,imp_implementationWithBlock(^CFTypeRef(id obj,id key,uint64_t client,id h,Err20 error) {
            id local=read20(key,h);
            if (!local) return orig(obj,get,key,client,h,error);
            if (error) *error=nil;
            static std::atomic<unsigned> seen{0};
            if (seen.fetch_add(1)<5) os_log(OS_LOG_DEFAULT,"[k70-panel20] read %{public}@",key);
            return CFBridgingRetain(local);
        }));
        ++n;
    }
    SEL legacy=sel_registerName("copyPropertyForKey:client:");
    Method lm=class_getInstanceMethod(cls,legacy);
    if (exact20(lm,"@32@0:8@16@24")) {
        auto orig=(CFTypeRef (*)(id,SEL,id,id))method_getImplementation(lm);
        method_setImplementation(lm,imp_implementationWithBlock(^CFTypeRef(id obj,id key,id client) {
            id local=read20(key,nil);
            return local ? CFBridgingRetain(local) : orig(obj,legacy,key,client);
        }));
        ++n;
    }
    SEL set=sel_registerName("setProperty:forKey:andClient:andHandle:error:");
    Method wm=class_getInstanceMethod(cls,set);
    if (exact20(wm,"B56@0:8@16@24Q32@40^@48")) {
        auto orig=(BOOL (*)(id,SEL,id,id,uint64_t,id,Err20))method_getImplementation(wm);
        SEL notify=sel_registerName("notifyClientsForProperty:key:origin:");
        bool canNotify=exact20(class_getInstanceMethod(cls,notify),"v40@0:8@16@24@32");
        method_setImplementation(wm,imp_implementationWithBlock(^BOOL(id obj,id value,id key,uint64_t client,id h,Err20 error) {
            if (!builtin20(h)) return orig(obj,set,value,key,client,h,error);
            NSNumber *v=fraction20(key,value);
            if (v && send(@"fuxi-slider",(unsigned)(v.doubleValue*65535.+0.5))) {
                if (error) *error=nil;
                if (canNotify) {
                    NSDictionary *p=@{@"Brightness":v};
                    ((void (*)(id,SEL,id,id,id))objc_msgSend)(obj,notify,p,@"DisplayBrightness",nil);
                }
                return YES;
            }
            BOOL ok=orig(obj,set,value,key,client,h,error);
            if (ok && ([key isEqual:@"DisplayAutoBrightnessStatus"] || [key isEqual:@"DisplayAutoBrightnessActive"]))
                observe(key,value);
            return ok;
        }));
        ++n;
    }
    os_log(OS_LOG_DEFAULT,"[k70-panel20] display methods=%u ready=%d",n,level20()!=nil);
    return n;
}
