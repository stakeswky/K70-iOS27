#include "K70AudioRoutes19.h"
#include <assert.h>
#include <stdio.h>
int main(void) {
    CFArrayRef list=NULL, second=NULL;
    assert(K70AddMissingEndpoint(CFSTR("preserve"), &list)==-1 && !list);
    assert(K70AddMissingEndpoint(NULL, &list)==1 && CFArrayGetCount(list)==1);
    assert(CFEqual(CFArrayGetValueAtIndex(list,0),CFSTR("AirPlay")));
    assert(K70AddMissingEndpoint(list, &second)==0 && !second);
    CFRelease(list);
    const void *arr[]={CFSTR("ExistingSetting"), CFSTR("Unknown")};
    CFArrayRef prior=CFArrayCreate(NULL,arr,2,&kCFTypeArrayCallBacks);
    assert(K70AddMissingEndpoint(prior,&list)==1);
    assert(CFArrayGetCount(list)==3 && CFArrayGetCount(prior)==2);
    for (CFIndex i=0; i<2; ++i) assert(CFEqual(CFArrayGetValueAtIndex(list,i),arr[i]));
    assert(CFEqual(CFArrayGetValueAtIndex(list,2),CFSTR("AirPlay")));
    assert(K70AddMissingEndpoint(list,&second)==0 && !second);
    CFRelease(list); CFRelease(prior);
    puts("PASS route registration: missing, incompatible, append, original preserved and idempotent");
}
