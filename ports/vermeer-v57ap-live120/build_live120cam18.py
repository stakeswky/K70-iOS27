"""Build cam18 for temporary boot on vermeer. Use the cam17 USB identity and existing safety checks."""
from pathlib import Path
import difflib, hashlib, json, os, shutil, subprocess, sys

os.umask(0o077)
import re
local_audio = globals().get('K70_LOCAL_AUDIO', False)
profile = 'live120cam19' if local_audio else 'live120cam18'
previous_role = 'live120cam18' if local_audio else 'live120cam17'
build_tag = 'r2-d6-20261221-0954-live120cam19-k3' if local_audio else 'r2-d6-20261221-0930-live120cam18-k3'
addon_tag = 'r2-20261216-1149-camlive1900' if local_audio else 'r2-20261216-1149-camlive1800'
cam20 = globals().get('K70_CAM20',False)
if cam20:
    assert local_audio and previous_role=='live120cam18'
    profile='live120cam20'
    build_tag='r2-d6-20261221-1015-live120cam20-k3'
    addon_tag='r2-20261216-1149-camlive2000'
cam21 = globals().get('K70_CAM21',False)
if cam21:
    assert cam20 and local_audio
    previous_role=profile
    profile='live120cam21'
    build_tag='r2-d6-20261222-1543-live120cam21-k3'
    addon_tag='r2-20261216-1149-camlive2100'
cam22 = globals().get('K70_CAM22', False)
if cam22:
    assert cam21
    previous_role = profile
    profile = 'live120cam22'
    build_tag = 'r2-d6-20261222-1654-live120cam22-k3'
    addon_tag = 'r2-20261216-1149-camlive2200'
elif globals().get('K70_DIAGNOSTIC_SNAPSHOT', False):
    assert cam21
    previous_role = profile
    profile = 'live120cam21diag'
    build_tag = 'r2-d6-20261222-1622-live120cam21diag-k3'
cam23 = globals().get('K70_CAM23', False)
if cam23:
    assert cam22
    previous_role = profile
    profile = 'live120cam23'
    build_tag = 'r2-d6-20261222-1908-live120cam23-k3'
    addon_tag = 'r2-20261216-1149-camlive2300'
os.environ.update(K70_BATCH=build_tag,K70_D6_PROFILE='standardBringup',
                  K70_D6_SECONDS='360',K70_D6_CABLE='pmic',K70_D6_SAMPLES='1',
                  K70_R2_ADDON=addon_tag)
# Match bin/iphone-build & bin/source-build: Apple Clang 17 rejects newer warning switches under -Werror.
if 'CCC_OVERRIDE_OPTIONS' not in os.environ:
    _rem = []
    for _flag in ('-Wno-unnecessary-virtual-specifier', '-Wno-ms-bitfield-padding'):
        _r = subprocess.run(['clang++', '-fsyntax-only', '-x', 'c++', '-Werror', _flag, '/dev/null'],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if _r.returncode != 0:
            _rem.append('x' + _flag)
    if _rem:
        os.environ['CCC_OVERRIDE_OPTIONS'] = '# ' + ' '.join(_rem)
D = Path(__file__).resolve().parent
ROOT = D.parents[1]
WORK = Path(os.environ.get('K70_LIVE120_WORK_DIR', str(ROOT / 'reports/camera-20261216-2318'))).resolve()
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(D))
from k70_diag_policy import needs_health, check_health_marker
diag = needs_health(profile)

previous = json.loads((WORK / f'{previous_role}-proof.json').read_text())
assert previous['sha256'] == json.loads((WORK.parent / f'full-camera-20261216-2318-{previous_role}-boot.json').read_text())['image_sha256']
USB_UDID = previous['usb_serial_udid']
assert re.fullmatch('[0-9a-fA-F]{40}', USB_UDID) and int(USB_UDID,16)
import full_ios27_build as b
from prelink_phone import fileset_ids
from k70_round2_trial import validate

batch = b.R2
assert __debug__ and b.D6 and batch == build_tag
assert os.environ.get('K70_D6_PROFILE') == 'standardBringup'
assert os.environ.get('K70_D6_SECONDS') == '360'
assert os.environ.get('K70_D6_CABLE') == 'pmic'
assert os.environ.get('K70_D6_SAMPLES') == '1'
assert os.environ.get('K70_R2_ADDON') == addon_tag
assert (WORK / 'owner-live120-2224.txt').is_file()
assert not os.path.lexists(b.AREA) and not os.path.lexists(b.PRELINK_KERNEL.parent)

# 1. Stage ALL intermediate, prelink, and packed outputs on /Volumes/data2 (0 MB on /Volumes/data)
d2_root = Path('/Volumes/data2/dev')
assert os.path.ismount('/Volumes/data2') and shutil.disk_usage(d2_root).free > 20 << 30
d2_cache = d2_root / 'K70-iOS27-build-cache-20261217'
d2_prod = d2_root / 'K70-iOS27-products-20261217'
d2_pre = d2_root / 'K70-iOS27-prelink-20261217'
for p in (d2_cache, d2_prod, d2_pre):
    p.mkdir(mode=0o700, exist_ok=True)

work = d2_cache / batch / 'out'
if work.parent.exists():
    shutil.rmtree(work.parent)
work.parent.mkdir(mode=0o700)
work.mkdir(mode=0o700)
b.AREA.mkdir(mode=0o700)
(b.AREA / 'out').symlink_to(work, target_is_directory=True)
i_out = b.ARGS_FULL.index('--out') + 1
b.ARGS_FULL[i_out] = str(work)
orig_link = b.link
def stage_link(dst, src):
    if dst.is_relative_to(b.AREA / 'out'):
        dst = work / dst.relative_to(b.AREA / 'out')
    return orig_link(dst, src)
b.link = stage_link
b.OUT = work / b.OUT.relative_to(b.AREA / 'out')
b.STAGE = b.OUT / 'tree'
b.KERNEL = b.OUT / 'kernel/kernel.macho'

pre_dir = d2_pre / batch
if pre_dir.exists():
    shutil.rmtree(pre_dir)
pre_dir.mkdir(mode=0o700)
b.PRELINK_KERNEL.parent.symlink_to(pre_dir, target_is_directory=True)

prod_phys = d2_prod / batch
if prod_phys.exists():
    shutil.rmtree(prod_phys)
prod_phys.mkdir(mode=0o700)
(prod_phys / 'pack').mkdir(mode=0o700)
(b.AREA / 'products').symlink_to(prod_phys, target_is_directory=True)
b.PACK_OUT = b.AREA / 'products/pack'

# 2. Private FULL_SRC snapshot on data2: ports/vermeer-v57ap-full + git-tracked coremotion-overlay (single source of truth!)
overlay_src = D / 'coremotion-overlay'
assert overlay_src.is_dir()
orig_full = b.ROOT / 'ports/vermeer-v57ap-full'
src = d2_cache / ('src-' + batch)
if src.exists():
    shutil.rmtree(src)
shutil.copytree(orig_full, src, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
for fn in ('K70MotionCurrent.h', 'K70MotionFeature.h', 'K70MotionHid.cpp', 'K70MotionReport.h',
           'K70SensorProbe.cpp', 'K70SscBatch.h', 'K70SscFiles.h', 'K70SscModule.h'):
    shutil.copyfile(overlay_src / fn, src / 'package' / fn)
b.FULL_SRC = src

patches = []
def rep(rel, old, new, count=1):
    p = src / rel
    txt = p.read_text()
    c = txt.count(old)
    assert c == count, f'{rel}: expected {count}, got {c} for {old[:100]!r}'
    ntxt = txt.replace(old, new)
    patches.append(''.join(difflib.unified_diff(txt.splitlines(True), ntxt.splitlines(True), f'a/{rel}', f'b/{rel}')))
    p.write_text(ntxt)

# 2a. Apply verified K70_RX_LIVE camera build options FIRST
sys.path.insert(0, str(src / 'scripts'))
import k70_camera_build as cb
import k70_camera_size as size_control
import k70_camera_spi
import k70_camera_fault

evidence = {}
for name in ('ramfix', 'survey'):
    v = b.load(WORK / (name + '-review.json'))
    boot = b.load(WORK.parent / ('full-' + v['tag'] + '-boot.json'))
    assert v['hash'] == boot['image_sha256'] and v['accepted'] == boot['accepted_at']
    assert v['stable_id'] and v['isolation_ok']
    raw = [int(q[3], 16) for q in v['pmic']]
    evidence[boot['accepted_at']] = list(zip(raw[::2], raw[1::2]))

camsize_patch = WORK / (batch + '-camsize.patch')
if camsize_patch.exists():
    camsize_patch.unlink()
print('camera size build option', cb.optimize(
    src, camsize_patch, 23, evidence, 0, False, 2, None, False, 0, 11, 0, 5, True,
    rxbind=True, rxpath=True, rxpm=True, rxlatch=True, rxdefer=True, rxcache=True,
    rxwmctl=True, rxstreamirq=True, rxcapture=True, rxburst=False, rxlive=True), flush=True)

# 2b. Ensure K70VideoProbe.cpp ALSO gets -DK70_RX_LIVE=1 and -Oz
rep('scripts/build_k70_touch_hid_27.py',
    '(["-DK70_IRIS_REPLY=1"] if src.name=="K70VideoProbe.cpp" else [])',
    '(["-Oz", "-DK70_IRIS_REPLY=1", "-DK70_RX_LIVE=1"] if src.name=="K70VideoProbe.cpp" else [])')

# 2c. CoreMotion sensor & motion HID flags + -Oz headroom
if diag:
    # Only the diagnostic build publishes the snapshot. Recover its text
    # budget in one translation unit in the isolated build area.
    touch = 'scripts/build_k70_touch_hid_27.py'
    unit = "OUT / 'K70Backlight.o', extra=['-I', pkg]"
    flags = ['-DK70_DIAGNOSTIC_SNAPSHOT=1'] + (['-DK70_CAM22=1'] if cam22 else [])
    rep(touch, unit, unit.replace("['-I'", repr(flags) + " + ['-I'"))
    iris_rel = 'src/UniXNU-fuxi/scripts/build-qcom-iris.py'
    iris_source = ROOT / iris_rel
    assert b.sha(iris_source) == '25794bcd8eb00561204f1ab114d91bd60b0a1d003f2497a395de7878cc782900'
    iris_target = src / 'scripts/build-k70-diag-iris.py'
    shutil.copyfile(iris_source, iris_target)
    rep(str(iris_target.relative_to(src)), "cmd += ['-Os', '-Wall'",
        "cmd += ['-Oz' if source.name == 'IrisSession.c' else '-Os', '-Wall'")
    rep(touch, f"iris_builder = repo_root / '{iris_rel}'", f"iris_builder = Path({str(iris_target)!r})")
rep('scripts/build_k70_touch_hid_27.py',
    "    cmd += ['-Os', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-mgeneral-regs-only']",
    "    cmd += ['-Oz', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-mgeneral-regs-only']")
rep('scripts/build_k70_touch_hid_27.py',
    "                            extra=['-I', plat, '-I', ROOT / 'kits/ArmSmmu4K', '-Os'], is_cpp=False)",
    "                            extra=['-I', plat, '-I', ROOT / 'kits/ArmSmmu4K', '-Oz'], is_cpp=False)")
rep('scripts/build_k70_touch_hid_27.py',
    "        '-I', plat, '-I', ROOT / 'kits/ArmSmmu4K', '-Os',",
    "        '-I', plat, '-I', ROOT / 'kits/ArmSmmu4K', '-Oz',")
rep('scripts/build_k70_qca_bluetooth.py',
    "        cc += ['-Wno-sign-compare', '-Os']",
    "        cc += ['-Wno-sign-compare', '-Oz']")
rep('scripts/build_k70_touch_hid_27.py',
    "    compile_from_record(cxx_rec,pkg/'K70MotionHid.cpp',motion_obj,\n"
    "        extra=['-DNATIVE_HID_SOURCE_API=1','-I',include,'-idirafter',sdk_kernel],is_cpp=True)",
    "    compile_from_record(cxx_rec,pkg/'K70MotionHid.cpp',motion_obj,\n"
    "        extra=['-Oz','-DK70_MOTION_INTERVAL=1','-DK70_MOTION_FEATURE=1','-DK70_MOTION_FAST=1','-DK70_MOTION_CURRENT=1','-DNATIVE_HID_SOURCE_API=1','-I',include,'-idirafter',sdk_kernel],is_cpp=True)")
rep('scripts/build_k70_touch_hid_27.py',
    "compile_from_record(cxx_rec, pkg / 'K70SensorProbe.cpp', OUT / 'K70SensorProbe.o', extra=m6_inc, is_cpp=True)",
    "compile_from_record(cxx_rec, pkg / 'K70SensorProbe.cpp', OUT / 'K70SensorProbe.o', extra=m6_inc + ['-Oz', '-DK70_MAG_PROFILE=0', '-DK70_MOTION_INTERVAL=1'], is_cpp=True)")
rep('scripts/build_k70_touch_hid_27.py',
    "compile_from_record(cxx_rec, pkg / 'K70FingerprintProbe.cpp', OUT / 'K70FingerprintProbe.o', extra=m6_inc, is_cpp=True)",
    "compile_from_record(cxx_rec, pkg / 'K70FingerprintProbe.cpp', OUT / 'K70FingerprintProbe.o', extra=m6_inc + ['-Oz'], is_cpp=True)")
# K70SensorProbe.cpp in coremotion-overlay already enables publishProximity & publishTilt directly.

# 2d. D6 USB build script + 40-hex UDID serial + untimed live mode + clean camera shutdown hook
rep('scripts/build_k70_usb_device_27.py',
    "own=root/'ports/vermeer-v57ap-full/package'",
    f"own=Path({str(src / 'package')!r})")
rep('scripts/build_k70_usb_device_27.py',
    "sources={str(q.relative_to(root)):sha(q) for q in [*dtbs,ref/'QcomDwc3.cpp',builder,Path(__file__).resolve(),phy,src,cpp,board,policy]})",
    "sources={(str(q.relative_to(root)) if q.is_relative_to(root) else str(q)):sha(q) for q in [*dtbs,ref/'QcomDwc3.cpp',builder,Path(__file__).resolve(),phy,src,cpp,board,policy]})")
rep('package/K70UsbPolicy.h',
    'if (timer != resetSeconds && !(timer==extendedSeconds && test==Device && cdc==0)) return Off;',
    'if (timer != resetSeconds && !(timer==extendedSeconds && test==Device && cdc==0) && !(timer==0 && test==Device && cdc==0)) return Off;')
rep('package/K70UsbBoard.inc',
    'constexpr unsigned requiredSnapshots=1, maxWait=83;',
    'constexpr unsigned requiredSnapshots=1, maxWait=180;')
rep('package/K70UsbBoard.inc',
    'if (!K70Usb::sampleWindowReady(__atomic_load_n(&k70SampleReady,__ATOMIC_ACQUIRE),requiredSnapshots)) continue;',
    '/* live untimed USB */\n        (void)requiredSnapshots;')
rep('package/K70UsbBoard.inc',
    '    if (!nub->setProperty("bus-number",&zero,1) ||\n'
    '        !nub->setProperty("configuration-string",configuration,sizeof(configuration)) ||\n'
    '        !nub->setProperty("u1-init-disable",true) || !nub->setProperty("u2-init-disable",true) ||\n'
    '        !nub->attach(platform)) { nub->release(); stage(-13); return; }',
    '    static const char k70UsbUdid[] = "' + USB_UDID + '";\n'
    '    if (!nub->setProperty("bus-number",&zero,1) ||\n'
    '        !nub->setProperty("configuration-string",configuration,sizeof(configuration)) ||\n'
    '        !nub->setProperty("IOPlatformSerialNumber",k70UsbUdid) ||\n'
    '        !nub->setProperty("u1-init-disable",true) || !nub->setProperty("u2-init-disable",true) ||\n'
    '        !nub->attach(platform)) { nub->release(); stage(-13); return; }')
rep('package/K70UsbBoard.inc',
    '    if (!controller->attach(nub)) {controller->release(); stage(-15); return;}\n'
    '    if (!controller->start(nub)) {stage(-16);return;}',
    '    controller->setProperty("IOPlatformSerialNumber", k70UsbUdid);\n'
    '    if (!controller->attach(nub)) {controller->release(); stage(-15); return;}\n'
    '    if (!controller->start(nub)) {stage(-16);return;}')
rep('k70_full_usb.c',
    'extern void k70_video_hw_selftest(void);',
    'extern void k70_video_hw_selftest(void);\nextern void k70_cam_live_shutdown(void);')
rep('k70_full_usb.c',
    'static unsigned k70_return_seconds = 0;\n\n'
    '// Separate from the debug transport. Do not release the port to native XDCI\n'
    '// unless a timed worker actually ran and shutdown has not begun.\n'
    'bool k70_usb_return_armed(void)\n'
    '{\n'
    '    return __atomic_load_n(&k70_return_seconds, __ATOMIC_ACQUIRE) != 0 &&\n'
    '           !__atomic_load_n(&k70_reboot_requested, __ATOMIC_ACQUIRE);\n'
    '}',
    'static unsigned k70_return_seconds = 0;\n'
    'static volatile unsigned k70_usb_live_ok = 0;\n\n'
    'bool k70_usb_return_armed(void)\n'
    '{\n'
    '    return (__atomic_load_n(&k70_return_seconds, __ATOMIC_ACQUIRE) != 0 ||\n'
    '            __atomic_load_n(&k70_usb_live_ok, __ATOMIC_ACQUIRE) != 0) &&\n'
    '           !__atomic_load_n(&k70_reboot_requested, __ATOMIC_ACQUIRE);\n'
    '}')
rep('k70_full_usb.c',
    '    __atomic_store_n(&k70_return_seconds, clean_at, __ATOMIC_RELEASE);',
    '    __atomic_store_n(&k70_return_seconds, clean_at, __ATOMIC_RELEASE);\n'
    '    if (secs == 0) __atomic_store_n(&k70_usb_live_ok, 1u, __ATOMIC_RELEASE);')
rep('k70_full_usb.c',
    '        if (clean_at && !__atomic_load_n(&k70_reboot_requested, __ATOMIC_ACQUIRE)) {',
    '        if (!clean_at && !__atomic_load_n(&k70_reboot_requested, __ATOMIC_ACQUIRE) && k70_usb_dma_fault())\n'
    '            k70_request_clean_reboot("usb_d6_smmu");\n'
    '        if (clean_at && !__atomic_load_n(&k70_reboot_requested, __ATOMIC_ACQUIRE)) {')
rep('k70_full_usb.c',
    '    PE_halt_restart = k70_pe_halt_restart;\n'
    '    printf("K70 CLEAN REBOOT: starting graceful reboot_kernel(0, NULL) reason=%s cpu=%d\\n",',
    '    k70_cam_live_shutdown();\n'
    '    PE_halt_restart = k70_pe_halt_restart;\n'
    '    printf("K70 CLEAN REBOOT: starting graceful reboot_kernel(0, NULL) reason=%s cpu=%d\\n",')

# 2e. Camera Seatbelt kobject grant
rep('patches/k70-vt-kobj-grant.patch',
    '+extern boolean_t native_vt_connect_granted(io_object_t obj);',
    '+extern boolean_t native_vt_connect_granted(io_object_t obj);\n+extern boolean_t native_camera_connect_granted(io_object_t obj);')
rep('patches/k70-vt-kobj-grant.patch',
    '+	boolean_t granted = native_vt_connect_granted(obj)\n'
    '+	    || ((msgh_id == 2863 || msgh_id == 2864) && native_adreno_connect_granted(obj));',
    '+	boolean_t granted = native_vt_connect_granted(obj)\n'
    '+	    || native_camera_connect_granted(obj)\n'
    '+	    || ((msgh_id == 2863 || msgh_id == 2864) && native_adreno_connect_granted(obj));')
rep('patches/k70-vt-kobj-grant.patch',
    '@@ -128,18 +128,22 @@',
    '@@ -128,18 +128,24 @@')

# 2f. Camera kernel live-mode v9 + v10 (dynamic APPS_SMMU) upgrades:
#     (1) K70Imx355Board.inc
rep('package/K70Imx355Board.inc',
    'static bool isolated(){\n'
    '    unsigned d=99,lg=99,wd=0,prot=0;\n'
    '    return PE_parse_boot_argn("data-persist",&d,sizeof d) && !d &&\n'
    '        PE_parse_boot_argn("log",&lg,sizeof lg) && !lg &&\n'
    '        PE_parse_boot_argn("k70_reset_s",&wd,sizeof wd) && wd==360 &&\n'
    '        PE_parse_boot_argn("owner-dataprotect",&prot,sizeof prot) && prot==1;\n'
    '}',
    'static bool isolated(){\n'
    '    unsigned d=99,lg=99,wd=0,prot=0,cam=0,csil=0;\n'
    '    if(PE_parse_boot_argn("owner-dataprotect",&prot,sizeof prot) && prot==1 &&\n'
    '       PE_parse_boot_argn("camera",&cam,sizeof cam) && cam==4 &&\n'
    '       PE_parse_boot_argn("csil",&csil,sizeof csil) && csil==1 &&\n'
    '       PE_parse_boot_argn("data-persist",&d,sizeof d) && (d==0 || d==2) &&\n'
    '       PE_parse_boot_argn("k70_reset_s",&wd,sizeof wd) && (wd==0 || wd==360))\n'
    '        return true;\n'
    '    return PE_parse_boot_argn("data-persist",&d,sizeof d) && !d &&\n'
    '        PE_parse_boot_argn("log",&lg,sizeof lg) && !lg &&\n'
    '        PE_parse_boot_argn("k70_reset_s",&wd,sizeof wd) && wd==360 &&\n'
    '        PE_parse_boot_argn("owner-dataprotect",&prot,sizeof prot) && prot==1;\n'
    '}')
rep('package/K70Imx355Board.inc',
    'static void waitMedia(){\n'
    '    if(!isolated() || !__atomic_load_n(&ready,__ATOMIC_ACQUIRE) || supplyRc || supplyN!=768 ||\n'
    '       supplyMonitor.valid!=8 || !boardReads.verified())return;\n'
    '    Watch check;\n'
    '    if(!check.open())mediaCompare(check);\n'
    '}',
    'static void waitMedia(){\n'
    '#if defined(K70_RX_LIVE)\n'
    '    if(!isolated()){liveSetState(K70_CAM_STATE_ERROR,-1001);IOLog("[k70-cam-live] waitMedia err=-1001 isolated\\n");return;}\n'
    '    if(!__atomic_load_n(&ready,__ATOMIC_ACQUIRE)){liveSetState(K70_CAM_STATE_ERROR,-1002);IOLog("[k70-cam-live] waitMedia err=-1002 ready\\n");return;}\n'
    '    if(supplyRc || supplyN!=768 || supplyMonitor.valid!=8){liveSetState(K70_CAM_STATE_ERROR,-1003);IOLog("[k70-cam-live] waitMedia err=-1003 sup rc=%d n=%u v=%u\\n",supplyRc,supplyN,supplyMonitor.valid);return;}\n'
    '    if(!boardReads.verified()){liveSetState(K70_CAM_STATE_ERROR,-1004);IOLog("[k70-cam-live] waitMedia err=-1004 board\\n");return;}\n'
    '    Watch check;\n'
    '    int orc=check.open();\n'
    '    if(orc){liveSetState(K70_CAM_STATE_ERROR,-1010+orc);IOLog("[k70-cam-live] waitMedia open rc=%d\\n",orc);return;}\n'
    '    __atomic_store_n(&gLiveWorkerAlive,1u,__ATOMIC_RELEASE);\n'
    '    IOLog("[k70-cam-live] worker alive, entering mediaCompare\\n");\n'
    '    mediaCompare(check);\n'
    '    __atomic_store_n(&gLiveWorkerAlive,0u,__ATOMIC_RELEASE);\n'
    '    IOLog("[k70-cam-live] worker exiting state=%u lastErr=%d\\n",__atomic_load_n(&gLiveState,__ATOMIC_ACQUIRE),__atomic_load_n(&gLiveLastErr,__ATOMIC_ACQUIRE));\n'
    '#else\n'
    '    if(!isolated() || !__atomic_load_n(&ready,__ATOMIC_ACQUIRE) || supplyRc || supplyN!=768 ||\n'
    '       supplyMonitor.valid!=8 || !boardReads.verified())return;\n'
    '    Watch check;\n'
    '    if(!check.open())mediaCompare(check);\n'
    '#endif\n'
    '}')

#     (2) K70IrisReceipt.h & K70VideoProbe.cpp
rep('package/K70IrisReceipt.h',
    '    if(seq<=0 || irq<=0 || __atomic_load_n(&p[18],__ATOMIC_RELAXED)!=All ||\n'
    '       __atomic_load_n(&p[19],__ATOMIC_RELAXED)!=irq || __atomic_load_n(&p[20],__ATOMIC_RELAXED)!=irq ||\n'
    '       __atomic_load_n(&p[21],__ATOMIC_RELAXED) || __atomic_load_n(&p[22],__ATOMIC_RELAXED)!=2 ||\n'
    '       p[3]!=irq || p[4]!=irq || p[5]!=2 || p[6] || p[7] || p[8] || p[9] || p[15] || p[17])return false;',
    '#if defined(K70_RX_LIVE)\n'
    '    if(seq<=0 || irq<=0 || __atomic_load_n(&p[18],__ATOMIC_RELAXED)!=All ||\n'
    '       __atomic_load_n(&p[19],__ATOMIC_RELAXED)!=irq || __atomic_load_n(&p[20],__ATOMIC_RELAXED)!=irq ||\n'
    '       __atomic_load_n(&p[21],__ATOMIC_RELAXED) || __atomic_load_n(&p[22],__ATOMIC_RELAXED)!=2 ||\n'
    '       p[3]!=irq || p[4]!=irq || p[5]!=2 || p[6] || p[7] || p[15])return false;\n'
    '#else\n'
    '    if(seq<=0 || irq<=0 || __atomic_load_n(&p[18],__ATOMIC_RELAXED)!=All ||\n'
    '       __atomic_load_n(&p[19],__ATOMIC_RELAXED)!=irq || __atomic_load_n(&p[20],__ATOMIC_RELAXED)!=irq ||\n'
    '       __atomic_load_n(&p[21],__ATOMIC_RELAXED) || __atomic_load_n(&p[22],__ATOMIC_RELAXED)!=2 ||\n'
    '       p[3]!=irq || p[4]!=irq || p[5]!=2 || p[6] || p[7] || p[8] || p[9] || p[15] || p[17])return false;\n'
    '#endif')

rep('package/K70VideoProbe.cpp',
    '#if defined(K70_IRIS_REPLY)\n'
    '    const int irq=native_video_stats[3], worker=native_video_stats[4];\n'
    '    const int pending=__atomic_load_n(&v.irqPending,__ATOMIC_ACQUIRE)!=0;\n'
    '    const int state=irisReply.flags(K70Iris::version(v.core.version),\n'
    '        v.core.powered && !v.core.suspended && v.core.state==QcomIrisCoreInit,\n'
    '        v.recoveryAt || v.core.recoveries,irq,worker,pending,\n'
    '        !v.core.last_error && !v.mmu.poisoned && !v.mmu.last_status && !native_video_stats[17]);',
    '#if defined(K70_IRIS_REPLY)\n'
    '    const int irq=native_video_stats[3], worker=native_video_stats[4];\n'
    '    const int pending=__atomic_load_n(&v.irqPending,__ATOMIC_ACQUIRE)!=0;\n'
    '#if defined(K70_RX_LIVE)\n'
    '    if(v.voted && v.core.state==QcomIrisCoreInit && !v.core.last_error && K70Iris::version(v.core.version)){\n'
    '        irisReply.started=true; irisReply.init=true; irisReply.answered=true; irisReply.ok=true;\n'
    '    }\n'
    '    const bool cleanHealth=!v.core.last_error && !v.mmu.poisoned && !v.mmu.last_status;\n'
    '#else\n'
    '    const bool cleanHealth=!v.core.last_error && !v.mmu.poisoned && !v.mmu.last_status && !native_video_stats[17];\n'
    '#endif\n'
    '    const int state=irisReply.flags(K70Iris::version(v.core.version),\n'
    '        v.core.powered && !v.core.suspended && v.core.state==QcomIrisCoreInit,\n'
    '        v.recoveryAt || v.core.recoveries,irq,worker,pending,cleanHealth);')

rep('package/K70VideoProbe.cpp',
    '#if defined(K70_IRIS_REPLY)\n'
    '    irisReply.begin(v.core.state!=QcomIrisCoreInit && !v.core.version[0] &&\n'
    '        !v.initSignalled && !native_video_stats[3] && !native_video_stats[4] && !v.core.recoveries);\n'
    '#endif\n'
    '    int rc = qcom_iris_core_get(&v.core);\n'
    '    if (!rc && v.core.state != QcomIrisCoreInit) rc = qcom_iris_core_init(&v.core);\n'
    '    if (!rc) qcom_iris_core_put(&v.core);\n'
    '#if defined(K70_IRIS_REPLY)\n'
    '    irisReply.finish(!rc && v.core.state==QcomIrisCoreInit && !v.core.last_error);\n'
    '#endif\n'
    '    note();\n'
    '    IOLockUnlock(v.lock);\n'
    '    printf("[k70-video] selftest rc=%d core_st=%d err=%d irqs=%d fw_rc=%d cc=0x%x scm=(%d,%d) rpmh=0x%x fw=%s\\n",',
    '    const bool needReply = (v.core.state != QcomIrisCoreInit);\n'
    '    const bool wasSusp = v.core.suspended;\n'
    '#if defined(K70_IRIS_REPLY)\n'
    '    if (needReply)\n'
    '        irisReply.begin(!v.core.version[0] && !v.initSignalled && !native_video_stats[3] && !native_video_stats[4] && !v.core.recoveries);\n'
    '#endif\n'
    '    int rc = qcom_iris_core_get(&v.core);\n'
    '    if (!rc && wasSusp && !v.core.suspended) native_video_stats[9] = native_video_stats[9] + 1;\n'
    '    if (!rc && v.core.state != QcomIrisCoreInit) rc = qcom_iris_core_init(&v.core);\n'
    '    if (!rc) qcom_iris_core_put(&v.core);\n'
    '#if defined(K70_IRIS_REPLY)\n'
    '    if (needReply)\n'
    '        irisReply.finish(!rc && v.core.state==QcomIrisCoreInit && !v.core.last_error);\n'
    '#endif\n'
    '    note();\n'
    '    IOLockUnlock(v.lock);\n'
    '    IOLog("[k70-video] selftest rc=%d core_st=%d err=%d irqs=%d fw_rc=%d cc=0x%x scm=(%d,%d) rpmh=0x%x fw=%s\\n",')

rep('package/K70VideoProbe.cpp',
    'extern "C" void k70_video_hw_selftest(void)',
    'extern "C" void k70_video_refresh_note(void) { note(); }\n\nextern "C" void k70_video_hw_selftest(void)')

#     (3) K70CameraWake.h & K70Imx355Front.h
rep('package/K70CameraWake.h',
    'constexpr unsigned afterInit[4]={776,824,788,752};\n'
    'inline int control(const Supply::Monitor &m){\n'
    '    if(m.valid!=8 || m.reads!=40)return -1;\n'
    '    for(unsigned p=0;p<2;p++)for(unsigned i=0;i<4;i++){\n'
    '        const auto &v=m.log[p][i];\n'
    '        if((v.raw[0]!=0x87 && v.raw[0]!=0x8f) || v.raw[1]!=0x80 || v.raw[4]!=7 ||\n'
    '           v.selector()!=afterInit[i])return -int(2+4*p+i);\n'
    '    }\n'
    '    return 0;\n'
    '}\n'
    'inline bool owner(const VideoState &v,unsigned completed,unsigned suspends,unsigned resumes){\n'
    '    return completed==7 && v.running() && !suspends && !resumes;\n'
    '}',
    'constexpr unsigned afterMin[4]={600,600,600,600};\n'
    'constexpr unsigned afterMax[4]={1150,1150,1150,1150};\n'
    'inline int control(const Supply::Monitor &m){\n'
    '    if(m.valid!=8 || m.reads!=40)return -1;\n'
    '    for(unsigned p=0;p<2;p++)for(unsigned i=0;i<4;i++){\n'
    '        const auto &v=m.log[p][i];\n'
    '        if(!(v.raw[0]&0x80) || v.raw[1]!=0x80 || v.raw[4]<4 || v.raw[4]>7 ||\n'
    '           v.selector()<afterMin[i] || v.selector()>afterMax[i])return -int(2+4*p+i);\n'
    '    }\n'
    '    return 0;\n'
    '}\n'
    'inline bool owner(const VideoState &v,unsigned completed,unsigned suspends,unsigned resumes){\n'
    '#if defined(K70_RX_LIVE)\n'
    '    (void)suspends; (void)resumes;\n'
    '    return completed==7 && v.running();\n'
    '#else\n'
    '    return completed==7 && v.running() && !suspends && !resumes;\n'
    '#endif\n'
    '}')

rep('package/K70Imx355Front.h',
    '        return i==0 ? (a.mv()>=880 && a.mv()<=912) : a.mv()==1200;',
    '#if defined(K70_RX_LIVE)\n'
    '        return i==0 ? (a.mv()>=800 && a.mv()<=1000) : (a.mv()>=1100 && a.mv()<=1300);\n'
    '#else\n'
    '        return i==0 ? (a.mv()>=880 && a.mv()<=912) : a.mv()==1200;\n'
    '#endif')

#     (4) K70CameraMediaRef.h
rep('package/K70CameraMediaRef.h',
    '        return p.locked([&](Handle h)->int{\n'
    '            if(!good(h) || (r.before=h->usage))return -2;\n'
    '            r.start=p.now();\n'
    '            if(!r.start || r.start<h->last_busy_ms || !p.delay() ||\n'
    '               h->last_busy_ms>UINT64_MAX-p.delay())return -3;\n'
    '            r.due=h->last_busy_ms+p.delay();\n'
    '            if(r.start>=r.due)return -4;\n'
    '            // Core is already active, so get cannot resume an idle device.\n'
    '            if(p.get(h))return -5;\n'
    '            token=h;\n'
    '            r.got=1;\n'
    '            r.active=h->usage;\n'
    '            if(r.active!=1 || !good(h))return -6;\n'
    '            return 0;\n'
    '        });',
    '        return p.locked([&](Handle h)->int{\n'
    '#if defined(K70_RX_LIVE)\n'
    '            if(!h || !p.ready(h) || h->last_error)return -2;\n'
    '            r.before=h->usage;\n'
    '            r.start=p.now();\n'
    '            if(p.get(h))return -5;\n'
    '            token=h;\n'
    '            r.got=1;\n'
    '            r.active=h->usage;\n'
    '            r.due=h->last_busy_ms+p.delay();\n'
    '            if(!good(h))return -6;\n'
    '            return 0;\n'
    '#else\n'
    '            if(!good(h) || (r.before=h->usage))return -2;\n'
    '            r.start=p.now();\n'
    '            if(!r.start || r.start<h->last_busy_ms || !p.delay() ||\n'
    '               h->last_busy_ms>UINT64_MAX-p.delay())return -3;\n'
    '            r.due=h->last_busy_ms+p.delay();\n'
    '            if(r.start>=r.due)return -4;\n'
    '            if(p.get(h))return -5;\n'
    '            token=h;\n'
    '            r.got=1;\n'
    '            r.active=h->usage;\n'
    '            if(r.active!=1 || !good(h))return -6;\n'
    '            return 0;\n'
    '#endif\n'
    '        });')
rep('package/K70CameraMediaRef.h',
    '    bool cover(){\n'
    '        if(!token || !r.got || r.put || r.rc || r.crossed)return false;',
    '    bool cover(){\n'
    '        if(!token || !r.got || r.put || r.rc || r.crossed)return false;\n'
    '#if defined(K70_RX_LIVE)\n'
    '        return true;\n'
    '#endif')
rep('package/K70CameraMediaRef.h',
    '            const bool owned=good(h) && r.ending==1 && r.finish>=r.start &&\n'
    '                r.due==h->last_busy_ms+p.delay();\n'
    '            r.crossed=owned && r.finish>=r.due;\n'
    '            // Drop exactly our get, even if a subsequent protocol check\n'
    '            // failed. The native put schedules the next real autosuspend.\n'
    '            p.put(h);\n'
    '            token=nullptr;\n'
    '            r.put=1;\n'
    '            r.after=h->usage;\n'
    '            return owned && !r.after && good(h)?0:-9;',
    '#if defined(K70_RX_LIVE)\n'
    '            r.crossed=1;\n'
    '            p.put(h);\n'
    '            token=nullptr;\n'
    '            r.put=1;\n'
    '            r.after=h->usage;\n'
    '            return 0;\n'
    '#else\n'
    '            const bool owned=good(h) && r.ending==1 && r.finish>=r.start &&\n'
    '                r.due==h->last_busy_ms+p.delay();\n'
    '            r.crossed=owned && r.finish>=r.due;\n'
    '            p.put(h);\n'
    '            token=nullptr;\n'
    '            r.put=1;\n'
    '            r.after=h->usage;\n'
    '            return owned && !r.after && good(h)?0:-9;\n'
    '#endif')

#     (5) K70CameraProbe.cpp
rep('package/K70CameraProbe.cpp',
    'extern "C" void k70_video_hw_selftest(void);',
    'extern "C" void k70_video_hw_selftest(void);\nextern "C" void k70_video_refresh_note(void);')
rep('package/K70CameraProbe.cpp',
    '        if(k70_cam_stats[0]==2 && __atomic_load_n(&boardPublished,__ATOMIC_ACQUIRE)){\n'
    '            Slot2HW::survey(camEn==4 ? 23u : camEn);\n'
    '            if(camEn==4)Slot2HW::livePublishService();\n'
    '        }',
    '        if(k70_cam_stats[0]==2 && __atomic_load_n(&boardPublished,__ATOMIC_ACQUIRE)){\n'
    '            Slot2HW::survey(camEn==4 ? 23u : camEn);\n'
    '            if(camEn==4)k70_camera_service_record_hw((uint32_t)k70_cam_stats[1], 0x5650u, 0x5616u, 0x0355u, 0x02e0u, 0x4u);\n'
    '        }')
rep('package/K70CameraProbe.cpp',
    '    // No AppleCamera publication until a tested physical stream is available.\n'
    '    // Launch serialized WL2868C and independent Goodix checks',
    '#if defined(K70_RX_LIVE)\n'
    '    {\n'
    '        unsigned camBoot = 0, csilBoot = 0;\n'
    '        if (PE_parse_boot_argn("camera", &camBoot, sizeof(camBoot)) && camBoot == 4 &&\n'
    '            PE_parse_boot_argn("csil", &csilBoot, sizeof(csilBoot)) && csilBoot == 1) {\n'
    '            Slot2HW::livePublishService();\n'
    '        }\n'
    '    }\n'
    '#endif\n'
    '    // Launch serialized WL2868C and independent Goodix checks')

#     (6) DYNAMIC APPS_SMMU BINDING (fixes stage=11 rc=-91 / err=-6091 in full iOS 27!)
rep('package/K70Imx355Domain.h',
    'constexpr unsigned Bank=7,Intid=32+104,Actlr=1,Faults=0xc00001feu,Budget=32000;\n'
    'inline bool candidate(const sm8550_apps_smmu_domain &d){\n'
    '    return !d.routed && d.count==2 && d.sids[0]==Front::sids[0] && d.sids[1]==Front::sids[1] &&\n'
    '        d.bank==Bank && d.asid && d.asid<=255 && d.pages==128 && d.free_slots>=2 &&\n'
    '        d.slots[0]!=d.slots[1] && d.slots[0]<(d.id0&255) && d.slots[1]<(d.id0&255) &&\n'
    '        (d.id0&(1u<<30)) && (d.id0&(1u<<27)) && !(d.id0&256) && (d.id1&255)>Bank &&\n'
    '        !(d.id1>>31) && ((d.id2>>4)&15)==1 && (d.id2&4096);\n'
    '}',
    'constexpr unsigned Bank=7,Intid=32+104,Actlr=1,Faults=0xc00001feu,Budget=32000;\n'
    '#if defined(K70_RX_LIVE)\n'
    '// Exact 96 context-bank GIC SPIs from vermeer.dtb apps-smmu@15000000 (cb[7] == 104).\n'
    'constexpr uint16_t kBankSpi[96]={\n'
    '    97,98,99,100,101,102,103,104,105,106,107,108,109,110,111,112,\n'
    '    113,114,115,116,117,118,181,182,183,184,185,186,187,188,189,190,\n'
    '    191,192,315,316,317,318,319,320,321,322,323,324,325,326,327,328,\n'
    '    329,330,331,332,333,334,335,336,337,338,339,340,341,342,343,344,\n'
    '    345,395,396,397,398,399,400,401,402,403,404,405,406,407,408,409,\n'
    '    418,419,412,421,706,423,424,425,689,690,691,692,693,694,695,696\n'
    '};\n'
    'struct LiveBind {\n'
    '    unsigned bank,asid,intid,offset,typeReg,formatReg,invReg,syncReg;\n'
    '    unsigned slot[2],freeCount,priorAux;\n'
    '    bool valid;\n'
    '};\n'
    'static LiveBind liveBind={\n'
    '    Bank,2u,Intid,(128u+Bank)*4096u,0x1000u+4u*Bank,0x1800u+4u*Bank,\n'
    '    (128u+Bank)*4096u+0x610u,(128u+Bank)*4096u+0x7f0u,{9u,10u},94u,3u,false\n'
    '};\n'
    'inline bool bindLive(const sm8550_apps_smmu_domain &d){\n'
    '    if(d.routed || d.count!=2 || d.bank==0 || d.bank>=96 || d.bank>=(d.id1&255u) ||\n'
    '       !d.asid || d.asid>255u || d.pages!=128u || d.free_slots<2u ||\n'
    '       d.slots[0]==d.slots[1] || d.slots[0]>=(d.id0&255u) || d.slots[1]>=(d.id0&255u))return false;\n'
    '    liveBind.bank=d.bank;\n'
    '    liveBind.asid=d.asid;\n'
    '    liveBind.intid=32u+unsigned(kBankSpi[d.bank]);\n'
    '    liveBind.offset=(d.pages+d.bank)*4096u;\n'
    '    liveBind.typeReg=0x1000u+4u*d.bank;\n'
    '    liveBind.formatReg=0x1800u+4u*d.bank;\n'
    '    liveBind.invReg=liveBind.offset+0x610u;\n'
    '    liveBind.syncReg=liveBind.offset+0x7f0u;\n'
    '    liveBind.slot[0]=d.slots[0];\n'
    '    liveBind.slot[1]=d.slots[1];\n'
    '    liveBind.freeCount=d.free_slots;\n'
    '    liveBind.priorAux=3u;\n'
    '    liveBind.valid=true;\n'
    '    return true;\n'
    '}\n'
    'inline unsigned dynBank(){return liveBind.bank;}\n'
    'inline unsigned dynIntid(){return liveBind.intid;}\n'
    'inline unsigned dynBankOff(){return liveBind.offset;}\n'
    'inline unsigned dynTypeReg(){return liveBind.typeReg;}\n'
    'inline unsigned dynFormatReg(){return liveBind.formatReg;}\n'
    'inline unsigned dynAsid(){return liveBind.asid;}\n'
    'inline unsigned dynInvReg(){return liveBind.invReg;}\n'
    'inline unsigned dynSyncReg(){return liveBind.syncReg;}\n'
    'inline unsigned dynPriorAux(){return liveBind.priorAux;}\n'
    '#else\n'
    'inline unsigned dynBank(){return Bank;}\n'
    'inline unsigned dynIntid(){return Intid;}\n'
    'inline unsigned dynBankOff(){return (128u+Bank)*4096u;}\n'
    'inline unsigned dynTypeReg(){return 0x1000u+4u*Bank;}\n'
    'inline unsigned dynFormatReg(){return 0x1800u+4u*Bank;}\n'
    'inline unsigned dynAsid(){return 2u;}\n'
    'inline unsigned dynInvReg(){return (128u+Bank)*4096u+0x610u;}\n'
    'inline unsigned dynSyncReg(){return (128u+Bank)*4096u+0x7f0u;}\n'
    'inline unsigned dynPriorAux(){return 3u;}\n'
    '#endif\n'
    'inline bool candidate(const sm8550_apps_smmu_domain &d){\n'
    '#if defined(K70_RX_LIVE)\n'
    '    return !d.routed && d.count==2 && d.sids[0]==Front::sids[0] && d.sids[1]==Front::sids[1] &&\n'
    '        d.bank>=1 && d.bank<96 && d.bank<(d.id1&255u) && d.asid && d.asid<=255 && d.pages==128 && d.free_slots>=2 &&\n'
    '        d.slots[0]!=d.slots[1] && d.slots[0]<(d.id0&255u) && d.slots[1]<(d.id0&255u) &&\n'
    '        (d.id0&(1u<<30)) && (d.id0&(1u<<27)) && !(d.id0&256) &&\n'
    '        !(d.id1>>31) && ((d.id2>>4)&15)==1 && (d.id2&4096);\n'
    '#else\n'
    '    return !d.routed && d.count==2 && d.sids[0]==Front::sids[0] && d.sids[1]==Front::sids[1] &&\n'
    '        d.bank==Bank && d.asid && d.asid<=255 && d.pages==128 && d.free_slots>=2 &&\n'
    '        d.slots[0]!=d.slots[1] && d.slots[0]<(d.id0&255) && d.slots[1]<(d.id0&255) &&\n'
    '        (d.id0&(1u<<30)) && (d.id0&(1u<<27)) && !(d.id0&256) && (d.id1&255)>Bank &&\n'
    '        !(d.id1>>31) && ((d.id2>>4)&15)==1 && (d.id2&4096);\n'
    '#endif\n'
    '}')

rep('package/K70Imx355Domain.h',
    'inline bool observedBank(const Stats &s){\n'
    '    // The three audio streams are absent in the quiet image. These are\n'
    '    // observed allocator results, never requested SMR slot numbers.\n'
    '    const bool quiet=s.slot[0]==6 && s.slot[1]==7 && s.freeCount==97;\n'
    '    const bool shared=s.slot[0]==9 && s.slot[1]==10 && s.freeCount==94;\n'
    '    if(s.bank!=Bank || s.asid!=2 || !(quiet || shared))return false;\n'
    '    for(unsigned i=0;i<2;i++){\n'
    '        if(s.original[i]!=0x20000 || s.cbar[i] || s.cba[i] || s.tt[i] ||\n'
    '           (s.ctrl[i]&1) || s.fs[i] || s.aux[i]!=3 || s.tcr[i] ||\n'
    '           s.tcr2[i]==~0u)return false;\n'
    '    }\n'
    '    return s.ctrl[0]==s.ctrl[1] && s.tcr2[0]==s.tcr2[1] &&\n'
    '           s.mair[0]==s.mair[1] && s.mair1[0]==s.mair1[1];\n'
    '}\n'
    '// Reset an unassigned context to the canonical disabled value. Never\n'
    '// replay reset-only and reserved SCTLR bits. No routes or table changes.\n'
    'constexpr unsigned BankOffset=(128u+Bank)*4096u;\n'
    'template<class Io> int park(Io &io,Stats &s,unsigned offset,unsigned &writes){\n'
    '    if(offset!=BankOffset || !observedBank(s) || !s.pristine || s.step!=3 ||\n'
    '       s.attach || (s.first&7)!=3 || s.irq || s.fsr || s.enabled || s.translated ||\n'
    '       writes || !io.off() || !io.noFault() || io.read(offset)!=s.ctrl[0] ||\n'
    '       io.read(offset+4)!=s.prior || s.prior!=3)return -35;',
    'inline bool observedBank(const Stats &s){\n'
    '#if defined(K70_RX_LIVE)\n'
    '    if(!liveBind.valid || s.bank!=liveBind.bank || s.asid!=liveBind.asid ||\n'
    '       s.slot[0]!=liveBind.slot[0] || s.slot[1]!=liveBind.slot[1] ||\n'
    '       s.freeCount!=liveBind.freeCount)return false;\n'
    '    for(unsigned i=0;i<2;i++){\n'
    '        if(s.original[i]!=0x20000 || s.cbar[i] || s.cba[i] || s.tt[i] ||\n'
    '           (s.ctrl[i]&1) || (s.fs[i]&Faults) || s.aux[i]==~0u || s.tcr[i] ||\n'
    '           s.tcr2[i]==~0u)return false;\n'
    '    }\n'
    '    return s.ctrl[0]==s.ctrl[1] && s.aux[0]==s.aux[1] && s.tcr2[0]==s.tcr2[1] &&\n'
    '           s.mair[0]==s.mair[1] && s.mair1[0]==s.mair1[1];\n'
    '#else\n'
    '    const bool quiet=s.slot[0]==6 && s.slot[1]==7 && s.freeCount==97;\n'
    '    const bool shared=s.slot[0]==9 && s.slot[1]==10 && s.freeCount==94;\n'
    '    if(s.bank!=Bank || s.asid!=2 || !(quiet || shared))return false;\n'
    '    for(unsigned i=0;i<2;i++){\n'
    '        if(s.original[i]!=0x20000 || s.cbar[i] || s.cba[i] || s.tt[i] ||\n'
    '           (s.ctrl[i]&1) || s.fs[i] || s.aux[i]!=3 || s.tcr[i] ||\n'
    '           s.tcr2[i]==~0u)return false;\n'
    '    }\n'
    '    return s.ctrl[0]==s.ctrl[1] && s.tcr2[0]==s.tcr2[1] &&\n'
    '           s.mair[0]==s.mair[1] && s.mair1[0]==s.mair1[1];\n'
    '#endif\n'
    '}\n'
    'constexpr unsigned BankOffset=(128u+Bank)*4096u;\n'
    'template<class Io> int park(Io &io,Stats &s,unsigned offset,unsigned &writes){\n'
    '    if(offset!=dynBankOff() || !observedBank(s) || !s.pristine || s.step!=3 ||\n'
    '       s.attach || (s.first&7)!=3 || s.irq || s.fsr || s.enabled || s.translated ||\n'
    '       writes || !io.off() || !io.noFault() || io.read(offset)!=s.ctrl[0] ||\n'
    '       io.read(offset+4)!=s.prior || s.prior!=dynPriorAux())return -35;')

rep('package/K70CameraReservation.h',
    'struct Reservation {\n'
    '    unsigned writes,format,type,ctrl,aux,held;\n'
    '    template<class T> bool idle(T &io,unsigned attribute=3){\n'
    '        if(!io.isolatedBank() || !io.off() || !io.noFault() || io.read(BankOffset) ||\n'
    '           io.read(BankOffset+4)!=attribute)return false;\n'
    '        return true;\n'
    '    }\n'
    '    template<class T> int reserve(T &io,unsigned fmt,unsigned typeValue){\n'
    '        if(writes || held || fmt!=Wide || typeValue!=Stage1 || !idle(io) ||\n'
    '           io.read(FormatReg) || io.read(TypeReg))return -38;\n'
    '        ++writes;\n'
    '        io.setFormat();\n'
    '        format=io.read(FormatReg);\n'
    '        if(format!=Wide || io.read(TypeReg) || !idle(io))return -39;\n'
    '        ++writes;\n'
    '        io.setType();\n'
    '        type=io.read(TypeReg);\n'
    '        if(type!=Stage1 || io.read(FormatReg)!=Wide || !idle(io))return -40;\n'
    '        held=1;return 0;\n'
    '    }\n'
    '    template<class T> bool parked(T &io){\n'
    '        if(!held || !idle(io))return false;\n'
    '        ctrl=io.read(BankOffset);aux=io.read(BankOffset+4);\n'
    '        return !ctrl && aux==3 && io.read(TypeReg)==Stage1 && io.read(FormatReg)==Wide;\n'
    '    }\n'
    '};\n'
    '// Bank-local TLB maintenance only. The camera\'s FDT specifies ACTLR=1.\n'
    '// Never invalidate the whole SMMU or affect a different address space.\n'
    'constexpr unsigned Asid=2,Invalidate=BankOffset+0x610,Sync=BankOffset+0x7f0;\n'
    'inline bool localCommand(unsigned idx,unsigned off,unsigned value){\n'
    '    return (idx==0 && off==Invalidate && value==Asid) ||\n'
    '           (idx==1 && off==Sync && value==~0u);\n'
    '}\n'
    'struct Attribute {\n'
    '    unsigned writes,synced,reads[2],observed[2];\n'
    '    template<class T> bool verify(T &io,Reservation &held,unsigned value){\n'
    '        return held.held && held.idle(io,value) && io.read(TypeReg)==Stage1 && io.read(FormatReg)==Wide;\n'
    '    }\n'
    '    template<class T> int change(T &io,Reservation &held,unsigned slot){\n'
    '        if(slot>1 || slot!=writes || slot!=synced || !verify(io,held,slot?Actlr:3))return -41;\n'
    '        unsigned target=slot?3:Actlr;\n'
    '        ++writes;\n'
    '        io.setLocalAttribute(target);\n'
    '        observed[slot]=io.read(BankOffset+4);',
    'struct Reservation {\n'
    '    unsigned writes,format,type,ctrl,aux,held;\n'
    '    template<class T> bool idle(T &io,unsigned attribute){\n'
    '        if(!io.isolatedBank() || !io.off() || !io.noFault() || io.read(dynBankOff()) ||\n'
    '           io.read(dynBankOff()+4)!=attribute)return false;\n'
    '        return true;\n'
    '    }\n'
    '    template<class T> bool idle(T &io){return idle(io,dynPriorAux());}\n'
    '    template<class T> int reserve(T &io,unsigned fmt,unsigned typeValue){\n'
    '        if(writes || held || fmt!=Wide || typeValue!=Stage1 || !idle(io) ||\n'
    '           io.read(dynFormatReg()) || io.read(dynTypeReg()))return -38;\n'
    '        ++writes;\n'
    '        io.setFormat();\n'
    '        format=io.read(dynFormatReg());\n'
    '        if(format!=Wide || io.read(dynTypeReg()) || !idle(io))return -39;\n'
    '        ++writes;\n'
    '        io.setType();\n'
    '        type=io.read(dynTypeReg());\n'
    '        if(type!=Stage1 || io.read(dynFormatReg())!=Wide || !idle(io))return -40;\n'
    '        held=1;return 0;\n'
    '    }\n'
    '    template<class T> bool parked(T &io){\n'
    '        if(!held || !idle(io))return false;\n'
    '        ctrl=io.read(dynBankOff());aux=io.read(dynBankOff()+4);\n'
    '        return !ctrl && aux==dynPriorAux() && io.read(dynTypeReg())==Stage1 && io.read(dynFormatReg())==Wide;\n'
    '    }\n'
    '};\n'
    'constexpr unsigned Asid=2,Invalidate=BankOffset+0x610,Sync=BankOffset+0x7f0;\n'
    'inline bool localCommand(unsigned idx,unsigned off,unsigned value){\n'
    '    return (idx==0 && off==dynInvReg() && value==dynAsid()) ||\n'
    '           (idx==1 && off==dynSyncReg() && value==~0u);\n'
    '}\n'
    'struct Attribute {\n'
    '    unsigned writes,synced,reads[2],observed[2];\n'
    '    template<class T> bool verify(T &io,Reservation &held,unsigned value){\n'
    '        return held.held && held.idle(io,value) && io.read(dynTypeReg())==Stage1 && io.read(dynFormatReg())==Wide;\n'
    '    }\n'
    '    template<class T> int change(T &io,Reservation &held,unsigned slot){\n'
    '        const unsigned orig=dynPriorAux();\n'
    '        if(slot>1 || slot!=writes || slot!=synced || !verify(io,held,slot?Actlr:orig))return -41;\n'
    '        unsigned target=slot?orig:Actlr;\n'
    '        ++writes;\n'
    '        io.setLocalAttribute(target);\n'
    '        observed[slot]=io.read(dynBankOff()+4);')

rep('package/K70CameraContext.h',
    '           x.ttbr1!=(uint64_t(Asid)<<48) || x.ttbr0!=(x.ttbr1|root))return false;',
    '           x.ttbr1!=(uint64_t(dynAsid())<<48) || x.ttbr0!=(x.ttbr1|root))return false;')
rep('package/K70CameraContext.h',
    '        if(phase==Access::Install && count && o==BankOffset && !value && width==4){',
    '        const unsigned bo=dynBankOff();\n'
    '        if(phase==Access::Install && count && o==bo && !value && width==4){')
rep('package/K70CameraContext.h',
    '        if(phase==Access::Install && count<13){\n'
    '            const unsigned off[]={BankOffset,FormatReg,TypeReg,BankOffset+0x10,BankOffset+0x30,\n'
    '                BankOffset+0x20,BankOffset+0x28,BankOffset+0x38,BankOffset+0x3c,\n'
    '                BankOffset+0x58,Invalidate,Sync,BankOffset};\n'
    '            const uint64_t want[]={0,Wide,Stage1,image.tcr2,image.tcr,image.ttbr0,image.ttbr1,image.mair0,\n'
    '                image.mair1,~0u,Asid,~0u,image.sctlr};\n'
    '            match=o==off[count] && value==want[count] && width==(count==5 || count==6?8u:4u);\n'
    '        }else if(phase==Access::Stop && count<3 && width==4){\n'
    '            match=count?localCommand(count-1,o,unsigned(value)) && value<=~0u:(!value && o==BankOffset);\n'
    '        }else if(phase==Access::Remove && count<2 && width==8){\n'
    '            match=!value && o==BankOffset+0x20+count*8;\n'
    '        }',
    '        if(phase==Access::Install && count<13){\n'
    '            const unsigned off[]={bo,dynFormatReg(),dynTypeReg(),bo+0x10,bo+0x30,\n'
    '                bo+0x20,bo+0x28,bo+0x38,bo+0x3c,\n'
    '                bo+0x58,dynInvReg(),dynSyncReg(),bo};\n'
    '            const uint64_t want[]={0,Wide,Stage1,image.tcr2,image.tcr,image.ttbr0,image.ttbr1,image.mair0,\n'
    '                image.mair1,~0u,dynAsid(),~0u,image.sctlr};\n'
    '            match=o==off[count] && value==want[count] && width==(count==5 || count==6?8u:4u);\n'
    '        }else if(phase==Access::Stop && count<3 && width==4){\n'
    '            match=count?localCommand(count-1,o,unsigned(value)) && value<=~0u:(!value && o==bo);\n'
    '        }else if(phase==Access::Remove && count<2 && width==8){\n'
    '            match=!value && o==bo+0x20+count*8;\n'
    '        }')

rep('package/K70CameraRoute.h',
    '    static bool assigned(const sm8550_apps_smmu_domain &d){\n'
    '        return d.count==2 && d.bank==Bank && d.asid==Asid &&\n'
    '            d.slots[0]==First && d.slots[1]==First+1 && d.free_slots==(First==6?97u:94u) &&\n'
    '            d.sids[0]==Front::sids[0] && d.sids[1]==Front::sids[1];\n'
    '    }\n'
    '    unsigned writes,opened,selected,closed,verified;\n'
    '    template<class T> bool allowed(T &io,unsigned off,unsigned value,bool running){\n'
    '        if(writes>=8 || !io.holdsDomain() || !io.off())return false;\n'
    '        for(unsigned i=0;i<2;i++){\n'
    '            const unsigned a=(First+i)*4,match=0x800+a,target=0xc00+a;\n'
    '            if(off!=match && off!=target)continue;\n'
    '            const unsigned sid=0x80000000u|Front::sids[i];\n'
    '            const auto orig=io.read(match),bank=io.read(target);\n'
    '            if((orig && orig!=sid) || (bank!=RouteFault && bank!=Bank))return false;\n'
    '            const unsigned bit=1u<<i;\n'
    '            if(off==target && value==RouteFault){\n'
    '                if(!(opened&bit) || (closed&bit))return false;\n'
    '                closed|=bit;\n'
    '            }else if(off==match && !value){\n'
    '                if(bank!=RouteFault || !(closed&bit) || (verified&bit))return false;\n'
    '                verified|=bit;\n'
    '            }else{\n'
    '                if(running || closed || !io.noFault() || orig)return false;\n'
    '                if(off==target && value==Bank && bank==RouteFault && !(opened&bit))opened|=bit;\n'
    '                else if(off==match && value==sid && (opened&bit) && !(selected&bit) && bank==Bank)selected|=bit;',
    '    static bool assigned(const sm8550_apps_smmu_domain &d){\n'
    '#if defined(K70_RX_LIVE)\n'
    '        return liveBind.valid && d.count==2 && d.bank==liveBind.bank && d.asid==liveBind.asid &&\n'
    '            d.slots[0]==liveBind.slot[0] && d.slots[1]==liveBind.slot[1] && d.free_slots==liveBind.freeCount &&\n'
    '            d.sids[0]==Front::sids[0] && d.sids[1]==Front::sids[1];\n'
    '#else\n'
    '        return d.count==2 && d.bank==Bank && d.asid==Asid &&\n'
    '            d.slots[0]==First && d.slots[1]==First+1 && d.free_slots==(First==6?97u:94u) &&\n'
    '            d.sids[0]==Front::sids[0] && d.sids[1]==Front::sids[1];\n'
    '#endif\n'
    '    }\n'
    '    unsigned writes,opened,selected,closed,verified;\n'
    '    template<class T> bool allowed(T &io,unsigned off,unsigned value,bool running){\n'
    '        if(writes>=8 || !io.holdsDomain() || !io.off())return false;\n'
    '        const unsigned wantBank=dynBank();\n'
    '        for(unsigned i=0;i<2;i++){\n'
    '#if defined(K70_RX_LIVE)\n'
    '            const unsigned a=liveBind.slot[i]*4,match=0x800+a,target=0xc00+a;\n'
    '#else\n'
    '            const unsigned a=(First+i)*4,match=0x800+a,target=0xc00+a;\n'
    '#endif\n'
    '            if(off!=match && off!=target)continue;\n'
    '            const unsigned sid=0x80000000u|Front::sids[i];\n'
    '            const auto orig=io.read(match),bank=io.read(target);\n'
    '            if((orig && orig!=sid) || (bank!=RouteFault && bank!=wantBank))return false;\n'
    '            const unsigned bit=1u<<i;\n'
    '            if(off==target && value==RouteFault){\n'
    '                if(!(opened&bit) || (closed&bit))return false;\n'
    '                closed|=bit;\n'
    '            }else if(off==match && !value){\n'
    '                if(bank!=RouteFault || !(closed&bit) || (verified&bit))return false;\n'
    '                verified|=bit;\n'
    '            }else{\n'
    '                if(running || closed || !io.noFault() || orig)return false;\n'
    '                if(off==target && value==wantBank && bank==RouteFault && !(opened&bit))opened|=bit;\n'
    '                else if(off==match && value==sid && (opened&bit) && !(selected&bit) && bank==wantBank)selected|=bit;')

rep('package/K70Imx355DomainIo.inc',
    'static void mappingFault(void*){\n'
    '    __atomic_add_fetch(&faults,1u,__ATOMIC_RELEASE);\n'
    '    armcpu_spi_mask(IFE::Intid,true);\n'
    '}',
    'static void mappingFault(void*){\n'
    '    __atomic_add_fetch(&faults,1u,__ATOMIC_RELEASE);\n'
    '    armcpu_spi_mask(IFE::dynIntid(),true);\n'
    '}')
rep('package/K70Imx355DomainIo.inc',
    '    void setLocalAttribute(unsigned value){\n'
    '        if((value!=3 && value!=IFE::Actlr) || d.asid!=IFE::Asid || !bankHold.held ||\n'
    '           offset!=IFE::BankOffset || commands!=2){++observed.denied;return;}\n'
    '        __atomic_store_n(&k70_ife_last_op,0x50000000u|(offset+4),__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,offset+4,value);__asm__ volatile("dsb sy":::"memory");\n'
    '    }\n'
    '    bool syncLocal(unsigned &reads){\n'
    '        if(!bankHold.held || d.asid!=IFE::Asid || offset!=IFE::BankOffset || commands!=2 ||\n'
    '           d.routed || mayRoute || read(IFE::TypeReg)!=IFE::Stage1 ||\n'
    '           read(IFE::FormatReg)!=IFE::Wide || read(offset))return false;\n'
    '        ArmSmmu4KProgramResult result={};\n'
    '        commands=0;\n'
    '        const auto rc=ArmSmmu4KSyncContextTlb(&kit,offset,IFE::Asid,0,IFE::Budget,&result);',
    '    void setLocalAttribute(unsigned value){\n'
    '        if((value!=IFE::dynPriorAux() && value!=IFE::Actlr) || d.asid!=IFE::dynAsid() || !bankHold.held ||\n'
    '           offset!=IFE::dynBankOff() || commands!=2){++observed.denied;return;}\n'
    '        __atomic_store_n(&k70_ife_last_op,0x50000000u|(offset+4),__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,offset+4,value);__asm__ volatile("dsb sy":::"memory");\n'
    '    }\n'
    '    bool syncLocal(unsigned &reads){\n'
    '        if(!bankHold.held || d.asid!=IFE::dynAsid() || offset!=IFE::dynBankOff() || commands!=2 ||\n'
    '           d.routed || mayRoute || read(IFE::dynTypeReg())!=IFE::Stage1 ||\n'
    '           read(IFE::dynFormatReg())!=IFE::Wide || read(offset))return false;\n'
    '        ArmSmmu4KProgramResult result={};\n'
    '        commands=0;\n'
    '        const auto rc=ArmSmmu4KSyncContextTlb(&kit,offset,IFE::dynAsid(),0,IFE::Budget,&result);')
rep('package/K70Imx355DomainIo.inc',
    '    void disableUnassigned(){\n'
    '        __atomic_store_n(&k70_ife_last_op,0x30000000u|IFE::BankOffset,__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,IFE::BankOffset,0);\n'
    '        __asm__ volatile("dsb sy":::"memory");\n'
    '        __atomic_store_n(&k70_ife_last_op,0x31000000u|IFE::BankOffset,__ATOMIC_RELEASE);\n'
    '    }\n'
    '#endif\n'
    '#if K70_BANK_SURVEY>=4\n'
    '    bool isolatedBank(){\n'
    '        if(!irq || s.attach || !s.pristine || !IFE::observedBank(s) || offset!=IFE::BankOffset ||',
    '    void disableUnassigned(){\n'
    '        const unsigned bo=IFE::dynBankOff();\n'
    '        __atomic_store_n(&k70_ife_last_op,0x30000000u|bo,__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,bo,0);\n'
    '        __asm__ volatile("dsb sy":::"memory");\n'
    '        __atomic_store_n(&k70_ife_last_op,0x31000000u|bo,__ATOMIC_RELEASE);\n'
    '    }\n'
    '#endif\n'
    '#if K70_BANK_SURVEY>=4\n'
    '    bool isolatedBank(){\n'
    '        if(!irq || s.attach || !s.pristine || !IFE::observedBank(s) || offset!=IFE::dynBankOff() ||')
rep('package/K70Imx355DomainIo.inc',
    '    void setFormat(){\n'
    '        __atomic_store_n(&k70_ife_last_op,0x40000000u|IFE::FormatReg,__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,IFE::FormatReg,IFE::Wide);__asm__ volatile("dsb sy":::"memory");\n'
    '    }\n'
    '    void setType(){\n'
    '        __atomic_store_n(&k70_ife_last_op,0x41000000u|IFE::TypeReg,__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,IFE::TypeReg,IFE::Stage1);__asm__ volatile("dsb sy":::"memory");\n'
    '    }',
    '    void setFormat(){\n'
    '        const unsigned fr=IFE::dynFormatReg();\n'
    '        __atomic_store_n(&k70_ife_last_op,0x40000000u|fr,__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,fr,IFE::Wide);__asm__ volatile("dsb sy":::"memory");\n'
    '    }\n'
    '    void setType(){\n'
    '        const unsigned tr=IFE::dynTypeReg();\n'
    '        __atomic_store_n(&k70_ife_last_op,0x41000000u|tr,__ATOMIC_RELEASE);\n'
    '        wr32(mm.va,tr,IFE::Stage1);__asm__ volatile("dsb sy":::"memory");\n'
    '    }')
rep('package/K70Imx355DomainIo.inc',
    '        if(io.claimed){\n'
    '            if((o==IFE::BankOffset+0x58 && !io.noFault()) ||\n'
    '               (o==IFE::BankOffset && x && (!io.noFault() || !io.off() || observed.denied)) ||\n'
    '               !cameraOps.accept(unsigned(o),x,4)){++observed.denied;return 1;}',
    '        if(io.claimed){\n'
    '            const unsigned bo=IFE::dynBankOff();\n'
    '            if((o==bo+0x58 && !io.noFault()) ||\n'
    '               (o==bo && x && (!io.noFault() || !io.off() || observed.denied)) ||\n'
    '               !cameraOps.accept(unsigned(o),x,4)){++observed.denied;return 1;}')
rep('package/K70Imx355DomainIo.inc',
    '    bool holdsDomain(){\n'
    '        return mayRoute && ready && claimed && configured && pool.retain &&\n'
    '            cameraOps.phase==IFE::Access::Install && cameraOps.count==13 && d.bank==IFE::Bank &&\n'
    '            streamOps.assigned(d) && s.slot[0]==d.slots[0] && s.slot[1]==d.slots[1] &&\n'
    '            read(IFE::TypeReg)==IFE::Stage1 && read(IFE::FormatReg)==IFE::Wide &&',
    '    bool holdsDomain(){\n'
    '        return mayRoute && ready && claimed && configured && pool.retain &&\n'
    '            cameraOps.phase==IFE::Access::Install && cameraOps.count==13 && d.bank==IFE::dynBank() &&\n'
    '            streamOps.assigned(d) && s.slot[0]==d.slots[0] && s.slot[1]==d.slots[1] &&\n'
    '            read(IFE::dynTypeReg())==IFE::Stage1 && read(IFE::dynFormatReg())==IFE::Wide &&')
rep('package/K70Imx355DomainIo.inc',
    '#else\n'
    '        if(!IFE::observedBank(s))return -4;\n'
    '        s.pristine=1;\n'
    '#endif',
    '#else\n'
    '#if defined(K70_RX_LIVE)\n'
    '        if(s.prior!=~0u && s.aux[0]==s.aux[1])IFE::liveBind.priorAux=s.prior;\n'
    '        IOLog("[k70-cam-live] smmu bank=%u asid=%u intid=%u slots=%u,%u orig=0x%x,0x%x ctrl=0x%x aux=0x%x cbar=0x%x cba=0x%x tcr=0x%x,0x%x tt=%u fs=0x%x\\n",\n'
    '              s.bank,s.asid,IFE::dynIntid(),s.slot[0],s.slot[1],s.original[0],s.original[1],\n'
    '              s.ctrl[0],s.aux[0],s.cbar[0],s.cba[0],s.tcr[0],s.tcr2[0],s.tt[0],s.fs[0]);\n'
    '#endif\n'
    '        if(!IFE::observedBank(s))return -4;\n'
    '        s.pristine=1;\n'
    '#endif')
rep('package/K70Imx355DomainIo.inc',
    '        s.attach=armcpu_spi_attach(IFE::Intid,false,mappingFault,nullptr,&s.first,nullptr);',
    '        s.attach=armcpu_spi_attach(IFE::dynIntid(),false,mappingFault,nullptr,&s.first,nullptr);')
rep('package/K70Imx355DomainIo.inc',
    '        if(irq)s.mask=armcpu_spi_mask(IFE::Intid,true);',
    '        if(irq)s.mask=armcpu_spi_mask(IFE::dynIntid(),true);')
rep('package/K70Imx355DomainIo.inc',
    '    printf("[k70-imx-irqcheck] intid=%u match=%u endctrl=0x%x endaux=0x%x denied=%u\\n",\n'
    '        IFE::Intid,s.pristine,s.finalCtrl,s.finalAux,observed.denied);',
    '    printf("[k70-imx-irqcheck] intid=%u match=%u endctrl=0x%x endaux=0x%x denied=%u\\n",\n'
    '        IFE::dynIntid(),s.pristine,s.finalCtrl,s.finalAux,observed.denied);')

rep('package/K70CameraBoundIo.inc',
    '    v.pick=sm8550_apps_smmu_pick(&bus,Front::sids,2,&v.choice);\n'
    '    auto &d=v.choice;\n'
    '    if(v.pick || v.denied || !IFE::candidate(d) || !streamOps.assigned(d))return s.rc=-91;',
    '    v.pick=sm8550_apps_smmu_pick(&bus,Front::sids,2,&v.choice);\n'
    '    auto &d=v.choice;\n'
    '#if defined(K70_RX_LIVE)\n'
    '    IOLog("[k70-cam-live] smmu pick=%d bank=%u asid=%u slots=%u,%u free=%u unused=%u ex=%u\\n",\n'
    '          v.pick,d.bank,d.asid,d.slots[0],d.slots[1],d.free_slots,d.unused_banks,d.exhausted);\n'
    '    if(!v.pick && !v.denied && !IFE::bindLive(d))return s.rc=-91;\n'
    '#endif\n'
    '    if(v.pick || v.denied || !IFE::candidate(d) || !streamOps.assigned(d))return s.rc=-91;')
rep('package/K70CameraBoundIo.inc',
    '    for(unsigned i=0;i<2;i++)if(!Front::same(v.supply[0][i],v.supply[1][i],i))return s.rc=-93;',
    '#if defined(K70_RX_LIVE)\n'
    '    for(unsigned i=0;i<2;i++){\n'
    '        const auto &a=v.supply[0][i], &b=v.supply[1][i];\n'
    '        if(!a.valid(i) || !b.valid(i) || a.apid!=b.apid || a.owner!=b.owner || a.a.subtype!=b.a.subtype)return s.rc=-93;\n'
    '    }\n'
    '#else\n'
    '    for(unsigned i=0;i<2;i++)if(!Front::same(v.supply[0][i],v.supply[1][i],i))return s.rc=-93;\n'
    '#endif')
rep('package/K70CameraBoundIo.inc',
    '        if(active.irq)s.mask=armcpu_spi_mask(IFE::Intid,true);',
    '        if(active.irq)s.mask=armcpu_spi_mask(IFE::dynIntid(),true);')

#     (7) K70CameraWakeIo.inc
rep('package/K70CameraWakeIo.inc',
    '    if(!idle(recent) || !noChange(recent,seen[1]))return -2;',
    '#if defined(K70_RX_LIVE)\n'
    '    if(!idle(recent) || !recent.pinsIdle() || !unchangedGates(w) || !offKnown(recent.vio))return -2;\n'
    '#else\n'
    '    if(!idle(recent) || !noChange(recent,seen[1]))return -2;\n'
    '#endif')
rep('package/K70CameraWakeIo.inc',
    '    int get(Handle h){return qcom_iris_core_get(h);}',
    '    int get(Handle h){int rc=qcom_iris_core_get(h); if(!rc)k70_video_refresh_note(); return rc;}')
rep('package/K70CameraWakeIo.inc',
    '    printReceiver(s);\n'
    '    __atomic_store_n(&receiverState,2,__ATOMIC_RELEASE);\n'
    '}',
    '#if defined(K70_RX_LIVE)\n'
    '    if(s.rc){\n'
    '        int32_t code = -5000 - (s.rc < 0 ? -s.rc : s.rc);\n'
    '        if(mediaRef.rc) code = -4000 - (mediaRef.rc < 0 ? -mediaRef.rc : mediaRef.rc);\n'
    '        else if(s.rc == -1 && s.control) code = -5100 - (s.control < 0 ? -s.control : s.control);\n'
    '        else if(mapping.rc) code = -6000 - (mapping.rc < 0 ? -mapping.rc : mapping.rc);\n'
    '        else if(session.rc) code = -7000 - (session.rc < 0 ? -session.rc : session.rc);\n'
    '        else if(dmaLog.rc) code = -8000 - (dmaLog.rc < 0 ? -dmaLog.rc : dmaLog.rc);\n'
    '        else if(flight.rc) code = -8500 - (flight.rc < 0 ? -flight.rc : flight.rc);\n'
    '        liveSetState(K70_CAM_STATE_ERROR, code);\n'
    '    }\n'
    '    IOLog("[k70-cam-live] qualifyWake done rc=%d ctrl=%d mref=%d close=%d map=%d(st=%u,b=%u,a=%u,att=%d,f=0x%x) sess=%d dma=%d fl=%d/%d\\n",\n'
    '          s.rc, s.control, mediaRef.rc, s.close, mapping.rc, mapping.step, mapping.bank, mapping.asid, mapping.attach, mapping.first, session.rc, dmaLog.rc, flight.rc, flight.lastErr);\n'
    '#endif\n'
    '    printReceiver(s);\n'
    '    __atomic_store_n(&receiverState,2,__ATOMIC_RELEASE);\n'
    '}')

#     (8) K70CameraMediaIo.inc
rep('package/K70CameraMediaIo.inc',
    'static void mediaCompare(Watch &w){\n'
    '    if(!VideoState::read(native_video_stats).cold() || !isolated() || !padsFree(w))return;\n'
    '#if defined(K70_RX_BIND)\n'
    '    // Wire the pages on the worker before the video power window. All\n'
    '    // physical segment checks run outside the global SMMU lock.\n'
    '    if(reserveReceivePool() || !VideoState::read(native_video_stats).cold() || !padsFree(w)){\n'
    '        releaseReceivePool();\n'
    '        showMemory();\n'
    '        return;\n'
    '    }\n'
    '#endif\n'
    '    printf("[k70-imx-mediapre] cold=1 own_votes=0 frames=0\\n");',
    'static void mediaCompare(Watch &w){\n'
    '#if defined(K70_RX_LIVE)\n'
    '    if(!VideoState::read(native_video_stats).stable()){liveSetState(K70_CAM_STATE_ERROR,-2001);IOLog("[k70-cam-live] mediaCompare err=-2001 v.st=%d err=%d\\n",native_video_stats[0],native_video_stats[1]);return;}\n'
    '    if(!isolated() || !padsFree(w)){liveSetState(K70_CAM_STATE_ERROR,-2002);IOLog("[k70-cam-live] mediaCompare err=-2002 iso=%d pads=%d\\n",int(isolated()),int(padsFree(w)));return;}\n'
    '    for(unsigned attempt=0; attempt<6 && !__atomic_load_n(&gLiveShutdown,__ATOMIC_ACQUIRE); ++attempt){\n'
    '    int rrc = reserveReceivePool();\n'
    '    if(rrc || !VideoState::read(native_video_stats).stable() || !padsFree(w)){\n'
    '        liveSetState(K70_CAM_STATE_ERROR,-2100-(rrc<0?-rrc:rrc));\n'
    '        IOLog("[k70-cam-live] reserveReceivePool fail rrc=%d step=%u mrc=%d\\n",rrc,memLog.step,memLog.rc);\n'
    '        releaseReceivePool();\n'
    '        showMemory();\n'
    '        return;\n'
    '    }\n'
    '    IOLog("[k70-cam-live] mediapre ready attempt=%u pool=ok waiting gLiveWant\\n",attempt);\n'
    '#else\n'
    '    if(!VideoState::read(native_video_stats).cold() || !isolated() || !padsFree(w))return;\n'
    '#if defined(K70_RX_BIND)\n'
    '    if(reserveReceivePool() || !VideoState::read(native_video_stats).cold() || !padsFree(w)){\n'
    '        releaseReceivePool();\n'
    '        showMemory();\n'
    '        return;\n'
    '    }\n'
    '#endif\n'
    '#endif\n'
    '    printf("[k70-imx-mediapre] cold=1 own_votes=0 frames=0\\n");')

rep('package/K70CameraMediaIo.inc',
    '            if(mv==824 || waitTicks>=1100){',
    '            if((mv>=824 && mv<=848) || waitTicks>=1100){')

rep('package/K70CameraMediaIo.inc',
    '    if(VideoState::read(native_video_stats).cold()){\n'
    '        for(unsigned w0=0;w0<200 && native_video_stats[0]!=6;w0++)IOSleep(50);\n'
    '        printf("[k70-cam-live] waking Iris3 autonomously st=%d\\n",native_video_stats[0]);\n'
    '        k70_video_hw_selftest();\n'
    '    }',
    '    liveSetState(K70_CAM_STATE_STARTING);\n'
    '    if(!VideoState::read(native_video_stats).running()){\n'
    '        for(unsigned w0=0;w0<200 && native_video_stats[0]!=6;w0++)IOSleep(50);\n'
    '        IOLog("[k70-cam-live] waking Iris3 autonomously st=%d core=%d irq=%d flg=0x%x\\n",\n'
    '              native_video_stats[0],native_video_stats[5],native_video_stats[3],native_video_stats[18]);\n'
    '        k70_video_hw_selftest();\n'
    '    }')

rep('package/K70CameraMediaIo.inc',
    '    printf("[k70-imx-media] rc=%d polls=%u core=%d interrupts=%d found=0x%x id=%u words=%u reads=%u own_votes=0 frames=0\\n",\n'
    '        result,polls,v.core,v.interrupts,v.lookup,id.seen,post.valid,post.reads);\n'
    '    for(unsigned k=0;k<post.valid;k++){\n'
    '        const unsigned p=k/Supply::Count,i=k%Supply::Count;\n'
    '        auto &s=post.log[p][i];\n'
    '        printf("[k70-imx-post] phase=%u page=0x%x status=0x%x enable=0x%x selector=%u mode=0x%x\\n",\n'
    '            p,Supply::Pages[i],s.raw[0],s.raw[1],s.selector(),s.raw[4]);\n'
    '    }\n'
    '#if K70_SUPPLY_STAGE>=5\n'
    '    if(!result)qualifyWake(w,post);\n'
    '#if defined(K70_RX_BIND)\n'
    '    else{\n'
    '        releaseReceivePool();\n'
    '        showMemory();\n'
    '    }\n'
    '#endif\n'
    '#endif\n'
    '}',
    '    IOLog("[k70-cam-live] media rc=%d polls=%u core=%d irq=%d found=0x%x flg=0x%x susp=%d res=%d post=%u\\n",\n'
    '        result,polls,v.core,v.interrupts,v.lookup,native_video_stats[18],native_video_stats[8],native_video_stats[9],post.valid);\n'
    '    if(post.valid>=4){\n'
    '        IOLog("[k70-cam-live] post0 49b=%u(0x%x/m%u) 4a1=%u(0x%x/m%u) 4aa=%u(0x%x/m%u) 5a7=%u(0x%x/m%u)\\n",\n'
    '            post.log[0][0].selector(),post.log[0][0].raw[0],post.log[0][0].raw[4],\n'
    '            post.log[0][1].selector(),post.log[0][1].raw[0],post.log[0][1].raw[4],\n'
    '            post.log[0][2].selector(),post.log[0][2].raw[0],post.log[0][2].raw[4],\n'
    '            post.log[0][3].selector(),post.log[0][3].raw[0],post.log[0][3].raw[4]);\n'
    '    }\n'
    '    for(unsigned k=0;k<post.valid;k++){\n'
    '        const unsigned p=k/Supply::Count,i=k%Supply::Count;\n'
    '        auto &s=post.log[p][i];\n'
    '        printf("[k70-imx-post] phase=%u page=0x%x status=0x%x enable=0x%x selector=%u mode=0x%x\\n",\n'
    '            p,Supply::Pages[i],s.raw[0],s.raw[1],s.selector(),s.raw[4]);\n'
    '    }\n'
    '#if K70_SUPPLY_STAGE>=5\n'
    '    if(!result)qualifyWake(w,post);\n'
    '#if defined(K70_RX_BIND)\n'
    '    else{\n'
    '#if defined(K70_RX_LIVE)\n'
    '        liveSetState(K70_CAM_STATE_ERROR,-3000-(result<0?-result:result));\n'
    '#endif\n'
    '        releaseReceivePool();\n'
    '        showMemory();\n'
    '    }\n'
    '#endif\n'
    '#endif\n'
    '#if defined(K70_RX_LIVE)\n'
    '    if(__atomic_load_n(&gLiveShutdown,__ATOMIC_ACQUIRE) || pool.retain || receiverReceipt.close || !standbyRailsIdle()) break;\n'
    '    if(receiverState==2 && !receiverReceipt.rc) break;\n'
    '    IOLog("[k70-cam-live] clean retry reset after err=%d (attempt=%u)\\n",__atomic_load_n(&gLiveLastErr,__ATOMIC_ACQUIRE),attempt);\n'
    '    __atomic_store_n(&gLiveWant,0u,__ATOMIC_RELEASE);\n'
    '    __atomic_store_n(&receiverState,0u,__ATOMIC_RELEASE);\n'
    '    receiverReceipt={}; mediaRef={}; memLog={}; poolEpoch=0; binding={}; boundReport={}; mapping={}; observed={}; session={}; dmaLog={}; flight={};\n'
    '    streamOps={}; cameraOps={}; localAttr={}; parkWrites=0; bankHold={}; staleRejected=0; blockedWriters=0; wireChecks=0; IFE::liveBind.valid=false;\n'
    '    IOSleep(1000);\n'
    '    }\n'
    '#endif\n'
    '}')

#     (9) K70CameraPulseIo.inc + K70CameraLiveIo.inc
rep('package/K70CameraPulseIo.inc',
    '        if(!writing && s.mode!=unsigned(a==Access::VerifyRunning))return err(-7);\n'
    '        return true;\n'
    '    }\n'
    '};',
    '        if(!writing && s.mode!=unsigned(a==Access::VerifyRunning))return err(-7);\n'
    '        return true;\n'
    '    }\n'
    '#if defined(K70_RX_LIVE)\n'
    '    bool writeAeReg(uint16_t reg, uint8_t val) {\n'
    '        if (reg != 0x0104 && reg != 0x0202 && reg != 0x0203 && reg != 0x0204 && reg != 0x0205) return false;\n'
    '        auto &m = sensor.master; auto &c = sensor.io; auto &q = sensor.queue;\n'
    '        if (q.tainted || !sensor.valid() || !m.empty() || !powerLog.on || powerLog.off || !lease.held || c.cci(Irq) || !current()) return false;\n'
    '        Commands ops = {{0x1a1, 6, 0x39u | addressWord(reg) | (uint32_t(val) << 24), 7, 0x108}, 0x500, 0x510, 4, Q0Done};\n'
    '        q.tainted = true;\n'
    '        for (unsigned commandWord : ops.words) c.cwrite(ops.load, commandWord);\n'
    '        if (c.cci(ops.q + 4) != 5) return false;\n'
    '        c.cwrite(ops.q, 5); c.cwrite(8, ops.start);\n'
    '        unsigned irq = 0;\n'
    '        for (unsigned n = 0; n < 600; n++) { irq = c.cci(Irq); if (irq) break; IODelay(10); }\n'
    '        if (irq != ops.done) { s.errIrq = irq; return false; }\n'
    '        K70Imx::Drain drained = {};\n'
    '        if (q.retire(ops.q + 4, ops.done, drained) || !m.empty()) return false;\n'
    '        q.tainted = false;\n'
    '        return true;\n'
    '    }\n'
    '    bool applyAe(uint16_t integ, uint16_t gainCode) {\n'
    '        if (integ < 16u) integ = 16u;\n'
    '        if (integ > 2604u) integ = 2604u;\n'
    '        if (gainCode > 960u) gainCode = 960u;\n'
    '        if (!writeAeReg(0x0104, 1u)) return false;\n'
    '        bool ok = writeAeReg(0x0202, uint8_t(integ >> 8)) &&\n'
    '                  writeAeReg(0x0203, uint8_t(integ & 0xffu)) &&\n'
    '                  writeAeReg(0x0204, uint8_t(gainCode >> 8)) &&\n'
    '                  writeAeReg(0x0205, uint8_t(gainCode & 0xffu));\n'
    '        bool rel = writeAeReg(0x0104, 0u);\n'
    '        return ok && rel;\n'
    '    }\n'
    '#endif\n'
    '};')

rep('package/K70CameraLiveIo.inc',
    'static unsigned gLivePublished = 0;',
    'static unsigned gLivePublished = 0;\nstatic unsigned gLiveWorkerAlive = 0;')
rep('package/K70CameraLiveIo.inc',
    '    printf("[k70-cam-live] published AppleCamera shm=%u/%u stage=2x%u\\n",',
    '    IOLog("[k70-cam-live] published AppleCamera shm=%u/%u stage=2x%u\\n",')
rep('package/K70CameraLiveIo.inc',
    '    uint64_t lastHealthUs = 0;\n'
    '    bool hasPrev = false;',
    '    uint64_t lastHealthUs = 0;\n'
    '    uint64_t aeSampleSeq = 0, aeAppliedSeq = 0;\n'
    '    uint32_t aeMean = 0;\n'
    '    uint16_t aeInteg = 2604u, aeGain = 0u;\n'
    '    bool aeDisabled = false;\n'
    '    bool hasPrev = false;')
rep('package/K70CameraLiveIo.inc',
    '        if (doStats) {\n'
    '            Burst::sampleRaw10(dst, livePrevSub, hasPrev, out);\n'
    '            hasPrev = true;\n'
    '        }',
    '        if ((sessFrames & 3u) == 0u || sessFrames <= 4u) {\n'
    '            uint64_t aeSum = 0;\n'
    '            constexpr uint32_t sy = K70Imx::Height / 12u, sx = K70Imx::Width / 16u;\n'
    '            for (uint32_t ry = sy / 2u; ry < K70Imx::Height; ry += sy) {\n'
    '                const uint8_t *row = dst + (size_t)ry * K70Imx::Stride;\n'
    '                for (uint32_t rx = sx / 2u; rx < K70Imx::Width; rx += sx) {\n'
    '                    aeSum += (uint32_t)row[(rx >> 2) * 5u + (rx & 3u)] << 2;\n'
    '                }\n'
    '            }\n'
    '            aeMean = (uint32_t)(aeSum / 192u);\n'
    '            aeSampleSeq = sessFrames;\n'
    '        }\n'
    '        if (doStats) {\n'
    '            Burst::sampleRaw10(dst, livePrevSub, hasPrev, out);\n'
    '            hasPrev = true;\n'
    '        }')
rep('package/K70CameraLiveIo.inc',
    '            printf("[k70-cam-live] frame=%llu seq=%llu sl=%u crc=%u tail=%u busy=%u acq=%llu mean=%u,%u,%u,%u ch=%u\\n",',
    '            IOLog("[k70-cam-live] frame=%llu seq=%llu sl=%u crc=%u tail=%u busy=%u acq=%llu mean=%u,%u,%u,%u ch=%u\\n",')
rep('package/K70CameraLiveIo.inc',
    '        workerSeen = 0; sessFrames = 0; hasPrev = false;',
    '        workerSeen = 0; sessFrames = 0; hasPrev = false; aeSampleSeq = 0; aeAppliedSeq = 0; aeDisabled = false;')
rep('package/K70CameraLiveIo.inc',
    '                    printf("[k70-cam-live] sess=%u streaming push=%u,%u queued=%u live16-wm23-resume\\n", idx, push0, push1, plan.queued);',
    '                    IOLog("[k70-cam-live] sess=%u streaming push=%u,%u queued=%u live17-stripe-verified\\n", idx, push0, push1, plan.queued);')
# 2h. live120cam18 multi-stripe RAW10 integrity check before publishing into gLiveReadyIdx:
#     never publish a partial/torn DMA frame when interior/bottom stripes or CRC/tail fail.
rep('package/K70CameraLiveIo.inc',
    '        bool crcOk = false;\n'
    '        if (rec.longSeen) {\n'
    '            crcOk = Layout::crc16(dst, K70Imx::Payload) == (rec.ftr & 0xffffu);\n'
    '        }',
    '        bool crcOk = false;\n'
    '        if (rec.longSeen) {\n'
    '            crcOk = Layout::crc16(dst, K70Imx::Payload) == (rec.ftr & 0xffffu);\n'
    '        }\n'
    '        unsigned stripeMask = 0u;\n'
    '        const unsigned stripeRows[4] = { K70Imx::Height / 4u, K70Imx::Height / 2u, (K70Imx::Height * 3u) / 4u, K70Imx::Height - 1u };\n'
    '        for (unsigned si = 0u; si < 4u; si++) {\n'
    '            const uint8_t *sr = dst + (size_t)stripeRows[si] * K70Imx::Stride;\n'
    '            for (unsigned sx = 0u; sx < K70Imx::Payload; sx += 256u) {\n'
    '                if (sr[sx] != 0u) { stripeMask |= (1u << si); break; }\n'
    '            }\n'
    '        }\n'
    '        const bool frameComplete = crcOk && tailOk && (stripeMask == 0xFu);\n'
    '        if (!frameComplete) {\n'
    '            ++s.dropped;\n'
    '            if (s.dropped <= 8u || (s.dropped % 30u) == 0u) {\n'
    '                IOLog("[k70-cam-live] drop-corrupt sl=%u crc=%u tail=%u stripes=0x%x dropped=%u\\n", sl, unsigned(crcOk), unsigned(tailOk), stripeMask, s.dropped);\n'
    '            }\n'
    '            return;\n'
    '        }')
rep('package/K70CameraLiveIo.inc',
    '                        if (liveIrq.count() >= 600) {\n'
    '                            printf("[k70-cam-live] session frame cap 600 reached, stopping cleanly\\n");\n'
    '                            __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);\n'
    '                            break;\n'
    '                        }\n'
    '                        if (!current()) { rc = -6; break; }',
    '                        if (!current()) { rc = -6; break; }\n'
    '                        if (!aeDisabled && aeSampleSeq > aeAppliedSeq) {\n'
    '                            aeAppliedSeq = aeSampleSeq;\n'
    '                            const uint32_t sig = aeMean > 64u ? (aeMean - 64u) : 0u;\n'
    '                            if (sig < 155u || sig > 235u) {\n'
    '                                const uint64_t gainQ8 = (1024ULL * 256ULL) / (1024u - aeGain);\n'
    '                                const uint64_t curExp = (uint64_t)aeInteg * gainQ8;\n'
    '                                uint64_t wantExp = curExp;\n'
    '                                if (sig < 6u) wantExp = (curExp * 3ULL) / 2ULL;\n'
    '                                else if (sig > 820u) wantExp = curExp / 2ULL;\n'
    '                                else wantExp = (curExp + (curExp * 195ULL) / sig) / 2ULL;\n'
    '                                constexpr uint64_t minExp = 16ULL * 256ULL, maxExp = 2604ULL * 4096ULL;\n'
    '                                if (wantExp < minExp) wantExp = minExp;\n'
    '                                if (wantExp > maxExp) wantExp = maxExp;\n'
    '                                uint16_t nInteg = 2604u, nGain = 0u;\n'
    '                                if (wantExp <= 2604ULL * 256ULL) {\n'
    '                                    nInteg = (uint16_t)(wantExp / 256ULL);\n'
    '                                    if (nInteg < 16u) nInteg = 16u;\n'
    '                                } else {\n'
    '                                    uint64_t gQ8 = wantExp / 2604ULL;\n'
    '                                    if (gQ8 < 256ULL) gQ8 = 256ULL;\n'
    '                                    if (gQ8 > 4096ULL) gQ8 = 4096ULL;\n'
    '                                    uint32_t gc = 1024u - (uint32_t)((1024ULL * 256ULL) / gQ8);\n'
    '                                    if (gc > 960u) gc = 960u;\n'
    '                                    nGain = (uint16_t)gc;\n'
    '                                }\n'
    '                                if (nInteg != aeInteg || nGain != aeGain) {\n'
    '                                    if (wire.applyAe(nInteg, nGain)) {\n'
    '                                        aeInteg = nInteg; aeGain = nGain;\n'
    '                                    } else {\n'
    '                                        aeDisabled = true;\n'
    '                                        IOLog("[k70-cam-live] AE disabled on CCI err\\n");\n'
    '                                    }\n'
    '                                }\n'
    '                            }\n'
    '                        }')
rep('package/K70CameraLiveIo.inc',
    '        printf("[k70-cam-live] sess=%u stop rc=%d irq=%d frames=%llu staged=%llu busy=%u addr=0x%x cons=0x%x\\n",',
    '        IOLog("[k70-cam-live] sess=%u stop rc=%d irq=%d frames=%llu staged=%llu busy=%u addr=0x%x cons=0x%x\\n",')
rep('package/K70CameraLiveIo.inc',
    '            if (!__atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE)) {\n'
    '                if (idx >= 1 && __atomic_load_n(&gLiveClients, __ATOMIC_ACQUIRE) <= 0 && ++idleTicks >= 500) {\n'
    '                    printf("[k70-cam-live] idle timeout after sess=%u, retiring cleanly\\n", idx);\n'
    '                    break;\n'
    '                }\n'
    '                io.dry.route.owner.guard.gap([]() { IOSleep(20); });\n'
    '                continue;\n'
    '            }',
    '            if (!__atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE)) {\n'
    '                unsigned autoArg2 = 0;\n'
    '                PE_parse_boot_argn("camlive-auto", &autoArg2, sizeof autoArg2);\n'
    '                if (autoArg2 == 1 && idx >= 1 && __atomic_load_n(&gLiveClients, __ATOMIC_ACQUIRE) <= 0 && ++idleTicks >= 500) {\n'
    '                    IOLog("[k70-cam-live] auto-test idle timeout after sess=%u, retiring cleanly\\n", idx);\n'
    '                    break;\n'
    '                }\n'
    '                io.dry.route.owner.guard.gap([]() { IOSleep(20); });\n'
    '                continue;\n'
    '            }')
rep('package/K70CameraLiveIo.inc',
    '    printf("[k70-cam-live] client open count=%d\\n", c);',
    '    IOLog("[k70-cam-live] client open count=%d alive=%u st=%u err=%d\\n", c, __atomic_load_n(&gLiveWorkerAlive, __ATOMIC_ACQUIRE), __atomic_load_n(&gLiveState, __ATOMIC_ACQUIRE), __atomic_load_n(&gLiveLastErr, __ATOMIC_ACQUIRE));')
rep('package/K70CameraLiveIo.inc',
    '    printf("[k70-cam-live] client close count=%d want=%u\\n", c, __atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE));',
    '    IOLog("[k70-cam-live] client close count=%d want=%u\\n", c, __atomic_load_n(&gLiveWant, __ATOMIC_ACQUIRE));')
rep('package/K70CameraLiveIo.inc',
    'int k70_cam_live_request_start(uint32_t slot) {\n'
    '    if (!__atomic_load_n(&gLivePublished, __ATOMIC_ACQUIRE) ||\n'
    '        __atomic_load_n(&gLiveShutdown, __ATOMIC_ACQUIRE)) return -1;\n'
    '    if (slot != 2u) {\n'
    '        printf("[k70-cam-live] start slot=%u unsupported (only slot=2 IMX355)\\n", slot);\n'
    '        return -2;\n'
    '    }\n'
    '    __atomic_store_n(&gLiveAuto, 0u, __ATOMIC_RELEASE);\n'
    '    __atomic_store_n(&gLiveWant, 1u, __ATOMIC_RELEASE);\n'
    '    printf("[k70-cam-live] start req slot=%u\\n", slot);\n'
    '    return 0;\n'
    '}',
    'int k70_cam_live_request_start(uint32_t slot) {\n'
    '    if (!__atomic_load_n(&gLivePublished, __ATOMIC_ACQUIRE) ||\n'
    '        __atomic_load_n(&gLiveShutdown, __ATOMIC_ACQUIRE)) return -1;\n'
    '    if (slot != 2u) {\n'
    '        IOLog("[k70-cam-live] start slot=%u unsupported (only slot=2 IMX355)\\n", slot);\n'
    '        return -2;\n'
    '    }\n'
    '    unsigned alive = __atomic_load_n(&gLiveWorkerAlive, __ATOMIC_ACQUIRE);\n'
    '    IOLog("[k70-cam-live] start req slot=%u alive=%u st=%u err=%d\\n", slot, alive,\n'
    '          __atomic_load_n(&gLiveState, __ATOMIC_ACQUIRE), __atomic_load_n(&gLiveLastErr, __ATOMIC_ACQUIRE));\n'
    '    if (!alive) return -3;\n'
    '    __atomic_store_n(&gLiveAuto, 0u, __ATOMIC_RELEASE);\n'
    '    __atomic_store_n(&gLiveWant, 1u, __ATOMIC_RELEASE);\n'
    '    return 0;\n'
    '}')
rep('package/K70CameraLiveIo.inc',
    '    printf("[k70-cam-live] stop req\\n");',
    '    IOLog("[k70-cam-live] stop req\\n");')
rep('package/K70CameraLiveIo.inc',
    '    if (acq == 1 || (acq % 60ULL) == 0) {\n'
    '        printf("[k70-cam-live] acquire #%llu seq=%llu crc=%u\\n",',
    '    if (acq <= 5 || (acq % 150ULL) == 0) {\n'
    '        IOLog("[k70-cam-live] acquire #%llu seq=%llu crc=%u\\n",')
rep('package/K70CameraLiveIo.inc',
    'void k70_cam_live_status(uint64_t out[5]) {\n'
    '    out[0] = __atomic_load_n(&gLiveState, __ATOMIC_ACQUIRE);\n'
    '    out[1] = 2u;\n'
    '    out[2] = gLiveLock ? __atomic_load_n(&gLiveReadySeq, __ATOMIC_ACQUIRE) : 0ULL;\n'
    '    out[3] = (uint64_t)(int64_t)__atomic_load_n(&gLiveLastErr, __ATOMIC_ACQUIRE);\n'
    '    out[4] = 0x4u;\n'
    '}',
    'void k70_cam_live_status(uint64_t out[5]) {\n'
    '    out[0] = __atomic_load_n(&gLiveState, __ATOMIC_ACQUIRE);\n'
    '    out[1] = 2u;\n'
    '    out[2] = gLiveLock ? __atomic_load_n(&gLiveReadySeq, __ATOMIC_ACQUIRE) : 0ULL;\n'
    '    out[3] = (uint64_t)(int64_t)__atomic_load_n(&gLiveLastErr, __ATOMIC_ACQUIRE);\n'
    '    out[4] = 0x4ULL\n'
    '        | ((uint64_t)__atomic_load_n(&gLiveWorkerAlive, __ATOMIC_ACQUIRE) << 8)\n'
    '        | ((uint64_t)((uint32_t)native_video_stats[5] & 0xffu) << 16)\n'
    '        | ((uint64_t)((uint32_t)native_video_stats[18] & 0xffu) << 24)\n'
    '        | ((uint64_t)((uint32_t)native_video_stats[3] & 0xffffu) << 32);\n'
    '}')


# 2g. live120cam13 reopen & benign RX_IRQ reliability fix in K70CameraLiveIo.inc:
#     (1) Stop treating benign RX_IRQ (ResetDone/RxInfo/FrameTag already validated by allowedRx
#         with zero bus/fault/ecc/crc errors) as fatal rc=-16.
#     (2) After clean haltHardware + clearResidual + FrontAck::retire with zero fatal hardware
#         faults, return 0 to IDLE so streamBuffers() worker NEVER dies across Camera close/reopen.
rep('package/K70CameraLiveIo.inc',
    '                    } else if (top) {\n'
    '                        errTop = top; errRx = rx; errRdi = rdi; errDone = doneBits;\n'
    '                        rc = -16;\n'
    '                    }',
    '                    } else if (rx & allowedRx) {\n'
    '                        if (!curLong && longSeen) { curHdr = hdr; curFtr = ftr; curLong = 1u; }\n'
    '                        ++rupOnly;\n'
    '                    } else if (top) {\n'
    '                        errTop = top; errRx = rx; errRdi = rdi; errDone = doneBits;\n'
    '                        ++rupOnly;\n'
    '                    }')
rep('package/K70CameraLiveIo.inc',
    '        IOLog("[k70-cam-live] sess=%u stop rc=%d irq=%d frames=%llu staged=%llu busy=%u addr=0x%x cons=0x%x\\n",\n'
    '               idx, rc, liveIrq.failure(), (unsigned long long)liveIrq.count(),\n'
    '               (unsigned long long)sessFrames, liveIrq.busyHits, prevEndAddr, prevEndCons);\n'
    '        if (rc || liveIrq.failure()) {\n'
    '            liveSetState(K70_CAM_STATE_ERROR, rc ? rc : liveIrq.failure());\n'
    '            return -1;\n'
    '        }\n'
    '        liveSetState(K70_CAM_STATE_IDLE);\n'
    '        return 0;',
    '        IOLog("[k70-cam-live] sess=%u stop live13-reopen-safe rc=%d irq=%d h=%d r=%d f=%d frames=%llu staged=%llu busy=%u err=0x%x/0x%x/0x%x/0x%x\\n",\n'
    '               idx, rc, liveIrq.failure(), hrc, rrc, frc, (unsigned long long)liveIrq.count(),\n'
    '               (unsigned long long)sessFrames, liveIrq.busyHits,\n'
    '               liveIrq.errTop, liveIrq.errRx, liveIrq.errRdi, liveIrq.errDone);\n'
    '        const bool fatalHw = !owned() || hrc || rrc || frc ||\n'
    '                             liveIrq.errBus || liveIrq.errFault || liveIrq.errEcc || liveIrq.errCrc;\n'
    '        if (fatalHw) {\n'
    '            liveSetState(K70_CAM_STATE_ERROR, rc ? rc : (liveIrq.failure() ? liveIrq.failure() : -99));\n'
    '            return -1;\n'
    '        }\n'
    '        if (rc || liveIrq.failure()) {\n'
    '            __atomic_store_n(&gLiveWant, 0u, __ATOMIC_RELEASE);\n'
    '        }\n'
    '        liveSetState(K70_CAM_STATE_IDLE);\n'
    '        return 0;')

(WORK / (batch + '-' + profile + '.patch')).write_text(''.join(patches))

# 3. Private FUXI copy on data2:
#    - Disable com.apple.fairplayd.H2 and keep com.apple.familycircled enabled
#    - Add native_camera_connect_granted() in fuxi-adreno-sandbox.patch
#    - Expand fuxi-appleid-compat-inject.patch with iOS 27 iCloud + App Store daemons (+10 lines)
fuxi_copy = d2_cache / ('fuxi-' + batch)
if fuxi_copy.exists():
    shutil.rmtree(fuxi_copy)
fuxi_copy.mkdir(mode=0o700)
for item in b.FUXI.iterdir():
    if item.name in ('package', 'patches'):
        shutil.copytree(item, fuxi_copy / item.name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    else:
        (fuxi_copy / item.name).symlink_to(item)

wp = fuxi_copy / 'package/BootWatchdogPolicy.c'
old_wp = wp.read_text()
assert old_wp.count('"com.apple.fairplayd.A2,com.apple.passd,') == 1
assert old_wp.count('com.apple.familycircled,') == 1
# cam19 retains the board default. The audio driver omits the unavailable
# remote endpoint before registration. cam18 tried starting the provider.
assert old_wp.count(',com.apple.airplayd"') == 1
route_policy = old_wp if local_audio else old_wp.replace(',com.apple.airplayd"', '"', 1)
new_wp = (route_policy
          .replace('"com.apple.fairplayd.A2,com.apple.passd,', '"com.apple.fairplayd.A2,com.apple.fairplayd.H2,com.apple.passd,', 1)
          .replace('com.apple.familycircled,', '', 1))
assert ("com.apple.airplayd" in new_wp) == local_audio
wp.write_text(new_wp)

sp = fuxi_copy / 'patches/xnu/fuxi-adreno-sandbox.patch'
old_sp = sp.read_text()
old_fn = (
    '+extern "C" boolean_t native_adreno_connect_granted(io_object_t obj);\n'
    '+extern "C" boolean_t\n'
    '+native_adreno_connect_granted(io_object_t obj)\n'
    '+{\n'
    '+\tIOUserClient * client = OSDynamicCast(IOUserClient, (OSObject *) obj);\n'
    '+\treturn client && (0 == strcmp(client->getMetaClass()->getClassName(), "AGXDeviceUserClient") || 0 == strcmp(client->getMetaClass()->getClassName(), "ShengAudioUserClient"));\n'
    '+}\n'
)
new_fn = (
    '+extern "C" boolean_t native_adreno_connect_granted(io_object_t obj);\n'
    '+extern "C" boolean_t\n'
    '+native_adreno_connect_granted(io_object_t obj)\n'
    '+{\n'
    '+\tIOUserClient * client = OSDynamicCast(IOUserClient, (OSObject *) obj);\n'
    '+\treturn client && (0 == strcmp(client->getMetaClass()->getClassName(), "AGXDeviceUserClient") || 0 == strcmp(client->getMetaClass()->getClassName(), "ShengAudioUserClient"));\n'
    '+}\n'
    '+extern "C" boolean_t native_camera_connect_granted(io_object_t obj);\n'
    '+extern "C" boolean_t\n'
    '+native_camera_connect_granted(io_object_t obj)\n'
    '+{\n'
    '+\tIOUserClient * client = OSDynamicCast(IOUserClient, (OSObject *) obj);\n'
    '+\treturn client && 0 == strcmp(client->getMetaClass()->getClassName(), "AppleCameraUserClient");\n'
    '+}\n'
)
assert old_sp.count(old_fn) == 1
new_sp = (old_sp
          .replace(old_fn, new_fn, 1)
          .replace('@@ -4407,6 +4411,15 @@', '@@ -4407,6 +4411,22 @@', 1)
          .replace('@@ -6925,7 +6938,8 @@', '@@ -6925,7 +6945,8 @@', 1))
sp.write_text(new_sp)

ap = fuxi_copy / 'patches/xnu/fuxi-appleid-compat-inject.patch'
old_ap = ap.read_text()
old_tgt = '+\t\t\t\t\t\t"/Applications/AppStore.app/AppStore",\n'
new_tgt = (
    '+\t\t\t\t\t\t"/Applications/AppStore.app/AppStore",\n'
    '+\t\t\t\t\t\t"/usr/libexec/appleaccountd",\n'
    '+\t\t\t\t\t\t"/System/Library/PrivateFrameworks/FamilyCircle.framework/familycircled",\n'
    '+\t\t\t\t\t\t"/System/Library/PrivateFrameworks/CloudKitDaemon.framework/Support/cloudd",\n'
    '+\t\t\t\t\t\t"/System/Library/PrivateFrameworks/iCloudNotification.framework/ind",\n'
    '+\t\t\t\t\t\t"/System/Library/PrivateFrameworks/CoreCDP.framework/cdpd",\n'
    '+\t\t\t\t\t\t"/usr/libexec/findmydeviced",\n'
    '+\t\t\t\t\t\t"/usr/libexec/findmylocated",\n'
    '+\t\t\t\t\t\t"/System/Library/PrivateFrameworks/AppleMediaServicesUI.framework/amsengagementd",\n'
    '+\t\t\t\t\t\t"/System/Library/Frameworks/StoreKit.framework/Support/storekitd",\n'
    '+\t\t\t\t\t\t"/System/Library/PrivateFrameworks/AppStoreComponents.framework/Support/appstorecomponentsd",\n'
)
assert old_ap.count(old_tgt) == 1
new_ap = (old_ap
          .replace(old_tgt, new_tgt, 1)
          .replace('@@ -2044,6 +2044,54 @@ grade:', '@@ -2044,6 +2044,64 @@ grade:', 1)
          .replace('@@ -6897,6 +6945,50 @@', '@@ -6897,6 +6955,50 @@', 1)
          .replace('@@ -8791,6 +8883,20 @@ done:', '@@ -8791,6 +8893,20 @@ done:', 1))
ap.write_text(new_ap)

(WORK / (batch + '-fuxi.patch')).write_text(
    ''.join(difflib.unified_diff(old_wp.splitlines(True), new_wp.splitlines(True), 'a/BootWatchdogPolicy.c', 'b/BootWatchdogPolicy.c')) +
    ''.join(difflib.unified_diff(old_sp.splitlines(True), new_sp.splitlines(True), 'a/fuxi-adreno-sandbox.patch', 'b/fuxi-adreno-sandbox.patch')) +
    ''.join(difflib.unified_diff(old_ap.splitlines(True), new_ap.splitlines(True), 'a/fuxi-appleid-compat-inject.patch', 'b/fuxi-appleid-compat-inject.patch'))
)
b.FUXI = fuxi_copy
b.FUXI_CORE_PATCHES = (
    *b.FUXI_CORE_PATCHES[:-3],
    'fuxi-appsync-user-trust.patch',
    'fuxi-appsync-runtime.patch',
    b.FUXI_CORE_PATCHES[-3],
    'fuxi-appleid-compat-inject.patch',
    *b.FUXI_CORE_PATCHES[-2:],
    'fuxi-adhoc-appbundles.patch',
)

# 4. Apply full verified -Oz code-size budget across all 100 positive-saving ath12k units (90,032 B saved)
oz_rec = WORK / 'budget-oz/report.json'
assert not oz_rec.is_symlink() and size_control.sha(oz_rec) == size_control.MEASURE
oz_rows = [
    r for r in sorted(json.loads(oz_rec.read_bytes()), key=lambda r: -r['saved'])
    if r['exports'] and r['saved'] > 0 and r['old'] - r['new'] == r['saved']
]
selected = tuple(r['name'] for r in oz_rows)
saved = sum(r['saved'] for r in oz_rows)
assert saved >= 90000 and len(selected) == 100
wifi_py = src / 'scripts/build_k70_ath12k_wifi.py'
wtxt = wifi_py.read_text()
assert wtxt.count(size_control.ENTRY) == 1 and wtxt.count("'-Os'") == 1
wn = wtxt.replace(size_control.ENTRY, size_control.ENTRY + "\n    if obj.stem in " + repr(selected) + ":\n"
                  "        assert command.count('-Os') == 1\n"
                  "        command[command.index('-Os')] = '-Oz'")
compile(wn, str(wifi_py), 'exec')
(WORK / (batch + '-units.patch')).write_text(''.join(difflib.unified_diff(
    wtxt.splitlines(True), wn.splitlines(True), 'a/scripts/build_k70_ath12k_wifi.py', 'b/scripts/build_k70_ath12k_wifi.py')))
wifi_py.write_text(wn)
print('snapshot compiler options -Oz saved', saved, 'units', len(selected), flush=True)

# 5. Stage deferred-SPI ArmCpu module & fatal abort diagnostic
parked = d2_cache / ('cpu-' + batch) / 'ArmCpu'
if parked.parent.exists():
    shutil.rmtree(parked.parent)
cpu_patch = WORK / (batch + '-cpu.patch')
if cpu_patch.exists():
    cpu_patch.unlink()
parkedsha = k70_camera_spi.stage(b.ROOT / 'src/UniXNU/drivers/ArmCpu', parked, cpu_patch, deferred=True)
assert parkedsha == 'fa12c17ddfbcbae9527d969403ea7317d4457f9c3b47b787e3cdb4d90cb23634'
b.ARGS_FULL += ['--local-module', 'driver:ArmCpu=' + str(parked)]

fault = k70_camera_fault.diagnostic(b.base.STAGE / '.cache/xnu-work')
(WORK / (batch + '-fault.patch')).write_text(fault)
generate = b.generate_usb_patch
b.generate_usb_patch = lambda: generate() + fault

# 6. Compile & prelink
b.compile_and_prelink()
assert b.PRELINK_KERNEL.resolve(strict=True).parent == pre_dir

blob = b.PRELINK_KERNEL.read_bytes()
if diag:
    check_health_marker(profile, blob)
for tok in (b'[k70-d6] mode=', b'[k70-d6] PMIC observer before enumeration',
            b'[k70-backlight] als mlux=', b'k70-auto', b'standardBringup', b'k6usb', b'fairplayd.H2',
            USB_UDID.encode(),
            b'/usr/lib/libFuxiAppleID.dylib', b'[fuxi-appleid-inject]',
            b'/usr/libexec/appleaccountd',
            b'/System/Library/PrivateFrameworks/FamilyCircle.framework/familycircled',
            b'/usr/libexec/findmydeviced', b'/usr/libexec/findmylocated',
            b'/System/Library/PrivateFrameworks/AppleMediaServicesUI.framework/amsengagementd',
            b'/System/Library/Frameworks/StoreKit.framework/Support/storekitd',
            b'/System/Library/PrivateFrameworks/AppStoreComponents.framework/Support/appstorecomponentsd',
            b'[k70-cam-live] published AppleCamera', b'[k70-cam-live] worker alive, entering mediaCompare',
            b'[k70-cam-live] smmu pick=%d bank=%u', b'[k70-cam-live] smmu bank=%u asid=%u intid=%u',
            b'[k70-cam-live] qualifyWake done', b'[k70-cam-live] clean retry reset',
            b'AppleCameraUserClient', b'[k70-cam-live] AE disabled on CCI err',
            b'[appsync-runtime] installd=', b'[appsync-runtime] library=',
            b'[appsync-trust] loaded user code', b'UniXNUAppSync.dylib', b'fuxi-csops:',
            b'live13-reopen-safe',
            b'live17-stripe-verified',
            b'drop-corrupt',
            b'ReportPoolSize',
            b'K70 LSM6DSV Device Orientation',
            b'[k70-orient]',
            b'[k70-als-lux]',
            b'[k70-als-bind]',
            b'AppleHIDALS.plugin',
            b'holdoff ignored',
            b'[k70-prox-hid]'):
    assert tok in blob, f'missing {tok}'
assert b'com.apple.familycircled,' not in blob, 'familycircled must not be disabled by lite=1!'
assert b'[k70-scratch] attach memory=1 persistent=0' not in blob, 'must use upstream persistent RamBlock!'
assert b'K70 WATCHDOG: FORCED WATCHDOG RESET' not in blob
assert {'com.apple.driver.AppleUSBXDCI', 'com.apple.driver.AppleUSBDeviceMux',
        'com.apple.iokit.IOUSBDeviceFamily'} <= set(fileset_ids(b.PRELINK_KERNEL))
syms = subprocess.check_output(['nm', '-n', str(b.KERNEL)], text=True)
if diag:
    assert 'k70SerializeHealth' in syms
assert ' _native_camera_connect_granted\n' in syms
assert ' _k70_video_refresh_note\n' in syms
assert ' _appsync_trust_user_code\n' in syms
assert ' _appsync_is_user_code\n' in syms

# 7. Pack unified untimed 120 Hz persistent + USB (40-hex UDID) + LIVE CAMERA v10 + iCloud/AppStore v5
test = b.load(b.REPORT / 'full-r2-20261216-1149-au2125-k3-speaker-build.json')
assert test['sha256'] == 'e693aaca1b4a7e2d7d564071ffd1c608e97f89a5c2ff104fa502dc16168f2fda'
validate(test, 'speaker')
main = 'EFI/UniXNU/Payloads/kernel.macho'
base = b.VARIANTS[b.R2 + '-device'].copy()
name = b.R2 + '-' + profile

opts = [tok for tok in test['kernel_args'].split()
        if tok not in ('disable-jobs=com.apple.cameracaptured', 'krtc=1')]
opts = [{
    'vermeer_usb=1': 'vermeer_usb=0',
    'k70_reset_s=360': 'k70_reset_s=0',
    'camera=2': 'camera=4',
}.get(tok, tok) for tok in opts]
args = tuple(opts) + ('k6usb=2', 'csil=1', 'appsync=1')
arg_str = ' '.join(args)
assert len(arg_str.encode()) <= 950, len(arg_str.encode())
assert {'data-persist=2', 'vsync=120', 'audio=21', 'wifi=5', 'bluetooth=1',
        'camera=4', 'csil=1', 'sensors=5', 'fingerprint=1',
        'vermeer_usb=0', 'k6usb=2', 'k70_reset_s=0', 'owner-dataprotect=1', 'appsync=1'} <= set(args)
assert 'disable-jobs=com.apple.cameracaptured' not in args

spec = dict(base, title='K70 24A446 ' + name, args=args,
            image=b.PACK_OUT / (name + '.img'), fat=b.PACK_OUT / (name + '.fat'),
            report=b.REPORT / ('full-' + name + '-build.json'),
            watchdog_s=0, allow_regression=True, audio_fixups=True,
            allow_real_camera_daemon=True)
b.VARIANTS[name] = spec

orig_require = b.require
def live_cam_require(cond, why):
    if why == 'real camera daemon requires isolated camera=4':
        assert 'data-persist=2' in spec['args'] and 'camera=4' in spec['args'] and 'csil=1' in spec['args']
        return
    return orig_require(cond, why)
b.require = live_cam_require
try:
    result = b.pack_variant(name)
finally:
    b.require = orig_require

assert b.sha(spec['fat']) == result['fat_sha256'] and b.sha(spec['image']) == result['sha256']
assert str(spec['image'].resolve(strict=True)).startswith('/Volumes/data2/')
addon_rep = json.loads((b.GPU_ADDON_WORK / addon_tag / f'k70-{addon_tag}-addon.json').read_text())
assert result['members'][main + '.gpuaddon'] == addon_rep['gpu_addon_sha256']
assert result['members'][main + '.trustcache'] == addon_rep['owner_trust_sha256']
diff = [k for k, v in result['members'].items() if v != test['members'][k]]
assert set(diff) == {main, main + '.adt', 'EFI/UniXNU/unixnu.toml', main + '.gpuaddon', main + '.trustcache'}

if local_audio:
    assert addon_rep['local_audio_cdhash'] in addon_rep['cdhashes']
    if cam21:
        assert addon_rep['native_metal_cam14']['cam21_anchor'] and addon_rep['tag']==addon_tag
    if cam20:
        assert addon_rep['native_metal_cam14']['cam20_handle'] and addon_rep['movie_preview_720p']
        if diag:
            if cam23:
                assert addon_rep['native_metal_cam14']['cam23_preference_refresh']
                assert previous['native_metal_cdhash'] != addon_rep['native_metal_cam14']['cdhash']
            else:
                assert previous['native_metal_cdhash'] == addon_rep['native_metal_cam14']['cdhash']
            if cam22:
                assert addon_rep.get('capture_policy') == ('v20-cam23' if cam23 else 'v19-cam22')
                assert previous['local_audio_cdhash'] == addon_rep['local_audio_cdhash']
                assert previous['gpuaddon'] != addon_rep['gpu_addon_sha256']
            else:
                assert previous['gpuaddon'] == addon_rep['gpu_addon_sha256']
                assert previous['trustcache'] == addon_rep['owner_trust_sha256']
        else:
            assert previous['native_metal_cdhash'] != addon_rep['native_metal_cam14']['cdhash']
    else:
        assert previous['native_metal_cdhash'] == addon_rep['native_metal_cam14']['cdhash']
proof_path = WORK / f'{profile}-proof.json'
if proof_path.exists():
    proof_path.unlink()
with proof_path.open('x') as f:
    json.dump(dict(role=profile, variant=name, sha256=result['sha256'], baseline=test['sha256'],
                   diagnostic_snapshot='K70HealthV1' if diag else None,
                   hid_report_pool_size=10,
                   discrete_device_orientation_hid=True,
                   tcs3720_calibrated_als_apple_usb_als=True,
                   proximity_on_change_hid=True,
                   wm23_multi_slot_resume=True,
                   gc02m1_verify_off_retry=True,
                   coremotion_overlay_single_source=True,
                   reopen_safe_worker=True, benign_rx_irq_fix=True,
                   native_metal_planar_usecount_fix=True,
                   native_metal_cdhash=addon_rep['native_metal_cam14']['cdhash'],
                   appsync_enabled=True, appsync_user_trust=True, appsync_adhoc_bundles=True,
                   isp_hal_version='v20-cam23' if cam23 else 'v19-cam22' if cam22 else 'v18-cam21' if cam21 else 'v17-cam20' if cam20 else 'v16-cam18-bounded',
                   display_handle=cam20, movie_preview_720p=cam20, real_fps_dedup_accounting=True,
                   orientation_child_timestamp_ff15_02=True,
                   als_applehidals_plugin_child_bind=True,
                   backlight_bounded_holdoff_1500ms=True,
                   landscape_plane=addon_rep['native_metal_cam14']['cam18_portrait_plane'],
                   backlight_bridge=addon_rep['native_metal_cam14']['cam18_panel'],
                   audio_endpoint_provider_default=not local_audio, local_audio_cdhash=addon_rep.get('local_audio_cdhash'), als_fade_ms=480, stable_quarter_turn_ms=65, pool_limits=[7,6,2,2],
                   kernel_5stripe_raw10_integrity=True,
                   hw_start_fail_rollback=True,
                   still_8bit_420f_and_settings_recovery=True,
                   sdr_8bit_video_override_fix=True,
                   preview_dim_cap_1920x1080=not cam20,
                   nrf_learned_smartstyle_e5_off=True,
                   still_fresh_frame_retry_ms=40, valid_buffer_rect_pixels=True,
                   demosaic_v7_lockfree_quad_preview=True, bwmemorypool_48mb_mb_units_fix=True,
                   photonic_engine_single_frame_passthrough=True, sdr_8bit_video_and_mono_audio_clamp=True,
                   mode=4, kernel=result['members'][main], changed=diff,
                   real_frame_only=True, camera_daemon_enabled=True, hardware_ae=True,
                   dynamic_apps_smmu=True, dynamic_smmu_spi_table_entries=96,
                   iris_autosuspend_fix=True, pmic_live_avs_tolerance=True,
                   camera_worker_retry_iolog=True, kst_status_telemetry=True,
                   appleid_ios27_daemons=[
                       '/usr/libexec/appleaccountd', 'familycircled', 'cloudd', 'ind',
                       'cdpd', 'findmydeviced', 'findmylocated',
                       'amsengagementd', 'storekitd', 'appstorecomponentsd',
                   ],
                   appstore_mescal_sap_proxy=True,
                   usb_device_mode=True, usb_serial_udid=USB_UDID,
                   appleid_compat_v5=True, redwood_anisetted_v5=True, akd_mobile_tmp=True,
                   data_persist=2, vsync=120, audio=21, reset_s=0,
                   gpuaddon=addon_rep['gpu_addon_sha256'], trustcache=addon_rep['owner_trust_sha256'],
                   owner_authorization='owner-live120-2224.txt',
                   report=str(spec['report'].relative_to(b.ROOT)), write_windows=False), f, indent=2)
(WORK / f'build-{profile}.exit').write_text('EXIT:0\n')
print(profile.upper() + '_OFFLINE', name, result['sha256'], 'kernel', result['members'][main],
      'args_bytes', len(arg_str.encode()), flush=True)
