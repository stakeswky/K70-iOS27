"""Build cam18 with bounded real-frame pools, hardware brightness control and the K70 landscape path."""
from cam18_isp import patch_source_v16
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
ABSINTHE_RELAY = os.environ.get('K70_ABSINTHE_RELAY', '127.0.0.1:16969')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def main(routes19=None,cam20=False,cam21=False,cam22=False,cam23=False):
    TAG = 'r2-20261216-1149-camlive1900' if routes19 else 'r2-20261216-1149-camlive1800'
    if cam20:
        assert routes19
        TAG = 'r2-20261216-1149-camlive2000'
    if cam21:
        assert cam20
        TAG = 'r2-20261216-1149-camlive2100'
    if cam22:
        assert cam21
        TAG = 'r2-20261216-1149-camlive2200'
    if cam23:
        assert cam22
        TAG = 'r2-20261216-1149-camlive2300'
    version = 'v20-cam23' if cam23 else 'v19-cam22' if cam22 else 'v18-cam21' if cam21 else 'v17-cam20' if cam20 else 'v16-cam18-bounded'
    graph_marker = f'BWGraph commitConfig {version} ACTIVE'.encode()
    d2_cache = Path('/Volumes/data2/dev/K70-iOS27-build-cache-20261217')
    assert os.path.ismount('/Volumes/data2') and shutil.disk_usage('/Volumes/data2/dev').free > 20 << 30
    sdk = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()

    # 0. Verify prebuilt cam14 NativeAdrenoMetal.bundle (per-NBCommandBuffer planar IOSurfaceUseCount fix)
    metal_dir = d2_cache / ('adreno-plugin-cam23' if cam23 else 'adreno-plugin-cam21' if cam21 else 'adreno-plugin-cam20' if cam20 else 'adreno-plugin-cam18')
    metal_bundle = metal_dir / 'NativeAdrenoMetal.bundle'
    metal_trust = json.loads((metal_dir / 'trust.json').read_text())
    assert metal_trust['cam18_panel'] and metal_trust['cam18_portrait_plane']
    assert metal_trust.get('cam14_planar_usecount_fix') is True
    assert sha256_file(metal_bundle / 'NativeAdrenoMetal') == metal_trust['executable_sha256']
    assert sha256_file(metal_bundle / 'libvulkan_freedreno.dylib') == metal_trust['turnip_sha256']
    os.chmod(metal_bundle / 'NativeAdrenoMetal', 0o755)
    os.chmod(metal_bundle / 'libvulkan_freedreno.dylib', 0o755)
    subprocess.run(['codesign', '--verify', '--strict', str(metal_bundle)], check=True)
    print(f"VERIFIED patched NativeAdrenoMetal.bundle cdhash={metal_trust['cdhash']}", flush=True)

    # 1. Build real-frame-only ISP.mediacapture v16 on /Volumes/data2
    cam_dir = d2_cache / ('camhal-2300' if cam23 else 'camhal-2200' if cam22 else 'camhal-2100' if cam21 else 'camhal-2000' if cam20 else 'camhal-1900' if routes19 else 'camhal-1800')
    if cam_dir.exists():
        shutil.rmtree(cam_dir)
    mc_dir = cam_dir / 'MediaCapture'
    mc_dir.mkdir(parents=True)
    src_in = ROOT / 'src/UniXNU-fuxi/camera/FuxiIspCapture.m'
    from cam20_isp import patch_source_v17
    if cam21:
        from cam21_isp import patch_source_v18
    if cam22:
        from cam22_isp import patch_source_v19
    if cam23:
        from cam23_isp import patch_source_v20
        assert metal_trust['cam23_preference_refresh']
    patched = (patch_source_v20 if cam23 else patch_source_v19 if cam22 else patch_source_v18 if cam21 else patch_source_v17 if cam20 else patch_source_v16)(src_in.read_text())
    dylib = mc_dir / 'ISP.mediacapture'
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / 'K70IspCaptureV16.m'
        p.write_text(patched)
        subprocess.run([
            'xcrun', 'clang', '-target', 'arm64e-apple-ios27.0', '-isysroot', sdk,
            '-I', str(D), '-I', str(ROOT / 'ports/vermeer-v57ap-full/camera'),
            '-O2', '-g0', '-fobjc-arc', '-fvisibility=hidden',
            '-Wall', '-Wextra', '-Wno-unused-function', '-Wno-unused-variable',
            '-dynamiclib', '-install_name', '/System/Library/MediaCapture/ISP.mediacapture',
            '-framework', 'Foundation', '-framework', 'CoreFoundation',
            '-framework', 'CoreMedia', '-framework', 'CoreVideo', '-framework', 'IOKit',
            *(['-framework','AVFoundation'] if cam20 else []),
            str(p), '-o', str(dylib),
        ], check=True)
    exports = subprocess.check_output(['nm', '-gU', str(dylib)], text=True)
    assert ' _ISPCaptureDeviceCreate' in exports
    blob = dylib.read_bytes()
    for need in (
        b'K70CameraLive-REAL-ONLY', b'cam18 pool=', b'cam18 tick=',
        graph_marker,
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
        'version': version,
        'real_frame_only': True,
        'hw_start_fail_rollback': True,
        'lock_free_demosaic_v7': True,
        'multi_stripe_raw10_check': True,
        'preview_dim_cap_1920x1080': not cam20,
        'movie_preview_720p': cam20,
        'still_8bit_420f_and_settings_recovery': True,
        'sdr_8bit_video_override_fix': True,
        'nrf_learned_smartstyle_e5_off': True,
        'per_stream_gen_cadence': True,
        'cdhash': cam_cdhash,
        'sha256': cam_sha,
        'size': dylib.stat().st_size,
        'directories': {'camera/MediaCapture': 'MediaCapture'},
    }, indent=2) + '\n')
    print(f'BUILT ISP.mediacapture {version} ({dylib.stat().st_size} B, cdhash={cam_cdhash}, sha256={cam_sha[:12]})', flush=True)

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
        '--audio-dir', str(routes19 or F / 'm5-userspace/audio'),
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

    with tempfile.TemporaryDirectory(prefix='k70-addon18-', dir=addon_phys) as td:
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
    assert cam_cdhash in hash_set, 'ISP.mediacapture v16 CDHash missing'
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
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', graph_marker)
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'cam17 CMCapture hooks active')
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'START FAILED slot=%u hw=0')
    cam4.verify_ngpuadd2_member(out_addon, 'appsync/lib/UniXNUAppSync.dylib', b'UniXNUAppSync')
    cam4.verify_ngpuadd2_member(out_addon, 'appsync/lib/libunixnu-ldid.dylib', b'unixnu_ldid_sign_bundle')

    for check in [b'k70-panel18',b'k70-rot18']:
        cam4.verify_ngpuadd2_member(out_addon, 'addons/NativeAdrenoMetal.bundle/NativeAdrenoMetal', check)
    cam4.verify_ngpuadd2_member(out_addon, 'camera/MediaCapture/ISP.mediacapture', b'cam18 pool=')
    if cam20:
        assert metal_trust['cam20_handle']
        cam4.verify_ngpuadd2_member(out_addon,'addons/NativeAdrenoMetal.bundle/NativeAdrenoMetal',b'k70-panel20')
        for marker in ([b'[k70-movie21]',b'[k70-still21]'] if cam21 else [b'[k70-movie20]']) + [b'[k70-lines20]']:
            cam4.verify_ngpuadd2_member(out_addon,'camera/MediaCapture/ISP.mediacapture',marker)
    if cam22:
        for marker in (b'[k70-pool22]', b'[k70-still22]', version.encode()):
            cam4.verify_ngpuadd2_member(out_addon,'camera/MediaCapture/ISP.mediacapture',marker)
    if cam23:
        cam4.verify_ngpuadd2_member(out_addon,'addons/NativeAdrenoMetal.bundle/NativeAdrenoMetal',b'k70-panel23')
        cam4.verify_ngpuadd2_member(out_addon,'camera/MediaCapture/ISP.mediacapture',b'[k70-still23]')
    route_cdhash = None
    if routes19:
        route_cdhash = json.loads((routes19/'report.json').read_text())['cdhash']
        assert route_cdhash in hash_set
        cam4.verify_ngpuadd2_member(out_addon, 'audio/ShengAudio.driver/ShengAudio', b'[k70-route19]')
    rep = dict(
        local_audio_cdhash=route_cdhash, tag=TAG, movie_preview_720p=cam20, capture_policy=version,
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
