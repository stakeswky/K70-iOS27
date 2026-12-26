// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <stdint.h>

// Input is calibrated TCS3720 millilux, output is a panel code, never nits.
// Keep manual levels until a real light change. Do not wake a sleeping panel.
namespace K70Ambient {
struct State {
    bool enabled = true;
    uint32_t filtered = 0, reference = 0, candidate = 0;
    uint8_t run = 0;
    uint64_t next = 0;
    static uint32_t level(uint32_t x) {
        constexpr uint32_t lux[] = {0, 3000, 15000, 50000, 150000, 600000, 4000000};
        constexpr uint16_t code[] = {155, 235, 385, 675, 1040, 1630, 2350};
        for (unsigned i = 1; i < 7; ++i) {
            if (x <= lux[i])
                return code[i-1] + (uint32_t)((uint64_t)(x-lux[i-1]) * (code[i]-code[i-1]) / (lux[i]-lux[i-1]));
        }
        return code[6];
    }
    // Hold one in-memory user preference across display sleep. It is a point
    // on the lux curve, not a timer or a second source of panel writes.
    uint32_t anchor = 0, selected = 0;
    bool initialized = false;
    void manual(uint32_t panel) {
        selected = panel < 25 ? 25 : panel > 2866 ? 2866 : panel;
        anchor = initialized ? level(filtered) : 0;
        reference = anchor; candidate = run = 0;
    }
    uint32_t adjusted(uint32_t base) const {
        if (!anchor || !selected) return base;
        // Keep a small dead zone around the lux at release, then taper
        // continuously toward the two safe panel end points.
        const uint32_t width = 15 + anchor/20;
        if (base+width < anchor)
            return 25+(selected-25)*(base-25)/(anchor-width-25);
        if (base > anchor+width)
            return selected+(2866-selected)*(base-anchor-width)/(2866-anchor-width);
        return selected;
    }
    void reset(bool on) {
        initialized = false;
        enabled = on; filtered = reference = candidate = run = 0;
        next = 0;
    }
    uint32_t update(uint64_t ns, uint32_t mlux, bool awake, uint64_t manualUntil) {
        if (!enabled || !awake) return 0;
        if (mlux > 4000000) mlux = 4000000;
        filtered = initialized ? (filtered * 3 + mlux + 2) / 4 : mlux;
        initialized = true;
        uint32_t goal = level(filtered);
        if (selected && !anchor) anchor = reference = goal;
        if (ns < manualUntil) {
            if (!selected) reference = goal;
            run = 0;
            return 0;
        }
        if (ns < next) return 0;
        const uint32_t delta = goal > reference ? goal - reference : reference - goal;
        const bool returning = anchor && reference != anchor && adjusted(goal) == selected;
        if (!returning && delta < 35u + reference/10) { run = 0; return 0; }
        if (!run || (candidate < reference) != (goal < reference)) {
            candidate = goal; run = 1; return 0;
        }
        if (++run < 5) return 0;  // require a sustained change for at least 200 ms at 20 Hz
        reference = returning ? anchor : goal;
        run = 0; next = ns + 650000000ULL;
        return adjusted(reference);
    }
};
}
