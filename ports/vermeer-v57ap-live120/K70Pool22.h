// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <time.h>
#include <unistd.h>

// Only retry backpressure. Never allocate beyond the pool limit, hold the
// stream lock while waiting, or spin on a bad pool/format. Called on the
// rendering queue after taking a snapshot of the sensor frame.
static CVReturn k70_allocate22(CVPixelBufferPoolRef pool, CFDictionaryRef aux,
                              CVPixelBufferRef *pixel, unsigned budgetUs) {
    if (!pool || !pixel) return kCVReturnInvalidArgument;
    *pixel = NULL;
    const uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    unsigned attempts = 0;
    CVReturn status;
    do {
        status = CVPixelBufferPoolCreatePixelBufferWithAuxAttributes(NULL,pool,aux,pixel);
        if (status != kCVReturnWouldExceedAllocationThreshold) break;
        uint64_t elapsed = (clock_gettime_nsec_np(CLOCK_MONOTONIC)-start)/1000;
        if (elapsed >= budgetUs || attempts >= 80) break;
        unsigned delay = attempts < 2 ? 150 : 400;
        usleep((useconds_t)(delay > budgetUs-elapsed ? budgetUs-elapsed : delay));
        ++attempts;
    } while (true);
    if (attempts) {
        static unsigned recovered, expired;
        unsigned n=__atomic_add_fetch(status == kCVReturnSuccess ? &recovered : &expired,1u,__ATOMIC_RELAXED);
        if (n <= 3 || n%120 == 0)
            fuxi_cam_log("[k70-pool22] rc=%d count=%u retries=%u waitUs=%llu", (int)status, n,
                         attempts,(unsigned long long)((clock_gettime_nsec_np(CLOCK_MONOTONIC)-start)/1000));
    }
    return status;
}
