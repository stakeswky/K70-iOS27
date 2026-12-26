"""Use the shared staged exposure once per reader and honor StillImage queue settings."""
from cam22_isp import patch_source_v19


def patch_source_v20(raw):
    s = patch_source_v19(raw)

    def replace(old, new):
        nonlocal s
        assert s.count(old) == 1, (old[:90], s.count(old))
        s = s.replace(old, new)

    replace('#define K70_CAM22 1', '#define K70_CAM23 1\n#define K70_CAM22 1')
    replace('static CVPixelBufferRef fuxi_create_filled_pixel_buffer(',
            '#include "K70Output23.inc"\nstatic CVPixelBufferRef fuxi_create_filled_pixel_buffer(')
    at = s.index('static CVPixelBufferRef fuxi_create_filled_pixel_buffer(')
    lo = s.index('    uint32_t width = 1280u;', at)
    hi = s.index('    const bool isStillOut', lo)
    replace(s[lo:hi], '')
    replace('K70Output18 p=k70_output18(channel,width,height,pixfmt);',
            'K70Output18 p=k70_requested23(channel,cfg);')
    lo = s.index('            K70Output18 wanted=k70_output18')
    hi = s.index('            // Transfer the private second image', lo)
    replace(s[lo:hi], '            K70Output18 wanted=k70_requested23(k70_channel18(outID),cfg);\n')
    lo = s.index('                        K70Output18 dims=k70_output18')
    hi = s.index('                        if (k70_match18', lo)
    replace(s[lo:hi], '                        K70Output18 dims=k70_requested23(ch,other);\n')

    # Waiting for the next exposure and waiting for a free pixel buffer have
    # different deadlines. Do not repeat the pool wait for each exposure.
    replace('    unsigned limit;\n} K70PbRenderCtx;',
            '    unsigned limit;\n    bool rendered;\n} K70PbRenderCtx;')
    replace('NULL,p.limit };', 'NULL,p.limit,false };')
    replace('    if (!c->pool) return false;', '    c->rendered = true;\n    if (!c->pool) return false;')
    replace('        unsigned waitedMs = 0;', '''        unsigned waitedMs = 0;
        const int64_t deadline23 = k70_now_us() + 40000;''')
    replace('''            usleep(2000);
            waitedMs += 2u;
        }
        if (!gotFrame) {''','''            int64_t left = deadline23 - k70_now_us();
            if (rctx.rendered || left <= 0) break;
            usleep((useconds_t)(left < 2000 ? left : 2000));
            waitedMs += 2u;
        }
        if (!gotFrame && !rctx.rendered) {''')
    # Only retry via the alternate queue if no handler rendered this request.
    replace('    bool delivered = false;\n    if (handlers', '    bool delivered = false;\n    bool triedStill23 = false;\n    if (handlers')
    replace('            if (twin) { pb=shared; shared=NULL; }',
            '            if (stillOnly) triedStill23 = true;\n            if (twin) { pb=shared; shared=NULL; }')

    # Bind the destination at trigger time. Do not move the photo to another
    # queue after a configuration change on the same stream generation.
    replace('    int64_t activeAtTrigger = 0;', '''    int64_t activeAtTrigger = 0;
    CMBufferQueueRef target23 = NULL;''')
    replace('        activeAtTrigger = k70_still_active_capture_id();', '''        if (!sq || !st->running || !k70_lifecycle_gen_active(&st->lifecycle,stillGen,false)) {
            os_unfair_lock_unlock(&st->lock);
            fuxi_cam_log("[k70-still23] rejected stopped stream");
            return kFuxiErrInvalidated;
        }
        if (st->stillBufferQueue) target23 = (CMBufferQueueRef)CFRetain(st->stillBufferQueue);
        activeAtTrigger = k70_still_active_capture_id();''')
    replace('uint64_t expectedGen, bool stillOnly, NSDictionary *stillOpts) {',
            'uint64_t expectedGen, bool stillOnly, NSDictionary *stillOpts, CMBufferQueueRef target23) {')
    replace('fuxi_deliver_frame(st, myGen, false, nil);','fuxi_deliver_frame(st, myGen, false, nil, NULL);')
    replace('fuxi_deliver_frame(st, stillGen, true, stillOpts);',
            'fuxi_deliver_frame(st, stillGen, true, stillOpts, target23);\n            if (target23) CFRelease(target23);')
    replace('if (stillOnly && st->stillBufferQueue) {',
            'if (stillOnly && target23 && target23 == st->stillBufferQueue) {')
    replace('''        if (!delivered) {
            uint64_t realSeq = 0, realHostNs = 0;
            CVPixelBufferRef pb = fuxi_create_filled_pixel_buffer(st, @"StillImage", nil, NULL, &realSeq, &realHostNs);
            if (pb) {
                uint64_t seq = __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;''',
            '''        if (!delivered && !triedStill23) {
            uint64_t realSeq = 0, realHostNs = 0;
            CVPixelBufferRef pb = fuxi_create_filled_pixel_buffer(st, @"StillImage", configs[@"StillImage"], NULL, &realSeq, &realHostNs);
            if (pb) {
                os_unfair_lock_lock(&st->lock);
                bool valid = k70_lifecycle_gen_active(&st->lifecycle,expectedGen,false) && stillQ == st->stillBufferQueue;
                CMTime now = CMClockGetTime(CMClockGetHostTimeClock());
                int64_t nowNs = CMTimeConvertScale(now,1000000000,kCMTimeRoundingMethod_Default).value;
                int64_t ns = valid ? k70_align_monotonic_pts_ns(nowNs,realHostNs,&st->lifecycle.lastPtsNs) : 0;
                os_unfair_lock_unlock(&st->lock);
                if (!valid) { CFRelease(pb); pb = NULL; }
                else pts = ns > 0 ? CMTimeMake(ns,1000000000) : now;
            }
            if (pb) {
                uint64_t seq = __atomic_add_fetch(&st->framesSent,1ULL,__ATOMIC_RELAXED);''')
    return s.replace('v19-cam22', 'v20-cam23')
