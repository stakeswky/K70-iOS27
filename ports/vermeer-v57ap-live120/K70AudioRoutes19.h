// SPDX-License-Identifier: BSD-2-Clause-Patent
#pragma once
#include <CoreFoundation/CoreFoundation.h>
#include <stdbool.h>

// Only AirPlay is absent on this board. Keep all existing choices, including
// unrecognized endpoints. Do not change a preference with an unexpected type.
static int K70AddMissingEndpoint(CFTypeRef prior, CFArrayRef *result) {
    *result = NULL;
    if (prior && CFGetTypeID(prior) != CFArrayGetTypeID()) return -1;
    CFArrayRef list = (CFArrayRef)prior;
    if (list && CFArrayContainsValue(list, CFRangeMake(0, CFArrayGetCount(list)), CFSTR("AirPlay")))
        return 0;
    CFMutableArrayRef updated = list ? CFArrayCreateMutableCopy(NULL, 0, list)
                                     : CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
    if (!updated) return -2;
    CFArrayAppendValue(updated, CFSTR("AirPlay"));
    *result = updated;
    return 1;
}

#if defined(K70_AUDIO_ROUTE_SETUP)
#include <stdlib.h>
#include <string.h>
#include <os/log.h>
// MediaExperience reads this array in the mobile user's preferences while
// creating endpoint managers. Do the merge at factory load, never on a render
// callback. Keep local I/O available even if preferences are not accessible.
static void K70ConfigureLocalAudio(void) {
    const char *proc = getprogname();
    if (!proc || strcmp(proc,"audiomxd")) return;
    CFStringRef domain = CFSTR("com.apple.mediaexperience");
    CFStringRef key = CFSTR("EndpointManagerDenyList");
    CFStringRef user = kCFPreferencesCurrentUser, host = kCFPreferencesAnyHost;
    CFPropertyListRef old = CFPreferencesCopyValue(key, domain, user, host);
    CFArrayRef list = NULL;
    int status = K70AddMissingEndpoint(old, &list);
    if (old) CFRelease(old);
    if (status == 1) {
        CFPreferencesSetValue(key, list, domain, user, host);
        if (!CFPreferencesSynchronize(domain, user, host)) status = -3;
        CFPropertyListRef readback = CFPreferencesCopyValue(key, domain, user, host);
        if (!readback || !CFEqual(list, readback)) status = -4;
        if (readback) CFRelease(readback);
        CFRelease(list);
    }
    os_log(OS_LOG_DEFAULT, "[k70-route19] AirPlay unsupported, preference result=%{public}d",status);
}
#endif
