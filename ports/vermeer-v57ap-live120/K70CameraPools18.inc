// The caller owns the returned +1 pool. Never reuse a differently sized system pool.
// All pool swaps are serialized with generation changes; consumers may outlive stop.
static unsigned k70_channel18(NSString *out) {
    if ([out isEqual:@"StillImage"]) return kK70Still;
    if ([out isEqual:@"SecondaryScaler"]) return kK70Secondary;
    if ([out isEqual:@"IntermediateTap"]) return kK70Intermediate;
    return kK70Primary;
}
static CVPixelBufferPoolRef k70_pool18(FuxiStreamStorage *st, unsigned idx, K70Output18 p) {
    os_unfair_lock_lock(&st->lock);
    if (!st->running) { os_unfair_lock_unlock(&st->lock); return NULL; }
    CVPixelBufferPoolRef prev = st->local18[idx];
    if (prev && k70_match18(st->dims18[idx],p.w,p.h,p.fmt)) {
        CFRetain(prev);
        os_unfair_lock_unlock(&st->lock);
        return prev;
    }
    os_unfair_lock_unlock(&st->lock);
    NSDictionary *attrs = @{
        (__bridge NSString *)kCVPixelBufferWidthKey: @(p.w),
        (__bridge NSString *)kCVPixelBufferHeightKey: @(p.h),
        (__bridge NSString *)kCVPixelBufferPixelFormatTypeKey: @(p.fmt),
        (__bridge NSString *)kCVPixelBufferIOSurfacePropertiesKey: @{},
        (__bridge NSString *)kCVPixelBufferMetalCompatibilityKey: @YES,
        (__bridge NSString *)kCVPixelBufferBytesPerRowAlignmentKey: @64,
        (__bridge NSString *)kCVPixelBufferPlaneAlignmentKey: @4096,
    };
    CVPixelBufferPoolRef next = NULL;
    if (CVPixelBufferPoolCreate(NULL,NULL,(__bridge CFDictionaryRef)attrs,&next)!=kCVReturnSuccess || !next)
        return NULL;
    os_unfair_lock_lock(&st->lock);
    if (!st->running) { os_unfair_lock_unlock(&st->lock); CFRelease(next); return NULL; }
    prev = st->local18[idx];
    st->local18[idx] = (CVPixelBufferPoolRef)CFRetain(next);
    st->dims18[idx] = p;
    os_unfair_lock_unlock(&st->lock);
    if (prev) CFRelease(prev);
    fuxi_cam_log("cam18 pool=%u size=%ux%u limit=%u",idx,p.w,p.h,p.limit);
    return next;
}
static void k70_end_pools18(FuxiStreamStorage *st) {
    for (unsigned i=0;i<kK70PoolCount;i++) {
        if (st->local18[i]) CFRelease(st->local18[i]);
        st->local18[i]=NULL;
    }
}
static void k70_bound_cfg18(NSString *outID, NSMutableDictionary *cfg) {
    unsigned i = k70_channel18(outID);
    int32_t w = [cfg[@"Width"] intValue] ?: [cfg[@"OutputWidth"] intValue];
    int32_t h = [cfg[@"Height"] intValue] ?: [cfg[@"OutputHeight"] intValue];
    if (w<64 || h<64 || w>4896 || h>4896) return;
    K70Output18 p = k70_output18(i,w,h,[cfg[@"PixelFormat"] unsignedIntValue]);
    cfg[@"Width"]=@(p.w); cfg[@"Height"]=@(p.h);
    if (cfg[@"OutputWidth"]) cfg[@"OutputWidth"]=@(p.w);
    if (cfg[@"OutputHeight"]) cfg[@"OutputHeight"]=@(p.h);
    if (p.fmt) cfg[@"PixelFormat"]=@(p.fmt);
    cfg[@"BufferPoolCountForCaptureStream"]=@(p.limit);
    [cfg removeObjectForKey:@"BufferPool"];
}
static void k70_memory18(uint64_t seq) {
    if (seq!=1 && seq%60) return;
    task_vm_info_data_t info = {0};
    mach_msg_type_number_t n=TASK_VM_INFO_COUNT;
    if (task_info(mach_task_self(),TASK_VM_INFO,(task_info_t)&info,&n)==KERN_SUCCESS)
        fuxi_cam_log("cam18 tick=%llu footprintMiB=%llu",(unsigned long long)seq,
                     (unsigned long long)(info.phys_footprint>>20));
}
