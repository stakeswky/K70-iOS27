"""Build unified production addon r2-20261216-1149-camlive1700 on /Volumes/data2:
- Reuses verified cam14 NativeAdrenoMetal.bundle (per-NBCommandBuffer planar IOSurfaceUseCount fix;
  zero -6689 freeze, Turnip untouched).
- Upgrades ISP.mediacapture to v15 (v15-cam17-full-fix) atop v14 (cam16):
  1. Lazy os_log_create inside fuxi_cam_log so early constructor hook logs are never dropped.
  2. Strict fuxi_stream_start hwOk==false rollback:
     - Calls k70_cam_start() BEFORE setting running=true, creating timer, or posting StreamStarted.
     - Rejects unsupported slots (e.g. Front slot=1) immediately with -12782 without hanging 9s.
  3. Generation-guarded stream lifecycle + per-stream deduplicated FPS cadence (K70CameraHalPolicy.h):
     - Resets cadence window cleanly on every START/reconfiguration (no cross-session static leak).
     - Drops stale timer/async blocks from prior generations immediately.
     - Single-in-flight preview gate prevents stale preview backlog during pans.
     - High-QoS QOS_CLASS_USER_INTERACTIVE stream + separate StillImage queue.
  4. Lock-free render & multi-stripe RAW10 integrity (K70CameraClientV7.h + K70CameraDemosaicV7.h):
     - Releases gK70CamLock after ~1-3 ms RAW snapshot copy BEFORE CPU demosaic.
     - 5-stripe non-zero integrity check before rendering; releases preview/still scratch promptly.
     - Real kernel frame hostNs-aligned strictly monotonic PTS.
  5. StillImage capture settings & CID continuity + 8-bit 420f StillImage:
     - Propagates kFigCaptureStreamMetadata_CaptureID (CaptureID), SynchronizedStreamsCaptureID,
       BracketedCaptureSequenceNumber, SettingsID, CaptureSettingsID, StillImageCaptureType.
     - Tracks active FigCaptureStillImageSettings by settingsID across BWStillImageCoordinatorNode
       initiate/commit/capture hooks so CTM timing never leaves _currentStillImageSettings nil
       (eliminating Missing requested settings, FinalAspectRatio, and Error -11800).
     - Forces 8-bit 420f StillImage (stillImageOutputRequires10BitPixelFormat=NO,
       usesPacked10BitFirmwareStillImageOutputPixelFormat=NO) -> 2x faster shutter, 2x less RAM.
  6. True 8-bit 420v/420f SDR Video negotiation:
     - Strips x420/xf20/x422 from streaming SupportedPixelFormats and sanitizes pixelFormatOverride
       in FigCaptureSourceFormat/FigCaptureSourceVideoFormat initWithFigCaptureStreamFormatDictionary:pixelFormatOverride:.
  7. Preview dimension cap + Metal/NRF/SmartStyle/ANE/IntrinsicMatrix Jetsam & latency fix:
     - Caps preview PrimaryScaler cleanly to <=1920x1080 (1440x1080 for 4:3, 1920x1080 for 16:9)
       via PreferredPreviewWidth/Height + previewDimensions/_finalPreviewOutputDimensions while
       keeping StillImage full-res (slashes preview time & cameracaptured IOSurface RAM ~4-7x).
     - Disables iOS 27 int/dict/array LearnedFusionMode, LearnedNRMode, TextureStyle, SmartStyle
       versions, DeepZoom, SWFR, and uncalibrated CameraIntrinsicMatrixDelivery (stops per-frame
       lensCoefficientsValid -12780 storm, NRFV4 warpFrameWithBlendingWeight -73465, StyleEngine
       errors, and BWE5InferenceProvider 1.2s ANE stall).
- Reuses verified Apple ID / iCloud / App Store runtime v5 (appleid-1000) & UniXNUAppSync (appsync-1200).
- Stages 100% on /Volumes/data2 (0 MB on /Volumes/data)."""
from pathlib import Path
import hashlib, importlib.util, json, os, re, shutil, subprocess, sys, tempfile

os.umask(0o077)
D = Path(__file__).resolve().parent
ROOT = D.parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / 'ports/vermeer-v57ap-full/scripts'))
import build_k70_camera_hal as hal
sys.path.insert(0, str(D))
import build_live120cam4_addon as cam4
import build_live120cam14_addon as cam14
import build_live120cam16_addon as cam16
from vermeer_payload import trust_bundle

BUNDLE_ID = hal.BUNDLE_ID
TAG = 'r2-20261216-1149-camlive1700'
ABSINTHE_RELAY = os.environ.get('K70_ABSINTHE_RELAY', '127.0.0.1:16969')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def patch_source_v15(src_text: str) -> str:
    out = cam16.patch_source_v14(src_text)

    def rep(old: str, new: str, label: str):
        nonlocal out
        c = out.count(old)
        assert c == 1, f'patch_source_v15 anchor mismatch ({c}) for {label}'
        out = out.replace(old, new, 1)

    # 1. Switch to lock-free K70CameraClientV7.h (includes K70CameraHalPolicy.h + K70CameraDemosaicV7.h)
    #    and add active StillImage settings cache + CaptureID key resolution helpers.
    rep(
        '#include "K70CameraClientV6.h"\n'
        '#include <unistd.h>\n'
        'static uint64_t gK70LastDeliveredSeq = 0;\n'
        'static bool gK70LastDeliveredIsNew = false;\n'
        'static void k70_clear_int_ivar(id obj, const char *ivarName, int newVal);\n',
        '#include "K70CameraClientV7.h"\n'
        '#include <unistd.h>\n'
        'static uint64_t gK70LastDeliveredSeq = 0;\n'
        'static uint64_t gK70LastDeliveredHostNs = 0;\n'
        'static bool gK70LastDeliveredIsNew = false;\n'
        'static void k70_clear_int_ivar(id obj, const char *ivarName, int newVal);\n'
        '\n'
        '/* Bounded thread-safe cache of real user FigCaptureStillImageSettings by settingsID so\n'
        ' * CTM uncommitted/committed handoff never leaves BWStillImageSettings requestedSettings nil. */\n'
        'typedef struct K70StillSettingsSlot {\n'
        '    int64_t settingsID;\n'
        '    CFTypeRef reqSettings; /* retained FigCaptureStillImageSettings */\n'
        '} K70StillSettingsSlot;\n'
        'static os_unfair_lock gK70StillCacheLock = OS_UNFAIR_LOCK_INIT;\n'
        'static K70StillSettingsSlot gK70StillSlots[8] = { {0, NULL} };\n'
        'static unsigned gK70StillSlotCursor = 0;\n'
        'static int64_t gK70ActiveStillCaptureID = 0;\n'
        '\n'
        'static void k70_still_cache_record(id reqSettings, int64_t explicitID) {\n'
        '    int64_t sid = explicitID;\n'
        '    if (sid <= 0 && reqSettings) {\n'
        '        SEL sSel = sel_registerName("settingsID");\n'
        '        if ([reqSettings respondsToSelector:sSel]) {\n'
        '            sid = ((int64_t (*)(id, SEL))objc_msgSend)(reqSettings, sSel);\n'
        '        }\n'
        '    }\n'
        '    if (sid <= 0) return;\n'
        '    os_unfair_lock_lock(&gK70StillCacheLock);\n'
        '    gK70ActiveStillCaptureID = sid;\n'
        '    if (reqSettings) {\n'
        '        for (unsigned i = 0; i < 8u; i++) {\n'
        '            if (gK70StillSlots[i].settingsID == sid) {\n'
        '                if (gK70StillSlots[i].reqSettings) CFRelease(gK70StillSlots[i].reqSettings);\n'
        '                gK70StillSlots[i].reqSettings = CFRetain((__bridge CFTypeRef)reqSettings);\n'
        '                os_unfair_lock_unlock(&gK70StillCacheLock);\n'
        '                return;\n'
        '            }\n'
        '        }\n'
        '        unsigned idx = (gK70StillSlotCursor++) & 7u;\n'
        '        if (gK70StillSlots[idx].reqSettings) CFRelease(gK70StillSlots[idx].reqSettings);\n'
        '        gK70StillSlots[idx].settingsID = sid;\n'
        '        gK70StillSlots[idx].reqSettings = CFRetain((__bridge CFTypeRef)reqSettings);\n'
        '    }\n'
        '    os_unfair_lock_unlock(&gK70StillCacheLock);\n'
        '}\n'
        '\n'
        'static id k70_still_cache_lookup(int64_t sid) {\n'
        '    if (sid <= 0) return nil;\n'
        '    id found = nil;\n'
        '    os_unfair_lock_lock(&gK70StillCacheLock);\n'
        '    for (unsigned i = 0; i < 8u; i++) {\n'
        '        if (gK70StillSlots[i].settingsID == sid && gK70StillSlots[i].reqSettings) {\n'
        '            found = (__bridge id)gK70StillSlots[i].reqSettings;\n'
        '            break;\n'
        '        }\n'
        '    }\n'
        '    os_unfair_lock_unlock(&gK70StillCacheLock);\n'
        '    return found;\n'
        '}\n'
        '\n'
        'static int64_t k70_still_active_capture_id(void) {\n'
        '    os_unfair_lock_lock(&gK70StillCacheLock);\n'
        '    int64_t sid = gK70ActiveStillCaptureID;\n'
        '    os_unfair_lock_unlock(&gK70StillCacheLock);\n'
        '    return sid;\n'
        '}\n'
        '\n'
        'static NSString *k70_sym_cfstring(const char *symName, NSString *fallback) {\n'
        '    void *sym = dlsym(RTLD_DEFAULT, symName);\n'
        '    if (sym) {\n'
        '        CFStringRef s = *(CFStringRef *)sym;\n'
        '        if (s && CFGetTypeID(s) == CFStringGetTypeID()) {\n'
        '            return (__bridge NSString *)s;\n'
        '        }\n'
        '    }\n'
        '    return fallback;\n'
        '}\n',
        'v15 client V7 + still settings cache',
    )

    # 2. Lazy os_log_create inside fuxi_cam_log so early constructor logs are never silently dropped!
    rep(
        'static void fuxi_cam_log(const char *fmt, ...) {\n'
        '    char buf[1024];\n'
        '    va_list ap;\n'
        '    va_start(ap, fmt);\n'
        '    vsnprintf(buf, sizeof(buf), fmt, ap);\n'
        '    va_end(ap);\n'
        '    if (gLog) {\n'
        '        os_log_error(gLog, "[fuxi-camera-hal] %{public}s", buf);\n'
        '    }\n'
        '}',
        'static void fuxi_cam_log(const char *fmt, ...) {\n'
        '    static dispatch_once_t sLogOnce;\n'
        '    dispatch_once(&sLogOnce, ^{\n'
        '        if (!gLog) gLog = os_log_create("com.apple.camera.fuxi", "ISP");\n'
        '    });\n'
        '    char buf[1024];\n'
        '    va_list ap;\n'
        '    va_start(ap, fmt);\n'
        '    vsnprintf(buf, sizeof(buf), fmt, ap);\n'
        '    va_end(ap);\n'
        '    if (gLog) {\n'
        '        os_log_error(gLog, "[fuxi-camera-hal] %{public}s", buf);\n'
        '    }\n'
        '}',
        'lazy gLog init in fuxi_cam_log',
    )

    # 3. Extend FuxiStreamStorage with K70StreamLifecycle and dedicated stillQueue.
    rep(
        '    void *queue;                 /* retained dispatch_queue_t via CFBridgingRetain */\n'
        '    void *timer;                 /* retained dispatch_source_t via CFBridgingRetain */\n'
        '} FuxiStreamStorage;',
        '    void *queue;                 /* retained dispatch_queue_t via CFBridgingRetain */\n'
        '    void *stillQueue;            /* dedicated high-QoS StillImage queue */\n'
        '    void *timer;                 /* retained dispatch_source_t via CFBridgingRetain */\n'
        '    K70StreamLifecycle lifecycle;\n'
        '} FuxiStreamStorage;',
        'FuxiStreamStorage lifecycle + stillQueue',
    )

    # 4. fuxi_make_format_entry: advertise strictly 8-bit SDR streaming pixel formats
    #    (420f, 420v, BGRA — removing x420/xf20/x422 HDR10!) AND populate PreferredPreviewWidth/Height
    #    (capped to <=1920x1080 aspect-preserving: 1440x1080 for 4:3, 1920x1080 for 16:9).
    rep(
        '    NSArray<NSNumber *> *videoPixfmts = @[\n'
        '        @(FUXI_PIXFMT_420F),\n'
        '        @(FUXI_PIXFMT_420V),\n'
        '        @(FUXI_PIXFMT_X420),\n'
        '        @(FUXI_PIXFMT_XF20),\n'
        '        @(FUXI_PIXFMT_X422),\n'
        '        @(FUXI_PIXFMT_BGRA),\n'
        '    ];',
        '    NSArray<NSNumber *> *videoPixfmts = @[\n'
        '        @(FUXI_PIXFMT_420F),\n'
        '        @(FUXI_PIXFMT_420V),\n'
        '        @(FUXI_PIXFMT_BGRA),\n'
        '    ];\n'
        '    int32_t prefPrevW = outW, prefPrevH = outH;\n'
        '    k70_cap_preview_dims(outW, outH, 1920, 1080, &prefPrevW, &prefPrevH);',
        '8-bit SDR videoPixfmts + PreferredPreview dims',
    )
    rep(
        '        @"SensorWidth": @(spec->sensorW),\n'
        '        @"SensorHeight": @(spec->sensorH),',
        '        @"SensorWidth": @(spec->sensorW),\n'
        '        @"SensorHeight": @(spec->sensorH),\n'
        '        @"PreferredPreviewWidth": @(prefPrevW),\n'
        '        @"PreferredPreviewHeight": @(prefPrevH),\n'
        '        @"PreviewWidth": @(prefPrevW),\n'
        '        @"PreviewHeight": @(prefPrevH),',
        'PreferredPreviewWidth/Height in format entry',
    )

    # 5. fuxi_create_filled_pixel_buffer: use k70_cam_with_real_frame_v8 (lock-free render + real hostNs)
    #    and return realSeq/realHostNs to fuxi_deliver_frame via out-parameters.
    rep(
        'static CVPixelBufferRef fuxi_create_filled_pixel_buffer(FuxiStreamStorage *st,\n'
        '                                                        NSString *outputID,\n'
        '                                                        NSDictionary *cfg,\n'
        '                                                        CVPixelBufferPoolRef pool) {',
        'static CVPixelBufferRef fuxi_create_filled_pixel_buffer(FuxiStreamStorage *st,\n'
        '                                                        NSString *outputID,\n'
        '                                                        NSDictionary *cfg,\n'
        '                                                        CVPixelBufferPoolRef pool,\n'
        '                                                        uint64_t *outRealSeq,\n'
        '                                                        uint64_t *outRealHostNs) {',
        'fuxi_create_filled_pixel_buffer signature',
    )
    rep(
        '    K70PbRenderCtx rctx = { pool, width, height, pixfmt, NULL };\n'
        '    uint64_t realSeq = 0, realSof = 0;\n'
        '    uint32_t realCrc = 0;\n'
        '    uint32_t curZQ8 = __atomic_load_n(&st->zoomQ8, __ATOMIC_RELAXED);\n'
        '    float curZoom = (curZQ8 >= 256u) ? ((float)curZQ8 / 256.0f) : 1.0f;\n'
        '    const float curK1 = st->isFront ? 0.0f : -0.18f;\n'
        '    const float curK2 = st->isFront ? 0.0f :  0.02f;\n'
        '    const bool isStillOut = (outputID && [outputID isEqualToString:@"StillImage"]);\n'
        '    bool isNewFrame = false;\n'
        '    bool gotFrame = false;\n'
        '    if (isStillOut) {\n'
        '        unsigned waitedMs = 0;\n'
        '        for (unsigned attempt = 0; attempt < 20u; attempt++) {\n'
        '            if (k70_cam_with_real_frame_v7(st->isFront, true, false, curZoom, curK1, curK2,\n'
        '                                           &realSeq, &realCrc, &realSof, &isNewFrame,\n'
        '                                           k70_render_into_pb, &rctx) && rctx.pb) {\n'
        '                gotFrame = true;\n'
        '                break;\n'
        '            }\n'
        '            usleep(2000);\n'
        '            waitedMs += 2u;\n'
        '        }\n'
        '        if (!gotFrame) {\n'
        '            gotFrame = k70_cam_with_real_frame_v7(st->isFront, false, false, curZoom, curK1, curK2,\n'
        '                                                  &realSeq, &realCrc, &realSof, &isNewFrame,\n'
        '                                                  k70_render_into_pb, &rctx) && rctx.pb;\n'
        '        }\n'
        '        if (gotFrame) {\n'
        '            fuxi_cam_log("still-capture seq=%llu isNew=%u waitMs=%u",\n'
        '                         (unsigned long long)realSeq, isNewFrame ? 1u : 0u, waitedMs);\n'
        '        }\n'
        '    } else {\n'
        '        gotFrame = k70_cam_with_real_frame_v7(st->isFront, false, true, curZoom, curK1, curK2,\n'
        '                                              &realSeq, &realCrc, &realSof, &isNewFrame,\n'
        '                                              k70_render_into_pb, &rctx) && rctx.pb;\n'
        '    }\n'
        '    if (gotFrame) {\n'
        '        gK70LastDeliveredSeq = realSeq;\n'
        '        gK70LastDeliveredIsNew = isNewFrame;\n'
        '    }\n'
        '    if (!gotFrame) {',
        '    const bool isStillOut = (outputID && [outputID isEqualToString:@"StillImage"]);\n'
        '    K70PbRenderCtx rctx = { pool, width, height, k70_sanitize_sdr_pixfmt(pixfmt), NULL };\n'
        '    uint64_t realSeq = 0, realSof = 0, realHostNs = 0;\n'
        '    uint32_t realCrc = 0;\n'
        '    uint32_t curZQ8 = __atomic_load_n(&st->zoomQ8, __ATOMIC_RELAXED);\n'
        '    float curZoom = (curZQ8 >= 256u) ? ((float)curZQ8 / 256.0f) : 1.0f;\n'
        '    const float curK1 = st->isFront ? 0.0f : -0.18f;\n'
        '    const float curK2 = st->isFront ? 0.0f :  0.02f;\n'
        '    bool isNewFrame = false;\n'
        '    bool gotFrame = false;\n'
        '    if (isStillOut) {\n'
        '        unsigned waitedMs = 0;\n'
        '        for (unsigned attempt = 0; attempt < 20u; attempt++) {\n'
        '            if (k70_cam_with_real_frame_v8(st->isFront, true, false, curZoom, curK1, curK2,\n'
        '                                           &realSeq, &realCrc, &realSof, &realHostNs, &isNewFrame,\n'
        '                                           k70_render_into_pb, &rctx) && rctx.pb) {\n'
        '                gotFrame = true;\n'
        '                break;\n'
        '            }\n'
        '            usleep(2000);\n'
        '            waitedMs += 2u;\n'
        '        }\n'
        '        if (!gotFrame) {\n'
        '            gotFrame = k70_cam_with_real_frame_v8(st->isFront, false, false, curZoom, curK1, curK2,\n'
        '                                                  &realSeq, &realCrc, &realSof, &realHostNs, &isNewFrame,\n'
        '                                                  k70_render_into_pb, &rctx) && rctx.pb;\n'
        '        }\n'
        '        if (gotFrame) {\n'
        '            fuxi_cam_log("still-capture seq=%llu isNew=%u waitMs=%u digest=0x%08x",\n'
        '                         (unsigned long long)realSeq, isNewFrame ? 1u : 0u, waitedMs,\n'
        '                         (unsigned)gK70CamLastStripeDigest);\n'
        '        }\n'
        '    } else {\n'
        '        gotFrame = k70_cam_with_real_frame_v8(st->isFront, false, true, curZoom, curK1, curK2,\n'
        '                                              &realSeq, &realCrc, &realSof, &realHostNs, &isNewFrame,\n'
        '                                              k70_render_into_pb, &rctx) && rctx.pb;\n'
        '    }\n'
        '    if (gotFrame) {\n'
        '        gK70LastDeliveredSeq = realSeq;\n'
        '        gK70LastDeliveredHostNs = realHostNs;\n'
        '        gK70LastDeliveredIsNew = isNewFrame;\n'
        '        if (outRealSeq) *outRealSeq = realSeq;\n'
        '        if (outRealHostNs) *outRealHostNs = realHostNs;\n'
        '    }\n'
        '    if (!gotFrame) {',
        'k70_cam_with_real_frame_v8 + hostNs + stripe digest',
    )

    # 6. Upgrade fuxi_deliver_frame with generation guard, single-in-flight preview drop,
    #    real hostNs-aligned monotonic PTS, full CaptureID/StillImage metadata propagation,
    #    and per-stream deduplicated cadence (eliminating cross-session static counters!).
    rep(
        'static void fuxi_deliver_frame(FuxiStreamStorage *st, bool stillOnly, NSDictionary *stillOpts) {\n'
        '    @autoreleasepool {\n'
        '    NSDictionary *enabled = nil;\n'
        '    NSDictionary *configs = nil;\n'
        '    NSDictionary *handlers = nil;\n'
        '    NSDictionary *pools = nil;\n'
        '    CMBufferQueueRef stillQ = NULL;\n'
        '    int32_t fmtIdx = 0;\n'
        '    double maxFps = 30.0;\n'
        '    os_unfair_lock_lock(&st->lock);\n'
        '    if (st->invalidated || (!stillOnly && !st->running)) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        return;\n'
        '    }\n'
        '    fmtIdx = st->formatIndex;\n'
        '    maxFps = st->maxFps;\n'
        '    enabled = st->outputsEnabled ? [(__bridge NSDictionary *)st->outputsEnabled copy] : nil;\n'
        '    configs = st->outputConfigs ? [(__bridge NSDictionary *)st->outputConfigs copy] : nil;\n'
        '    handlers = st->outputHandlers ? [(__bridge NSDictionary *)st->outputHandlers copy] : nil;\n'
        '    pools = st->bufferPools ? [(__bridge NSDictionary *)st->bufferPools copy] : nil;\n'
        '    if (stillOnly && st->stillBufferQueue) {\n'
        '        stillQ = (CMBufferQueueRef)CFRetain(st->stillBufferQueue);\n'
        '    }\n'
        '    os_unfair_lock_unlock(&st->lock);\n'
        '\n'
        '    CMTime pts = CMClockGetTime(CMClockGetHostTimeClock());',
        'static void k70_apply_still_metadata(NSMutableDictionary *meta, NSDictionary *stillOpts) {\n'
        '    if (!meta) return;\n'
        '    NSString *kCapID = k70_sym_cfstring("kFigCaptureStreamMetadata_CaptureID", @"CaptureID");\n'
        '    NSString *kSyncCapID = k70_sym_cfstring("kFigCaptureStreamMetadata_SynchronizedStreamsCaptureID", @"SynchronizedStreamsCaptureID");\n'
        '    NSString *kBrSeq = k70_sym_cfstring("kFigCaptureStreamMetadata_BracketedCaptureSequenceNumber", @"BracketedCaptureSequenceNumber");\n'
        '    K70StillIdentity ident = { 0 };\n'
        '    if ([stillOpts isKindOfClass:NSDictionary.class]) {\n'
        '        for (NSString *sk in @[ kCapID, @"CaptureID", @"SettingsID", @"CaptureSettingsID",\n'
        '                                @"StillImageCaptureType", @"CaptureType", kSyncCapID, kBrSeq ]) {\n'
        '            id v = stillOpts[sk];\n'
        '            if (v) meta[sk] = v;\n'
        '        }\n'
        '        id cidObj = stillOpts[kCapID] ?: stillOpts[@"CaptureID"];\n'
        '        if ([cidObj respondsToSelector:@selector(longLongValue)]) {\n'
        '            ident.captureID = [cidObj longLongValue];\n'
        '            ident.hasCaptureID = true;\n'
        '        }\n'
        '        id sidObj = stillOpts[@"SettingsID"] ?: stillOpts[@"CaptureSettingsID"];\n'
        '        if ([sidObj respondsToSelector:@selector(longLongValue)]) {\n'
        '            ident.settingsID = [sidObj longLongValue];\n'
        '            ident.hasSettingsID = true;\n'
        '        }\n'
        '    }\n'
        '    int64_t resolvedCID = k70_resolve_still_capture_id(&ident, k70_still_active_capture_id());\n'
        '    if (resolvedCID > 0) {\n'
        '        if (!meta[kCapID]) meta[kCapID] = @(resolvedCID);\n'
        '        if (!meta[@"CaptureID"]) meta[@"CaptureID"] = @(resolvedCID);\n'
        '        if (!meta[@"SettingsID"]) meta[@"SettingsID"] = @(resolvedCID);\n'
        '        if (!meta[@"CaptureSettingsID"]) meta[@"CaptureSettingsID"] = @(resolvedCID);\n'
        '    }\n'
        '}\n'
        '\n'
        'static void fuxi_deliver_frame(FuxiStreamStorage *st, uint64_t expectedGen, bool stillOnly, NSDictionary *stillOpts) {\n'
        '    if (!stillOnly && !k70_lifecycle_try_enter_preview(&st->lifecycle)) {\n'
        '        return;\n'
        '    }\n'
        '    @autoreleasepool {\n'
        '    NSDictionary *enabled = nil;\n'
        '    NSDictionary *configs = nil;\n'
        '    NSDictionary *handlers = nil;\n'
        '    NSDictionary *pools = nil;\n'
        '    CMBufferQueueRef stillQ = NULL;\n'
        '    int32_t fmtIdx = 0;\n'
        '    double maxFps = 30.0;\n'
        '    os_unfair_lock_lock(&st->lock);\n'
        '    if (!k70_lifecycle_gen_active(&st->lifecycle, expectedGen, stillOnly)) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        if (!stillOnly) k70_lifecycle_leave_preview(&st->lifecycle);\n'
        '        return;\n'
        '    }\n'
        '    fmtIdx = st->formatIndex;\n'
        '    maxFps = st->maxFps;\n'
        '    enabled = st->outputsEnabled ? [(__bridge NSDictionary *)st->outputsEnabled copy] : nil;\n'
        '    configs = st->outputConfigs ? [(__bridge NSDictionary *)st->outputConfigs copy] : nil;\n'
        '    handlers = st->outputHandlers ? [(__bridge NSDictionary *)st->outputHandlers copy] : nil;\n'
        '    pools = st->bufferPools ? [(__bridge NSDictionary *)st->bufferPools copy] : nil;\n'
        '    if (stillOnly && st->stillBufferQueue) {\n'
        '        stillQ = (CMBufferQueueRef)CFRetain(st->stillBufferQueue);\n'
        '    }\n'
        '    os_unfair_lock_unlock(&st->lock);\n'
        '\n'
        '    CMTime pts = CMClockGetTime(CMClockGetHostTimeClock());',
        'fuxi_deliver_frame lifecycle + CaptureID helper',
    )

    rep(
        '            CVPixelBufferRef pb = fuxi_create_filled_pixel_buffer(st, outID, cfg, pool);\n'
        '            if (!pb) continue;\n'
        '\n'
        '            uint64_t seq = __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;\n'
        '            float zNow = (float)__atomic_load_n(&st->zoomQ8, __ATOMIC_RELAXED) / 256.0f;\n'
        '            NSMutableDictionary *meta = fuxi_make_frame_metadata_dims(st->isFront, fmtIdx, maxFps, pts, seq,\n'
        '                                                                      (uint32_t)CVPixelBufferGetWidth(pb),\n'
        '                                                                      (uint32_t)CVPixelBufferGetHeight(pb), zNow);\n'
        '            if (stillOnly && [stillOpts isKindOfClass:NSDictionary.class]) {\n'
        '                for (NSString *sk in @[ @"SettingsID", @"CaptureSettingsID", @"StillImageCaptureType", @"CaptureType" ]) {\n'
        '                    if (stillOpts[sk]) meta[sk] = stillOpts[sk];\n'
        '                }\n'
        '            }',
        '            uint64_t realSeq = 0, realHostNs = 0;\n'
        '            CVPixelBufferRef pb = fuxi_create_filled_pixel_buffer(st, outID, cfg, pool, &realSeq, &realHostNs);\n'
        '            if (!pb) continue;\n'
        '\n'
        '            /* Verify stream generation is still current before invoking upstream handler! */\n'
        '            os_unfair_lock_lock(&st->lock);\n'
        '            bool genStillOk = k70_lifecycle_gen_active(&st->lifecycle, expectedGen, stillOnly);\n'
        '            int64_t alignedPtsNs = 0;\n'
        '            if (genStillOk) {\n'
        '                CMTime nowHost = CMClockGetTime(CMClockGetHostTimeClock());\n'
        '                int64_t nowNs = (nowHost.timescale > 0)\n'
        '                    ? (int64_t)(((__int128)nowHost.value * 1000000000LL) / nowHost.timescale)\n'
        '                    : 0;\n'
        '                alignedPtsNs = k70_align_monotonic_pts_ns(nowNs, realHostNs, &st->lifecycle.lastPtsNs);\n'
        '            }\n'
        '            os_unfair_lock_unlock(&st->lock);\n'
        '            if (!genStillOk) {\n'
        '                CFRelease(pb);\n'
        '                continue;\n'
        '            }\n'
        '            if (alignedPtsNs > 0) {\n'
        '                pts = CMTimeMake(alignedPtsNs, 1000000000);\n'
        '            }\n'
        '\n'
        '            uint64_t seq = __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;\n'
        '            float zNow = (float)__atomic_load_n(&st->zoomQ8, __ATOMIC_RELAXED) / 256.0f;\n'
        '            NSMutableDictionary *meta = fuxi_make_frame_metadata_dims(st->isFront, fmtIdx, maxFps, pts, seq,\n'
        '                                                                      (uint32_t)CVPixelBufferGetWidth(pb),\n'
        '                                                                      (uint32_t)CVPixelBufferGetHeight(pb), zNow);\n'
        '            if (stillOnly) {\n'
        '                k70_apply_still_metadata(meta, stillOpts);\n'
        '            }',
        'fuxi_deliver_frame aligned PTS + gen check + still metadata',
    )

    rep(
        '                static int64_t sFpsWinStartUs = 0, sLastFrameUs = 0, sMaxGapUs = 0;\n'
        '                static uint64_t sPrevCadenceSeq = 0;\n'
        '                static uint32_t sFpsWinCnt = 0, sFpsNewCnt = 0, sFpsDupCnt = 0;\n'
        '                if (!stillOnly) {\n'
        '                    int64_t nowUs = k70_now_us();\n'
        '                    uint64_t curSeq = gK70LastDeliveredSeq;\n'
        '                    if (sFpsWinStartUs == 0 || n == 1) {\n'
        '                        sFpsWinStartUs = nowUs; sLastFrameUs = nowUs; sMaxGapUs = 0;\n'
        '                        sFpsWinCnt = 0; sFpsNewCnt = 0; sFpsDupCnt = 0; sPrevCadenceSeq = curSeq;\n'
        '                    } else {\n'
        '                        int64_t gap = nowUs - sLastFrameUs;\n'
        '                        if (gap > sMaxGapUs) sMaxGapUs = gap;\n'
        '                        sLastFrameUs = nowUs;\n'
        '                        sFpsWinCnt++;\n'
        '                        if (curSeq != 0 && curSeq != sPrevCadenceSeq) {\n'
        '                            sFpsNewCnt++;\n'
        '                            sPrevCadenceSeq = curSeq;\n'
        '                        } else {\n'
        '                            sFpsDupCnt++;\n'
        '                        }\n'
        '                        if (sFpsWinCnt >= 30u) {\n'
        '                            int64_t span = nowUs - sFpsWinStartUs;\n'
        '                            double fps30 = (span > 0) ? ((double)sFpsWinCnt * 1000000.0 / (double)span) : 0.0;\n'
        '                            double newFps = (span > 0) ? ((double)sFpsNewCnt * 1000000.0 / (double)span) : 0.0;\n'
        '                            double avgMs = (double)span / ((double)sFpsWinCnt * 1000.0);\n'
        '                            fuxi_cam_log("stream(%s) cadence#%llu fps30=%.1f newFps=%.1f new=%u dup=%u seq=%llu avgMs=%.1f maxMs=%.1f deliverUs=%lld",\n'
        '                                         st->isFront ? "Front-OV16A1Q" : "Back-IMX355",\n'
        '                                         (unsigned long long)n, fps30, newFps, sFpsNewCnt, sFpsDupCnt,\n'
        '                                         (unsigned long long)curSeq, avgMs,\n'
        '                                         (double)sMaxGapUs / 1000.0, (long long)deliverUs);\n'
        '                            sFpsWinStartUs = nowUs; sMaxGapUs = 0;\n'
        '                            sFpsWinCnt = 0; sFpsNewCnt = 0; sFpsDupCnt = 0;\n'
        '                        }\n'
        '                    }\n'
        '                }',
        '                if (!stillOnly) {\n'
        '                    K70CadenceReport rep;\n'
        '                    os_unfair_lock_lock(&st->lock);\n'
        '                    bool emitCadence = k70_cadence_record(&st->lifecycle.cadence, k70_now_us(), realSeq, &rep);\n'
        '                    uint32_t drops = st->lifecycle.previewDrops;\n'
        '                    os_unfair_lock_unlock(&st->lock);\n'
        '                    if (emitCadence) {\n'
        '                        fuxi_cam_log("stream(%s) cadence#%llu gen=%llu fps30=%.1f newFps=%.1f new=%u dup=%u seq=%llu avgMs=%.1f maxMs=%.1f deliverUs=%lld drops=%u",\n'
        '                                     st->isFront ? "Front-OV16A1Q" : "Back-IMX355",\n'
        '                                     (unsigned long long)n, (unsigned long long)expectedGen,\n'
        '                                     rep.fps30, rep.newFps, rep.newCnt, rep.dupCnt,\n'
        '                                     (unsigned long long)rep.seq, rep.avgMs, rep.maxMs,\n'
        '                                     (long long)deliverUs, drops);\n'
        '                    }\n'
        '                }',
        'per-stream cadence tracker',
    )

    rep(
        '    if (stillOnly && stillQ) {\n'
        '        if (!delivered) {\n'
        '            CVPixelBufferRef pb = fuxi_create_filled_pixel_buffer(st, @"StillImage", nil, NULL);\n'
        '            if (pb) {\n'
        '                uint64_t seq = __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;\n'
        '                float zNow = (float)__atomic_load_n(&st->zoomQ8, __ATOMIC_RELAXED) / 256.0f;\n'
        '                NSMutableDictionary *meta = fuxi_make_frame_metadata_dims(st->isFront, fmtIdx, maxFps, pts, seq,\n'
        '                                                                          (uint32_t)CVPixelBufferGetWidth(pb),\n'
        '                                                                          (uint32_t)CVPixelBufferGetHeight(pb), zNow);\n'
        '                if ([stillOpts isKindOfClass:NSDictionary.class]) {\n'
        '                    for (NSString *sk in @[ @"SettingsID", @"CaptureSettingsID", @"StillImageCaptureType", @"CaptureType" ]) {\n'
        '                        if (stillOpts[sk]) meta[sk] = stillOpts[sk];\n'
        '                    }\n'
        '                }',
        '    if (stillOnly && stillQ) {\n'
        '        if (!delivered) {\n'
        '            uint64_t realSeq = 0, realHostNs = 0;\n'
        '            CVPixelBufferRef pb = fuxi_create_filled_pixel_buffer(st, @"StillImage", nil, NULL, &realSeq, &realHostNs);\n'
        '            if (pb) {\n'
        '                uint64_t seq = __atomic_load_n(&st->framesSent, __ATOMIC_RELAXED) + 1ULL;\n'
        '                float zNow = (float)__atomic_load_n(&st->zoomQ8, __ATOMIC_RELAXED) / 256.0f;\n'
        '                NSMutableDictionary *meta = fuxi_make_frame_metadata_dims(st->isFront, fmtIdx, maxFps, pts, seq,\n'
        '                                                                          (uint32_t)CVPixelBufferGetWidth(pb),\n'
        '                                                                          (uint32_t)CVPixelBufferGetHeight(pb), zNow);\n'
        '                k70_apply_still_metadata(meta, stillOpts);',
        'stillQ fallback metadata + v8 signature',
    )

    rep(
        '        CFRelease(stillQ);\n'
        '    }\n'
        '    } /* @autoreleasepool */\n'
        '}',
        '        CFRelease(stillQ);\n'
        '    }\n'
        '    } /* @autoreleasepool */\n'
        '    if (!stillOnly) {\n'
        '        k70_lifecycle_leave_preview(&st->lifecycle);\n'
        '    }\n'
        '}',
        'leave preview in-flight gate',
    )

    # 7. Update invalidate / finalize / stop_timer_locked to sync lifecycle & release stillQueue.
    rep(
        'static void fuxi_stream_stop_timer_locked(FuxiStreamStorage *st) {\n'
        '    if (st->timer) {\n'
        '        dispatch_source_t t = (dispatch_source_t)CFBridgingRelease(st->timer);\n'
        '        st->timer = NULL;\n'
        '        dispatch_source_cancel(t);\n'
        '    }\n'
        '    st->running = false;\n'
        '}',
        'static void fuxi_stream_stop_timer_locked(FuxiStreamStorage *st) {\n'
        '    if (st->timer) {\n'
        '        dispatch_source_t t = (dispatch_source_t)CFBridgingRelease(st->timer);\n'
        '        st->timer = NULL;\n'
        '        dispatch_source_cancel(t);\n'
        '    }\n'
        '    (void)k70_lifecycle_stop(&st->lifecycle);\n'
        '    st->running = false;\n'
        '}',
        'stop_timer_locked lifecycle sync',
    )
    rep(
        '    st->invalidated = true;\n'
        '    fuxi_stream_stop_timer_locked(st);',
        '    st->invalidated = true;\n'
        '    (void)k70_lifecycle_invalidate(&st->lifecycle);\n'
        '    fuxi_stream_stop_timer_locked(st);',
        'invalidate lifecycle sync',
    )
    rep(
        '    if (st->queue) {\n'
        '        dispatch_queue_t q = (dispatch_queue_t)CFBridgingRelease(st->queue);\n'
        '        st->queue = NULL;\n'
        '        dispatch_sync(q, ^{});\n'
        '    }',
        '    if (st->stillQueue) {\n'
        '        dispatch_queue_t sq = (dispatch_queue_t)CFBridgingRelease(st->stillQueue);\n'
        '        st->stillQueue = NULL;\n'
        '        dispatch_sync(sq, ^{});\n'
        '    }\n'
        '    if (st->queue) {\n'
        '        dispatch_queue_t q = (dispatch_queue_t)CFBridgingRelease(st->queue);\n'
        '        st->queue = NULL;\n'
        '        dispatch_sync(q, ^{});\n'
        '    }',
        'release stillQueue in finalize',
    )

    # 8. Compact single-line StillImageCaptureNow log + dispatch on dedicated stillQueue with streamGen!
    rep(
        '    } else if ([k isEqualToString:@"StillImageCaptureNow"] ||\n'
        '               [k isEqualToString:@"StillImageCaptureNowAfterAutofocusTimeout"]) {\n'
        '        triggerStill = true;\n'
        '        if (value && [(__bridge id)value isKindOfClass:NSDictionary.class]) {\n'
        '            stillOpts = [(__bridge NSDictionary *)value copy];\n'
        '        }\n'
        '        fuxi_cam_log("stream(%s) %s opts=%s",\n'
        '                     st->isFront ? "Front-OV16A1Q" : "Back-IMX355",\n'
        '                     k.UTF8String, stillOpts ? stillOpts.description.UTF8String : "(null)");',
        '    } else if ([k isEqualToString:@"StillImageCaptureNow"] ||\n'
        '               [k isEqualToString:@"StillImageCaptureNowAfterAutofocusTimeout"]) {\n'
        '        triggerStill = true;\n'
        '        if (value && [(__bridge id)value isKindOfClass:NSDictionary.class]) {\n'
        '            stillOpts = [(__bridge NSDictionary *)value copy];\n'
        '        }\n'
        '        NSString *optKeys = stillOpts ? [[stillOpts.allKeys componentsJoinedByString:@","] copy] : @"-";\n'
        '        fuxi_cam_log("stream(%s) %s activeCID=%lld keys=[%s]",\n'
        '                     st->isFront ? "Front-OV16A1Q" : "Back-IMX355",\n'
        '                     k.UTF8String, (long long)k70_still_active_capture_id(),\n'
        '                     optKeys.UTF8String ?: "-");',
        'compact single-line StillImageCaptureNow log',
    )
    rep(
        '    if (triggerStill && st->queue) {\n'
        '        dispatch_queue_t q = (__bridge dispatch_queue_t)st->queue;\n'
        '        CFRetain(obj);\n'
        '        dispatch_async(q, ^{\n'
        '            fuxi_deliver_frame(st, true, stillOpts);\n'
        '            dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{\n'
        '                CFRelease(obj);\n'
        '            });\n'
        '        });\n'
        '    }',
        '    if (triggerStill && (st->stillQueue || st->queue)) {\n'
        '        os_unfair_lock_lock(&st->lock);\n'
        '        uint64_t stillGen = st->lifecycle.streamGen;\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        dispatch_queue_t sq = (__bridge dispatch_queue_t)(st->stillQueue ?: st->queue);\n'
        '        CFRetain(obj);\n'
        '        dispatch_async(sq, ^{\n'
        '            fuxi_deliver_frame(st, stillGen, true, stillOpts);\n'
        '            dispatch_async(dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^{\n'
        '                CFRelease(obj);\n'
        '            });\n'
        '        });\n'
        '    }',
        'dispatch still on dedicated stillQueue with gen',
    )

    # 9. CRITICAL FIX ③: fuxi_stream_start MUST validate k70_cam_start() FIRST!
    #    On hwOk==false: do NOT set running=true, do NOT start timer, do NOT post StreamStarted,
    #    return kFuxiErrNotSupported (-12782) immediately!
    rep(
        'static OSStatus fuxi_stream_start(FuxiBaseObjectRef obj) {\n'
        '    if (!obj) return kFuxiErrParam;\n'
        '    FuxiStreamStorage *st = (FuxiStreamStorage *)gCMBaseObjectGetDerivedStorage(obj);\n'
        '    if (!st) return kFuxiErrParam;\n'
        '\n'
        '    os_unfair_lock_lock(&st->lock);\n'
        '    if (st->invalidated) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        return kFuxiErrInvalidated;\n'
        '    }\n'
        '    if (st->running) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        return noErr;\n'
        '    }\n'
        '    double fps = st->maxFps > 0.0 ? st->maxFps : 30.0;\n'
        '    if (fps < 1.0) fps = 1.0;\n'
        '    if (fps > 30.0) fps = 30.0;\n'
        '    uint64_t intervalNs = (uint64_t)(1000000000.0 / fps);\n'
        '    st->running = true;\n'
        '    dispatch_queue_t q = (__bridge dispatch_queue_t)st->queue;\n'
        '    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, q);\n'
        '    dispatch_source_set_timer(timer, DISPATCH_TIME_NOW, intervalNs, intervalNs / 10);\n'
        '    dispatch_source_set_event_handler(timer, ^{\n'
        '        fuxi_deliver_frame(st, false, nil);\n'
        '    });\n'
        '    st->timer = (void *)CFBridgingRetain(timer);\n'
        '    dispatch_resume(timer);\n'
        '    os_unfair_lock_unlock(&st->lock);\n'
        '\n'
        '    uint32_t hwSlot = 0;\n'
        '    bool hwOk = k70_cam_start(st->isFront, &hwSlot);\n'
        '    __atomic_store_n(&gK70EmptyTicks, 0u, __ATOMIC_RELAXED);\n'
        '    uint64_t kst[5] = { 0 };\n'
        '    bool stOk = k70_cam_query_status(kst);\n'
        '    fuxi_cam_log("stream(%s) START slot=%u hw=%d open=0x%x map=0x%x fps=%.1f kst=%d(st=%llu seq=%llu err=%lld flg=0x%llx)",\n'
        '                 st->isFront ? "Front-OV16A1Q" : "Back-IMX355", hwSlot, (int)hwOk,\n'
        '                 (unsigned)gK70CamLastOpenErr, (unsigned)gK70CamLastMapErr, fps,\n'
        '                 (int)stOk, (unsigned long long)kst[0], (unsigned long long)kst[2],\n'
        '                 (long long)kst[3], (unsigned long long)kst[4]);\n'
        '    if (gCMNotifCenter && gCMNotifPost) {\n'
        '        gCMNotifPost(gCMNotifCenter(), CFSTR("StreamStarted"), obj, NULL);\n'
        '    }\n'
        '    return noErr;\n'
        '}',
        'static OSStatus fuxi_stream_start(FuxiBaseObjectRef obj) {\n'
        '    if (!obj) return kFuxiErrParam;\n'
        '    FuxiStreamStorage *st = (FuxiStreamStorage *)gCMBaseObjectGetDerivedStorage(obj);\n'
        '    if (!st) return kFuxiErrParam;\n'
        '\n'
        '    os_unfair_lock_lock(&st->lock);\n'
        '    if (st->invalidated) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        return kFuxiErrInvalidated;\n'
        '    }\n'
        '    if (st->running) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        return noErr;\n'
        '    }\n'
        '    double fps = st->maxFps > 0.0 ? st->maxFps : 30.0;\n'
        '    if (fps < 1.0) fps = 1.0;\n'
        '    if (fps > 30.0) fps = 30.0;\n'
        '    bool isFront = st->isFront;\n'
        '    os_unfair_lock_unlock(&st->lock);\n'
        '\n'
        '    /* Start physical kernel stream FIRST; never claim StreamStarted on hwOk==false! */\n'
        '    uint32_t hwSlot = 0;\n'
        '    bool hwOk = k70_cam_start(isFront, &hwSlot);\n'
        '    uint64_t kst[5] = { 0 };\n'
        '    bool stOk = k70_cam_query_status(kst);\n'
        '    if (!hwOk) {\n'
        '        fuxi_cam_log("stream(%s) START FAILED slot=%u hw=0 open=0x%x map=0x%x kst=%d(st=%llu seq=%llu err=%lld) -> err=%d",\n'
        '                     isFront ? "Front-OV16A1Q" : "Back-IMX355", hwSlot,\n'
        '                     (unsigned)gK70CamLastOpenErr, (unsigned)gK70CamLastMapErr,\n'
        '                     (int)stOk, (unsigned long long)kst[0], (unsigned long long)kst[2],\n'
        '                     (long long)kst[3], (int)kFuxiErrNotSupported);\n'
        '        return kFuxiErrNotSupported;\n'
        '    }\n'
        '\n'
        '    uint64_t myGen = 0;\n'
        '    os_unfair_lock_lock(&st->lock);\n'
        '    if (!k70_lifecycle_commit_start(&st->lifecycle, true, &myGen)) {\n'
        '        os_unfair_lock_unlock(&st->lock);\n'
        '        k70_cam_stop(isFront);\n'
        '        return kFuxiErrInvalidated;\n'
        '    }\n'
        '    st->running = true;\n'
        '    __atomic_store_n(&gK70EmptyTicks, 0u, __ATOMIC_RELAXED);\n'
        '    uint64_t intervalNs = (uint64_t)(1000000000.0 / fps);\n'
        '    dispatch_queue_t q = (__bridge dispatch_queue_t)st->queue;\n'
        '    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, q);\n'
        '    dispatch_source_set_timer(timer, DISPATCH_TIME_NOW, intervalNs, intervalNs / 10);\n'
        '    dispatch_source_set_event_handler(timer, ^{\n'
        '        fuxi_deliver_frame(st, myGen, false, nil);\n'
        '    });\n'
        '    st->timer = (void *)CFBridgingRetain(timer);\n'
        '    dispatch_resume(timer);\n'
        '    os_unfair_lock_unlock(&st->lock);\n'
        '\n'
        '    fuxi_cam_log("stream(%s) START slot=%u gen=%llu hw=1 open=0x%x map=0x%x fps=%.1f kst=%d(st=%llu seq=%llu err=%lld flg=0x%llx)",\n'
        '                 isFront ? "Front-OV16A1Q" : "Back-IMX355", hwSlot, (unsigned long long)myGen,\n'
        '                 (unsigned)gK70CamLastOpenErr, (unsigned)gK70CamLastMapErr, fps,\n'
        '                 (int)stOk, (unsigned long long)kst[0], (unsigned long long)kst[2],\n'
        '                 (long long)kst[3], (unsigned long long)kst[4]);\n'
        '    if (gCMNotifCenter && gCMNotifPost) {\n'
        '        gCMNotifPost(gCMNotifCenter(), CFSTR("StreamStarted"), obj, NULL);\n'
        '    }\n'
        '    return noErr;\n'
        '}',
        'fuxi_stream_start hwOk==false rollback + generation',
    )

    # 10. Initialize lifecycle + high-QoS queues in fuxi_create_stream.
    rep(
        '    dispatch_queue_t q = dispatch_queue_create(isFront ? "org.unixnu.fuxi.camera.front" : "org.unixnu.fuxi.camera.back",\n'
        '                                               DISPATCH_QUEUE_SERIAL);\n'
        '    st->queue = (void *)CFBridgingRetain(q);',
        '    k70_lifecycle_init(&st->lifecycle);\n'
        '    dispatch_queue_attr_t qattr = dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INTERACTIVE, 0);\n'
        '    dispatch_queue_t q = dispatch_queue_create(isFront ? "org.unixnu.fuxi.camera.front" : "org.unixnu.fuxi.camera.back", qattr);\n'
        '    dispatch_queue_t sq = dispatch_queue_create(isFront ? "org.unixnu.fuxi.camera.front.still" : "org.unixnu.fuxi.camera.back.still", qattr);\n'
        '    st->queue = (void *)CFBridgingRetain(q);\n'
        '    st->stillQueue = (void *)CFBridgingRetain(sq);',
        'high-QoS stream + still queues',
    )

    # 11. Add cam17 CMCapture hooks right after k70_install_cam15_cmcapture_hooks:
    #     - FigCaptureSourceFormat / FigCaptureSourceVideoFormat pixelFormatOverride x420/xf20/x422 -> 8-bit SDR!
    #     - FigCaptureSourceVideoFormat previewDimensions & BWMultiStreamCameraSourceNode _finalPreviewOutputDimensions cap <=1920x1080!
    #     - FigCaptureSourceVideoFormat usesPacked10BitFirmwareStillImageOutputPixelFormat -> NO &
    #       BWMultiStreamCameraSourceNodeConfiguration stillImageOutputRequires10BitPixelFormat -> NO (8-bit 420f StillImage)!
    #     - Disable iOS 27 int/dict/array LearnedFusionMode / LearnedNRMode / TextureStyle / SmartStyle / DeepZoom / SWFR
    #       on BWNRFProcessorControllerConfiguration, BWPhotonicEngineNodeConfiguration, FigCaptureSourceVideoFormat!
    #     - Disable uncalibrated cameraIntrinsicMatrixDelivery* on BWMultiStreamCameraSourceNodeConfiguration (kills -12780 storm!).
    #     - Fast-return -31710 in BWE5InferenceProvider _prepareWithSharedANEMemoryProvider: / prepareForExecution (kills 1.2s ANE stall!).
    #     - Track BWStillImageCoordinatorNode initiate/commit/capture FigCaptureStillImageSettings by settingsID & guard
    #       _currentStillImageSettings against nil requestedSettings!
    cam17_hooks = r'''
static IMP gK70OrigFmtInitOverride = NULL;
static IMP gK70OrigVideoFmtInitOverride = NULL;
static IMP gK70OrigPreviewDims = NULL;
static IMP gK70OrigFinalPreviewDims = NULL;
static IMP gK70OrigCoordInitiate = NULL;
static IMP gK70OrigCoordCommit = NULL;
static IMP gK70OrigCoordCapture = NULL;
static IMP gK70OrigCoordCurrentSettings = NULL;
static volatile int gK70Cam17Hooked = 0;

static void k70_set_empty_dict(id self, SEL _cmd, id val) {
    (void)self; (void)_cmd; (void)val;
}
static id k70_get_empty_dict(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    return @{};
}
static void k70_set_empty_array(id self, SEL _cmd, id val) {
    (void)self; (void)_cmd; (void)val;
}
static id k70_get_empty_array(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    return @[];
}
static void k70_set_bool_no(id self, SEL _cmd, BOOL val) {
    (void)self; (void)_cmd; (void)val;
}
static int k70_e5_fast_fail_ane(id self, SEL _cmd, id memProv) {
    (void)self; (void)_cmd; (void)memProv;
    return -31710; /* Honest immediate ANE-unavailable return; avoids 1.2s Espresso stall + RAM bloat */
}
static int k70_e5_fast_fail_ane0(id self, SEL _cmd) {
    (void)self; (void)_cmd;
    return -31710;
}

static id k70_fmt_init_override(id self, SEL _cmd, id dict, uint32_t pixfmtOverride) {
    uint32_t clean = k70_sanitize_sdr_pixfmt(pixfmtOverride);
    if (gK70OrigFmtInitOverride) {
        return ((id (*)(id, SEL, id, uint32_t))gK70OrigFmtInitOverride)(self, _cmd, dict, clean);
    }
    return nil;
}

static id k70_videofmt_init_override(id self, SEL _cmd, id dict, uint32_t pixfmtOverride) {
    uint32_t clean = k70_sanitize_sdr_pixfmt(pixfmtOverride);
    if (gK70OrigVideoFmtInitOverride) {
        return ((id (*)(id, SEL, id, uint32_t))gK70OrigVideoFmtInitOverride)(self, _cmd, dict, clean);
    }
    return nil;
}

static CMVideoDimensions k70_fmt_preview_dims(id self, SEL _cmd) {
    CMVideoDimensions d = { 0, 0 };
    if (gK70OrigPreviewDims) {
        d = ((CMVideoDimensions (*)(id, SEL))gK70OrigPreviewDims)(self, _cmd);
    }
    if (d.width > 1920 || d.height > 1080) {
        k70_cap_preview_dims(d.width, d.height, 1920, 1080, &d.width, &d.height);
    }
    return d;
}

static CMVideoDimensions k70_mscsn_final_preview_dims(id self, SEL _cmd) {
    CMVideoDimensions d = { 0, 0 };
    if (gK70OrigFinalPreviewDims) {
        d = ((CMVideoDimensions (*)(id, SEL))gK70OrigFinalPreviewDims)(self, _cmd);
    }
    if (d.width > 1920 || d.height > 1080) {
        int32_t ow = d.width, oh = d.height;
        k70_cap_preview_dims(d.width, d.height, 1920, 1080, &d.width, &d.height);
        static volatile uint32_t sLog = 0;
        if (__atomic_add_fetch(&sLog, 1u, __ATOMIC_RELAXED) <= 12u) {
            fuxi_cam_log("BWMultiStreamCameraSourceNode cap preview %dx%d -> %dx%d",
                         (int)ow, (int)oh, (int)d.width, (int)d.height);
        }
    }
    return d;
}

static int k70_coord_initiate_still(id self, SEL _cmd, id settings) {
    if (settings) k70_still_cache_record(settings, 0);
    fuxi_cam_log("BWStillImageCoordinatorNode initiateStillImage sid=%lld cls=%s",
                 (long long)k70_still_active_capture_id(),
                 settings ? class_getName(object_getClass(settings)) : "nil");
    if (gK70OrigCoordInitiate) {
        return ((int (*)(id, SEL, id))gK70OrigCoordInitiate)(self, _cmd, settings);
    }
    return 0;
}

static int k70_coord_commit_moment(id self, SEL _cmd, id settings) {
    if (settings) k70_still_cache_record(settings, 0);
    fuxi_cam_log("BWStillImageCoordinatorNode commitMoment sid=%lld cls=%s",
                 (long long)k70_still_active_capture_id(),
                 settings ? class_getName(object_getClass(settings)) : "nil");
    if (gK70OrigCoordCommit) {
        return ((int (*)(id, SEL, id))gK70OrigCoordCommit)(self, _cmd, settings);
    }
    return 0;
}

static int k70_coord_capture_still(id self, SEL _cmd, id settings) {
    if (settings) k70_still_cache_record(settings, 0);
    fuxi_cam_log("BWStillImageCoordinatorNode captureStill sid=%lld cls=%s",
                 (long long)k70_still_active_capture_id(),
                 settings ? class_getName(object_getClass(settings)) : "nil");
    if (gK70OrigCoordCapture) {
        return ((int (*)(id, SEL, id))gK70OrigCoordCapture)(self, _cmd, settings);
    }
    return 0;
}

static id k70_coord_current_still_settings(id self, SEL _cmd) {
    id res = gK70OrigCoordCurrentSettings
        ? ((id (*)(id, SEL))gK70OrigCoordCurrentSettings)(self, _cmd)
        : nil;
    if (res) return res;
    /* If original returned nil because _currentRequestedStillImageCaptureSettings was nil
     * while _currentResolvedStillImageCaptureSettings has a valid settingsID, recover the real
     * user FigCaptureStillImageSettings recorded at initiate/commit/capture time. */
    Class cls = object_getClass(self);
    Ivar ivReq = class_getInstanceVariable(cls, "_currentRequestedStillImageCaptureSettings");
    Ivar ivCap = class_getInstanceVariable(cls, "_currentResolvedStillImageCaptureSettings");
    Ivar ivProc = class_getInstanceVariable(cls, "_currentResolvedStillImageProcessingSettings");
    if (!ivCap) return nil;
    id req = ivReq ? object_getIvar(self, ivReq) : nil;
    id cap = object_getIvar(self, ivCap);
    id proc = ivProc ? object_getIvar(self, ivProc) : nil;
    if (req || !cap) return nil;
    SEL sSel = sel_registerName("settingsID");
    int64_t sid = [cap respondsToSelector:sSel] ? ((int64_t (*)(id, SEL))objc_msgSend)(cap, sSel) : 0;
    id cachedReq = k70_still_cache_lookup(sid);
    if (!cachedReq) return nil;
    Class sisCls = objc_getClass("BWStillImageSettings");
    SEL initSel = sel_registerName("initWithRequestedSettings:captureSettings:processingSettings:");
    if (sisCls && [sisCls instancesRespondToSelector:initSel]) {
        id rebuilt = ((id (*)(id, SEL, id, id, id))objc_msgSend)([sisCls alloc], initSel, cachedReq, cap, proc);
        fuxi_cam_log("BWStillImageCoordinatorNode recovered real requestedSettings for sid=%lld rebuilt=%p",
                     (long long)sid, (__bridge void *)rebuilt);
        return rebuilt;
    }
    return nil;
}

static unsigned k70_hook_bool_pair(Class cls, const char *getter, const char *setter) {
    if (!cls) return 0;
    unsigned n = 0;
    if (getter) {
        Method mg = class_getInstanceMethod(cls, sel_registerName(getter));
        if (mg && method_getNumberOfArguments(mg) == 2) {
            char *ret = method_copyReturnType(mg);
            if (ret && (ret[0] == 'B' || ret[0] == 'c' || ret[0] == 'C')) {
                method_setImplementation(mg, (IMP)k70_ret_no_bool);
                n++;
            }
            free(ret);
        }
    }
    if (setter) {
        Method ms = class_getInstanceMethod(cls, sel_registerName(setter));
        if (ms && method_getNumberOfArguments(ms) == 3) {
            char *ret = method_copyReturnType(ms);
            if (ret && ret[0] == 'v') {
                method_setImplementation(ms, (IMP)k70_set_bool_no);
                n++;
            }
            free(ret);
        }
    }
    return n;
}

static unsigned k70_hook_int_zero_pair(Class cls, const char *getter, const char *setter) {
    if (!cls) return 0;
    unsigned n = 0;
    if (getter) {
        Method mg = class_getInstanceMethod(cls, sel_registerName(getter));
        if (mg && method_getNumberOfArguments(mg) == 2) {
            char *ret = method_copyReturnType(mg);
            if (ret && (ret[0] == 'i' || ret[0] == 'I' || ret[0] == 'q' || ret[0] == 'Q')) {
                method_setImplementation(mg, (IMP)k70_get_int_zero);
                n++;
            }
            free(ret);
        }
    }
    if (setter) {
        Method ms = class_getInstanceMethod(cls, sel_registerName(setter));
        if (ms && method_getNumberOfArguments(ms) == 3) {
            char *ret = method_copyReturnType(ms);
            if (ret && ret[0] == 'v') {
                method_setImplementation(ms, (IMP)k70_set_int_zero);
                n++;
            }
            free(ret);
        }
    }
    return n;
}

static unsigned k70_hook_empty_dict_pair(Class cls, const char *getter, const char *setter) {
    if (!cls) return 0;
    unsigned n = 0;
    if (getter) {
        Method mg = class_getInstanceMethod(cls, sel_registerName(getter));
        if (mg && method_getNumberOfArguments(mg) == 2) {
            char *ret = method_copyReturnType(mg);
            if (ret && ret[0] == '@') {
                method_setImplementation(mg, (IMP)k70_get_empty_dict);
                n++;
            }
            free(ret);
        }
    }
    if (setter) {
        Method ms = class_getInstanceMethod(cls, sel_registerName(setter));
        if (ms && method_getNumberOfArguments(ms) == 3) {
            char *ret = method_copyReturnType(ms);
            if (ret && ret[0] == 'v') {
                method_setImplementation(ms, (IMP)k70_set_empty_dict);
                n++;
            }
            free(ret);
        }
    }
    return n;
}

static unsigned k70_hook_empty_arr_pair(Class cls, const char *getter, const char *setter) {
    if (!cls) return 0;
    unsigned n = 0;
    if (getter) {
        Method mg = class_getInstanceMethod(cls, sel_registerName(getter));
        if (mg && method_getNumberOfArguments(mg) == 2) {
            char *ret = method_copyReturnType(mg);
            if (ret && ret[0] == '@') {
                method_setImplementation(mg, (IMP)k70_get_empty_array);
                n++;
            }
            free(ret);
        }
    }
    if (setter) {
        Method ms = class_getInstanceMethod(cls, sel_registerName(setter));
        if (ms && method_getNumberOfArguments(ms) == 3) {
            char *ret = method_copyReturnType(ms);
            if (ret && ret[0] == 'v') {
                method_setImplementation(ms, (IMP)k70_set_empty_array);
                n++;
            }
            free(ret);
        }
    }
    return n;
}

static void k70_install_cam17_cmcapture_hooks(void) {
    if (__atomic_load_n(&gK70Cam17Hooked, __ATOMIC_ACQUIRE)) return;
    Class vfmtCls = objc_getClass("FigCaptureSourceVideoFormat");
    if (!vfmtCls) return;
    int exp = 0;
    if (!__atomic_compare_exchange_n(&gK70Cam17Hooked, &exp, 1, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return;

    unsigned hooked = 0;

    /* 1. Force 8-bit SDR on FigCaptureSourceFormat / FigCaptureSourceVideoFormat pixelFormatOverride
     *    (stops V57 AVCaptureSession.plist Variants from selecting x420 10-bit HDR Video!). */
    SEL ovSel = sel_registerName("initWithFigCaptureStreamFormatDictionary:pixelFormatOverride:");
    Class baseFmtCls = objc_getClass("FigCaptureSourceFormat");
    if (baseFmtCls) {
        Method mb = class_getInstanceMethod(baseFmtCls, ovSel);
        if (mb && method_getNumberOfArguments(mb) == 4) {
            gK70OrigFmtInitOverride = method_getImplementation(mb);
            method_setImplementation(mb, (IMP)k70_fmt_init_override);
            hooked++;
        }
    }
    Method mv = class_getInstanceMethod(vfmtCls, ovSel);
    if (mv && method_getNumberOfArguments(mv) == 4 &&
        (!baseFmtCls || mv != class_getInstanceMethod(baseFmtCls, ovSel))) {
        gK70OrigVideoFmtInitOverride = method_getImplementation(mv);
        method_setImplementation(mv, (IMP)k70_videofmt_init_override);
        hooked++;
    }

    /* 2. Cap previewDimensions & _finalPreviewOutputDimensions <= 1920x1080 (keeps StillImage full-res!). */
    Method mPrev = class_getInstanceMethod(vfmtCls, sel_registerName("previewDimensions"));
    if (mPrev && method_getNumberOfArguments(mPrev) == 2) {
        char *ret = method_copyReturnType(mPrev);
        if (ret && ret[0] == '{') {
            gK70OrigPreviewDims = method_getImplementation(mPrev);
            method_setImplementation(mPrev, (IMP)k70_fmt_preview_dims);
            hooked++;
        }
        free(ret);
    }
    Class mscsnCls = objc_getClass("BWMultiStreamCameraSourceNode");
    if (mscsnCls) {
        Method mFin = class_getInstanceMethod(mscsnCls, sel_registerName("_finalPreviewOutputDimensions"));
        if (mFin && method_getNumberOfArguments(mFin) == 2) {
            char *ret = method_copyReturnType(mFin);
            if (ret && ret[0] == '{') {
                gK70OrigFinalPreviewDims = method_getImplementation(mFin);
                method_setImplementation(mFin, (IMP)k70_mscsn_final_preview_dims);
                hooked++;
            }
            free(ret);
        }
    }

    /* 3. Disable 10-bit packed StillImage + iOS 27 LearnedFusion/LearnedNR/SmartStyle/TextureStyle
     *    capability flags on FigCaptureSourceVideoFormat. */
    const char *vfmtNoBools[] = {
        "usesPacked10BitFirmwareStillImageOutputPixelFormat",
        "isSmartStyleRenderingSupported",
        "isApplyStandardSmartStyleForStillsWhenNoStyleRequestedSupported",
        "isTextureStyleSupported",
        "isTextureStyleBaseLookSupported",
        "isLearnedFusionSupported",
        "isLearnedFusionEnhancedResolutionSupported",
        "isLearnedFusionUltraHighResolutionSupported",
        "isLearnedNRSupported",
        "isLearnedHRNRSupported",
        "isSpatialOverCaptureSupported",
    };
    for (size_t i = 0; i < sizeof(vfmtNoBools) / sizeof(vfmtNoBools[0]); i++) {
        hooked += k70_hook_bool_pair(vfmtCls, vfmtNoBools[i], NULL);
    }

    /* 4. Disable 10-bit StillImage, uncalibrated CameraIntrinsicMatrixDelivery (stops per-frame
     *    lensCoefficientsValid -12780 storm!), and SmartStyle/LTM/WeightSegmentMap on preview
     *    in BWMultiStreamCameraSourceNodeConfiguration. */
    Class mscCfg = objc_getClass("BWMultiStreamCameraSourceNodeConfiguration");
    if (mscCfg) {
        hooked += k70_hook_bool_pair(mscCfg, "stillImageOutputRequires10BitPixelFormat", "setStillImageOutputRequires10BitPixelFormat:");
        hooked += k70_hook_bool_pair(mscCfg, "cameraIntrinsicMatrixDeliveryOnPreviewOutputEnabled", "setCameraIntrinsicMatrixDeliveryOnPreviewOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "cameraIntrinsicMatrixDeliveryOnVideoCaptureOutputEnabled", "setCameraIntrinsicMatrixDeliveryOnVideoCaptureOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "originalCameraIntrinsicMatrixDeliveryOnPreviewOutputEnabled", "setOriginalCameraIntrinsicMatrixDeliveryOnPreviewOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "originalCameraIntrinsicMatrixDeliveryOnVideoCaptureOutputEnabled", "setOriginalCameraIntrinsicMatrixDeliveryOnVideoCaptureOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "originalCameraIntrinsicMatrixDeliveryOnStillImageOutputEnabled", "setOriginalCameraIntrinsicMatrixDeliveryOnStillImageOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "originalCameraIntrinsicMatrixDeliveryOnDepthOutputEnabled", "setOriginalCameraIntrinsicMatrixDeliveryOnDepthOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "smartStyleOnPreviewOutputEnabled", "setSmartStyleOnPreviewOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "smartStyleOnSecondaryPreviewOutputEnabled", "setSmartStyleOnSecondaryPreviewOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "smartStyleOnVideoCaptureOutputEnabled", "setSmartStyleOnVideoCaptureOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "smartStyleOnSecondaryVideoCaptureOutputEnabled", "setSmartStyleOnSecondaryVideoCaptureOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "weightSegmentMapOnPreviewOutputEnabled", "setWeightSegmentMapOnPreviewOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "weightSegmentMapOnVideoCaptureOutputEnabled", "setWeightSegmentMapOnVideoCaptureOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "ltmThumbnailOnPreviewOutputEnabled", "setLtmThumbnailOnPreviewOutputEnabled:");
        hooked += k70_hook_bool_pair(mscCfg, "ltmThumbnailOnVideoCaptureOutputEnabled", "setLtmThumbnailOnVideoCaptureOutputEnabled:");
    }

    /* 5. Disable iOS 27 int/dict/array LearnedFusionMode/LearnedNRMode/SWFR/SmartStyle/TextureStyle
     *    on BWNRFProcessorControllerConfiguration & BWPhotonicEngineNodeConfiguration (eliminates
     *    NRFV4 warpFrameWithBlendingWeight -73465, RegDenseV4, LearnedFusionProcessor, StyleEngine,
     *    and >150 MiB FigMetalAllocator heap bloat!). */
    Class nrfCfg = objc_getClass("BWNRFProcessorControllerConfiguration");
    if (nrfCfg) {
        hooked += k70_hook_int_zero_pair(nrfCfg, "learnedFusionMode", "setLearnedFusionMode:");
        hooked += k70_hook_int_zero_pair(nrfCfg, "learnedNRMode", "setLearnedNRMode:");
        hooked += k70_hook_int_zero_pair(nrfCfg, "semanticRenderingVersion", "setSemanticRenderingVersion:");
        hooked += k70_hook_int_zero_pair(nrfCfg, "greenGhostMitigationVersion", "setGreenGhostMitigationVersion:");
        hooked += k70_hook_bool_pair(nrfCfg, "learnedNRUsingNRFEnabled", "setLearnedNRUsingNRFEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "deepFusionEnabled", "setDeepFusionEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "adaptiveFusionEnabled", "setAdaptiveFusionEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "unifiedBracketingFusionEnabled", "setUnifiedBracketingFusionEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "lowLightFusionEnabled", "setLowLightFusionEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "rawNightModeEnabled", "setRawNightModeEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "swfrEnabled", "setSwfrEnabled:");
        hooked += k70_hook_bool_pair(nrfCfg, "depthDataDeliveryEnabled", "setDepthDataDeliveryEnabled:");
    }
    Class peCfg = objc_getClass("BWPhotonicEngineNodeConfiguration");
    if (peCfg) {
        hooked += k70_hook_empty_dict_pair(peCfg, "learnedFusionModeByPortType", "setLearnedFusionModeByPortType:");
        hooked += k70_hook_int_zero_pair(peCfg, "learnedNRMode", "setLearnedNRMode:");
        hooked += k70_hook_int_zero_pair(peCfg, "smartStyleRenderingVersion", "setSmartStyleRenderingVersion:");
        hooked += k70_hook_int_zero_pair(peCfg, "textureStyleRenderingVersion", "setTextureStyleRenderingVersion:");
        hooked += k70_hook_int_zero_pair(peCfg, "swfrVersion", "setSwfrVersion:");
        hooked += k70_hook_int_zero_pair(peCfg, "semanticRenderingVersion", "setSemanticRenderingVersion:");
        hooked += k70_hook_int_zero_pair(peCfg, "semanticDevelopmentVersion", "setSemanticDevelopmentVersion:");
        hooked += k70_hook_int_zero_pair(peCfg, "deepZoomMode", "setDeepZoomMode:");
        hooked += k70_hook_int_zero_pair(peCfg, "deepZoomVersion", "setDeepZoomVersion:");
        hooked += k70_hook_int_zero_pair(peCfg, "personSemanticsVersion", "setPersonSemanticsVersion:");
        hooked += k70_hook_empty_arr_pair(peCfg, "portTypesWithDeepFusionEnabled", "setPortTypesWithDeepFusionEnabled:");
        hooked += k70_hook_empty_arr_pair(peCfg, "portTypesWithRawNightModeEnabled", "setPortTypesWithRawNightModeEnabled:");
        hooked += k70_hook_empty_arr_pair(peCfg, "portTypesWithTextureStyleBaseLookEnabled", "setPortTypesWithTextureStyleBaseLookEnabled:");
        hooked += k70_hook_empty_arr_pair(peCfg, "portTypesWithDepthSegmentationPortraitParameters", "setPortTypesWithDepthSegmentationPortraitParameters:");
        hooked += k70_hook_bool_pair(peCfg, "smartStyleRenderingEnabled", "setSmartStyleRenderingEnabled:");
        hooked += k70_hook_bool_pair(peCfg, "smartStyleReversibilityEnabled", "setSmartStyleReversibilityEnabled:");
        hooked += k70_hook_bool_pair(peCfg, "semanticStyleRenderingEnabled", "setSemanticStyleRenderingEnabled:");
        hooked += k70_hook_bool_pair(peCfg, "textureStyleBaseLookEnabled", "setTextureStyleBaseLookEnabled:");
        hooked += k70_hook_bool_pair(peCfg, "textureStyleCreativeEffectsEnabled", "setTextureStyleCreativeEffectsEnabled:");
        hooked += k70_hook_bool_pair(peCfg, "textureStyleFSINCMasksRequired", "setTextureStyleFSINCMasksRequired:");
        hooked += k70_hook_bool_pair(peCfg, "personalPhotographerEnabled", "setPersonalPhotographerEnabled:");
        hooked += k70_hook_bool_pair(peCfg, "generateInferencesForSemanticProcessingIfNeeded", "setGenerateInferencesForSemanticProcessingIfNeeded:");
        hooked += k70_hook_bool_pair(peCfg, "deepFusionSyntheticsInNRSupportEnabled", "setDeepFusionSyntheticsInNRSupportEnabled:");
    }

    /* 6. Fast-fail BWE5InferenceProvider on non-ANE hardware (-31710 immediately instead of
     *    burning 1.2s in AppleNeuralEngine/Espresso during every graph start!). */
    Class e5Cls = objc_getClass("BWE5InferenceProvider");
    if (e5Cls) {
        Method m1 = class_getInstanceMethod(e5Cls, sel_registerName("_prepareWithSharedANEMemoryProvider:"));
        if (m1 && method_getNumberOfArguments(m1) == 3) {
            method_setImplementation(m1, (IMP)k70_e5_fast_fail_ane);
            hooked++;
        }
        Method m2 = class_getInstanceMethod(e5Cls, sel_registerName("prepareForExecutionWithSharedANEMemoryProvider:"));
        if (m2 && method_getNumberOfArguments(m2) == 3) {
            method_setImplementation(m2, (IMP)k70_e5_fast_fail_ane);
            hooked++;
        }
        Method m3 = class_getInstanceMethod(e5Cls, sel_registerName("prepareForExecution"));
        if (m3 && method_getNumberOfArguments(m3) == 2) {
            method_setImplementation(m3, (IMP)k70_e5_fast_fail_ane0);
            hooked++;
        }
    }

    /* 7. Track BWStillImageCoordinatorNode initiate/commit/capture settings & recover real
     *    requestedSettings in _currentStillImageSettings if CTM timing clears it early. */
    Class coordCls = objc_getClass("BWStillImageCoordinatorNode");
    if (coordCls) {
        Method mInit = class_getInstanceMethod(coordCls, sel_registerName("initiateStillImageCaptureNowWithSettings:"));
        if (mInit && method_getNumberOfArguments(mInit) == 3) {
            gK70OrigCoordInitiate = method_getImplementation(mInit);
            method_setImplementation(mInit, (IMP)k70_coord_initiate_still);
            hooked++;
        }
        Method mCom = class_getInstanceMethod(coordCls, sel_registerName("commitStillImageMomentCaptureWithSettings:"));
        if (mCom && method_getNumberOfArguments(mCom) == 3) {
            gK70OrigCoordCommit = method_getImplementation(mCom);
            method_setImplementation(mCom, (IMP)k70_coord_commit_moment);
            hooked++;
        }
        Method mCap = class_getInstanceMethod(coordCls, sel_registerName("captureStillImageNowWithSettings:"));
        if (mCap && method_getNumberOfArguments(mCap) == 3) {
            gK70OrigCoordCapture = method_getImplementation(mCap);
            method_setImplementation(mCap, (IMP)k70_coord_capture_still);
            hooked++;
        }
        Method mCur = class_getInstanceMethod(coordCls, sel_registerName("_currentStillImageSettings"));
        if (mCur && method_getNumberOfArguments(mCur) == 2) {
            gK70OrigCoordCurrentSettings = method_getImplementation(mCur);
            method_setImplementation(mCur, (IMP)k70_coord_current_still_settings);
            hooked++;
        }
    }

    fuxi_cam_log("cam17 CMCapture hooks active (hooked=%u: sdrOv+prevCap+8bitStill+nrfOff+e5Fast+coordStill)", hooked);
}
'''

    rep(
        '__attribute__((constructor)) static void k70_cam14_early_ctor(void) {\n'
        '    k70_install_cam14_cmcapture_hooks();\n'
        '    k70_install_cam15_cmcapture_hooks();\n'
        '}',
        cam17_hooks + '\n'
        '__attribute__((constructor)) static void k70_cam14_early_ctor(void) {\n'
        '    k70_install_cam14_cmcapture_hooks();\n'
        '    k70_install_cam15_cmcapture_hooks();\n'
        '    k70_install_cam17_cmcapture_hooks();\n'
        '}',
        'install cam17 hooks in early ctor',
    )

    rep(
        '    k70_install_cam14_cmcapture_hooks();\n'
        '    k70_install_cam15_cmcapture_hooks();\n'
        '    k70_install_dynamic_prewarm_and_remix_hooks();\n'
        '    fuxi_cam_log("Prewarm OOM guard installed',
        '    k70_install_cam14_cmcapture_hooks();\n'
        '    k70_install_cam15_cmcapture_hooks();\n'
        '    k70_install_cam17_cmcapture_hooks();\n'
        '    k70_install_dynamic_prewarm_and_remix_hooks();\n'
        '    fuxi_cam_log("Prewarm OOM guard installed',
        'install cam17 hooks in prewarm_base',
    )

    # Also call k70_install_cam17_cmcapture_hooks inside k70_ci_dyld_image_added
    rep(
        '    k70_install_cam14_cmcapture_hooks();\n'
        '    k70_install_cam15_cmcapture_hooks();\n'
        '    k70_install_dynamic_prewarm_and_remix_hooks();\n'
        '}',
        '    k70_install_cam14_cmcapture_hooks();\n'
        '    k70_install_cam15_cmcapture_hooks();\n'
        '    k70_install_cam17_cmcapture_hooks();\n'
        '    k70_install_dynamic_prewarm_and_remix_hooks();\n'
        '}',
        'install cam17 hooks in dyld_image_added',
    )

    # Also record active settingsID inside k70_dev_capture_still_observer!
    rep(
        '    fuxi_cam_log("BWFigVideoCaptureDevice captureStillImageNow type=%d flags=0x%llx",\n'
        '                 capType, (unsigned long long)capFlags);',
        '    int64_t capSid = 0;\n'
        '    if (capSettings) {\n'
        '        SEL sSel = sel_registerName("settingsID");\n'
        '        if ([capSettings respondsToSelector:sSel]) {\n'
        '            capSid = ((int64_t (*)(id, SEL))objc_msgSend)(capSettings, sSel);\n'
        '        }\n'
        '    }\n'
        '    k70_still_cache_record(settings, capSid);\n'
        '    fuxi_cam_log("BWFigVideoCaptureDevice captureStillImageNow sid=%lld type=%d flags=0x%llx",\n'
        '                 (long long)capSid, capType, (unsigned long long)capFlags);',
        'record active settingsID in captureStillImageNow observer',
    )

    # 12. Update version banner to v15-cam17-full-fix
    rep('BWGraph commitConfig v14-real-fps-fresh-still ACTIVE',
        'BWGraph commitConfig v15-cam17-full-fix ACTIVE', 'banner1')
    rep('OK#%u (v14-real-fps-fresh-still, fmt=%u com=%u)',
        'OK#%u (v15-cam17-full-fix, fmt=%u com=%u)', 'banner2')
    return out


def main():
    d2_cache = Path('/Volumes/data2/dev/K70-iOS27-build-cache-20261217')
    assert os.path.ismount('/Volumes/data2') and shutil.disk_usage('/Volumes/data2/dev').free > 20 << 30
    sdk = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()

    # 0. Verify prebuilt cam14 NativeAdrenoMetal.bundle (per-NBCommandBuffer planar IOSurfaceUseCount fix)
    metal_dir = d2_cache / 'adreno-plugin-cam14'
    metal_bundle = metal_dir / 'NativeAdrenoMetal.bundle'
    metal_trust = json.loads((metal_dir / 'trust.json').read_text())
    assert metal_trust.get('cam14_planar_usecount_fix') is True
    assert sha256_file(metal_bundle / 'NativeAdrenoMetal') == metal_trust['executable_sha256']
    assert sha256_file(metal_bundle / 'libvulkan_freedreno.dylib') == metal_trust['turnip_sha256']
    os.chmod(metal_bundle / 'NativeAdrenoMetal', 0o755)
    os.chmod(metal_bundle / 'libvulkan_freedreno.dylib', 0o755)
    subprocess.run(['codesign', '--verify', '--strict', str(metal_bundle)], check=True)
    print(f"VERIFIED patched NativeAdrenoMetal.bundle cdhash={metal_trust['cdhash']}", flush=True)

    # 1. Build real-frame-only ISP.mediacapture v15 on /Volumes/data2
    cam_dir = d2_cache / 'camhal-1700'
    if cam_dir.exists():
        shutil.rmtree(cam_dir)
    mc_dir = cam_dir / 'MediaCapture'
    mc_dir.mkdir(parents=True)
    src_in = ROOT / 'src/UniXNU-fuxi/camera/FuxiIspCapture.m'
    patched = patch_source_v15(src_in.read_text())
    dylib = mc_dir / 'ISP.mediacapture'
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / 'K70IspCaptureV15.m'
        p.write_text(patched)
        subprocess.run([
            'xcrun', 'clang', '-target', 'arm64e-apple-ios27.0', '-isysroot', sdk,
            '-I', str(D), '-I', str(ROOT / 'ports/vermeer-v57ap-full/camera'),
            '-O2', '-g0', '-fobjc-arc', '-fvisibility=hidden',
            '-Wall', '-Wextra', '-Wno-unused-function', '-Wno-unused-variable',
            '-dynamiclib', '-install_name', '/System/Library/MediaCapture/ISP.mediacapture',
            '-framework', 'Foundation', '-framework', 'CoreFoundation',
            '-framework', 'CoreMedia', '-framework', 'CoreVideo', '-framework', 'IOKit',
            str(p), '-o', str(dylib),
        ], check=True)
    exports = subprocess.check_output(['nm', '-gU', str(dylib)], text=True)
    assert ' _ISPCaptureDeviceCreate' in exports
    blob = dylib.read_bytes()
    for need in (
        b'K70CameraLive-REAL-ONLY',
        b'BWGraph commitConfig v15-cam17-full-fix ACTIVE',
        b'cam15 CMCapture hooks active',
        b'cam17 CMCapture hooks active',
        b'START FAILED slot=%u hw=0',
        b'BWStillImageCoordinatorNode recovered real requestedSettings',
        b'BWMultiStreamCameraSourceNode cap preview %dx%d -> %dx%d',
        b'BWPhotonicEngineNode passthrough emit',
        b'BWPhotoEncoderNode renderSampleBuffer',
        b'BWAudioSourceNode clamp audioCaptureMode',
        b'BWMemoryPool clamp async#%u raw=%llu->%llu',
        b'cadence#%llu gen=%llu fps30=%.1f newFps=%.1f new=%u dup=%u seq=%llu',
        b'still-capture seq=%llu isNew=%u waitMs=%u digest=0x%08x',
        b'PreferredPreviewWidth',
        b'PreferredPreviewHeight',
        b'ValidBufferRect',
        b'TotalSensorCropRect',
    ):
        assert need in blob, f'missing expected marker {need}'
    for bad in (
        b'FuxiCameraFill', b'Front-WHITE', b'Back-BLUE', b'fuxi_camera_fill_',
        b'stillImageNoiseReductionAndFusionSchemeForPortType:sensorIDString:',
        b'BWGNRNode',
    ):
        assert bad not in blob, f'forbidden string in binary: {bad}'
    subprocess.run(['codesign', '--force', '--sign', '-', '--pagesize', '4096',
                    '--identifier', BUNDLE_ID, str(dylib)], check=True)
    subprocess.run(['codesign', '--verify', '--strict', str(dylib)], check=True)
    info = subprocess.run(['codesign', '-dvvv', str(dylib)], capture_output=True, text=True, check=True)
    cam_cdhash = re.search(r'^CDHash=([0-9a-f]{40})$', info.stderr, re.M).group(1)
    cam_sha = sha256_file(dylib)
    (cam_dir / 'report.json').write_text(json.dumps({
        'bundle_id': BUNDLE_ID,
        'target': 'ios27',
        'version': 'v15-cam17-full-fix',
        'real_frame_only': True,
        'hw_start_fail_rollback': True,
        'lock_free_demosaic_v7': True,
        'multi_stripe_raw10_check': True,
        'preview_dim_cap_1920x1080': True,
        'still_8bit_420f_and_settings_recovery': True,
        'sdr_8bit_video_override_fix': True,
        'nrf_learned_smartstyle_e5_off': True,
        'per_stream_gen_cadence': True,
        'cdhash': cam_cdhash,
        'sha256': cam_sha,
        'size': dylib.stat().st_size,
        'directories': {'camera/MediaCapture': 'MediaCapture'},
    }, indent=2) + '\n')
    print(f'BUILT ISP.mediacapture v15 ({dylib.stat().st_size} B, cdhash={cam_cdhash}, sha256={cam_sha[:12]})', flush=True)

    # 2. Reuse verified Apple ID runtime (appleid-1000) & UniXNUAppSync 24A446 (appsync-1200)
    aid_dir = d2_cache / 'appleid-1000'
    appsync_dir = d2_cache / 'appsync-1200'
    as_rep = json.loads((appsync_dir / 'report.json').read_text())
    assert as_rep['target'] == 'ios27' and as_rep['build'] == '24A446'

    # 3. Build unified addon on /Volumes/data2
    F = ROOT / 'build/vermeer-v57ap/full-bringup'
    addon_phys = d2_cache / ('addon-' + TAG)
    if addon_phys.exists():
        shutil.rmtree(addon_phys)
    addon_phys.mkdir(mode=0o700)
    A = F / 'gpu-addon-work' / TAG
    if A.is_symlink():
        A.unlink()
    elif A.exists():
        raise SystemExit(f'Refusing to overwrite existing dir {A}')
    A.symlink_to(addon_phys, target_is_directory=True)

    W = A / 'wifi'
    shutil.copytree(F / 'gpu-addon-work/r2-20261216-1149-camlive1524/wifi', W)
    shutil.copy2(aid_dir / 'bin/fuxi-anisetted', W / 'bin/fuxi-anisetted')
    shutil.copy2(aid_dir / 'daemons/org.unixnu.fuxi.anisetted.plist', W / 'daemons/org.unixnu.fuxi.anisetted.plist')

    B = A / 'bt'
    shutil.copytree(F / 'm4-userspace/bt', B)
    shutil.copy2(aid_dir / 'lib/libFuxiAppleID.dylib', B / 'userland/lib/libFuxiAppleID.dylib')

    subprocess.run([
        sys.executable, '-B', str(ROOT / 'ports/vermeer-v57ap-full/scripts/build_k70_gpu_addon.py'),
        '--tag', TAG,
        '--wifi-dir', str(W),
        '--bt-dir', str(B),
        '--audio-dir', str(F / 'm5-userspace/audio'),
        '--bt-audio-plugin', str(F / 'os-assets/BTAudioHALPlugin.driver'),
        '--launchd-plist', str(F / 'os-assets/launchd.plist'),
        '--camera-dir', str(cam_dir),
        '--extra-dir', 'etc', str(aid_dir / 'etc'),
        '--akd-mobile-tmp',
    ], check=True)

    base_rep = json.loads((A / f'k70-{TAG}-addon.json').read_text())
    out_addon = A / f'k70-{TAG}.gpuaddon'
    out_trust = A / f'k70-{TAG}-owner.trustcache'
    unixnu_ro = ROOT / 'src/UniXNU'
    spec = importlib.util.spec_from_file_location('k70_build_boot_runtime', unixnu_ro / 'scripts/build-boot-runtime.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    old_metal_trust = json.loads((F / 'gpu-addon-work/r2-20261216-1044-c/UniXNU/build/adreno-metal-plugin27/trust.json').read_text())
    old_metal_cdhash = old_metal_trust['cdhash']

    with tempfile.TemporaryDirectory(prefix='k70-addon17-', dir=addon_phys) as td:
        tmp = Path(td)
        (tmp / 'trust-scratch').mkdir(parents=True, exist_ok=True)
        trust_bytes, _ = trust_bundle(tmp / 'trust-scratch')
        apple_trust = tmp / 'apple-static.trustcache'
        apple_trust.write_bytes(trust_bytes)

        extra_pairs = ['addons/NativeAdrenoMetal.bundle', str(metal_bundle)]
        for prefix, rel in as_rep['directories'].items():
            extra_pairs += [prefix, str(appsync_dir / rel)]
        cand_addon = tmp / 'gpuaddon-final.bin'
        subprocess.run([
            sys.executable, '-B', str(unixnu_ro / 'scripts/addon-add-dir.py'),
            str(out_addon), str(cand_addon), *extra_pairs,
        ], cwd=unixnu_ro, check=True)
        assert cand_addon.stat().st_size <= 64 * 1024 * 1024

        hashes = mod.addon_hashes(
            cand_addon, tmp / 'addon-verify',
            system_bundles=('BTAudioHALPlugin.driver',),
            system_executables=as_rep['system_executables'],
        )
        assert hashes
        cand_trust = tmp / 'owner-trust.bundle'
        subprocess.run([
            sys.executable, '-B', str(unixnu_ro / 'scripts/trust-append-module.py'),
            str(apple_trust), str(cand_trust), *hashes,
        ], cwd=unixnu_ro, check=True)
        shutil.copy2(cand_addon, out_addon)
        shutil.copy2(cand_trust, out_trust)

    bundle_entries = cam14.verify_addon_metal_bundle_modes(out_addon)
    assert bundle_entries['addons/NativeAdrenoMetal.bundle/NativeAdrenoMetal'][2] == metal_trust['executable_sha256']
    assert bundle_entries['addons/NativeAdrenoMetal.bundle/libvulkan_freedreno.dylib'][2] == metal_trust['turnip_sha256']

    hash_set = set(hashes)
    assert cam_cdhash in hash_set, 'ISP.mediacapture v15 CDHash missing'
    assert metal_trust['cdhash'] in hash_set, 'patched NativeAdrenoMetal CDHash missing'
    assert metal_trust['turnip_cdhash'] in hash_set, 'Turnip CDHash missing'
    assert old_metal_cdhash not in hash_set, 'stale NativeAdrenoMetal CDHash still present'
    for h in base_rep['cdhashes']:
        if h == old_metal_cdhash:
            continue
        assert h in hash_set, f'base CDHash {h} missing'
    for rel, meta in as_rep['files'].items():
        assert meta['cdhash'] in hash_set, f'AppSync {rel} CDHash missing'

    expected_relay = os.environ.get('K70_ABSINTHE_RELAY') or (aid_dir / 'etc/absinthe-relay.txt').read_text().strip()
    assert expected_relay, 'etc/absinthe-relay.txt is empty'
    cam4.verify_ngpuadd2_member(out_addon, 'etc/absinthe-relay.txt', expected_relay.encode())
    cam4.verify_ngpuadd2_member(out_addon, 'addons/NativeAdrenoMetal.bundle/NativeAdrenoMetal', b'k70-cam14-planar-usecount active')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'BWGraph commitConfig v15-cam17-full-fix ACTIVE')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'cam17 CMCapture hooks active')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'START FAILED slot=%u hw=0')
    cam4.verify_ngpuadd2_member(out_addon, 'appsync/lib/UniXNUAppSync.dylib', b'UniXNUAppSync')
    cam4.verify_ngpuadd2_member(out_addon, 'appsync/lib/libunixnu-ldid.dylib', b'unixnu_ldid_sign_bundle')

    rep = dict(
        tag=TAG,
        plugin_dir=str(metal_dir),
        native_metal_cam14=metal_trust,
        gpu_addon=str(out_addon.relative_to(ROOT)),
        gpu_addon_bytes=out_addon.stat().st_size,
        gpu_addon_sha256=sha256_file(out_addon),
        owner_trust=str(out_trust.relative_to(ROOT)),
        owner_trust_bytes=out_trust.stat().st_size,
        owner_trust_sha256=sha256_file(out_trust),
        cdhashes=hashes,
        include_vpu=True,
        appsync=as_rep,
    )
    (A / f'k70-{TAG}-addon.json').write_text(json.dumps(rep, indent=2) + '\n')
    print(f"DONE unified addon {TAG} bytes={rep['gpu_addon_bytes']} ({rep['gpu_addon_bytes']/(1024*1024):.2f} MiB) "
          f"addon_sha={rep['gpu_addon_sha256']} trust_sha={rep['owner_trust_sha256']} cdhashes={len(hashes)}", flush=True)


if __name__ == '__main__':
    main()
