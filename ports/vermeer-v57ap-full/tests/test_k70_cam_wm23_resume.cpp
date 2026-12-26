// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan+UBSan unit tests for Burst::planResume WM23 0/1/2-slot FIFO retention
// across Stop->Cold->Run sessions (IMX355, OVX8000, OV16A1Q, GC02M1, and multi-reopen Live).
#include <cassert>
#include <cstdio>
#include <deque>
#include "K70CameraBurst.h"

using namespace K70Slot2;
using namespace K70Slot2::Burst;
namespace I = K70Imx::Irq780;

struct Wm23Model {
    unsigned words[3];
    std::deque<unsigned> fifo; // hardware 2-deep ping-pong FIFO (front=active, back=shadow)
    unsigned regAddr = 0;
    unsigned regCons = 0;

    void push(unsigned slot) {
        assert(slot < 3u);
        assert(fifo.size() < 2u); // Overflowing WM23 is the exact bug planResume prevents!
        fifo.push_back(slot);
        regAddr = words[slot];
    }
    unsigned completeFrame() {
        assert(!fifo.empty());
        unsigned s = fifo.front();
        fifo.pop_front();
        regCons = words[s];
        return s;
    }
    void partialSofAbort() {
        assert(!fifo.empty());
        fifo.pop_front(); // Partial SOF pops active slot without updating Consumed
    }
};

static void testPlanResumeCases() {
    const unsigned words[3] = {
        unsigned(M::base(0) >> 8),
        unsigned(M::base(1) >> 8),
        unsigned(M::base(2) >> 8),
    };

    // 1. Cold start (zero endAddr) -> queued=0, pushCount=2, push0=0, push1=1.
    {
        auto p = planResume(words, 0, 0, 0, 0, 0, Buffers);
        assert(p.queued == 0 && p.pushCount == 2 && p.push0 == 0 && p.push1 == 1);
    }

    // 2. Exact qmain6 (OVX8000) / qfront2 (OV16A1Q) session 0 -> session 1:
    //    done=30, posted=32, sof=30, endAddr=slot0, endCons=slot1 -> WM23 retains [2, 0]!
    {
        auto p = planResume(words, words[0], words[1], 32, 30, 30, 1);
        assert(p.queued == 2 && p.pushCount == 0 && p.push0 == 2 && p.push1 == 0);
    }

    // 3. Exact qburstb (IMX355) session 0 -> session 1:
    //    done=30, posted=32, sof=31 (1 partial SOF popped slot 2), endAddr=slot0, endCons=slot1 -> retains [0].
    {
        auto p = planResume(words, words[0], words[1], 32, 30, 31, 1);
        assert(p.queued == 1 && p.pushCount == 1 && p.push0 == 0 && p.push1 == 1);
    }

    // 4. Full drain (2 extra SOFs popped both slots) -> queued=0, pushCount=2.
    {
        auto p = planResume(words, words[0], words[1], 32, 30, 32, 1);
        assert(p.queued == 0 && p.pushCount == 2 && p.push0 == 0 && p.push1 == 1);
    }

    // 5. noRefill blocked final refill (totalInFifo=31, done=30, sof=30) -> queued=1, pushCount=1.
    {
        auto p = planResume(words, words[0], words[1], 31, 30, 30, 1);
        assert(p.queued == 1 && p.pushCount == 1 && p.push0 == 0 && p.push1 == 1);
    }

    // 6. endAddr == endCons with only 1 remaining -> treated as drained (queued=0).
    {
        auto p = planResume(words, words[1], words[1], 31, 30, 30, 1);
        assert(p.queued == 0 && p.pushCount == 2 && p.push0 == 0 && p.push1 == 1);
    }
}

static void testMultiSessionHardwareFifoSimulation() {
    const unsigned words[3] = {
        unsigned(M::base(0) >> 8),
        unsigned(M::base(1) >> 8),
        unsigned(M::base(2) >> 8),
    };
    Wm23Model hw{{words[0], words[1], words[2]}, {}, 0, 0};

    // Mix of 6 consecutive Stop->Cold->Run sessions covering all sensor stop timings:
    //   sess 0: 30 frames, 0 extra SOF (OVX8000 / OV16A1Q clean boundary) -> next queued=2
    //   sess 1: 30 frames, 1 extra SOF (IMX355 partial SOF during stop)   -> next queued=1
    //   sess 2: 17 frames, 0 extra SOF + 1 noRefill trailing frame        -> next queued=1
    //   sess 3: 12 frames, 2 extra SOFs (full FIFO drain)                 -> next queued=0
    //   sess 4: 30 frames, 0 extra SOF                                    -> next queued=2
    //   sess 5: 30 frames, 0 extra SOF
    struct SessCfg { unsigned frames; unsigned extraSof; bool trailingNoRefill; unsigned expectQueued; };
    const SessCfg cfgs[] = {
        {30, 0, false, 0},
        {30, 1, false, 2},
        {17, 0, true,  1},
        {12, 2, false, 1},
        {30, 0, false, 0},
        {30, 0, false, 2},
    };

    unsigned prevEndAddr = 0, prevEndCons = 0, prevLastDone = Buffers;
    uint64_t prevTotalInFifo = 0, prevCompleted = 0, prevSof = 0;

    for (unsigned si = 0; si < sizeof(cfgs) / sizeof(cfgs[0]); si++) {
        const auto &c = cfgs[si];
        ResumePlan plan = si == 0
            ? ResumePlan{0u, 2u, 0u, 1u}
            : planResume(words, prevEndAddr, prevEndCons, prevTotalInFifo, prevCompleted, prevSof, prevLastDone);
        assert(plan.queued == c.expectQueued);
        assert(plan.queued + plan.pushCount == 2u);
        assert(hw.fifo.size() == plan.queued);

        if (plan.queued == 0u) hw.push(plan.push0);
        if (plan.queued <= 1u) hw.push(plan.push1);
        assert(hw.fifo.size() == 2u);
        assert(hw.fifo[0] == plan.push0);
        assert(hw.fifo[1] == plan.push1);

        unsigned lastPushed = plan.push1;
        unsigned lastDone = Buffers;
        uint64_t posted = plan.pushCount;
        uint64_t done = 0;
        uint64_t sof = 0;

        for (unsigned f = 0; f < c.frames; f++) {
            ++sof;
            unsigned s = hw.completeFrame();
            if (f == 0) assert(s == plan.push0); // ZERO unexpectedSlot!
            lastDone = s;
            ++done;
            const bool noRefillNow = c.trailingNoRefill && (f + 1 == c.frames);
            if (!noRefillNow) {
                unsigned next = pickNext(s, lastPushed);
                hw.push(next);
                lastPushed = next;
                ++posted;
            }
        }
        for (unsigned e = 0; e < c.extraSof; e++) {
            ++sof;
            hw.partialSofAbort();
        }

        prevEndAddr = hw.regAddr;
        prevEndCons = hw.regCons;
        prevLastDone = lastDone;
        prevTotalInFifo = plan.queued + posted;
        prevCompleted = done;
        prevSof = sof;
    }
}

int main() {
    testPlanResumeCases();
    testMultiSessionHardwareFifoSimulation();
    std::printf("host wm23 resume: 0/1/2-slot FIFO retention + 6-session multi-sensor Stop->Cold->Run sim ok\n");
    return 0;
}
