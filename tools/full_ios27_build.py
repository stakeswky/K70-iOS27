"""K70 Full Peripheral Bring-Up (M1-M7) Isolated Native iOS 27.0.1 (24A446 / V57AP) Builder & Packer.

Strictly isolated under:
  - ports/vermeer-v57ap-full/
  - build/vermeer-v57ap/full-bringup/ios27-build/
  - build/iphone-prelink/full-ios27/
  - reports/full-*

Never modifies src/*, private/*, or any of the 7 sealed historical SHA-256 manifests.
Enforces unixnu-only storage guard (hard refuses userdata), preserves Data seed & UUID,
validates boot-args length (<= 950 B), FAT volume capacity, prelink policy_pass, and double-pack SHA-256.
"""
import copy
import re
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import diagnostic_kernel as base
from iphone import ARGS, DRIVER, PHONE, POLICY, PROFILE, check_policies, link
from prelink_phone import build as prelink
from ram_trial import CONFIG, MACHO, wrapper
from unixnu.devicetree import generate
from unixnu.payload import check_args, check_native_root, write_volume
from vermeer_map import (FDT, HW, LAB, REPORT, ROOT, TREE, WINDOW,
                         atomic, digest, load, require, save, sha)
from vermeer_menu import bootimg, verify_image
from vermeer_payload import parse_adt, policies, readback, trust_bundle

FUXI = ROOT / 'src/UniXNU-fuxi'
DAY_SRC = ROOT / 'ports/vermeer-v57ap-day'
FULL_SRC = ROOT / 'ports/vermeer-v57ap-full'
R2 = os.getenv('K70_BATCH','')
if R2 and not re.fullmatch(r'r2-[a-z0-9-]{3,36}', R2):
    raise SystemExit('invalid K70_BATCH')
D6 = bool(re.fullmatch(r'r2-d6-[0-9]{8}-[0-9]{4}-[a-z0-9]+-k3',R2))
# The stock 24A446 configurator matches standardBringup on this board.
# Both configurations expose only AppleUSBMux. Keep the other as a control.
D6_CONFIGURATION = os.getenv('K70_D6_PROFILE','standardBringup')
if D6_CONFIGURATION not in ('standardMuxOnly','standardBringup') or (not D6 and 'K70_D6_PROFILE' in os.environ):
    raise SystemExit('invalid USB profile or non-D6 build')
D6_SECONDS = os.getenv('K70_D6_SECONDS','205')
if D6_SECONDS not in ('205','360') or (not D6 and 'K70_D6_SECONDS' in os.environ):
    raise SystemExit('invalid D6 timer or non-D6 build')
D6_CABLE = os.getenv('K70_D6_CABLE','controller')
if D6_CABLE not in ('controller','pmic') or (not D6 and 'K70_D6_CABLE' in os.environ):
    raise SystemExit('invalid D6 cable timing or non-D6 build')
D6_SAMPLES = os.getenv('K70_D6_SAMPLES','1')
if D6_SAMPLES not in ('1','2') or (not D6 and 'K70_D6_SAMPLES' in os.environ) or (
        D6_SAMPLES == '2' and D6_SECONDS != '360'):
    raise SystemExit('late USB observation requires the extended D6 diagnostic')
AREA = LAB / 'full-bringup' / (R2 or 'ios27-build')
DEV = AREA / 'vermeer'
OUT = AREA / 'out/vermeer' / PHONE / 'vermeer'
STAGE = OUT / 'tree'
KERNEL = OUT / 'kernel/kernel.macho'
PACK_OUT = AREA / 'pack'
PRELINK_TAG = R2 or 'full-ios27'
PRELINK_KERNEL = ROOT / 'build/iphone-prelink' / PRELINK_TAG / 'kernel.experimental.macho'

DATA_SEED = LAB / 'day-bringup/ios27/vermeer-data-30gib.dbr'
DATA_REPORT = LAB / 'day-bringup/ios27/vermeer-data-30gib.json'
DAY_EFI_ROOT = LAB / 'day-bringup/uefi/firmware'
DAY_FD = DAY_EFI_ROOT / 'Build/vermeerPkg/DEBUG_CLANGPDB/FV/SILICIUM_UEFI.fd'
DAY_UEFI_REPORT = REPORT / 'day-uefi-build.json'
FULL_UEFI_EFI_ROOT = LAB / 'full-bringup/uefi/firmware'
FULL_UEFI_FD = FULL_UEFI_EFI_ROOT / 'Build/vermeerPkg/DEBUG_CLANGPDB/FV/SILICIUM_UEFI.fd'
FULL_UEFI_REPORT = REPORT / 'full-uefi-8gib-build.json'

UPSTREAM_NATIVE_UFS_SHA = 'd558aa74bd3c519621b0475d9d842b64439d2834a5879ec29be5dc6ddc0c93cc'
OWNED_MEMORY_SIZE = 0x100000000  # 4 GiB inside K70 [0x8c0000000, 0xa40000000) window
OWNED_MEMORY_SIZE_8G = 0x200000000  # 8 GiB inside K70 [0x8c0000000, 0xb00000000) 9 GiB window
WINDOW_9G = (0x8c0000000, 0x240000000)
SYNTHETIC_CHIP_ID = '4b37305635374150'
FAT_MIB = 96
FAT_MIB_ADDON = 160

SM8550_FEED = LAB / 'full-bringup/feeds/UniXNU-sm8550-common'
GPU_ADDON_WORK = LAB / 'full-bringup/gpu-addon-work'

_ARGS_TAIL = []
_i = 6
while _i < len(ARGS):
    if ARGS[_i] == '--local-module' and _i + 1 < len(ARGS) and ARGS[_i + 1].startswith('soc:sm8550='):
        _i += 2
        continue
    _ARGS_TAIL.append(ARGS[_i])
    _i += 1

ARGS_FULL = [
    '-D', str(DEV), '--os', PHONE, '--out', str(AREA / 'out'), *_ARGS_TAIL,
    '--local-module', 'soc:sm8550=' + str(SM8550_FEED),
    '--local-module', 'driver:ShengUfs=' + str(DEV / 'drivers/ShengUfs'),
]

FUXI_CORE_PATCHES = (
    'armcpu-platform-sleep-hook.patch',
    'prelinked-corecrypto-start.patch',
    'fuxi-jetsam-thread-wake-guard.patch',
    'fuxi-shared-region-size.patch',
    'fuxi-ios27-bringup.patch',
    'fuxi-dyld-pager-source-release.patch',
    'fuxi-watchdog-policy.patch',
    'fuxi-cpu-idle.patch',
    'fuxi-staged-apps-union.patch',
    'fuxi-8gib-bootstrap-tables.patch',
    'fuxi-amp-edge.patch',
    'fuxi-edge-matrix.patch',
    'fuxi-jetsam-floor.patch',
    'fuxi-dataprotect-create.patch',
    'fuxi-vmm-present-proc-filter.patch',
    'fuxi-virtual-timebase-24m.patch',
    'fuxi-union-root-fsid.patch',
)

V57AP_TEXT_FIXUPS = [
    # QuartzCore -[CASecureIndicatorLayer _copyRenderLayer:layerFlags:commitFlags:]: skip Exclave/SIL check
    'dyld_shared_cache_arm64e.01,416f058,21020054,11000014',
    # UIKitCore dictation availability storm / loop fixups
    'dyld_shared_cache_arm64e.01,4c8e65c,17010037,08000014',
    'dyld_shared_cache_arm64e.01,4702038,c0120034,96000014',
    'dyld_shared_cache_arm64e.01,4c191dc,40030037,00130037',
]

# V57AP (24A446, AID8023) VirtualAudio built-in speaker route & IsVirtualized() fixups
V57AP_AUDIO_TEXT_FIXUPS = [
    'VirtualAudio,1460b4,73170036,1f2003d5',
    'VirtualAudio,10e468,49140036,1f2003d5',
    'VirtualAudio,10e6e4,000600b7,30000014',
    'VirtualAudio,35ae74,c0010036,1f2003d5',
    'VirtualAudio,173350,801d0035,1f2003d5',
    'VirtualAudio,1464e0,81870054,1f2003d5',
    'VirtualAudio,31caac,f80a0994,000080d2',
]

IOS27_BASE_ARGS = (
    'debug=0x14e',
    'use_contiguous_hint=0',
    'kt_fixed_zones=120',
    '-no_slto_panic',
    'sched_preemption_disable_debug_mode=0',
    'interrupt-masked-debug-mode=0',
    'sheng-smp=1',
    'armcpu-spi-ipi=1',
    'armcpu-self-ipi=1',
    'jetsam-min-mb=128',
    'native-source-storage=1',
    'native-ufs-root=1',
    'vermeer-root-partition=unixnu',
    'data-persist=2',
    'owner-staged-apps=1',
    '-apfs_shared_datavolume',
    'sheng-no-lc=1',
    'owner-dataprotect=1',
    'disable-watchdogd=1',
    'lite=1',
    'disable-jobs=com.apple.cameracaptured,com.apple.fairplayd.H2',
    'vm_compressor=2',
    'offline-mobile-graphics-load=1',
    'offline-legacy-register=1',
    'offline-legacy-gop=1',
    'offline-legacy-unit-scale=3',
    'offline-legacy-pm=1',
    'offline-legacy-validate=1',
    'offline-legacy-transfer=1',
    'offline-legacy-cpu-present=1',
    'offline-legacy-phase=4',
    'vsync=120',
    'offline-key-events=1',
    'aks=1',
    'aks-sls=3',
    'vermeer_usb=1',
)

M1_ARGS = (
    'offline-hid-input=1',
    'offline-hid-home=1',
    'touch-hid=1',
    'k70-touch=4',
    'buttons=1',
    'backlight=1',
    'haptics=2',
)

M2_ARGS = (
    'gpu-power=9',
    'gpu-owned-coherent=1',
    'gpu-metal=1',
    'fb-gpu=1',
    'fb-bgra=1',
    'dpu=2',
    'dpu-scanout=2',
    'gpu-dcvs=1',
    'gpu-addon=1',
)

# Compact M2 args for M4+ (gpu-power=9, gpu-owned-coherent=1, gpu-metal=1, gpu-dcvs=1 default ON in K70GpuPowerProbe.cpp,
# still overridable via =0 for isolation).
M2_ARGS_COMPACT = (
    'fb-gpu=1',
    'fb-bgra=1',
    'dpu=2',
    'dpu-scanout=2',
    'gpu-addon=1',
)

M3_ARGS = (
    'armcpu-edge=1',
    'edge-prime-cpu=7',
    'thermal=1',
    'cpufreq=4',
    'cpufreq-boost=1',
)

M4_ARGS = (
    'wifi=5',
    'bluetooth=1',
    'log-bluetooth=2',
)

# audio=7: bit0 serve speakers + bit1 1500ms 750Hz hardware boot tone + bit2 WCD938x mic capture
M5_ARGS = (
    'audio=7',
)

def enable_job(args, target):
    out = []
    for token in args:
        if not token.startswith('disable-jobs='):
            out.append(token)
            continue
        jobs = [x for x in token.partition('=')[2].split(',') if x and x != target]
        if jobs:
            out.append('disable-jobs='+','.join(jobs))
    return tuple(out)

# Never enable the camera daemon until a verified sensor pipeline is available.
IOS27_M6_BASE_ARGS = IOS27_BASE_ARGS
IOS27_STORE_BASE_ARGS = enable_job(IOS27_BASE_ARGS, 'com.apple.fairplayd.H2')
M6_ARGS = (
    'camera=1',
    'sensors=1',
    'fingerprint=1',
)

VARIANTS = {
    'm1-timed': dict(
        title='K70 iOS 27.0.1 M1 Input/CleanUnmount (Timed 210s)',
        args=(*IOS27_BASE_ARGS, *M1_ARGS, 'gpu-power=0', 'k70_reset_s=210'),
        image=PACK_OUT / 'vermeer-full-ios27-m1-timed.img',
        fat=PACK_OUT / 'full-ios27-m1-timed.fat',
        report=REPORT / 'full-m1-timed-build.json',
        volume_label='K70M1TIMED',
        watchdog_s=210,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB,
        allow_regression=True,
    ),
    'm1-interactive': dict(
        title='K70 iOS 27.0.1 M1 Input (Interactive)',
        args=(*IOS27_BASE_ARGS, *M1_ARGS, 'gpu-power=0', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-m1-interactive.img',
        fat=PACK_OUT / 'full-ios27-m1-interactive.fat',
        report=REPORT / 'full-m1-interactive-build.json',
        volume_label='K70M1INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB,
        allow_regression=False,
    ),
    'm2-timed': dict(
        title='K70 iOS 27.0.1 M2 GPU/DPU/VPU (Timed 210s)',
        args=(*IOS27_BASE_ARGS, *M1_ARGS, *M2_ARGS, 'k70_reset_s=210'),
        image=PACK_OUT / 'vermeer-full-ios27-m2-timed.img',
        fat=PACK_OUT / 'full-ios27-m2-timed.fat',
        report=REPORT / 'full-m2-timed-build.json',
        volume_label='K70M2TIMED',
        watchdog_s=210,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m2.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m2-owner.trustcache',
        allow_regression=True,
    ),
    'm2-interactive': dict(
        title='K70 iOS 27.0.1 M2 GPU/DPU/VPU (Interactive)',
        args=(*IOS27_BASE_ARGS, *M1_ARGS, *M2_ARGS, 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-m2-interactive.img',
        fat=PACK_OUT / 'full-ios27-m2-interactive.fat',
        report=REPORT / 'full-m2-interactive-build.json',
        volume_label='K70M2INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m2.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m2-owner.trustcache',
        allow_regression=False,
    ),
    'm3-timed': dict(
        title='K70 iOS 27.0.1 M3 IPC/ADSP/Battery/CPUFreq/Thermal (Timed 210s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS, *M3_ARGS, 'k70_reset_s=210'),
        image=PACK_OUT / 'vermeer-full-ios27-m3-timed.img',
        fat=PACK_OUT / 'full-ios27-m3-timed.fat',
        report=REPORT / 'full-m3-timed-build.json',
        volume_label='K70M3TIMED',
        watchdog_s=210,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m2.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m2-owner.trustcache',
        allow_regression=True,
    ),
    'm3-interactive': dict(
        title='K70 iOS 27.0.1 M3 IPC/ADSP/Battery/CPUFreq/Thermal (Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS, *M3_ARGS, 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-m3-interactive.img',
        fat=PACK_OUT / 'full-ios27-m3-interactive.fat',
        report=REPORT / 'full-m3-interactive-build.json',
        volume_label='K70M3INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m2.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m2-owner.trustcache',
        allow_regression=False,
    ),
    'm4-timed': dict(
        title='K70 iOS 27.0.1 M4 WCN7850 Wi-Fi+BT (Timed 210s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, 'k70_reset_s=210'),
        image=PACK_OUT / 'vermeer-full-ios27-m4-timed.img',
        fat=PACK_OUT / 'full-ios27-m4-timed.fat',
        report=REPORT / 'full-m4-timed-build.json',
        volume_label='K70M4TIMED',
        watchdog_s=210,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m4-owner.trustcache',
        wireless_adt=True,
        allow_regression=True,
    ),
    'm4-interactive': dict(
        title='K70 iOS 27.0.1 M4 WCN7850 Wi-Fi+BT (Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-m4-interactive.img',
        fat=PACK_OUT / 'full-ios27-m4-interactive.fat',
        report=REPORT / 'full-m4-interactive-build.json',
        volume_label='K70M4INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m4-owner.trustcache',
        wireless_adt=True,
        allow_regression=False,
    ),
    'm5-timed': dict(
        title='K70 iOS 27.0.1 M5 Audio AW88261+WCD938x (Timed 210s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, *M5_ARGS, 'k70_reset_s=210'),
        image=PACK_OUT / 'vermeer-full-ios27-m5-timed.img',
        fat=PACK_OUT / 'full-ios27-m5-timed.fat',
        report=REPORT / 'full-m5-timed-build.json',
        volume_label='K70M5TIMED',
        watchdog_s=210,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m5.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m5-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'm5-interactive': dict(
        title='K70 iOS 27.0.1 M5 Audio AW88261+WCD938x (Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, 'audio=5', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-m5-interactive.img',
        fat=PACK_OUT / 'full-ios27-m5-interactive.fat',
        report=REPORT / 'full-m5-interactive-build.json',
        volume_label='K70M5INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m5.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m5-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'm6-timed': dict(
        title='K70 iOS 27.0.1 M6 Camera+Sensors+FP (Timed 210s)',
        args=(*IOS27_M6_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, *M5_ARGS, *M6_ARGS, 'k70_reset_s=210'),
        image=PACK_OUT / 'vermeer-full-ios27-m6-timed.img',
        fat=PACK_OUT / 'full-ios27-m6-timed.fat',
        report=REPORT / 'full-m6-timed-build.json',
        volume_label='K70M6TIMED',
        watchdog_s=210,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'm6-interactive': dict(
        title='K70 iOS 27.0.1 M6 Camera+Sensors+FP (Interactive)',
        args=(*IOS27_M6_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, 'audio=5', *M6_ARGS, 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-m6-interactive.img',
        fat=PACK_OUT / 'full-ios27-m6-interactive.fat',
        report=REPORT / 'full-m6-interactive-build.json',
        volume_label='K70M6INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'final-timed': dict(
        title='K70 iOS 27.0.1 Full Peripherals (8GiB 120Hz Timed 300s)',
        # camera/sensors/fingerprint default to 1 in C++; omit redundant M6_ARGS to stay <= 950 B with fairplayd.H2 disable-jobs.
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, *M5_ARGS, 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-timed.img',
        fat=PACK_OUT / 'full-ios27-timed.fat',
        report=REPORT / 'full-final-timed-build.json',
        volume_label='K70IOS27TM',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'final-interactive': dict(
        title='K70 iOS 27.0.1 Full Peripherals (8GiB 120Hz Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, 'audio=5', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-interactive.img',
        fat=PACK_OUT / 'full-ios27-interactive.fat',
        report=REPORT / 'full-final-interactive-build.json',
        volume_label='K70IOS27IN',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'fix-d1-timed': dict(
        title='K70 iOS 27.0.1 Fix-D1 WiFi AutoJoin (8GiB 120Hz Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, *M5_ARGS, 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d1-timed.img',
        fat=PACK_OUT / 'full-ios27-fix-d1-timed.fat',
        report=REPORT / 'full-fix-d1-timed-build.json',
        volume_label='K70D1TIMED',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'fix-d1-interactive': dict(
        title='K70 iOS 27.0.1 Fix-D1 WiFi AutoJoin (8GiB 120Hz Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, *M4_ARGS, 'audio=5', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d1-interactive.img',
        fat=PACK_OUT / 'full-ios27-fix-d1-interactive.fat',
        report=REPORT / 'full-fix-d1-interactive-build.json',
        volume_label='K70D1INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'diag-d4-timed': dict(
        title='K70 iOS 27.0.1 Diag-D4 Crash/Net Probe (8GiB 120Hz Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'log-bluetooth=2', 'audio=7', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-diag-d4-timed.img',
        fat=PACK_OUT / 'full-ios27-diag-d4-timed.fat',
        report=REPORT / 'full-diag-d4-timed-build.json',
        volume_label='K70D4DIAG',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-diag-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-diag-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'diag-d4-interactive': dict(
        title='K70 iOS 27.0.1 Diag-D4 Crash/Net Probe (8GiB 120Hz Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'log-bluetooth=2', 'audio=5', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-diag-d4-interactive.img',
        fat=PACK_OUT / 'full-ios27-diag-d4-interactive.fat',
        report=REPORT / 'full-diag-d4-interactive-build.json',
        volume_label='K70D4INTER',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-diag-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-diag-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'fix-d4-timed': dict(
        title='K70 iOS 27.0.1 Fix-D4 Photos MTLLimits (8GiB 120Hz Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'log-bluetooth=2', 'audio=7', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d4-timed.img',
        fat=PACK_OUT / 'full-ios27-fix-d4-timed.fat',
        report=REPORT / 'full-fix-d4-timed-build.json',
        volume_label='K70D4FIX',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'fix-d4-selftest': dict(
        title='K70 iOS 27.0.1 Fix-D4 Photos 3x35s Verification (8GiB 120Hz Timed 360s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'k70-selftest-photos=1', 'k70_reset_s=360'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d4-selftest.img',
        fat=PACK_OUT / 'full-ios27-fix-d4-selftest.fat',
        report=REPORT / 'full-fix-d4-selftest-build.json',
        volume_label='K70D4TEST',
        watchdog_s=360,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'fix-d4-interactive': dict(
        title='K70 iOS 27.0.1 Fix-D4 Photos MTLLimits (8GiB 120Hz Interactive)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'log-bluetooth=2', 'audio=5', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d4-interactive.img',
        fat=PACK_OUT / 'full-ios27-fix-d4-interactive.fat',
        report=REPORT / 'full-fix-d4-interactive-build.json',
        volume_label='K70D4FINT',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'bench-d2-base': dict(
        title='K70 iOS 27.0.1 Bench-D2 Frame Stats Baseline (8GiB 120Hz Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'k70-bench-ui=1', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-bench-d2-base.img',
        fat=PACK_OUT / 'full-ios27-bench-d2-base.fat',
        report=REPORT / 'full-bench-d2-base-build.json',
        volume_label='K70D2BASE',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'bench-d2-lowlog': dict(
        title='K70 iOS 27.0.1 Bench-D2 Low-Log Control (8GiB 120Hz Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=1', 'bluetooth=1', 'audio=5', 'k70-bench-ui=1', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-bench-d2-lowlog.img',
        fat=PACK_OUT / 'full-ios27-bench-d2-lowlog.fat',
        report=REPORT / 'full-bench-d2-lowlog-build.json',
        volume_label='K70D2LOWL',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'fix-d2-bench': dict(
        title='K70 iOS 27.0.1 Fix-D2 120Hz Pacing+DCVS Bench (8GiB WiFi5 Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'k70-bench-ui=1', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d2-bench.img',
        fat=PACK_OUT / 'full-ios27-fix-d2-bench.fat',
        report=REPORT / 'full-fix-d2-bench-build.json',
        volume_label='K70D2OPT',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'fix-d3-test': dict(
        title='K70 iOS 27.0.1 Fix-D3 120W ChargeAuth+UCSI+ChgLog (8GiB Timed 300s)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'charge-auth=1', 'ucsi=1', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d3-test.img',
        fat=PACK_OUT / 'full-ios27-fix-d3-test.fat',
        report=REPORT / 'full-fix-d3-test-build.json',
        volume_label='K70D3TEST',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'fix-d5-store': dict(
        title='K70 iOS 27.0.1 Fix-D5 Perm+FairPlayH2+AppStore Probe (8GiB Timed 300s)',
        args=(*IOS27_STORE_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'k70-selftest-store=1', 'k70_reset_s=300'),
        image=PACK_OUT / 'vermeer-full-ios27-fix-d5-store.img',
        fat=PACK_OUT / 'full-ios27-fix-d5-store.fat',
        report=REPORT / 'full-fix-d5-store-build.json',
        volume_label='K70D5STOR',
        watchdog_s=300,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'cand-final-timed': dict(
        title='K70 iOS 27.0.1 Unified Candidate 20261216 (8GiB 120Hz Timed 360s)',
        args=(*IOS27_STORE_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'k70-selftest-photos=1', 'k70_reset_s=360'),
        image=PACK_OUT / 'vermeer-full-ios27-cand-20261216-timed.img',
        fat=PACK_OUT / 'full-ios27-cand-20261216-timed.fat',
        report=REPORT / 'full-cand-final-timed-build.json',
        volume_label='K70CANDTM',
        watchdog_s=360,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=True,
    ),
    'cand-final-interactive': dict(
        title='K70 iOS 27.0.1 Unified Candidate 20261216 (8GiB 120Hz Interactive)',
        args=(*IOS27_STORE_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-cand-20261216-interactive.img',
        fat=PACK_OUT / 'full-ios27-cand-20261216-interactive.fat',
        report=REPORT / 'full-cand-final-interactive-build.json',
        volume_label='K70CANDIN',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-fix-d4.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-fix-d4-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
    'final-install': dict(
        title='K70 iOS 27.0.1 Full Peripherals (8GiB Data Reset Install)',
        args=(*IOS27_BASE_ARGS, *M2_ARGS_COMPACT, *M3_ARGS, 'wifi=5', 'bluetooth=1', 'audio=5', 'sheng-data-reset=1', 'k70_reset_s=0'),
        image=PACK_OUT / 'vermeer-full-ios27-install.img',
        fat=PACK_OUT / 'full-ios27-install.fat',
        report=REPORT / 'full-final-install-build.json',
        volume_label='K70IOS27RS',
        watchdog_s=0,
        owned_memory_size=OWNED_MEMORY_SIZE_8G,
        uefi_8gib=True,
        fat_mib=FAT_MIB_ADDON,
        gpu_addon=GPU_ADDON_WORK / 'k70-m6.gpuaddon',
        owner_trust=GPU_ADDON_WORK / 'k70-m6-owner.trustcache',
        wireless_adt=True,
        audio_fixups=True,
        allow_regression=False,
    ),
}


if R2:
    addon_tag = os.getenv('K70_R2_ADDON', R2)
    if not re.fullmatch(r'r2-[a-z0-9-]{3,36}', addon_tag):
        raise SystemExit('invalid addon')
    folder = GPU_ADDON_WORK / addon_tag
    if D6:
        for suffix,selector,cdc in [('check',1,1),('device',2,0)]:
            key=R2+'-'+suffix
            timer=205 if cdc else int(D6_SECONDS)
            spec=VARIANTS['cand-final-interactive'].copy()
            base_args=tuple(a for a in spec['args'] if not a.startswith(('k70_reset_s=','vermeer_usb=','cpufreq-boost=')))
            args=base_args+('camera=2','sensors=5','fingerprint=1','krtc=1','cpufreq-cap=1056',
                            f'vermeer_usb={cdc}',f'k6usb={selector}',f'k70_reset_s={timer}')
            VARIANTS[key]=dict(spec,title=f'K70 24A446 {key}',args=args,watchdog_s=timer,
                image=PACK_OUT/(key+'.img'),fat=PACK_OUT/(key+'.fat'),report=REPORT/f'full-{key}-build.json',
                gpu_addon=folder/f'k70-{addon_tag}.gpuaddon',owner_trust=folder/f'k70-{addon_tag}-owner.trustcache',
                allow_regression=True)
    for role, extra in {
        **({
            'lowreg': ('sensors=4','rtc-check=1'),
            'lowmotion': ('sensors=5',),
            'lowcombo': ('camera=4','sensors=5','krtc=1','sscalt=4'),
            'lowpair': ('sensors=5','krtc=1','sscalt=4'),
            'lowjoint': ('camera=4','sensors=5','krtc=1','gwdiag=1','iparp=1'),
            'lowfield': ('sensors=5','krtc=1','sscalt=5'),
            'lowarp': ('sensors=5','krtc=1','gwdiag=1','cmread=2','iparp=1'),
            'lowarpoff': ('sensors=5','krtc=1','gwdiag=1','cmread=2','iparp=0'),
            'lowquick': ('sensors=5','krtc=1','gwdiag=1','iparp=1'),
            'lowhand': ('sensors=5','krtc=1','gwdiag=1','cmread=2'),
            'lowboard': ('sensors=5','krtc=1','sscalt=3','camera=4'),
            'lowclient': ('sensors=5','krtc=1','d4limits=1','cmread=1'),
            'lowmetal': ('krtc=1','d4limits=1'),
            'lowalt': ('sensors=5','krtc=1','sscalt=3'),
            'lowmag': ('sensors=5','krtc=1','sscalt=2'),
            'lowtrack': ('sensors=5','krtc=1','rtc-check=1'),
            'lowctrl': ('k70-bench-ui=1','k70-irq=0'),
            'lowbench': ('k70-bench-ui=1',),
            'lowshop': ('d5test=1',),
            'lowakd': ('d5test=1',),
            'lowphotos': ('k70-selftest-photos=1',),
            'lowpath': (),
            'lowstore': ('krtc=1','d5test=1'),
            'lowbase': ('krtc=1','k70-bench-ui=1','k70-irq=0'),
            'lowtest': ('krtc=1','k70-bench-ui=1'),
            'lowalbum': ('krtc=1','k70-selftest-photos=1'),
            'rpc': ('sensors=3','rtc-check=1'),
            'reg': ('sensors=4','rtc-check=1'),
            'clk': ('krtc=1','rtc-check=1'),
            'rail': ('camera=3',),
            'motion': ('sensors=5',),
            'perm': ('r3perms=1',),
            'store2': ('d5test=1',),
            'shop': ('d5test=1','krtc=1'),
            'control': ('k70-bench-ui=1','k70-irq=0'),
            'bench2': ('k70-bench-ui=1',),
        } if R2.startswith('r2-20261216-1149-') else {}),
        'c1': ('camera=2','sensors=0','fingerprint=0'),
        's': ('camera=0','sensors=1','fingerprint=0'),
        'fp': ('camera=0','sensors=0','fingerprint=1'),
        'bench': ('k70-bench-ui=1',),
        'base': ('k70-bench-ui=1','k70-irq=0'),
        'store': ('k70-selftest-store=1',),
        'photos': ('k70-selftest-photos=1',),
        'charge': ('chg-diag=1',),
        'live': ('camera=2','sensors=2','fingerprint=1','r3perms=1','d5test=1') if R2.endswith('-k3') else ('camera=2','sensors=0','fingerprint=1') if R2.endswith('-k2') else (),
    }.items():
        if D6: continue  # no untimed or unrelated boot configurations for these kernels
        name = R2 + '-' + role
        if R2.startswith('r2-20261216-1149-') and R2.split('-')[-2] not in ('a','b','c','d','e'):
            if role=='live':
                extra=('camera=2','sensors=5','fingerprint=1','krtc=1','chg-diag=1')
            elif role=='reg':
                extra=('sensors=4','rtc-check=1')
        spec = VARIANTS['cand-final-interactive'].copy()
        timer = 0 if role in ('live','charge') else 360
        args = tuple(a for a in spec['args'] if not a.startswith('k70_reset_s=')) + extra + (f'k70_reset_s={timer}',)
        if R2.endswith('-k3'):
            # CpuFreqProbe::boostEn defaults to 0. Keep the same cap used in k2.
            args = tuple(a for a in args if not a.startswith('cpufreq-boost=')) + ('cpufreq-cap=1490',)
        if R2.startswith('r2-20261216-1149-') and (role.startswith('low') or R2.split('-')[-2] not in tuple('abcdefg')):
            args=tuple('cpufreq-cap=1056' if x=='cpufreq-cap=1490' else x for x in args)
        if R2.endswith('-k2'):
            args = tuple('cpufreq-boost=0' if a=='cpufreq-boost=1' else a for a in args) + ('cpufreq-cap=1490',)
        spec.update(title=f'K70 24A446 {name}',args=args,image=PACK_OUT/(name+'.img'),
                    fat=PACK_OUT/(name+'.fat'),report=REPORT/f'full-{name}-build.json',watchdog_s=timer,
                    gpu_addon=folder/f'k70-{addon_tag}.gpuaddon',owner_trust=folder/f'k70-{addon_tag}-owner.trustcache',
                    allow_regression=bool(timer))
        VARIANTS[name]=spec
        if role=='live' and R2.endswith('-k3'):
            for suffix,toggles in [('safe',()),('restore',('r3perms=2',))]:
                # No API invokes either variant automatically.
                key=R2+'-'+suffix
                options=tuple(a for a in args if not a.startswith(('camera=','sensors=','fingerprint=','r3perms=','d5test=','k70_reset_s=','krtc=','chg-diag=')))
                if R2.startswith('r2-20261216-1149-') and R2.split('-')[-2] in ('s','t','u','v'):
                    options+=('iparp=0',)
                VARIANTS[key]=dict(spec,title=f'K70 24A446 {key}',image=PACK_OUT/(key+'.img'),
                    fat=PACK_OUT/(key+'.fat'),report=REPORT/f'full-{key}-build.json',
                    args=options+toggles+('k70_reset_s=0',))

def patch_unixnu_only_guard(native_ufs_src: str) -> str:
    """Enforce unixnu-only storage guard: default to unixnu and hard-refuse userdata."""
    s = base.replace_once(
        native_ufs_src,
        'const char *gRootPartitionName = "userdata";',
        'const char *gRootPartitionName = "unixnu";',
    )
    old_block = '''    if (PE_parse_boot_argn ("vermeer-root-partition", name, sizeof (name)) && name[0]) {
      for (unsigned i = 0; i < sizeof (partitionName); i++) {
        partitionName[i] = name[i];
      }
      partitionName[sizeof (partitionName) - 1] = 0;
      gRootPartitionName = partitionName;
      IOLog ("NativeUfs: root partition is \\"%s\\"\\n", partitionName);
    }'''
    new_block = '''    if (PE_parse_boot_argn ("vermeer-root-partition", name, sizeof (name)) && name[0]) {
      for (unsigned i = 0; i < sizeof (partitionName); i++) {
        partitionName[i] = name[i];
      }
      partitionName[sizeof (partitionName) - 1] = 0;
      if (strcmp (partitionName, "unixnu") != 0) {
        rootDiagnosticFailure ("K70 unixnu-only guard refused non-unixnu partition");
        IOLog ("NativeUfs: REFUSED forbidden root partition \\"%s\\" (unixnu-only guard)\\n", partitionName);
        return false;
      }
      gRootPartitionName = partitionName;
      IOLog ("NativeUfs: root partition verified \\"%s\\" (unixnu-only guard)\\n", partitionName);
    } else {
      gRootPartitionName = "unixnu";
      IOLog ("NativeUfs: root partition defaulted to \\"unixnu\\" (unixnu-only guard)\\n");
    }'''
    return base.replace_once(s, old_block, new_block)


def generate_usb_patch():
    xnu_base = base.STAGE / '.cache/xnu-work'
    parts = []
    for src_path, dest_name in (
        (DAY_SRC / 'k70_log_ring.h', 'k70_log_ring.h'),
        (DAY_SRC / 'k70_usb_protocol.h', 'k70_usb_protocol.h'),
        (FULL_SRC / 'k70_full_debug.c', 'k70_night_debug.c'),
        (FULL_SRC / 'k70_full_usb.c', 'k70_night_usb.c'),
    ):
        content = src_path.read_text()
        if D6 and dest_name=='k70_night_usb.c':
            stamp=hashlib.sha256(R2.encode('ascii')).hexdigest()[:16]
            content=base.replace_once(content,'#include "k70_usb_receipt.h"',
                                      (FULL_SRC/'k70_usb_receipt.h').read_text())
            content=(f'#define K70_D6_EXPERIMENT 1\n#define K70_D6_STAMP "{stamp}"\n'
                     f'#define K70_D6_NUMBER 0x{stamp}ULL\n'+content)
        rel = 'bsd/dev/' + dest_name
        parts.append(''.join(difflib.unified_diff([], content.splitlines(True), '/dev/null', 'b/' + rel)))

    rel = 'bsd/conf/files'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'bsd/dev/memdev.c\t\t\tstandard\n',
        'bsd/dev/k70_night_debug.c\t\tstandard\n'
        'bsd/dev/k70_night_usb.c\t\t\tstandard\n'
        'bsd/dev/memdev.c\t\t\tstandard\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    rel = 'osfmk/console/serial_console.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'console_write(char *str, int size)\n{\n\tif (disableConsoleOutput) {\n',
        'console_write(char *str, int size)\n{\n'
        '\textern void k70_debug_append(const char *, int);\n'
        '\tif (str != NULL && size > 0) {\n'
        '\t\tk70_debug_append(str, size);\n'
        '\t}\n'
        '\tif (disableConsoleOutput) {\n',
    )
    mod = base.replace_once(
        mod,
        'console_write_unbuffered(char c)\n{\n\tif (disableConsoleOutput) {\n',
        'console_write_unbuffered(char c)\n{\n'
        '\textern void k70_debug_append(const char *, int);\n'
        '\tk70_debug_append(&c, 1);\n'
        '\tif (disableConsoleOutput) {\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    rel = 'osfmk/kern/debug.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'panic_spin_forever(void)\n{\n\tfor (;;) {\n',
        'panic_spin_forever(void)\n{\n'
        '#if DEVELOPMENT\n'
        '\textern void k70_panic_drain_and_reset(void);\n'
        '\tk70_panic_drain_and_reset();\n'
        '#endif\n'
        '\tfor (;;) {\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    rel = 'pexpert/arm/pe_kprintf.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'serial_putc_crlf(char c)\n{\n\tif (c == \'\\n\') {\n',
        'serial_putc_crlf(char c)\n{\n'
        '\textern void k70_debug_append(const char *, int);\n'
        '\tk70_debug_append(&c, 1);\n'
        '\tif (c == \'\\n\') {\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Preserve OSKext::sKextLock -> OSMetaClass::sStalledClassesLock AB-BA deadlock fix
    rel = 'libkern/c++/OSKext.cpp'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'static IORecursiveLock    * sKextLock                  = NULL;',
        'static IORecursiveLock    * sKextLock                  = NULL;\n'
        '#if DEVELOPMENT || DEBUG\n'
        'extern "C" bool k70_oskext_lock_if_ready(void);\n'
        'extern "C" void k70_oskext_unlock(void);\n'
        'extern "C" bool k70_oskext_lock_if_ready(void) {\n'
        '\tif (sKextLock != NULL) { IORecursiveLockLock(sKextLock); return true; }\n'
        '\treturn false;\n'
        '}\n'
        'extern "C" void k70_oskext_unlock(void) {\n'
        '\tif (sKextLock != NULL) { IORecursiveLockUnlock(sKextLock); }\n'
        '}\n'
        '#endif',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    rel = 'libkern/c++/OSMetaClass.cpp'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'void *\nOSMetaClass::preModLoad(const char * kextIdentifier)\n{\n\tIOLockLock(sStalledClassesLock);',
        '#if DEVELOPMENT || DEBUG\n'
        'static bool sStalledTookKextLock = false;\n'
        'extern "C" bool k70_oskext_lock_if_ready(void);\n'
        'extern "C" void k70_oskext_unlock(void);\n'
        '#endif\n'
        'void *\nOSMetaClass::preModLoad(const char * kextIdentifier)\n{\n'
        '#if DEVELOPMENT || DEBUG\n'
        '\tbool tookKextLock = k70_oskext_lock_if_ready();\n'
        '#endif\n'
        '\tIOLockLock(sStalledClassesLock);\n'
        '#if DEVELOPMENT || DEBUG\n'
        '\tsStalledTookKextLock = tookKextLock;\n'
        '#endif',
    )
    mod = base.replace_once(
        mod,
        '\tIOLockUnlock(sStalledClassesLock);\n\n\treturn result;\n}',
        '#if DEVELOPMENT || DEBUG\n'
        '\tbool releaseKextLock = sStalledTookKextLock;\n'
        '\tsStalledTookKextLock = false;\n'
        '#endif\n'
        '\tIOLockUnlock(sStalledClassesLock);\n'
        '#if DEVELOPMENT || DEBUG\n'
        '\tif (releaseKextLock) { k70_oskext_unlock(); }\n'
        '#endif\n\n\treturn result;\n}',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Never panic on initproc/critical-process exit while an intentional reboot_kernel() shutdown is active.
    rel = 'bsd/kern/kern_exit.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'static bool\nproc_should_trigger_panic(proc_t p, int rv)\n{\n\tif (p == initproc) {',
        'static bool\nproc_should_trigger_panic(proc_t p, int rv)\n{\n'
        '\textern int system_inshutdown;\n'
        '\tif (system_inshutdown) {\n'
        '\t\treturn false;\n'
        '\t}\n'
        '\tif (p == initproc) {',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Fix clean unmount of MNT_UNION SystemCryptex mounted over '/':
    # 1) set_rootvnode() shares one vnode_ref between rootvnode and kernproc->p_fd.fd_cdir;
    #    checkdirs_callback(kernproc) must update kernproc->p_fd without releasing/taking a
    #    second ref so original_os_root does not underflow (usecount -1) on root unmount.
    # 2) Any mount covering '/' backs root (dyld shared cache) and must be marked MNTK_SYSTEM
    #    so vfs_unmountall(TRUE) keeps it mounted until proc_shutdown() terminates userspace.
    rel = 'bsd/vfs/vfs_syscalls.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        '\t/*\n'
        '\t * First, with the proc_fdlock held, check to see if we will need\n'
        '\t * to do any work.  If not, we will get out fast.\n'
        '\t */\n'
        '\tproc_fdlock(p);\n'
        '\tif (fdp->fd_cdir != olddp && fdp->fd_rdir != olddp) {\n'
        '\t\tproc_fdunlock(p);\n'
        '\t\treturn PROC_RETURNED;\n'
        '\t}\n'
        '\tproc_fdunlock(p);\n',
        '\t/*\n'
        '\t * First, with the proc_fdlock held, check to see if we will need\n'
        '\t * to do any work.  If not, we will get out fast.\n'
        '\t */\n'
        '\tproc_fdlock(p);\n'
        '\tif (fdp->fd_cdir != olddp && fdp->fd_rdir != olddp) {\n'
        '\t\tproc_fdunlock(p);\n'
        '\t\treturn PROC_RETURNED;\n'
        '\t}\n'
        '\tproc_fdunlock(p);\n'
        '\tif (p == kernproc && olddp == rootvnode) {\n'
        '\t\tproc_dirs_lock_exclusive(p);\n'
        '\t\tproc_fdlock(p);\n'
        '\t\tif (fdp->fd_cdir == olddp) {\n'
        '\t\t\tfdp->fd_cdir = newdp;\n'
        '\t\t}\n'
        '\t\tif (fdp->fd_rdir == olddp) {\n'
        '\t\t\tfdp->fd_rdir = newdp;\n'
        '\t\t}\n'
        '\t\tproc_fdunlock(p);\n'
        '\t\tproc_dirs_unlock_exclusive(p);\n'
        '\t\treturn PROC_RETURNED;\n'
        '\t}\n',
    )
    mod = base.replace_once(
        mod,
        '\tif (rootvnode == olddp) {\n'
        '\t\tvnode_ref(newdp);\n'
        '\t\tlck_rw_lock_exclusive(&rootvnode_rw_lock);\n'
        '\t\ttvp = rootvnode;\n'
        '\t\trootvnode = newdp;\n'
        '\t\tlck_rw_unlock_exclusive(&rootvnode_rw_lock);\n'
        '\t\tvnode_rele(tvp);\n'
        '\t}\n',
        '\tif (rootvnode == olddp) {\n'
        '\t\tvnode_ref(newdp);\n'
        '\t\tlck_rw_lock_exclusive(&rootvnode_rw_lock);\n'
        '\t\ttvp = rootvnode;\n'
        '\t\trootvnode = newdp;\n'
        '\t\tlck_rw_unlock_exclusive(&rootvnode_rw_lock);\n'
        '\t\tvnode_rele(tvp);\n'
        '\t\tif (olddp->v_mountedhere != NULL) {\n'
        '\t\t\tmount_lock(olddp->v_mountedhere);\n'
        '\t\t\tolddp->v_mountedhere->mnt_kern_flag |= MNTK_SYSTEM;\n'
        '\t\t\tmount_unlock(olddp->v_mountedhere);\n'
        '\t\t}\n'
        '\t}\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Accept both gpu-addon=1 and sheng-gpu-addon=1 in native_gpu_addon_prepare and log unpack/mount status.
    rel = 'bsd/kern/kern_exec.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'static void\nnative_gpu_addon_prepare(proc_t p, user_addr_t scratch)\n{\n\tuint32_t enabled = 0;\n'
        '\tif (!PE_parse_boot_argn("sheng-gpu-addon", &enabled, sizeof(enabled)) || enabled != 1) {\n'
        '\t\treturn;\n\t}\n\tnative_gpu_addon_install(p, scratch);\n'
        '\tstatic const char extensions_source[] = "/private/var/ngpu/addons", extensions_point[] = "/System/Library/Extensions";\n'
        '\tstatic const char daemons_source[] = "/private/var/ngpu/daemons", daemons_point[] = "/System/Library/LaunchDaemons";\n'
        '\tnative_gpu_addon_mount(p, scratch, 0x400, extensions_source, sizeof(extensions_source), extensions_point,\n'
        '\t    sizeof(extensions_point), "/System/Library/Extensions/AGXMetalA10.bundle",\n'
        '\t    "/System/Library/Extensions/NativeAdrenoMetal.bundle/Info.plist", &native_gpu_addon_stage,\n'
        '\t    &native_gpu_addon_status);\n',
        'static void\nnative_gpu_addon_prepare(proc_t p, user_addr_t scratch)\n{\n\tuint32_t enabled = 0;\n'
        '\tif (!PE_parse_boot_argn("gpu-addon", &enabled, sizeof(enabled))) {\n'
        '\t\tPE_parse_boot_argn("sheng-gpu-addon", &enabled, sizeof(enabled));\n'
        '\t}\n'
        '\tif (enabled != 1) {\n\t\treturn;\n\t}\n\tnative_gpu_addon_install(p, scratch);\n'
        '\t{\n'
        '\t\textern volatile int native_camera_hal_stage, native_camera_hal_status;\n'
        '\t\tuint32_t cam_enabled = 0;\n'
        '\t\tPE_parse_boot_argn("camera", &cam_enabled, sizeof(cam_enabled));\n'
        '\t\tif (cam_enabled == 4) {\n'
        '\t\t\tvnode_t mc_probe = NULLVP;\n'
        '\t\t\tint mc_exists = (vnode_lookup("/System/Library/MediaCapture", 0, &mc_probe, vfs_context_current()) == 0);\n'
        '\t\t\tif (mc_probe) { vnode_put(mc_probe); mc_probe = NULLVP; }\n'
        '\t\t\tif (mc_exists) {\n'
        '\t\t\t\tstatic const char cam_mc_source[] = "/private/var/ngpu/camera/MediaCapture",\n'
        '\t\t\t\t    cam_mc_point[] = "/System/Library/MediaCapture";\n'
        '\t\t\t\tnative_gpu_addon_mount(p, scratch, 0x400, cam_mc_source, sizeof(cam_mc_source),\n'
        '\t\t\t\t    cam_mc_point, sizeof(cam_mc_point), "/System/Library/MediaCapture",\n'
        '\t\t\t\t    "/System/Library/MediaCapture/ISP.mediacapture",\n'
        '\t\t\t\t    &native_camera_hal_stage, &native_camera_hal_status);\n'
        '\t\t\t} else {\n'
        '\t\t\t\tstatic const char cam_lib_source[] = "/private/var/ngpu/camera",\n'
        '\t\t\t\t    cam_lib_point[] = "/System/Library";\n'
        '\t\t\t\tnative_gpu_addon_mount(p, scratch, 0x400, cam_lib_source, sizeof(cam_lib_source),\n'
        '\t\t\t\t    cam_lib_point, sizeof(cam_lib_point), "/System/Library/Extensions",\n'
        '\t\t\t\t    "/System/Library/MediaCapture/ISP.mediacapture",\n'
        '\t\t\t\t    &native_camera_hal_stage, &native_camera_hal_status);\n'
        '\t\t\t}\n'
        '\t\t\tprintf("camera: hal mount stage %d status %d (mc_dir=%d)\\n",\n'
        '\t\t\t    native_camera_hal_stage, native_camera_hal_status, mc_exists);\n'
        '\t\t}\n'
        '\t}\n'
        '\tstatic const char extensions_source[] = "/private/var/ngpu/addons", extensions_point[] = "/System/Library/Extensions";\n'
        '\tstatic const char daemons_source[] = "/private/var/ngpu/daemons", daemons_point[] = "/System/Library/LaunchDaemons";\n'
        '\tnative_gpu_addon_mount(p, scratch, 0x400, extensions_source, sizeof(extensions_source), extensions_point,\n'
        '\t    sizeof(extensions_point), "/System/Library/Extensions/AGXMetalG18P.bundle",\n'
        '\t    "/System/Library/Extensions/NativeAdrenoMetal.bundle/Info.plist", &native_gpu_addon_stage,\n'
        '\t    &native_gpu_addon_status);\n'
        '\tprintf("[k70-addon] install files=%d written=%d same=%d failed=%d err=%d ext_mount=%d/%d\\n",\n'
        '\t    native_gpu_addon_files, native_gpu_addon_written, native_gpu_addon_same, native_gpu_addon_failed,\n'
        '\t    native_gpu_addon_error, native_gpu_addon_stage, native_gpu_addon_status);\n',
    )
    if D6:
        # The board's existing owner-volume check has validated the device and
        # APFS mount here. Inspect this test's own receipts before launchd starts.
        # Never change the mount request, its status, or ordinary system calls.
        mod=base.replace_once(mod,
            '\tif (!error) native_owner_data_stage = 4;\n',
            '\tif (!error) native_owner_data_stage = 4;\n'
            '\tif (!error) {\n'
            '\t\textern void k70_d6_after_mount(void);\n'
            '\t\tk70_d6_after_mount();\n'
            '\t}\n')
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Fix off-by-sizeof(cmd) assertion bug in libkern/os/log_encode.c (log_add_arg / log_add_range_arg
    # checked log_fits_cmd(ctx, arg_len) while log_add_cmd asserted log_fits_cmd(ctx, sizeof(*cmd) + arg_len)).
    rel = 'libkern/os/log_encode.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        '\tif (!log_fits_cmd(ctx, sizeof(range))) {\n\t\treturn ENOMEM;\n\t}\n',
        '\tif (!log_fits_cmd(ctx, sizeof(struct os_log_fmt_cmd_s) + sizeof(range))) {\n\t\treturn ENOMEM;\n\t}\n',
    )
    mod = base.replace_once(
        mod,
        '\tif (log_fits_cmd(ctx, arg_len)) {\n\t\tlog_add_cmd(ctx, type, OSLF_CMD_FLAG_PUBLIC, arg, arg_len);\n',
        '\tif (log_fits_cmd(ctx, sizeof(struct os_log_fmt_cmd_s) + arg_len)) {\n\t\tlog_add_cmd(ctx, type, OSLF_CMD_FLAG_PUBLIC, arg, arg_len);\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Enable ARMv8.1 LSE CAS atomics (required by CONFIG_SCHED_EDGE stir-the-pot) when __ARM_FEATURE_ATOMICS is set
    # without turning on Apple-only UAO save/restore in cswitch.s.
    rel = 'libkern/os/atomic_private.h'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        '#if defined(__arm64__) && defined(__ARM_ARCH_8_2__)\n#define OS_ATOMIC_USE_LLSC  0\n',
        '#if defined(__arm64__) && (defined(__ARM_ARCH_8_2__) || defined(__ARM_FEATURE_ATOMICS))\n#define OS_ATOMIC_USE_LLSC  0\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    # Publish armcpu_cpu_init_completed when ml_cpu_init_completed() finishes setting up the Edge cluster matrix.
    rel = 'osfmk/arm64/machine_routines.c'
    orig = (xnu_base / rel).read_text()
    mod = base.replace_once(
        orig,
        'void\nml_cpu_init_completed(void)\n{\n\tsched_cpu_init_completed();\n}\n',
        'volatile uint32_t armcpu_cpu_init_completed = 0;\n\n'
        'void\nml_cpu_init_completed(void)\n{\n\tsched_cpu_init_completed();\n'
        '\tos_atomic_store(&armcpu_cpu_init_completed, 1u, release);\n}\n',
    )
    parts.append(''.join(difflib.unified_diff(orig.splitlines(True), mod.splitlines(True), 'a/' + rel, 'b/' + rel)))

    parts.append(
        '--- a/osfmk/kern/startup.c\n'
        '+++ b/osfmk/kern/startup.c\n'
        '@@ -826,6 +826,11 @@\n'
        ' \tinitialize_screen(NULL, kPEAcquireScreen);\n'
        ' \n'
        '+#if DEVELOPMENT\n'
        '+\textern void k70_night_boot_hook(void);\n'
        '+\tk70_night_boot_hook();\n'
        '+#endif\n'
        '+\n'
        ' \t/*\n'
        ' \t *\tInitialize the shared region module.\n'
        ' \t */\n'
        ' \tvm_commpage_init();\n'
    )
    return ''.join(parts)


def prepare():
    check_policies()
    require(DATA_SEED.is_file() and DATA_REPORT.is_file(), 'missing 30 GiB persistent Data seed')
    data_meta = load(DATA_REPORT)
    data_uuid = data_meta['volume_uuid']
    require(data_uuid == 'C12EE215-882E-48D8-9D88-A255FE908897', f'unexpected Data UUID: {data_uuid}')
    require(not AREA.is_symlink() and not DEV.is_symlink(), 'unsafe build path')
    DEV.mkdir(parents=True, exist_ok=True)
    link(AREA / 'driver', DRIVER)
    link(AREA / 'out/feeds', DRIVER.parent / 'out/feeds')
    link(STAGE / 'build/verified-root-24A446', POLICY)
    for path in ('dts', 'feeds.toml', 'scripts/package.sh', 'scripts/policies'):
        link(DEV / path, base.DEV / path)

    bt = (base.DEV / 'board.toml').read_text()
    bt = base.replace_once(
        bt,
        'include = ["ArmDTPlatform", "ArmCpu", "XnuPrelink", "DarwinBoot", "GopFramebuffer", "AppleKeyStoreState", "ShengUfs", "RamBlock"]',
        'include = ["ArmDTPlatform", "ArmCpu", "SoftwareAES", "XnuPrelink", "DarwinBoot", "GopFramebuffer", "AppleKeyStoreState", "ShengUfs", "RamBlock", "Adreno740"]',
    )
    bt = base.replace_once(
        bt,
        'archives = ["build-corecrypto-14.py", "build-corecrypto-14.py --namespace", "component:ArmDTPlatform", "component:ArmCpu", "build-libpthread-kernel.py", "component:AppleKeyStoreState", "component:ShengUfs", "component:RamBlock", "build-fileset-release-reference.py --tree . --lto"]',
        'archives = ["build-corecrypto-14.py", "build-corecrypto-14.py --namespace", "component:ArmDTPlatform", "component:ArmCpu", "component:SoftwareAES", "build-libpthread-kernel.py", "component:AppleKeyStoreState", "component:ShengUfs", "component:RamBlock", "fetch-sheng-dts.py", "fetch-adreno-inputs.py", "prepare_k70_gmu.py", "prepare_k70_gpu_smmu.py", "prepare_k70_gmu_votes.py", "component:Adreno740", "build_k70_adreno740_kits.py", "build_k70_adreno740_accelerator.py", "build_k70_legacy_display_27.py", "build_k70_touch_hid_27.py"]',
    )
    if D6:
        bt=base.replace_once(bt,'"build_k70_touch_hid_27.py"]',
            '"build_k70_touch_hid_27.py", "build_k70_usb_device_27.py"]')
        atomic(DEV/'scripts/build_k70_usb_device_27.py',(FULL_SRC/'scripts/build_k70_usb_device_27.py').read_bytes())
    atomic(DEV / 'board.toml', bt.encode())

    cfg_dir = DEV / 'configs'
    if cfg_dir.is_symlink():
        cfg_dir.unlink()
    elif cfg_dir.exists():
        shutil.rmtree(cfg_dir)
    cfg_dir.mkdir(parents=True)
    defconfig = f'''# Redmi K70 (vermeer) full peripheral native iOS 27.0.1 (24A446 / V57AP) kernel configuration.
CONFIG_XNU_ARMVIRT_PLATFORM=n
CONFIG_XNU_CRYPTO_BOOTSTRAP="source"
CONFIG_XNU_KERNEL_CHAINED_FIXUPS=y
CONFIG_XNU_NATIVE_ADRENO=y
CONFIG_XNU_SOURCE_STORAGE=y
CONFIG_XNU_SOURCE_STORAGE_TABLES="userdata"
CONFIG_XNU_EXTRA_LD_ARCHIVES="-Wl,-force_load,{{tree}}/build/sheng-source-storage/libShengSourceStorage.a -Wl,-force_load,{{tree}}/build/k70-touch-hid/libK70TouchHid.a"
CONFIG_XNU_OWNER_ROOT_AUDIT=y
CONFIG_XNU_OWNER_ROOT_TRUST=y
CONFIG_XNU_OWNER_CACHE_MOUNT=y
CONFIG_XNU_OWNER_CACHE_STARTUP=y
CONFIG_XNU_OWNER_BOOT_MANIFEST=y
CONFIG_XNU_OWNER_UNION_SYSTEMOS=y
CONFIG_XNU_OWNER_DATA_MOUNT=y
CONFIG_XNU_NATIVE_RAM_BLOCK=y
CONFIG_XNU_OWNER_DATA_VOLUME_UUID="{data_uuid}"
CONFIG_XNU_NATIVE_LEGACY_DISPLAY=y
'''
    if D6:
        defconfig=base.replace_once(defconfig,'libK70TouchHid.a"',
            'libK70TouchHid.a -Wl,-force_load,{tree}/build/k70-usb-device/libK70UsbDevice.a"')
    atomic(cfg_dir / 'vermeer_defconfig', defconfig.encode())

    # Scripts + V57AP ABI fixtures
    atomic(DEV / 'scripts/prepare-xnu-source.py', (base.DEV / 'scripts/prepare-xnu-source.py').read_bytes())
    atomic(DEV / 'scripts/build-sheng-source-storage.py', (base.BOARD / 'scripts/build-sheng-source-storage.py').read_bytes())
    atomic(DEV / 'scripts/fetch-sheng-dts.py', (FUXI / 'scripts/fetch-sheng-dts.py').read_bytes())
    for k70_script in (
        'prepare_k70_gmu.py',
        'prepare_k70_gpu_smmu.py',
        'prepare_k70_gmu_votes.py',
        'build_k70_adreno740_kits.py',
        'build_k70_adreno740_accelerator.py',
        'build_k70_legacy_display_27.py',
        'build_k70_touch_hid_27.py',
        'build_k70_ath12k_wifi.py',
        'build_k70_qca_bluetooth.py',
    ):
        atomic(DEV / 'scripts' / k70_script, (FULL_SRC / 'scripts' / k70_script).read_bytes())
    # Only the isolated segmented display observer imports this helper.
    # Older frozen source trees do not ship it and remain buildable.
    if b'scripts/k70_panel_trace.py' in (DEV / 'scripts/build_k70_legacy_display_27.py').read_bytes():
        atomic(DEV / 'scripts/k70_panel_trace.py', (FULL_SRC / 'scripts/k70_panel_trace.py').read_bytes())
    if (DEV / 'scripts/data').is_dir() and not (DEV / 'scripts/data').is_symlink():
        shutil.rmtree(DEV / 'scripts/data')
    if (STAGE / 'scripts/data').is_dir() and not (STAGE / 'scripts/data').is_symlink():
        shutil.rmtree(STAGE / 'scripts/data')
    link(DEV / 'scripts/data', ROOT / 'src/UniXNU/scripts/data')
    link(STAGE / 'scripts/data', ROOT / 'src/UniXNU/scripts/data')
    atomic(DEV / 'scripts/ioaccelerator-base-abi-24A446-v57ap.json',
           (FUXI / 'scripts/data/ioaccelerator-base-abi-24A446-v57ap.json').read_bytes())
    for fix in (
        'legacy-display-24A446-v57ap.json',
        'software-aes-24A446-v57ap.json',
        'hid-device-24A446-v57ap.json',
        'hid-event-service-24A446-v57ap.json',
    ):
        atomic(DEV / 'scripts' / fix, (FUXI / 'scripts' / fix).read_bytes())

    # Package directory: base vermeer + fuxi reusable iOS27 helpers + K70 M1/M2 drivers
    pkg_dir = DEV / 'package'
    if pkg_dir.is_symlink():
        pkg_dir.unlink()
    elif pkg_dir.exists():
        shutil.rmtree(pkg_dir)
    shutil.copytree(base.BOARD / 'package', pkg_dir, ignore=shutil.ignore_patterns('.git', '__pycache__'))
    for name in (
        'SourceStorage.cpp',
        'BootWatchdogPolicy.c',
        'BootProcessProbe.c',
        'BootResetCore.h',
        'KeyStoreProbe.cpp',
        'SoftwareAesProbe.cpp',
        'NetworkStackProbe.cpp',
        'TouchBoard.h',
        'QcomRpmh.h',
        'QcomRpmh.c',
        'SmmuBypass.h',
        'AppsSmmuLock.h',
        'audit-adreno-platform.py',
        'ShengGmuVotes.c',
        'GpuPowerBoard.h',
        'BootLatencyTrace.h',
        'ThermalProbe.h',
        'ThermalProbe.cpp',
        'ThermalLevel.h',
        'ThermalLevel.cpp',
        'ThermalPolicy.h',
        'CpuFreqProbe.cpp',
        'CpuFreqSnapshot.h',
        'ShengAdsp.h',
        'QcomSmem.h',
        'QcomSmem.c',
        'QcomSmp2p.h',
        'QcomSmp2p.c',
        'QcomQmp.h',
        'QcomQmp.c',
        'QcomGlink.h',
        'QcomGlink.c',
        'QcomQrtr.h',
        'QcomQrtr.c',
        'ShengQrtr.c',
        'BatteryProbe.cpp',
        'ShengBattmgr.h',
        'ShengBattmgr.c',
        'ShengChargeAuth.h',
        'ShengChargeAuth.c',
        'QcomMdt.c',
        'QcomMdt.h',
        'QcomScm.h',
        'FatVolume.c',
        'FatVolume.h',
        'VideoToolboxProbe.cpp',
        'WifiNet.cpp',
        'MhiBoot.c',
        'MhiBoot.h',
        'FuxiWifiGlue.c',
        'WifiFirmware.c',
        'WifiFirmware.h',
        'WifiPcieTables.h',
        'WifiProtocol.h',
        'WifiScan.h',
        'WifiScanPolicy.h',
        'WifiScanResult.h',
        'WifiStateMachine.h',
        'WcnPower.h',
        'BluetoothProbe.cpp',
        'BluetoothFirmware.c',
        'BluetoothFirmware.h',
        'BluetoothHciTrace.h',
        'GeniI2c.c',
        'GeniI2c.h',
        'ShengGpr.c',
        'ShengGpr.h',
        'ShengAudioReach.c',
        'ShengAudioReach.h',
        'FuxiAudioRt.c',
        'ShengAudioAbi.h',
        'ShengAudioService.cpp',
    ):
        atomic(pkg_dir / name, (FUXI / 'package' / name).read_bytes())

    for src_file in sorted((FULL_SRC / 'package').iterdir()):
        if src_file.is_file():
            dst_name = {
                'K70LegacyDisplayProbe.cpp': 'LegacyDisplayProbe.cpp',
                'K70ShengBattery.cpp': 'ShengBattery.cpp',
                'K70ChargeAuth.c': 'ShengChargeAuth.c',
                'K70Qrtr.c': 'ShengQrtr.c',
            }.get(src_file.name, src_file.name)
            atomic(pkg_dir / dst_name, src_file.read_bytes())

    if R2.endswith('-k3'):
        bundle=REPORT/'r2-20261216-1044'
        if D6:
            stub=pkg_dir/'K70Stubs.c'
            atomic(stub,b'#define K70_D6_EXPERIMENT 1\n'+stub.read_bytes())
        if D6 or (R2.startswith('r2-20261216-1149-') and R2.split('-')[-2] not in ('a','b')):
            cal=REPORT/'r2-20261216-1149/K70RtcRef.h'
            require(sha(cal)=='5ab7a0f1f234adda0f5f3029b142f38eae95aad13c8d8246bf76fdb054cd3d09','RTC reference changed')
            atomic(pkg_dir/'K70RtcRef.h',cal.read_bytes())
        assets=pkg_dir/'K70SscAssets.h'
        newer=D6 or (R2.startswith('r2-20261216-1149-') and R2.split('-')[-2] not in ('a','b','c'))
        extra=[bundle/'ref/vendor/sns_reg_config'] if newer else []
        include_registry=D6 or (newer and R2.split('-')[-2] not in ('d',))
        if include_registry:
            snap=REPORT/'r2-20261216-1149/ssc-snapshot.json'
            require(sha(snap)=='8e86b0dd8c300ad3f4e7e7ab299ba36b8bb4ac5e5f0ee8e99f078ab0d2d84240','registry mirror changed')
            extra.append(snap)
        subprocess.run([sys.executable,'-B',FULL_SRC/'scripts/gen_k70_ssc_resources.py',assets,
                        bundle/'soc0verified.json',bundle/'stockbound.log',*extra],check=True)
        pin='ff3c2fc24fb6089354f1a5fec6ae7cf65e051f58364aab31d1859814107a30ac' if newer else '47ed1e8dca3dd8f8f232956793735e402f5766f466822308eb67fe6b0a0ca542'
        if include_registry:pin='c35935391feb3d1131594f560688184225c7d1658735d4597e8c28e9aaf62b71'
        require(sha(assets)==pin,'changed resource set')
    # Drivers: isolated ShengUfs with unixnu-only storage guard
    drv_dir = DEV / 'drivers'
    if drv_dir.exists():
        shutil.rmtree(drv_dir)
    shutil.copytree(base.BOARD / 'drivers', drv_dir, ignore=shutil.ignore_patterns('.git', '__pycache__'))
    ufs_cpp = drv_dir / 'ShengUfs/NativeUfs.cpp'
    require(sha(ufs_cpp) == UPSTREAM_NATIVE_UFS_SHA, 'upstream NativeUfs.cpp hash mismatch')
    guarded_ufs = patch_unixnu_only_guard(ufs_cpp.read_text())
    require('gRootPartitionName = "unixnu";' in guarded_ufs and 'REFUSED forbidden root partition' in guarded_ufs,
            'unixnu-only guard verification failed')
    atomic(ufs_cpp, guarded_ufs.encode())

    # Patches: clean V57AP iOS 27 series + vermeer-source-storage + K70 full USB + clean reboot hook
    pdir = DEV / 'patches/xnu'
    if pdir.exists():
        shutil.rmtree(pdir)
    pdir.mkdir(parents=True)
    series = []
    for name in ('armcpu-platform-sleep-hook.patch', 'prelinked-corecrypto-start.patch'):
        atomic(pdir / name, (FUXI / 'patches/xnu' / name).read_bytes())
        series.append(name)
    atomic(pdir / 'vermeer-source-storage.patch', (base.BOARD / 'patches/xnu/vermeer-source-storage.patch').read_bytes())
    series.append('vermeer-source-storage.patch')
    for name in FUXI_CORE_PATCHES[2:]:
        atomic(pdir / name, (FUXI / 'patches/xnu' / name).read_bytes())
        series.append(name)
        if name == 'fuxi-watchdog-policy.patch':
            atomic(pdir / 'fuxi-adreno-sandbox.patch', (FUXI / 'patches/xnu/fuxi-adreno-sandbox.patch').read_bytes())
            series.append('fuxi-adreno-sandbox.patch')
            atomic(pdir / 'k70-vt-kobj-grant.patch', (FULL_SRC / 'patches/k70-vt-kobj-grant.patch').read_bytes())
            series.append('k70-vt-kobj-grant.patch')
        elif name == 'fuxi-edge-matrix.patch':
            atomic(pdir / 'k70-edge-prime-cpu.patch', (FULL_SRC / 'patches/k70-edge-prime-cpu.patch').read_bytes())
            series.append('k70-edge-prime-cpu.patch')
        elif name == 'fuxi-dataprotect-create.patch':
            for wp in ('fuxi-wifi-launchd-cache.patch', 'fuxi-wifi-association-event.patch',
                       'fuxi-audio-hal-mount.patch', 'fuxi-bluetooth-runtime.patch'):
                atomic(pdir / wp, (FUXI / 'patches/xnu' / wp).read_bytes())
                series.append(wp)
    usb_diff = generate_usb_patch()
    atomic(pdir / 'k70-full-usb-debug.patch', usb_diff.encode())
    series.append('k70-full-usb-debug.patch')
    atomic(pdir / 'series', ('\n'.join(series) + '\n').encode())

    if R2.endswith('-k3'):
        # Private inputs only. Original fetchers still check Git blob IDs and SHA256 pins.
        cached=LAB/'full-bringup/r2-20261216-1044-k2/out/vermeer'/PHONE/'vermeer/tree/.cache'
        for folder in ('linux-dts','adreno-source','firmware/sheng-gpu'):
            if (cached/folder).is_dir():
                shutil.copytree(cached/folder, STAGE/'.cache'/folder,symlinks=True,dirs_exist_ok=True)
    shutil.copytree(base.STAGE / '.cache/sources', STAGE / '.cache/sources', dirs_exist_ok=True)
    subprocess.run([sys.executable, DRIVER / 'unixnu', 'defconfig', 'vermeer_defconfig', *ARGS_FULL], check=True)
    print(f'PASS staged K70 full iOS 27.0.1 tree (Data UUID={data_uuid}, unixnu-only guard=ON, {len(series)} XNU patches)', flush=True)


def compile_and_prelink():
    if R2: require(not PRELINK_KERNEL.exists(), 'already built; choose a fresh K70_BATCH')
    prepare()
    env = os.environ.copy()
    env['K70_REPO_ROOT'] = str(ROOT)
    subprocess.run([sys.executable, DRIVER / 'unixnu', 'build', 'kernel', '--skip-prelink', *ARGS_FULL, '-j', '6'],
                   check=True, env=env)
    require(KERNEL.is_file(), 'missing compiled native iOS 27 kernel')
    syms = subprocess.check_output(['nm', '-n', str(KERNEL)], text=True)
    for sym in (
        '_k70_night_boot_hook', '_k70_night_usb_start', '_k70_debug_append', '_k70_panic_drain_and_reset',
        '_native_legacy_display_probe', '_native_legacy_display_late_probe',
        '_native_source_storage_start', '_sheng_boot_watchdog_policy', '_sheng_software_aes_probe',
        '_fuxi_stall_diag_tick', '_native_touch_probe', '_native_hid_input_probe',
        '_fuxi_buttons_probe', '_fuxi_haptics_probe', '_fuxi_backlight_probe',
        '_k70_m1_dump_status', '_k70_backlight_test_level', '_k70_haptics_test_tap',
        '_sheng_gpu_power_probe', '_k70_m2_dump_status', '_native_dpu_direct_info',
        '_native_adreno_connect_granted', '_native_vt_connect_granted',
        '_sheng_video_probe', '_k70_video_hw_selftest', '_qcom_iris_core_init',
        '_sheng_adsp_probe', '_sheng_battery_probe', '_sheng_qrtr_start',
        '_sheng_thermal_probe', '_sheng_thermal_level_probe', '_sheng_cpufreq_probe',
        '_armcpu_cpu_init_completed', '_k70_m3_dump_status', '_k70_m3_dump_chglog',
        '_sheng_wifi_probe', '_sheng_bluetooth_probe', '_sheng_wcn_power_get',
        '_sheng_wifi_net_start', '_nw_wifi_start', '_qbt_boot', '_k70_m4_dump_status',
        '_sheng_wifi_firmware_read', '_sheng_bt_firmware_read',
        '_sheng_audio_probe', '_k70_aw_init_program', '_k70_m5_dump_status',
        '_sheng_audio_service_start', '_ar_open_speaker_device', '_geni_i2c_prepare', '_gpr_encode',
        '_fuxi_camera_probe', '_fuxi_camera_service_start', '_k70_m6_dump_status',
        '_k70_sensor_probe_start', '_k70_fingerprint_hw_probe',
        '_k70_adsp_attach_sensors', '_k70_qrtr_register_port',
    ):
        require(f' {sym}\n' in syms, f'missing expected symbol {sym}')
    require('_cs35l41' not in syms.lower(), 'forbidden fuxi CS35L41 symbol linked in K70 kernel!')
    if D6:
        for symbol in ('_k70_native_device_probe','_qcom_dwc3_publish','_qcom_dwc3_bring_up','_qcom_dwc3_vbus',
                       '_k70_usb_return_armed','_qcom_ucsi_start','_qcom_ucsi_connection'):
            require(syms.count(' '+symbol+'\n')==1,'missing or duplicate '+symbol)
        require('_qcom_dwc3_host_load' not in syms,'unexpected host stack')
    extra_roots=()
    if D6:
        usb=json.loads((STAGE/'build/k70-usb-device/result.json').read_bytes())
        require(usb['configuration']==D6_CONFIGURATION,'USB profile differs from static library')
        require(usb['cable_timing']==D6_CABLE,'USB cable timing differs from static library')
        require(usb['start_after_samples']==int(D6_SAMPLES),'wrong native USB observation window')
        # Keep the same factory matches for both system profiles, isolating
        # profile selection from the prelink dependency filter.
        extra_roots=('com.apple.iokit.IOUSBDeviceFamily',)
    pre = prelink(native=KERNEL, reference=base.CLT_REF, tag=PRELINK_TAG, board_symbols=True,extra_roots=extra_roots)
    print(f"Prelink summary: missing={pre['missing']} stubbed={pre['stubbed']} policy_pass={pre['policy_pass']}", flush=True)
    require(pre['policy_pass'], 'prelink regression: ' + str(pre))
    final = ROOT / pre['candidate']
    subprocess.run([sys.executable, ROOT / 'src/UniXNU/drivers/DarwinBoot/Test/test-kernel-parser.py', final], check=True)
    save(REPORT / f'{PRELINK_TAG}-kernel.json', dict(
        native_sha256=sha(KERNEL),
        fileset_sha256=sha(final),
        candidate=pre['candidate'],
        prelink_report=f'reports/iphone-prelink-{PRELINK_TAG}.json',
        missing=pre['missing'],
        stubbed=pre['stubbed'],
        policy_pass=pre['policy_pass'],
        unixnu_only_guard=True,
        data_seed=load(DATA_REPORT),
    ))
    print(f'PASS built & prelinked K70 full iOS 27.0.1 kernel: {final}', flush=True)
    return final


def prepare_wireless_dtb(dram_size: int = WINDOW[1]) -> Path:
    """Create isolated K70 DTB with /wlan and /bluetooth enabled (and optional 9 GiB window) without touching sealed HW DTB."""
    require(sha(HW) == load(REPORT / 'vermeer-board.json')['xnu_dtb_sha256'], 'hardware DTB changed')
    out_dtb = LAB / ('full-bringup/k70-xnu-m4-9g.dtb' if dram_size == WINDOW_9G[1] else 'full-bringup/k70-xnu-m4.dtb')
    if R2: out_dtb = AREA / out_dtb.name
    dts = subprocess.check_output(['dtc', '-I', 'dtb', '-O', 'dts', str(HW)], text=True, stderr=subprocess.DEVNULL)
    mod_dts = base.replace_once(
        dts,
        '\twlan {\n\t\tcompatible = "qcom,wcn7850";\n\t\tunixnu,adt-name = "wlan";\n\t\tstatus = "disabled";\n\t};',
        '\twlan {\n\t\tcompatible = "qcom,wcn7850";\n\t\tunixnu,adt-name = "wlan";\n\t\tstatus = "okay";\n\t};',
    )
    mod_dts = base.replace_once(
        mod_dts,
        '\tbluetooth {\n\t\tdevice_type = "bluetooth";\n\t\tcompatible = "qcom,wcn7850-bt";\n\t\tunixnu,adt-name = "bluetooth";\n\t\ttransport-encoding = <0x01>;\n\t\ttransport-speed = <0x30d400>;\n\t\tstatus = "disabled";\n\t};',
        '\tbluetooth {\n\t\tdevice_type = "bluetooth";\n\t\tcompatible = "qcom,wcn7850-bt";\n\t\tunixnu,adt-name = "bluetooth";\n\t\ttransport-encoding = <0x01>;\n\t\ttransport-speed = <0x30d400>;\n\t\tstatus = "okay";\n\t};',
    )
    if dram_size == WINDOW_9G[1]:
        mod_dts = base.replace_once(
            mod_dts,
            'reg = <0x08 0xc0000000 0x01 0x80000000>;',
            'reg = <0x08 0xc0000000 0x02 0x40000000>;',
        )
    out_dtb.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dtb.parent) as td:
        tmp_dts = Path(td) / 'k70-m4.dts'
        tmp_dtb = Path(td) / 'k70-m4.dtb'
        tmp_dts.write_text(mod_dts)
        subprocess.run(['dtc', '-I', 'dts', '-O', 'dtb', '-o', str(tmp_dtb), str(tmp_dts)],
                       check=True, stderr=subprocess.DEVNULL)
        atomic(out_dtb, tmp_dtb.read_bytes())
    return out_dtb


def assemble_ios27_adt(owned_memory_size=OWNED_MEMORY_SIZE, addon=False, wireless=False, audio_fixups=False, uefi_8gib=False):
    cfg = copy.deepcopy(PROFILE)
    cfg['payload']['adt']['owned_memory_size'] = hex(owned_memory_size)
    cfg['payload']['adt']['packed_data_ramdisk'] = True
    cfg['payload']['adt']['persistent_data'] = True
    fixups = list(V57AP_TEXT_FIXUPS) + (list(V57AP_AUDIO_TEXT_FIXUPS) if audio_fixups else [])
    cfg['payload']['text_fixups'] = fixups

    d32 = cfg.setdefault('adt', {}).setdefault('defaults', {}).setdefault('u32', {})
    d32['vmm-present'] = 1
    d32['sleep-disabled'] = 1
    d32['kern.maxvnodes'] = 66560

    c32 = cfg['adt'].setdefault('chosen', {}).setdefault('u32', {})
    c32['kernel-ctrr-to-be-enabled'] = 0

    ps = cfg['adt'].setdefault('product', {}).setdefault('string', {})
    ps['model'] = 'V57AP'
    ps['artwork-display-gamut'] = 'sRGB'
    p32 = cfg['adt']['product'].setdefault('u32', {})
    p32['thin-bezel'] = 1
    p32['artwork-device-subtype'] = 2622
    p32['artwork-scale-factor'] = 3
    p32['ui-reachability'] = 1
    p32['ui-pip'] = 1
    pb = cfg['adt']['product'].setdefault('bytes', {})
    pb['display-corner-radius'] = '1800000001000000'

    bs = cfg['adt'].setdefault('buttons', {}).setdefault('string', {})
    bs['compatible'] = 'buttons'
    bs['device_type'] = 'buttons'
    bss = cfg['adt']['buttons'].setdefault('strings', {})
    bss['button-names'] = ['hold', 'voldown', 'volup']
    b32 = cfg['adt']['buttons'].setdefault('u32', {})
    b32['home-button-type'] = 2

    rs = cfg['adt'].setdefault('root', {}).setdefault('string', {})
    rs['serial-number'] = 'K70V57AP01'
    rs['mlb-serial-number'] = 'HPX244600QXVMRK70'
    rs['model-number'] = 'MG484'
    rs['region-info'] = 'LL/A'
    rs['regulatory-model-number'] = 'A3258'

    require(sha(HW) == load(REPORT / 'vermeer-board.json')['xnu_dtb_sha256'], 'hardware DTB changed')
    expected_window = WINDOW_9G if uefi_8gib else WINDOW
    dtb_src = prepare_wireless_dtb(dram_size=expected_window[1]) if wireless else HW
    data = generate(dtb_src, cfg, unique_chip_id=SYNTHETIC_CHIP_ID, trust=True, root_policies=True, data=True, addon=addon)
    d = parse_adt(data)
    read = lambda p, k: int.from_bytes(d[p][k], 'little')
    require(read('/defaults', 'vmm-present') == 1 and read('/defaults', 'kern.maxvnodes') == 66560
            and read('/chosen', 'kernel-ctrr-to-be-enabled') == 0
            and 'boot-manifest-hash' not in d['/chosen']
            and 'text-fixups' in d['/chosen']
            and 'PackedRAMDisk' in d['/chosen/memory-map']
            and (not addon or 'GpuAddon' in d['/chosen/memory-map'])
            and (not wireless or (
                '/arm-io/wlan' in d and '/arm-io/bluetooth' in d
                and read('/arm-io/bluetooth', 'transport-encoding') == 1
                and read('/arm-io/bluetooth', 'transport-speed') == 3200000
            ))
            and (read('/chosen', 'dram-base'), read('/chosen', 'dram-size')) == expected_window, 'ADT check failed')
    return data, dict(
        adt_nodes=len(d),
        owned_memory_size=hex(owned_memory_size),
        dram_base=hex(expected_window[0]),
        dram_size=hex(expected_window[1]),
        text_fixups=len(fixups),
        packed_data_ramdisk=True,
        persistent_data=True,
        gpu_addon=bool(addon),
        wireless_adt=bool(wireless),
        audio_fixups=bool(audio_fixups),
    )


def readback_fat(volume: Path, expected_mib: int) -> dict:
    require(volume.is_file() and volume.stat().st_size == expected_mib * 1024 * 1024,
            f'unexpected FAT size {volume.stat().st_size} != {expected_mib} MiB')
    with tempfile.TemporaryDirectory(dir=PACK_OUT) as folder:
        subprocess.run(['mcopy', '-i', str(volume), '-s', '-Q', '::*', folder + '/'], check=True, capture_output=True)
        return {str(p.relative_to(folder)): p.read_bytes() for p in Path(folder).rglob('*') if p.is_file()}


def verify_bootimg_wrapper(blob: bytes, fat: bytes, menu: bytes, expected_mib: int) -> None:
    require(blob[:8] == b'ANDROID!' and len(blob) == len(menu) + len(fat) and len(fat) == expected_mib << 20,
            f'incorrect bootimg size ({len(blob)} != {len(menu)}+{len(fat)}, expected {expected_mib} MiB FAT)')
    fields = struct.unpack_from('<10I', blob, 8)
    prev = struct.unpack_from('<10I', menu, 8)
    require(fields == (*prev[:2], len(fat), 0x1000000, *prev[4:]) and fields[7:9] == (4096, 0),
            'unexpected boot header')
    require(blob[:16] == menu[:16] and blob[24:576] == menu[24:576] and blob[596:len(menu)] == menu[596:]
            and blob[len(menu):] == fat, 'changed firmware, command line, or ramdisk')
    h = hashlib.sha1()
    for section in (blob[4096:4096 + fields[0]], fat, b''):
        h.update(section)
        h.update(struct.pack('<I', len(section)))
    require(h.digest() == blob[576:596], 'bad Android image identifier')


def make_ios27_config(title, args_line):
    return (
        'version = 1\n'
        '[boot]\n'
        'timeout = 2\n'
        'default = "xnu"\n'
        '[kits]\n'
        'autoload = false\n'
        '[[entry]]\n'
        'id = "xnu"\n'
        f'title = "{title}"\n'
        'type = "xnu"\n'
        'path = "Payloads/kernel.macho"\n'
        'initrd = "Payloads/scratch-data.img"\n'
        f'args = "{args_line}"\n'
        '[[entry]]\n'
        'id = "reset"\n'
        'title = "Restart"\n'
        'type = "action"\n'
        'action = "reset"\n'
        '[[entry]]\n'
        'id = "shutdown"\n'
        'title = "Power off"\n'
        'type = "action"\n'
        'action = "shutdown"\n'
    ).encode()


def pack_variant(vname):
    PACK_OUT.mkdir(parents=True, exist_ok=True)
    spec = VARIANTS[vname]
    use_8gib = bool(spec.get('uefi_8gib', False))
    efi_root = FULL_UEFI_EFI_ROOT if use_8gib else DAY_EFI_ROOT
    uefi_fd = FULL_UEFI_FD if use_8gib else DAY_FD
    uefi_rep = FULL_UEFI_REPORT if use_8gib else DAY_UEFI_REPORT
    require(uefi_fd.is_file() and uefi_rep.is_file(), f'missing SILICIUM_UEFI.fd: {uefi_fd}')
    uefi_meta = load(uefi_rep)
    day_fd_sha = sha(uefi_fd)
    require(day_fd_sha == uefi_meta['fd_sha256'], 'UEFI FD digest mismatch')
    require(PRELINK_KERNEL.is_file(), f'missing prelinked kernel: {PRELINK_KERNEL}')
    from k70_diag_policy import needs_health, check_health_marker
    if needs_health(vname):
        check_health_marker(vname, PRELINK_KERNEL.read_bytes())
    require(DATA_SEED.is_file(), f'missing Data seed: {DATA_SEED}')

    if R2:
        require(vname.startswith(R2+'-') and not any(spec[k].exists() for k in ('image','fat','report')), 'refusing output reuse')
        keys=[a.partition('=')[0] for a in spec['args']]
        require(len(set(keys))==len(keys) and 'sheng-data-reset' not in keys, 'duplicate/unsafe boot keys')
        if spec.get('allow_real_camera_daemon') is True:
            require('data-persist=0' in spec['args'] and 'camera=4' in spec['args'], 'real camera daemon requires isolated camera=4')
        else:
            require('com.apple.cameracaptured' in [job for a in spec['args'] if a.startswith('disable-jobs=') for job in a.split('=',1)[1].split(',')], 'unsafe camera job')
    line = check_args(spec['args'])
    require(len(line.encode()) <= 950, f'boot-args too long ({len(line)} > 950): {line}')
    require('vermeer-root-partition=unixnu' in spec['args'], 'missing unixnu root partition arg')
    if spec.get('allow_regression', False):
        require(not any(a.startswith('sheng-data-reset=') for a in spec['args']),
                'sheng-data-reset forbidden in regression variant')
    check_native_root(PRELINK_KERNEL, spec['args'], vmm_present=True)
    cfg_data = make_ios27_config(spec['title'], line)

    with tempfile.TemporaryDirectory(dir=PACK_OUT) as scratch:
        tmp = Path(scratch)
        kcopy = tmp / 'kernel.macho'
        shutil.copyfile(PRELINK_KERNEL, kcopy)
        subprocess.run([sys.executable, ROOT / 'src/UniXNU/drivers/DarwinBoot/Test/test-kernel-parser.py', kcopy], check=True)
        kbytes = kcopy.read_bytes()

        addon_path = spec.get('gpu_addon')
        owner_trust_path = spec.get('owner_trust')
        fat_mib = int(spec.get('fat_mib', FAT_MIB))
        if owner_trust_path:
            require(Path(owner_trust_path).is_file(), f'missing owner trustcache: {owner_trust_path}')
            trust = Path(owner_trust_path).read_bytes()
            trust_entries = 'owner-bundle'
        else:
            trust, trust_entries = trust_bundle(tmp)
        vroot = policies()
        adt, adt_info = assemble_ios27_adt(
            spec.get('owned_memory_size', OWNED_MEMORY_SIZE),
            addon=bool(addon_path),
            wireless=bool(spec.get('wireless_adt', False)),
            audio_fixups=bool(spec.get('audio_fixups', False)),
            uefi_8gib=use_8gib,
        )
        intended = {
            CONFIG: cfg_data,
            MACHO: kbytes,
            MACHO + '.adt': adt,
            MACHO + '.vroot': vroot,
            MACHO + '.trustcache': trust,
            'EFI/UniXNU/Payloads/scratch-data.img': DATA_SEED.read_bytes(),
        }
        if addon_path:
            addon_bytes = Path(addon_path).read_bytes()
            require(addon_bytes[:8] == b'NGPUADD2' and len(addon_bytes) <= 64 * 1024 * 1024,
                    f'invalid or oversized GPU addon: {addon_path} ({len(addon_bytes)} B)')
            intended[MACHO + '.gpuaddon'] = addon_bytes
        payload_total = sum(len(v) for v in intended.values())
        require(payload_total < (fat_mib - 4) * 1024 * 1024,
                f'payload {payload_total} exceeds {fat_mib} MiB FAT volume budget')

        stage = tmp / 'in'
        for name, blob in intended.items():
            atomic(stage / name, blob)
        for item in [stage, *stage.rglob('*')]:
            os.utime(item, (1704067200, 1704067200))
        volume = tmp / f'full-{vname}.fat'
        write_volume(stage, volume, spec['volume_label'][:11], fat_mib)
        data = readback_fat(volume, fat_mib)
        require(data == intended, 'FAT readback differs')

        ctx = SimpleNamespace(board={'firmware': {'config': 'vermeer'}}, tree=TREE, work=tmp)
        menu_img = tmp / 'menu/menu.img'
        bootimg.build(ctx, efi_root, uefi_fd, FDT, output=menu_img)
        verify_image(menu_img.read_bytes(), uefi_fd.read_bytes(), FDT.read_bytes())

        first = tmp / 'first/boot.img'
        second = tmp / 'second/boot.img'
        for target_img in (first, second):
            bootimg.build(ctx, efi_root, uefi_fd, FDT, ramdisk=volume, output=target_img)
        require(first.read_bytes() == second.read_bytes(), 'double-pack mismatch')
        raw_img = first.read_bytes()
        verify_bootimg_wrapper(raw_img, volume.read_bytes(), menu_img.read_bytes(), fat_mib)
        atomic(spec['fat'], volume.read_bytes())
        atomic(spec['image'], raw_img)

        rep = dict(
            variant=vname,
            file=str(spec['image'].relative_to(ROOT)),
            bytes=len(raw_img),
            sha256=sha(spec['image']),
            fat_file=str(spec['fat'].relative_to(ROOT)),
            fat_sha256=sha(spec['fat']),
            fat_mib=fat_mib,
            payload_bytes=payload_total,
            fd_sha256=day_fd_sha,
            dtb_sha256=sha(FDT),
            menu_title=spec['title'],
            kernel_args=line,
            kernel_args_bytes=len(line),
            watchdog_reset_seconds=spec['watchdog_s'],
            trust_entries=trust_entries,
            data_seed=load(DATA_REPORT),
            members={k: digest(v) for k, v in sorted(data.items())},
            adt=adt_info,
            unixnu_only_guard=True,
            double_pack_identical=True,
            allow_flash=False,
            allow_regression=spec.get('allow_regression', False),
            internal_storage_enabled=True,
            host_verified=True,
        )
        save(spec['report'], rep)
        print(f"PASS packed {vname}: {spec['image'].name} ({len(raw_img)} B, args={len(line)}/950 B, "
              f"payload={payload_total/(1024*1024):.1f}/{fat_mib} MiB, sha256={rep['sha256'][:16]}...)", flush=True)
        return rep


def main():
    os.umask(0o077)
    args = sys.argv[1:]
    if not args:
        raise SystemExit('usage: full_ios27_build.py [build|pack <variant>|all <variant>]')
    if args[0] == 'build':
        compile_and_prelink()
    elif args[0] == 'pack':
        for v in args[1:]:
            pack_variant(v)
    elif args[0] == 'all':
        compile_and_prelink()
        for v in args[1:]:
            pack_variant(v)
    else:
        raise SystemExit(f'unknown command: {args[0]}')


if __name__ == '__main__':
    main()
