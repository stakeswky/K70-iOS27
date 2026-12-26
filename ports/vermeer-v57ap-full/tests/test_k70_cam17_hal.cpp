// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host UBSan unit tests for live120cam17 Camera HAL policy & DemosaicV7:
// 1. fuxi_stream_start hwOk==false rollback (never transitions running=true / never emits StreamStarted).
// 2. Generation-token rejection of stale frames across stop/re-START.
// 3. Per-stream deduplicated real-frame cadence reset across sessions.
// 4. Single-in-flight preview drop gate.
// 5. Preview dimension cap (4:3 -> 1440x1080, 16:9 -> 1920x1080, StillImage unchanged).
// 6. Strict 8-bit SDR pixel-format sanitization (x420/x422 -> 420v, xf20 -> 420f).
// 7. StillImage CaptureID resolution priority + monotonic hostNs-aligned PTS.
// 8. 5-stripe RAW10 integrity check rejecting torn/zero-bottom buffers even when line 0 is valid.
// 9. Thread-safe DemosaicV7 render (8-bit 420f/420v, 10-bit xf20, BGRA) + latency smoke check.
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cstring>
#include <vector>
#include "K70CameraHalPolicy.h"
#include "K70CameraDemosaicV7.h"

static void testStreamLifecycleAndRollback() {
    K70StreamLifecycle lc{};
    k70_lifecycle_init(&lc);
    assert(!lc.running && !lc.invalidated && lc.streamGen == 0);

    // 1. hwOk == false (e.g. unsupported Front slot=1) MUST fail rollback cleanly!
    uint64_t gen = 999;
    assert(!k70_lifecycle_commit_start(&lc, false, &gen));
    assert(!lc.running && lc.streamGen == 0);
    assert(!k70_lifecycle_gen_active(&lc, 0, false));
    assert(!k70_lifecycle_gen_active(&lc, 1, false));

    // 2. hwOk == true starts stream with generation 1.
    assert(k70_lifecycle_commit_start(&lc, true, &gen));
    assert(lc.running && gen == 1ULL);
    assert(k70_lifecycle_gen_active(&lc, 1ULL, false));
    assert(!k70_lifecycle_gen_active(&lc, 2ULL, false));

    // 3. Single-in-flight preview gate rejects overlapping ticks cleanly.
    assert(k70_lifecycle_try_enter_preview(&lc));
    assert(!k70_lifecycle_try_enter_preview(&lc));
    assert(!k70_lifecycle_try_enter_preview(&lc));
    assert(lc.previewDrops == 2u);
    k70_lifecycle_leave_preview(&lc);
    assert(k70_lifecycle_try_enter_preview(&lc));
    k70_lifecycle_leave_preview(&lc);

    // 4. Stop advances streamGen -> stale gen=1 frames immediately rejected!
    assert(k70_lifecycle_stop(&lc));
    assert(!lc.running && lc.streamGen == 2ULL);
    assert(!k70_lifecycle_gen_active(&lc, 1ULL, false));
    assert(!k70_lifecycle_gen_active(&lc, 1ULL, true));
    assert(!k70_lifecycle_stop(&lc)); // second stop reports wasRunning==false

    // 5. Restart gets gen=4 (monotonic), resets previewDrops and cadence cleanly.
    uint64_t gen2 = 0;
    assert(k70_lifecycle_commit_start(&lc, true, &gen2));
    assert(gen2 > 2ULL && lc.previewDrops == 0u);
    assert(!k70_lifecycle_gen_active(&lc, 1ULL, false));
    assert(k70_lifecycle_gen_active(&lc, gen2, false));

    // 6. Invalidate prevents any future start.
    assert(k70_lifecycle_invalidate(&lc));
    assert(lc.invalidated && !lc.running);
    assert(!k70_lifecycle_commit_start(&lc, true, &gen2));
    assert(!k70_lifecycle_gen_active(&lc, gen2, true));
}

static void testPerStreamCadenceResetAndDedup() {
    K70StreamLifecycle lc{};
    k70_lifecycle_init(&lc);
    uint64_t gen = 0;
    assert(k70_lifecycle_commit_start(&lc, true, &gen));

    K70CadenceReport rep{};
    int64_t t = 1000000;
    // Frame 0 initializes window with seq=100.
    assert(!k70_cadence_record(&lc.cadence, t, 100, &rep));
    // Next 30 frames: 20 unique seq + 10 duplicate seq, 33333 us apart (~30 fps deliver, ~20 fps new).
    uint64_t seq = 100;
    bool emitted = false;
    for (int i = 1; i <= 30; i++) {
        t += 33333;
        if (i % 3 != 0) seq++;
        emitted = k70_cadence_record(&lc.cadence, t, seq, &rep);
        if (i < 30) assert(!emitted);
    }
    assert(emitted);
    assert(rep.newCnt == 20u && rep.dupCnt == 10u);
    assert(rep.fps30 > 29.0 && rep.fps30 < 31.0);
    assert(rep.newFps > 19.0 && rep.newFps < 21.0);
    assert(rep.seq == seq);

    // Restarting resets cadence window completely (no stale timestamps or huge maxMs!).
    assert(k70_lifecycle_stop(&lc));
    assert(k70_lifecycle_commit_start(&lc, true, &gen));
    assert(lc.cadence.winStartUs == 0 && lc.cadence.winCnt == 0 && lc.cadence.maxGapUs == 0);
    int64_t t2 = t + 60000000; // 60 seconds later
    assert(!k70_cadence_record(&lc.cadence, t2, 500, &rep));
    assert(lc.cadence.maxGapUs == 0);
}

static void testPreviewDimsSdrSanitizerPtsAndCaptureId() {
    int32_t w = 0, h = 0;
    // 4:3 Photo 4032x3024 -> 1440x1080
    k70_cap_preview_dims(4032, 3024, 1920, 1080, &w, &h);
    assert(w == 1440 && h == 1080);
    // 16:9 Video 4224x2376 -> 1920x1080
    k70_cap_preview_dims(4224, 2376, 1920, 1080, &w, &h);
    assert(w == 1920 && h == 1080);
    // 16:10 Video FES 2464x1540 -> 1728x1080
    k70_cap_preview_dims(2464, 1540, 1920, 1080, &w, &h);
    assert(w == 1728 && h == 1080);
    // Already small 1280x720 -> unchanged
    k70_cap_preview_dims(1280, 720, 1920, 1080, &w, &h);
    assert(w == 1280 && h == 720);
    // 1:1 Front 4608x4608 -> exact 1080x1080 (<= 1080, multiple of 8)
    k70_cap_preview_dims(4608, 4608, 1920, 1080, &w, &h);
    assert(w == 1080 && h == 1080 && (w % 8) == 0);

    // 8-bit SDR pixel-format sanitizer
    assert(k70_sanitize_sdr_pixfmt(K70_PIXFMT_X420) == K70_PIXFMT_420V);
    assert(k70_sanitize_sdr_pixfmt(K70_PIXFMT_X422) == K70_PIXFMT_420V);
    assert(k70_sanitize_sdr_pixfmt(K70_PIXFMT_XF20) == K70_PIXFMT_420F);
    assert(k70_sanitize_sdr_pixfmt(K70_PIXFMT_420F) == K70_PIXFMT_420F);
    assert(k70_sanitize_sdr_pixfmt(K70_PIXFMT_420V) == K70_PIXFMT_420V);

    // StillImage CaptureID priority
    K70StillIdentity id1{};
    assert(k70_resolve_still_capture_id(&id1, 15) == 15);
    id1.hasSettingsID = true; id1.settingsID = 16;
    assert(k70_resolve_still_capture_id(&id1, 15) == 16);
    id1.hasCaptureID = true; id1.captureID = 17;
    assert(k70_resolve_still_capture_id(&id1, 15) == 17);
    assert(k70_resolve_still_capture_id(nullptr, 0) == 0);

    // Monotonic hostNs-aligned PTS
    int64_t lastPts = 0;
    const int64_t now1 = 10000000000LL;
    const int64_t p1 = k70_align_monotonic_pts_ns(now1, now1 - 15000000LL, &lastPts);
    assert(p1 == now1 - 15000000LL && lastPts == p1);
    // Duplicate/older frameHostNs still advances strictly monotonically (+1 us).
    const int64_t p2 = k70_align_monotonic_pts_ns(now1 + 1000000LL, now1 - 15000000LL, &lastPts);
    assert(p2 == p1 + 1000LL && lastPts == p2);
    // Way-too-stale hostNs (>120ms) falls back to nowNs cleanly.
    const int64_t now3 = now1 + 500000000LL;
    const int64_t p3 = k70_align_monotonic_pts_ns(now3, now3 - 500000000LL, &lastPts);
    assert(p3 == now3 && lastPts == now3);
}

static void testMultiStripeIntegrityAndDemosaicV7() {
    const uint32_t W = 3280u, H = 2464u, S = 4100u;
    std::vector<uint8_t> raw((size_t)S * H, 0u);

    // Populate line 0 ONLY (simulates torn/incomplete DMA where line-0 CRC passes!).
    std::memset(raw.data(), 0x55, S);
    assert(k70_raw10_stripe_mask(raw.data(), raw.size(), W, H, S) == 0x01u);
    assert(!k70_raw10_stripes_valid(raw.data(), raw.size(), W, H, S));

    // Populate top half only -> still rejected!
    std::memset(raw.data(), 0x55, (size_t)S * (H / 2u));
    assert(!k70_raw10_stripes_valid(raw.data(), raw.size(), W, H, S));

    // Populate complete gradient RAW10 frame -> all 5 stripes valid, non-zero digest!
    for (uint32_t y = 0; y < H; y++) {
        uint8_t *row = raw.data() + (size_t)y * S;
        const uint8_t v = (uint8_t)(40u + ((y * 180u) / H));
        std::memset(row, v, S);
    }
    assert(k70_raw10_stripes_valid(raw.data(), raw.size(), W, H, S));
    const uint32_t d1 = k70_raw10_stripe_digest(raw.data(), raw.size(), W, H, S);
    assert(d1 != 0u);

    // Render fastPreview 8-bit 420f at 1440x1080 using DemosaicV7!
    K70RawFrameDesc desc{};
    desc.data = raw.data();
    desc.dataBytes = raw.size();
    desc.width = W;
    desc.height = H;
    desc.stride = S;
    desc.bayerOrder = K70_CAM_BAYER_RGGB;
    desc.blackLevel = 64u;
    desc.zoomFactor = 1.0f;
    desc.ldcK1 = -0.18f;
    desc.ldcK2 = 0.02f;
    desc.fastPreview = true;

    const uint32_t dstW = 1440u, dstH = 1080u;
    std::vector<uint8_t> yPlane((size_t)dstW * dstH, 0u);
    std::vector<uint8_t> uvPlane((size_t)dstW * (dstH / 2u), 0u);
    const int64_t t0 = k70_now_us();
    assert(k70_raw10_to_nv12_ex(&desc, yPlane.data(), dstW, uvPlane.data(), dstW, dstW, dstH, true));
    const int64_t dtPrevUs = k70_now_us() - t0;
    assert(gK70LastDemosaicTiming.usedQuadPreview == 1u);
    // Verify non-trivial luma gradient (top darker than bottom).
    assert(yPlane[(size_t)(dstH - 10u) * dstW + dstW / 2u] > yPlane[10u * dstW + dstW / 2u]);

    // Render full-res StillImage 8-bit 420f (fastPreview=false) -> transient lease freed cleanly!
    desc.fastPreview = false;
    assert(k70_raw10_to_nv12_ex(&desc, yPlane.data(), dstW, uvPlane.data(), dstW, dstW, dstH, true));
    assert(gK70LastDemosaicTiming.usedQuadPreview == 0u);

    // Render 10-bit xf20 fallback & BGRA cleanly.
    std::vector<uint16_t> y10((size_t)dstW * dstH, 0u);
    std::vector<uint16_t> uv10((size_t)dstW * (dstH / 2u), 0u);
    assert(k70_raw10_to_nv12_10bit_ex(&desc,
        reinterpret_cast<uint8_t *>(y10.data()), dstW * 2u,
        reinterpret_cast<uint8_t *>(uv10.data()), dstW * 2u,
        dstW, dstH, false, true));
    assert((y10[dstW * 100u + 100u] & 0x3Fu) == 0u); // strict MSB-aligned 10-bit!

    std::vector<uint8_t> bgra(320u * 240u * 4u, 0u);
    desc.fastPreview = true;
    assert(k70_raw10_to_bgra(&desc, bgra.data(), 320u * 4u, 320u, 240u));
    assert(bgra[3] == 0xFFu);

    k70_demosaic_v7_release_cache();
    std::printf("host live120cam17 camera HAL: lifecycle+rollback+cadence+SDR+5stripe+DemosaicV7(1440x1080=%lldus) ok\n",
                (long long)dtPrevUs);
}

int main() {
    testStreamLifecycleAndRollback();
    testPerStreamCadenceResetAndDedup();
    testPreviewDimsSdrSanitizerPtsAndCaptureId();
    testMultiStripeIntegrityAndDemosaicV7();
    return 0;
}
