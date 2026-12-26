"""Integrate bounded, read-only preference refresh into the existing display bridge."""
from pathlib import Path


def patch_panel23(panel):
    def rep(old, new, count=1):
        nonlocal panel
        assert panel.count(old) == count, old[:90]
        panel = panel.replace(old, new)
    pos = panel.index('static void observe(id key,id value)')
    panel = panel[:pos] + Path(__file__).with_name('K70AutoBrightness23.inc').read_text() + panel[pos:]
    lo = panel.index('    if ([key isEqual:@"DisplayAutoBrightnessStatus"]')
    hi = panel.index('    if (![key isEqual:@"DisplayBrightness"]', lo)
    # Only property setters can confirm a change. A failed automatic setter
    # must not be treated as an accepted change by the legacy entry points.
    rep(panel[lo:hi], '')
    rep('''            if (ok && ([key isEqual:@"DisplayAutoBrightnessStatus"] || [key isEqual:@"DisplayAutoBrightnessActive"]))
                observe(key,value);''', '''            if (ok) applyAuto23(autoValue23(key,value),true);''')
    rep('''            observe(key,value);
            return ok;''','''            if (ok) applyAuto23(autoValue23(key,value),true);
            observe(key,value);
            return ok;''',2)
    lo = panel.index("        // Read the system's own preference")
    hi = panel.index('\n    }\n}\n__attribute__((constructor))',lo)
    rep(panel[lo:hi], '        refreshAuto23(0);')
    return panel
