// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host UBSan unit tests for K70BacklightPolicy (live120cam17):
// verifies bounded 1500 ms manual-slider holdoff, CoreBrightness auto-brightness resumption,
// lock/wake holdoff reset, awake zero-level guard, and sleep/wake level restore.
#include <cassert>
#include <cstdio>
#include <cstdint>
#include "K70BacklightPolicy.h"

using namespace K70BacklightPolicy;

static constexpr uint64_t kMs = 1000000ULL;

static void testManualHoldoffAndAutoResumption() {
    State st{};
    uint64_t now = 1000ULL * kMs;

    // 1. Before any manual slider drag, auto-brightness writes apply immediately.
    auto d1 = st.evaluate(Source::Nits, 1400, now);
    assert(d1.apply && !d1.ignoredByHoldoff && d1.effectiveGoal == 1400);
    assert(st.lastLit == 1400 && st.autoCount == 1);

    // 2. Manual slider drag applies immediately and starts 1500 ms holdoff window.
    now += 200ULL * kMs;
    auto d2 = st.evaluate(Source::Slider, 2600, now);
    assert(d2.apply && !d2.ignoredByHoldoff && d2.effectiveGoal == 2600);
    assert(st.hasSliderHoldoff && st.sliderHoldoffUntilNs == now + State::kDefaultHoldoffNs);
    assert(st.sliderCount == 1);

    // 3. Stale auto-brightness writes within 1500 ms are cleanly ignored (no flicker back).
    auto d3 = st.evaluate(Source::Nits, 1400, now + 500ULL * kMs);
    assert(!d3.apply && d3.ignoredByHoldoff);
    auto d4 = st.evaluate(Source::Brightness, 1500, now + 1499ULL * kMs);
    assert(!d4.apply && d4.ignoredByHoldoff);
    assert(st.holdoffIgnoredCount == 2);
    assert(st.lastLit == 2600);

    // 4. Subsequent manual slider drag refreshes the 1500 ms holdoff deadline.
    now += 1000ULL * kMs;
    auto d5 = st.evaluate(Source::Slider, 2800, now);
    assert(d5.apply && d5.effectiveGoal == 2800);
    auto d6 = st.evaluate(Source::Nits, 1800, now + 1000ULL * kMs);
    assert(!d6.apply && d6.ignoredByHoldoff);
    assert(st.holdoffIgnoredCount == 3);

    // 5. At exactly >= 1500 ms after last slider drag, auto-brightness resumes!
    now += State::kDefaultHoldoffNs;
    auto d7 = st.evaluate(Source::Nits, 950, now);
    assert(d7.apply && !d7.ignoredByHoldoff && d7.effectiveGoal == 950);
    assert(!st.hasSliderHoldoff);
    assert(st.lastLit == 950 && st.autoCount == 2);

    // 6. Brightness path also works after holdoff expires.
    auto d8 = st.evaluate(Source::Brightness, 2200, now + 300ULL * kMs);
    assert(d8.apply && !d8.ignoredByHoldoff && d8.effectiveGoal == 2200);
    assert(st.lastLit == 2200 && st.autoCount == 3);
}

static void testLockWakeAndAwakeZeroGuard() {
    State st{};
    uint64_t now = 5000ULL * kMs;

    // Manual drag sets level 2500 and activates holdoff.
    auto d1 = st.evaluate(Source::Slider, 2500, now);
    assert(d1.apply && d1.effectiveGoal == 2500 && st.hasSliderHoldoff);

    // Awake zero write is intercepted with clampedZeroWhileAwake (preserves lastLit, never blanks panel).
    auto dZero = st.evaluate(Source::Nits, 0, now + 2000ULL * kMs);
    assert(!dZero.apply && dZero.clampedZeroWhileAwake && dZero.effectiveGoal == 2500);

    // Display power OFF clears holdoff and marks panel unpowered.
    st.evaluate(Source::Slider, 2400, now + 2100ULL * kMs);
    assert(st.hasSliderHoldoff);
    st.onDisplayPower(false);
    assert(!st.powered && !st.hasSliderHoldoff);
    assert(st.restoreLevel() == 2400);

    // While asleep, zero write applies 0 (keeps display off, does NOT wake panel).
    auto dSleep0 = st.evaluate(Source::Nits, 0, now + 2300ULL * kMs);
    assert(dSleep0.apply && !dSleep0.wakeTriggered && dSleep0.effectiveGoal == 0 && !st.powered);

    // Display power ON clears holdoff so CoreBrightness auto-brightness works immediately on wake!
    st.onDisplayPower(true);
    assert(st.powered && !st.hasSliderHoldoff);
    auto dWakeAuto = st.evaluate(Source::Nits, 1200, now + 2400ULL * kMs);
    assert(dWakeAuto.apply && !dWakeAuto.ignoredByHoldoff && dWakeAuto.effectiveGoal == 1200);

    // Non-zero write while asleep wakes panel cleanly (both Slider and Nits).
    st.onDisplayPower(false);
    auto dWakeSlider = st.evaluate(Source::Slider, 1800, now + 3000ULL * kMs);
    assert(dWakeSlider.apply && dWakeSlider.wakeTriggered && st.powered && dWakeSlider.effectiveGoal == 1800);

    st.onDisplayPower(false);
    auto dWakeNits = st.evaluate(Source::Nits, 1600, now + 3100ULL * kMs);
    assert(dWakeNits.apply && dWakeNits.wakeTriggered && st.powered && dWakeNits.effectiveGoal == 1600);

    // Level clamp bounds [minLevel, maxLevel].
    auto dHi = st.evaluate(Source::Slider, 9999, now + 3200ULL * kMs);
    assert(dHi.apply && dHi.effectiveGoal == st.maxLevel);
    auto dLo = st.evaluate(Source::Slider, 1, now + 3300ULL * kMs);
    assert(dLo.apply && dLo.effectiveGoal == st.minLevel);
}

int main() {
    testManualHoldoffAndAutoResumption();
    testLockWakeAndAwakeZeroGuard();
    std::printf("host live120cam17 backlight policy: bounded 1500ms holdoff + auto-brightness + lock/wake ok\n");
    return 0;
}
