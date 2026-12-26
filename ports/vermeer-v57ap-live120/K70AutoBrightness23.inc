// SPDX-License-Identifier: GPL-3.0-or-later
// Startup reads and confirmed writes are different events. An initial
// inactive status may precede service setup. Never infer a user preference
// from ambient light, or turn a screen brightness target into a slider edit.
static NSNumber *autoValue23(id key, id value) {
    if (![key isKindOfClass:NSString.class]) return nil;
    NSDictionary *entry = [value isKindOfClass:NSDictionary.class] ? value : nil;
    if ([key isEqual:@"Transaction"] || [key isEqual:@"DisplayBrightnessTransaction"]) {
        key = entry[@"key"] ?: entry[@"Key"];
        value = entry[@"property"] ?: entry[@"Property"];
        entry = [value isKindOfClass:NSDictionary.class] ? value : nil;
    }
    if (![key isEqual:@"DisplayAutoBrightnessActive"] && ![key isEqual:@"DisplayAutoBrightnessStatus"]) return nil;
    NSNumber *n = number(entry ? entry[@"DisplayAutoBrightnessActive"] : value);
    return n && ([n isEqual:@0] || [n isEqual:@1]) ? n : nil;
}

static NSObject *autoLock23() {
    static NSObject *token = [NSObject new];
    return token;
}
static bool explicitAuto23 = false;
static int lastAuto23 = -1;
static void applyAuto23(NSNumber *status, bool fromSetter) {
    if (!status) return;
    @synchronized(autoLock23()) {
        if (fromSetter) explicitAuto23 = true;
        else if (explicitAuto23) return;
        int on = status.boolValue ? 1 : 0;
        if (!fromSetter && on == lastAuto23) return;
        bool ok = send(@"k70-auto", (unsigned)on);
        if (ok) lastAuto23 = on;
        os_log(OS_LOG_DEFAULT, "[k70-panel23] auto=%d setter=%d sent=%d", on, (int)fromSetter, (int)ok);
    }
}
static void refreshAuto23(unsigned step) {
    @autoreleasepool {
        @synchronized(autoLock23()) { if (explicitAuto23) return; }
        Class cls = objc_lookUpClass("BrightnessSystemClient");
        SEL key = sel_registerName("copyPropertyForKey:");
        Method m = class_getInstanceMethod(cls,key);
        if (m && method_getNumberOfArguments(m) == 3) {
            char t[16]={};
            method_getReturnType(m,t,sizeof t);
            if (t[0]=='@' || t[0]=='^') {
                id client=[[cls alloc] init];
                CFTypeRef result=((CFTypeRef (*)(id,SEL,id))objc_msgSend)(client,key,@"DisplayAutoBrightnessStatus");
                id value = result ? CFBridgingRelease(result) : nil;
                applyAuto23(autoValue23(@"DisplayAutoBrightnessStatus",value),false);
            }
        }
        static const int delays[] = {3,12,45};
        if (step < sizeof(delays)/sizeof(delays[0])) {
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(int64_t)delays[step]*NSEC_PER_SEC),
                           dispatch_get_main_queue(), ^{ refreshAuto23(step+1); });
        }
    }
}
