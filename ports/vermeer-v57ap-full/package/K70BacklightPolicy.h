// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure host-testable brightness arbitration policy for K70Backlight.cpp.
// Replaces permanent gSliderAuthoritative lockout with a bounded manual-slider
// holdoff window so manual slider drags stay bounce-free while CoreBrightness
// auto-brightness (brightness-nits / brightness) regains control once dragging ends.
#pragma once
#include <stdint.h>
#include <stdbool.h>

namespace K70BacklightPolicy {

enum class Source : uint8_t {
    Slider = 0,
    Nits = 1,
    Brightness = 2,
};

struct Decision {
    bool apply;
    bool ignoredByHoldoff;
    bool clampedZeroWhileAwake;
    bool wakeTriggered;
    uint32_t effectiveGoal;
};

struct State {
    static constexpr uint32_t kDefaultLit = 1400u;
    static constexpr uint64_t kDefaultHoldoffNs = 1500000000ULL; // 1.5 s manual holdoff

    bool powered = true;
    bool hasSliderHoldoff = false;
    uint64_t sliderHoldoffUntilNs = 0;
    uint32_t lastLit = kDefaultLit;
    uint32_t minLevel = 25u;
    uint32_t maxLevel = 2866u;
    uint64_t holdoffNs = kDefaultHoldoffNs;
    uint32_t sliderCount = 0;
    uint32_t autoCount = 0;
    uint32_t holdoffIgnoredCount = 0;

    // The local lux loop drives the panel directly. An external fade carries
    // the same stale target as an immediate write. Never discard a power
    // transition, or turn an old brightness into the new manual anchor.
    bool ignoreEcho(Source src, uint32_t goal, uint32_t selection) {
        if (!selection || !powered || !goal || src == Source::Slider) return false;
        ++holdoffIgnoredCount;
        return true;
    }

    void onDisplayPower(bool on) {
        powered = on;
        // Clear any stale manual holdoff on wake/sleep boundary so CoreBrightness
        // auto-brightness can adapt immediately after display wake.
        hasSliderHoldoff = false;
        sliderHoldoffUntilNs = 0;
    }

    uint32_t restoreLevel() const {
        return lastLit >= minLevel ? lastLit : kDefaultLit;
    }

    Decision evaluate(Source src, uint32_t goal, uint64_t nowNs) {
        Decision d{false, false, false, false, 0u};
        if (goal > maxLevel) goal = maxLevel;

        if (src == Source::Slider) {
            hasSliderHoldoff = true;
            sliderHoldoffUntilNs = nowNs + holdoffNs;
            ++sliderCount;
            if (!powered) {
                powered = true;
                d.wakeTriggered = true;
            }
        } else {
            if (hasSliderHoldoff) {
                if (nowNs < sliderHoldoffUntilNs) {
                    d.ignoredByHoldoff = true;
                    ++holdoffIgnoredCount;
                    return d;
                }
                hasSliderHoldoff = false;
                sliderHoldoffUntilNs = 0;
            }
            ++autoCount;
            if (src == Source::Nits && goal > 0u && !powered) {
                powered = true;
                d.wakeTriggered = true;
            }
        }

        if (goal == 0u && powered) {
            d.clampedZeroWhileAwake = true;
            d.effectiveGoal = restoreLevel();
            return d;
        }

        if (goal > 0u) {
            if (goal < minLevel) goal = minLevel;
            lastLit = goal;
        }
        d.apply = true;
        d.effectiveGoal = goal;
        return d;
    }
};

} // namespace K70BacklightPolicy
