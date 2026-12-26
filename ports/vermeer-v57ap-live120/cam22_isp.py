"""Tie a photo to its own request. Bound pool waits and isolate timer generations."""
from cam21_isp import patch_source_v18


def patch_source_v19(raw):
    s = patch_source_v18(raw)

    def rep(old, new, n=1):
        nonlocal s
        assert s.count(old) == n, (old[:110], s.count(old))
        s = s.replace(old, new)

    rep('#define K70_CAM21 1', '#define K70_CAM22 1\n#define K70_CAM21 1')
    rep('static uint64_t gK70LastDeliveredSeq = 0;\nstatic uint64_t gK70LastDeliveredHostNs = 0;\n'
        'static bool gK70LastDeliveredIsNew = false;', '')
    rep('''        gK70LastDeliveredSeq = realSeq;
        gK70LastDeliveredHostNs = realHostNs;
        gK70LastDeliveredIsNew = isNewFrame;
''', '')
    rep('static bool k70_render_into_pb(', '#include "K70Pool22.h"\nstatic bool k70_render_into_pb(')
    rep('cr = CVPixelBufferPoolCreatePixelBufferWithAuxAttributes(NULL,c->pool,(__bridge CFDictionaryRef)aux,&pb);',
        'cr = k70_allocate22(c->pool,(__bridge CFDictionaryRef)aux,&pb,desc->fastPreview ? 8000 : 30000);')

    lo = s.index("static void k70_apply_still_metadata(")
    hi = s.index("static void fuxi_deliver_frame(", lo)
    rep(s[lo:hi], '#include "K70StillMetadata22.inc"\n\n')
    # The same request may have no explicit IDs in StillImageCaptureNow.
    # Freeze the metadata before dispatching it, never when a later capture
    # has already advanced the global active ID.
    rep('    NSDictionary *stillOpts = nil;', '''    NSDictionary *stillOpts = nil;
    uint64_t stillGen = 0;
    dispatch_queue_t sq = nil;
    int64_t activeAtTrigger = 0;''')
    rep('''        NSString *optKeys = stillOpts ? [[stillOpts.allKeys componentsJoinedByString:@","] copy] : @"-";
        fuxi_cam_log("stream(%s) %s activeCID=%lld keys=[%s]",
                     st->isFront ? "Front-OV16A1Q" : "Back-IMX355",
                     k.UTF8String, (long long)k70_still_active_capture_id(),
                     optKeys.UTF8String ?: "-");''', '''        stillGen = st->lifecycle.streamGen;
        sq = (__bridge dispatch_queue_t)(st->stillQueue ?: st->queue);
        activeAtTrigger = k70_still_active_capture_id();''')
    rep('''    if (triggerStill && (st->stillQueue || st->queue)) {
        os_unfair_lock_lock(&st->lock);
        uint64_t stillGen = st->lifecycle.streamGen;
        os_unfair_lock_unlock(&st->lock);
        dispatch_queue_t sq = (__bridge dispatch_queue_t)(st->stillQueue ?: st->queue);''',
        '''    if (triggerStill && sq) {
        stillOpts = k70_snapshot_request22(stillOpts, activeAtTrigger);
        fuxi_cam_log("[k70-still22] queued gen=%llu hasID=%d",
                     (unsigned long long)stillGen,stillOpts[@"CaptureID"]!=nil);''')
    rep('if (stillOnly) k70_apply_still_metadata(fresh,stillOpts);',
        'if (stillOnly && stillOpts) [fresh addEntriesFromDictionary:stillOpts];')
    rep('k70_apply_still_metadata(meta, stillOpts);', 'if (stillOpts) [meta addEntriesFromDictionary:stillOpts];')
    rep('''                        (void)CMBufferQueueEnqueue(stillQ, sbuf);
                        CFRelease(sbuf);
                        fuxi_cam_log("stream(%s) enqueued still frame into StillImageBufferQueue",
                                     st->isFront ? "Front-OV16A1Q" : "Back-IMX355");''',
        '''                        os_unfair_lock_lock(&st->lock);
                        bool current = k70_lifecycle_gen_active(&st->lifecycle,expectedGen,true)
                                    && stillQ == st->stillBufferQueue;
                        os_unfair_lock_unlock(&st->lock);
                        OSStatus rc = current ? CMBufferQueueEnqueue(stillQ,sbuf) : kFuxiErrInvalidated;
                        CFRelease(sbuf);
                        fuxi_cam_log("[k70-still22] queue rc=%d",(int)rc);''')

    rep('''    if (!stillOnly && !k70_lifecycle_try_enter_preview(&st->lifecycle)) {
        return;
    }
''', '')
    rep('''    if (!k70_lifecycle_gen_active(&st->lifecycle, expectedGen, stillOnly)) {
        os_unfair_lock_unlock(&st->lock);
        if (!stillOnly) k70_lifecycle_leave_preview(&st->lifecycle);''',
        '''    if (!k70_enter_generation22(&st->lifecycle, expectedGen, stillOnly)) {
        os_unfair_lock_unlock(&st->lock);''')
    rep('        k70_lifecycle_leave_preview(&st->lifecycle);',
        '''        os_unfair_lock_lock(&st->lock);
        k70_leave_generation22(&st->lifecycle,expectedGen);
        os_unfair_lock_unlock(&st->lock);''')
    rep('            bool sentThisOut = false;', '''            // Splitting can wait for an encoder to release a surface.
            // Recheck before calling a handler after a stop or reconfiguration.
            os_unfair_lock_lock(&st->lock);
            bool current22 = k70_lifecycle_gen_active(&st->lifecycle,expectedGen,stillOnly);
            os_unfair_lock_unlock(&st->lock);
            if (!current22) { CFRelease(pb); break; }
            bool sentThisOut = false;''')
    rep('bool emitCadence = k70_cadence_record(',
        'bool emitCadence = k70_lifecycle_gen_active(&st->lifecycle,expectedGen,false) && k70_cadence_record(')
    # Never let starvation of one branch consume a second exposure in one
    # dispatch, or count that as another frame delivered to the viewfinder.
    rep('    NSString *peer20=nil;', '    NSString *peer20=nil;\n    bool paired22=false;')
    rep('                            shared=k70_split20(pb,alt,dims);',
        '                            paired22=true;\n                            shared=k70_split20(pb,alt,dims);')
    rep('            if (twin) { pb=shared; shared=NULL; }',
        '''            if (paired22 && !shared && [peer20 isEqual:outID]) continue;
            if (twin) { pb=shared; shared=NULL; }''')
    return s.replace('v18-cam21', 'v19-cam22')
