"""Build unified production addon r2-20261216-1149-camlive1600 on /Volumes/data2:
- Reuses verified cam14 NativeAdrenoMetal.bundle (per-NBCommandBuffer planar IOSurfaceUseCount fix;
  zero -6689 freeze, Turnip untouched).
- Upgrades ISP.mediacapture to v14 atop verified v13 (cam15):
  1. Real-frame-only FPS accounting (REPAIR_PLAN.md §4):
     - Tracks unique kernel frame sequence numbers (`realSeq != prevSeq`) separately from
       reused `kIOReturnStillOpen` frames and logs `newFps=%.1f new=%u dup=%u seq=%llu`
       in every 30-frame `cadence#` report (eliminating any duplicate-frame FPS inflation).
  2. Fresh-frame StillImage burst guarantee:
     - When capturing `StillImage`, retries `k70_cam_with_real_frame_v7(..., requireNew=true)`
       briefly (up to 40 ms in 2 ms steps) before falling back to the latest staged real frame,
       ensuring rapid consecutive shutter presses save distinct physical frames (`still-capture
       seq=%llu isNew=%u waitMs=%u`).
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
import build_live120cam15_addon as cam15
from vermeer_payload import trust_bundle

BUNDLE_ID = hal.BUNDLE_ID
TAG = 'r2-20261216-1149-camlive1600'
ABSINTHE_RELAY = os.environ.get('K70_ABSINTHE_RELAY', '127.0.0.1:16969')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def patch_source_v14(src_text: str) -> str:
    out = cam15.patch_source_v13(src_text)

    def rep(old: str, new: str, label: str):
        nonlocal out
        c = out.count(old)
        assert c == 1, f'patch_source_v14 anchor mismatch ({c}) for {label}'
        out = out.replace(old, new, 1)

    # 1. Track last delivered sequence & freshness for real-frame-only FPS accounting.
    rep(
        '#include "K70CameraClientV6.h"\n'
        'static void k70_clear_int_ivar(id obj, const char *ivarName, int newVal);\n',
        '#include "K70CameraClientV6.h"\n'
        '#include <unistd.h>\n'
        'static uint64_t gK70LastDeliveredSeq = 0;\n'
        'static bool gK70LastDeliveredIsNew = false;\n'
        'static void k70_clear_int_ivar(id obj, const char *ivarName, int newVal);\n',
        'v14 delivered seq globals',
    )

    # 2. Upgrade to k70_cam_with_real_frame_v7 with fresh-frame retry for StillImage captures.
    rep(
        '    const bool isStillOut = (outputID && [outputID isEqualToString:@"StillImage"]);\n'
        '    if (!k70_cam_with_real_frame_v6(st->isFront, false, !isStillOut, curZoom, curK1, curK2, &realSeq, &realCrc, &realSof, k70_render_into_pb, &rctx) || !rctx.pb) {',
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
        'k70_cam_with_real_frame_v7 + StillImage fresh retry',
    )

    # 3. Real-frame-only FPS cadence accounting (deduplicated by unique sensor sequence).
    rep(
        '                static int64_t sFpsWinStartUs = 0, sLastFrameUs = 0, sMaxGapUs = 0;\n'
        '                static uint32_t sFpsWinCnt = 0;\n'
        '                if (!stillOnly) {\n'
        '                    int64_t nowUs = k70_now_us();\n'
        '                    if (sFpsWinStartUs == 0 || n == 1) {\n'
        '                        sFpsWinStartUs = nowUs; sLastFrameUs = nowUs; sMaxGapUs = 0; sFpsWinCnt = 0;\n'
        '                    } else {\n'
        '                        int64_t gap = nowUs - sLastFrameUs;\n'
        '                        if (gap > sMaxGapUs) sMaxGapUs = gap;\n'
        '                        sLastFrameUs = nowUs;\n'
        '                        sFpsWinCnt++;\n'
        '                        if (sFpsWinCnt >= 30u) {\n'
        '                            int64_t span = nowUs - sFpsWinStartUs;\n'
        '                            double fps30 = (span > 0) ? ((double)sFpsWinCnt * 1000000.0 / (double)span) : 0.0;\n'
        '                            double avgMs = (double)span / ((double)sFpsWinCnt * 1000.0);\n'
        '                            fuxi_cam_log("stream(%s) cadence#%llu fps30=%.1f avgMs=%.1f maxMs=%.1f deliverUs=%lld",\n'
        '                                         st->isFront ? "Front-OV16A1Q" : "Back-IMX355",\n'
        '                                         (unsigned long long)n, fps30, avgMs,\n'
        '                                         (double)sMaxGapUs / 1000.0, (long long)deliverUs);\n'
        '                            sFpsWinStartUs = nowUs; sMaxGapUs = 0; sFpsWinCnt = 0;\n'
        '                        }\n'
        '                    }\n'
        '                }',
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
        'v14 real-frame-only FPS cadence log',
    )

    # 4. Update version banner to v14-real-fps-fresh-still
    rep('BWGraph commitConfig v13-fast-shutter-video ACTIVE',
        'BWGraph commitConfig v14-real-fps-fresh-still ACTIVE', 'banner1')
    rep('OK#%u (v13-fast-shutter-video, fmt=%u com=%u)',
        'OK#%u (v14-real-fps-fresh-still, fmt=%u com=%u)', 'banner2')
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

    # 1. Build real-frame-only ISP.mediacapture v14 on /Volumes/data2
    cam_dir = d2_cache / 'camhal-1600'
    if cam_dir.exists():
        shutil.rmtree(cam_dir)
    mc_dir = cam_dir / 'MediaCapture'
    mc_dir.mkdir(parents=True)
    src_in = ROOT / 'src/UniXNU-fuxi/camera/FuxiIspCapture.m'
    patched = patch_source_v14(src_in.read_text())
    dylib = mc_dir / 'ISP.mediacapture'
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / 'K70IspCaptureV14.m'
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
        b'BWGraph commitConfig v14-real-fps-fresh-still ACTIVE',
        b'cam15 CMCapture hooks active',
        b'BWPhotonicEngineNode passthrough emit',
        b'BWPhotoEncoderNode renderSampleBuffer',
        b'BWAudioSourceNode clamp audioCaptureMode',
        b'BWMemoryPool clamp async#%u raw=%llu->%llu',
        b'cadence#%llu fps30=%.1f newFps=%.1f new=%u dup=%u seq=%llu',
        b'still-capture seq=%llu isNew=%u waitMs=%u',
        b'prepareToCaptureStillImageNow completion FIRED!',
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
        'version': 'v14-real-fps-fresh-still',
        'real_frame_only': True,
        'real_fps_dedup_accounting': True,
        'still_fresh_frame_retry_ms': 40,
        'native_scheme5_preview': True,
        'valid_buffer_rect_pixels': True,
        'demosaic_v6_workstealing_quad_preview': True,
        'bwmemorypool_48mb_mb_units_fix': True,
        'photonic_engine_single_frame_passthrough': True,
        'sdr_8bit_video_and_mono_audio_clamp': True,
        'cdhash': cam_cdhash,
        'sha256': cam_sha,
        'size': dylib.stat().st_size,
        'directories': {'camera/MediaCapture': 'MediaCapture'},
    }, indent=2) + '\n')
    print(f'BUILT ISP.mediacapture v14 ({dylib.stat().st_size} B, cdhash={cam_cdhash}, sha256={cam_sha[:12]})', flush=True)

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

    with tempfile.TemporaryDirectory(prefix='k70-addon16-', dir=addon_phys) as td:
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
    assert cam_cdhash in hash_set, 'ISP.mediacapture v14 CDHash missing'
    assert metal_trust['cdhash'] in hash_set, 'patched NativeAdrenoMetal CDHash missing'
    assert metal_trust['turnip_cdhash'] in hash_set, 'Turnip CDHash missing'
    assert old_metal_cdhash not in hash_set, 'stale NativeAdrenoMetal CDHash still present'
    for h in base_rep['cdhashes']:
        if h == old_metal_cdhash:
            continue
        assert h in hash_set, f'base CDHash {h} missing'
    for rel, meta in as_rep['files'].items():
        assert meta['cdhash'] in hash_set, f'AppSync {rel} CDHash missing'

    cam4.verify_ngpuadd2_member(out_addon, 'etc/absinthe-relay.txt', ABSINTHE_RELAY.encode())
    cam4.verify_ngpuadd2_member(out_addon, 'addons/NativeAdrenoMetal.bundle/NativeAdrenoMetal', b'k70-cam14-planar-usecount active')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'BWGraph commitConfig v14-real-fps-fresh-still ACTIVE')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'cadence#%llu fps30=%.1f newFps=%.1f')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'still-capture seq=%llu isNew=%u waitMs=%u')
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
