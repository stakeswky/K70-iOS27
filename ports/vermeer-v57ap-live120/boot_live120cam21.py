"""Use the previously verified K70 temporary RAM boot workflow for cam21."""
import os, sys
from pathlib import Path

os.umask(0o077)
D = Path(__file__).resolve().parent
ROOT = D.parents[1]
WORK = Path(os.environ.get('K70_LIVE120_WORK_DIR', str(ROOT / 'reports/camera-20261216-2318'))).resolve()
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(D))
import k70_round2_trial as t
import temporary as p
p.B = WORK
from k70_round2_trial import BASELINE_PATH, output, load, sha
from k70_diag_policy import needs_health

cam23 = globals().get('K70_CAM23', False)
cam22 = cam23 or globals().get('K70_CAM22', False)
role = 'live120cam22' if cam22 else 'live120cam21diag' if globals().get('K70_DIAGNOSTIC_SNAPSHOT', False) else 'live120cam21'
if cam23:
    role = 'live120cam23'
diag = needs_health(role)
previous_role = 'live120cam22' if cam23 else 'live120cam21' if diag else 'live120cam20-pairlab-0015'
prev_tg = 'camera-20261216-2318-' + previous_role
tg = 'camera-20261216-2318-' + role
assert __debug__
assert (WORK / f'build-{role}.exit').read_text().strip() == 'EXIT:0'
assert '接受 R2 风险' in (WORK / 'owner-live120-2224.txt').read_text()
pf = load(WORK / f'{role}-proof.json')
spec = load(ROOT / pf['report'])
if diag:
    base = load(WORK / f'{previous_role}-proof.json')
    assert pf['diagnostic_snapshot'] == 'K70HealthV1'
    assert all(pf[k] == base[k] for k in ('local_audio_cdhash', 'usb_serial_udid'))
    if cam23:
        tag = 'r2-20261216-1149-camlive2300'
        addon = load(ROOT / 'build/vermeer-v57ap/full-bringup/gpu-addon-work' / tag / f'k70-{tag}-addon.json')
        metal = addon['native_metal_cam14']
        assert addon['tag'] == tag and addon['gpu_addon_sha256'] == pf['gpuaddon']
        assert metal['cam23_preference_refresh'] and metal['cam21_anchor'] and metal['cam14_planar_usecount_fix']
        assert pf['native_metal_cdhash'] == metal['cdhash'] != base['native_metal_cdhash']
        assert addon['capture_policy'] == pf['isp_hal_version'] == 'v20-cam23'
    else:
        assert pf['native_metal_cdhash'] == base['native_metal_cdhash']
    if cam22:
        assert pf['gpuaddon'] != base['gpuaddon']
    else:
        assert all(pf[k] == base[k] for k in ('gpuaddon', 'trustcache'))
    assert spec['kernel_args'] == load(ROOT / base['report'])['kernel_args']
    receipt = load(output(prev_tg, 'boot.json'))
    assert receipt['image_sha256'] == base['sha256'] and receipt['command_accepted']
    assert not receipt['flash'] and not receipt['partition_writes']
assert pf['display_handle'] and pf['movie_preview_720p']
assert pf['isp_hal_version'] == ('v20-cam23' if cam23 else 'v19-cam22' if cam22 else 'v18-cam21')
assert pf['landscape_plane'] and pf['backlight_bridge']
assert pf['local_audio_cdhash'] and not pf['audio_endpoint_provider_default']
assert pf['role'] == role and pf['sha256'] == spec['sha256'] == sha(ROOT / spec['file'])
assert sha(ROOT / spec['fat_file']) == spec['fat_sha256']
assert spec['host_verified'] and spec['double_pack_identical'] and not spec['allow_flash'] and spec['unixnu_only_guard']
args = set(spec['kernel_args'].split())
assert {'data-persist=2', 'vsync=120', 'vermeer_usb=0', 'k6usb=2', 'k70_reset_s=0',
        'audio=21', 'sensors=5', 'camera=4', 'csil=1', 'appsync=1', 'wifi=5', 'bluetooth=1',
        'fingerprint=1', 'owner-dataprotect=1'} <= args
assert 'disable-jobs=com.apple.cameracaptured' not in args

def do_boot():
    after_path = output(prev_tg, 'after.json')
    if after_path.exists():
        ref = load(after_path)
    else:
        ref = t.snapshot(75)
        t.verify_against_baseline(ref, load(BASELINE_PATH))
        prev_before = load(output(prev_tg, 'before.json'))
        assert ref['identity']['boot_id_sha256'] != prev_before['identity']['boot_id_sha256']
        t.once(after_path, ref)
    t.verify_against_baseline(ref, load(BASELINE_PATH))
    before = p.boot(tg, role, spec, ref)
    print(role.upper() + '_BOOT_ACCEPTED', tg, spec['sha256'], 'before_temp_deci_c', before['battery_temp_deci_c'], flush=True)
    return 0

if __name__ == '__main__':
    sys.exit(t.locked_main(do_boot))
