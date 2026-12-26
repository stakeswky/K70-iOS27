// SPDX-License-Identifier: GPL-3.0-or-later
// Provide a deterministic BrightnessSystem client and an in-memory panel sink.
#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#import <os/log.h>
#include <cassert>
static id reported;
static unsigned sends, lastCode;
static bool available;
@interface BrightnessSystemClient : NSObject
@end
@implementation BrightnessSystemClient
- (id)copyPropertyForKey:(NSString *)property {
    assert([property isEqual:@"DisplayAutoBrightnessStatus"]);
    return [reported copy];
}
@end
static bool send(NSString *key, unsigned on) {
    assert([key isEqual:@"k70-auto"] && on <= 1);
    ++sends;
    lastCode=on;
    return available;
}
static NSNumber *number(id value) {
    return [value isKindOfClass:NSNumber.class] ? value : nil;
}
#include "K70AutoBrightness23.inc"

int main() {
    @autoreleasepool {
        NSString *status=@"DisplayAutoBrightnessStatus";
        NSString *active=@"DisplayAutoBrightnessActive";
        assert(!autoValue23(status,nil));
        assert(!autoValue23(status,@{}));
        assert(!autoValue23(status,@"false"));
        assert(!autoValue23(active,@2));
        assert(!autoValue23(@"DisplayBrightnessTarget",@0));
        assert(!autoValue23(@"DisplayBrightnessSliderPosition",@1));
        refreshAuto23(3);
        assert(!sends);
        reported=@{active:@NO};
        refreshAuto23(3);
        assert(sends==1 && lastAuto23==-1);
        available=true;
        refreshAuto23(3);
        refreshAuto23(3);
        assert(sends==2 && lastCode==0 && lastAuto23==0);
        reported=@{active:@YES};
        refreshAuto23(3);
        assert(sends==3 && lastCode==1);
        NSNumber *off=autoValue23(@"Transaction",@{@"key":status,@"property":@{active:@NO}});
        assert(off && !off.boolValue);
        applyAuto23(off,true);
        assert(sends==4 && lastCode==0);
        refreshAuto23(3);
        applyAuto23(@YES,false); // A stale launch read returned after the setter.
        assert(sends==4 && lastCode==0);
        NSDictionary *cmd=@{@"Key":active,@"Property":@YES};
        applyAuto23(autoValue23(@"DisplayBrightnessTransaction",cmd),true);
        assert(sends==5 && lastCode==1);
        puts("PASS missing, offline, disabled, late enable, explicit off, stale read, explicit on");
    }
}
