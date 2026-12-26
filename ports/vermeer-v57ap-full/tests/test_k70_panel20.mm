// Host test with a simulated, single built-in display. No IOKit writes.
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <math.h>
#include <atomic>
#include <os/log.h>
#include <assert.h>
#include <string.h>
static unsigned value,notes,originals;
static bool available=true;
static unsigned panelService(){return available?1:0;}
static CFTypeRef getPanel(unsigned service,CFStringRef key,CFAllocatorRef,unsigned) {
    assert(service==1 && CFEqual(key,CFSTR("IODisplayParameters")));
    return CFBridgingRetain(@{@"brightness":@{@"min":@0,@"max":@2866,@"value":@531}});
}
static bool send(NSString *key,unsigned v) {
    assert([key isEqual:@"fuxi-slider"]);
    if (!available) return false;
    value=v; return true;
}
static NSNumber *number(id v){return [v isKindOfClass:NSNumber.class] ? v : nil;}
static void observe(id,id){}
#define dlopen(...) ((void *)1)
#define dlsym(a,b) (&getPanel)
#include "K70PanelHandle20.inc"
#undef dlsym
#undef dlopen
@interface LocalTestDisplay : NSObject
@end
@implementation LocalTestDisplay
- (id)copyPropertyForKey:(id)key client:(uint64_t)c handle:(id)h error:(NSError **)error { ++originals;return @"pass"; }
- (id)copyPropertyForKey:(id)key client:(id)c { ++originals;return @"pass"; }
- (BOOL)setProperty:(id)p forKey:(id)key andClient:(uint64_t)c andHandle:(id)h error:(NSError **)error { ++originals;return NO; }
- (void)notifyClientsForProperty:(id)p key:(id)key origin:(id)o {
    assert([key isEqual:@"DisplayBrightness"] && number(p[@"Brightness"]));++notes;
}
@end
int main(){
    @autoreleasepool {
        assert(install20(LocalTestDisplay.class)==3);
        LocalTestDisplay *d=[LocalTestDisplay new];
        NSError *err=nil;
        NSString *h=@"Display(id: 1)",*k=@"DisplayBrightness";
        id out=[d copyPropertyForKey:k client:42 handle:h error:&err];
        assert(!err && fabs([out[@"Brightness"] floatValue]-cbrt(506./2841.))<.0001);
        assert([[d copyPropertyForKey:@"CBBrightnessControlAvailable" client:nil] isEqual:@YES]);
        assert([d setProperty:@{@"Brightness":@0.5} forKey:k andClient:42 andHandle:h error:&err]);
        assert(value==32768 && notes==1);
        NSDictionary *txn=@{@"key":k,@"property":@{@"Brightness":@1}};
        assert([d setProperty:txn forKey:@"Transaction" andClient:1 andHandle:h error:&err]);
        assert(value==65535 && notes==2 && !originals);
        assert(![d setProperty:@(-.1) forKey:k andClient:42 andHandle:h error:&err]);
        assert(![d setProperty:@0.5 forKey:k andClient:42 andHandle:@"Display(id: 2)" error:&err]);
        assert([[d copyPropertyForKey:@"other" client:nil] isEqual:@"pass"]);
        available=false;
        assert([[d copyPropertyForKey:k client:42 handle:h error:&err] isEqual:@"pass"]);
        assert(![d setProperty:@1 forKey:k andClient:42 andHandle:h error:&err]);
        assert(notes==2 && originals==5);
        puts("PASS 3 selectors, built-in read, direct and transaction writes, notification, unavailable and external display fallback");
    }
}
