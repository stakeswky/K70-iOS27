"""Bound the movie input, skip incompatible photo prewarming, sample live RAW directly."""
from cam20_isp import patch_source_v17

def patch_source_v18(raw):
    s=patch_source_v17(raw)
    def rep(a,b):
        nonlocal s
        assert s.count(a)==1,(a,s.count(a))
        s=s.replace(a,b)
    rep('#define K70_720P_SCALERS 1','#define K70_CAM21 1\n#define K70_720P_SCALERS 1')
    rep('static void k70_setup_movie20(void);','''static void k70_setup_movie21(void);
static void k70_setup_still21(void);
static int64_t k70_plain_sid21;''')
    rep('    k70_setup_movie20();','    k70_setup_movie21();\n    k70_setup_still21();')
    rep('    k70_still_cache_record(settings, capSid);','''    __atomic_store_n(&k70_plain_sid21, capType==1 ? capSid : 0, __ATOMIC_RELEASE);
    k70_still_cache_record(settings, capSid);''')
    rep('#include "K70Movie20.inc"','#include "K70Movie21.inc"\n#include "K70Still21.inc"')
    # For a 30Hz producer poll at half the period after missed slots. Frame
    # acquisition requires a fresh kernel sequence, never re-stamp an old frame.
    rep('    dispatch_source_set_timer(timer, DISPATCH_TIME_NOW, intervalNs, intervalNs / 10);',
        '''    uint64_t tick = fps >= 29.99 ? intervalNs/2 : intervalNs;
    dispatch_source_set_timer(timer, DISPATCH_TIME_NOW, tick, tick/20);''')
    return s.replace('v17-cam20','v18-cam21')
