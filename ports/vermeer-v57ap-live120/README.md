# `vermeer-v57ap-live120` · 120 Hz 实机移植源码

项目于 2026 年 12 月 26 日结束开发。最后一次临时引导使用 `live120cam23`，其 ISP 版本为 `v20-cam23`。详见[实测与限制](../../docs/PROGRESS.md)和[只读诊断说明](../../docs/K70-XNU-只读诊断.md)。

## cam23 源码入口

| 部分 | 入口与作用 |
|---|---|
| 相机 | [K70CameraClientV7.h](K70CameraClientV7.h) 和 [K70CameraDemosaicV7.h](K70CameraDemosaicV7.h) 处理 RAW10。[cam23_isp.py](cam23_isp.py) 继承 [cam22_isp.py](cam22_isp.py)，按请求选择输出尺寸，绑定队列和会话。[K70Output23.inc](K70Output23.inc) 读取配置 |
| 背光与显示 | [build_adreno_plugin_cam18.py](build_adreno_plugin_cam18.py) 的 `--cam23` 分支加载 [cam23_panel.py](cam23_panel.py) 和 [K70AutoBrightness23.inc](K70AutoBrightness23.inc)，启动时同步自动亮度，优先保留已明确设置的状态 |
| 传感器 | [coremotion-overlay](coremotion-overlay/) 保存 CoreMotion、SSC 和 HID 叠加源码，公共内核构建脚本将其复制到独立构建目录 |
| 组件和打包 | [build_live120cam23_addon.py](build_live120cam23_addon.py) 使用本地音频和 cam23 的 ISP、Metal 组件。[build_live120cam23.py](build_live120cam23.py) 复用 [build_live120cam18.py](build_live120cam18.py) 的构建流程 |
| 引导与诊断 | [boot_live120cam23.py](boot_live120cam23.py) 无参数只校验本地材料。[temporary.py](temporary.py) 与 [诊断策略](../../tools/k70_diag_policy.py) 负责临时引导和 USB 快照检查。其他历史入口行为可能不同 |

## 本地依赖和离线测试

本目录保存分阶段实验源码。构建过程依赖上游源码、原厂系统组件、外置盘缓存、上一个版本的证明文件和启动回执。cam23 从 cam22 证明中沿用设备身份，另需既有音频、显示桥接组件和本机基线。`K70_LIVE120_WORK_DIR` 默认为项目下的 `reports/camera-20261216-2318`。仓库不包含这些本地证明或引导镜像，环境变量不能代替这些材料。

按[历史教程](../../docs/USAGE.md)准备好 Mac 工具链、Python 环境和上游源码后，可从**仓库根目录**单独运行 cam22 / cam23 的取帧、队列和自动亮度对照测试。测试使用合成输入，不需要 USB 设备。

```sh
bash ports/vermeer-v57ap-full/tests/run_cam23_checks.sh
```

已有本机构建产物和完整回执时，可离线复核 cam23。保持无参数运行。

```sh
bin/host python -B ports/vermeer-v57ap-live120/boot_live120cam23.py
```

## 早期版本与共用模块

- **实时相机解马赛克与客户端（V2–V6）**
  - `K70CameraDemosaicV6.h` / `K70CameraClientV6.h`（cam15）：4 核大核 work-stealing NEON、2×2 quad-Bayer 快速预览（`<1.5×`）、全分辨率双线性（`≥1.5×` 与静态照片）、LDC 畸变校正（`k1=-0.18, k2=0.02`）、微秒级分阶段耗时统计。
  - `K70CameraDemosaicV2.h`–`V5.h`、`K70CameraClientV2.h`–`V5.h`、`test_demosaic_v2.c`：各版本演进与主机测试。
- **GPU / Metal 修复**
  - `build_adreno_plugin_cam14.py`：修补 `NativeAdrenoMetal`（`NBTexture::countUse` 与 `NBCommandBuffer` 多平面 `IOSurfaceUseCount` 追踪/释放），解决 QuartzCore `CAImageQueue` 缓存导致相机预览 10 帧 `-6689` 冻结的问题。
- **统一 Addon 构建链（ISP HAL / iCloud & App Store / AppSync）**
  - `build_live120cam15_addon.py`（cam15）：`ISP.mediacapture` v13（DemosaicV6、`BWMemoryPool` MB 单位 48 MiB 限制、快门 `Resolving(128)` 修复、`BWPhotonicEngineNode` 单帧直通、8-bit SDR 录像与单声道音频钳制）。
  - `build_live120cam14_addon.py`、`build_live120cam13_addon.py`、`build_live120cam11_addon.py`、`build_live120cam{1,3,4,5,6,7,8,9}_addon.py`：演进与共用构建模块。
  - `build_live120cam10_addon.py`：arm64e `fuxi-anisetted` v5（`127.0.0.1:6969` Absinthe + `127.0.0.1:8099` FairPlay Mescal SAP 代理）与 `libFuxiAppleID.dylib` v5。
  - `build_live120cam12_addon.py`：iOS 27.0.1 (`24A446`) `UniXNUAppSync` 与 owner trustcache 打包。
- **内核与镜像打包 / 引导脚本**
  - `build_live120cam13.py`：完整预链接内核构建（动态 `APPS_SMMU` + 重进安全相机 worker + 原生 USB 40-hex UDID + AppSync + AppleID 守护进程注入）。
  - `build_live120cam14.py`、`build_live120cam15.py`：复用已验证的 `live120cam13` 预链接内核打包对应版本的 Addon。
  - `boot_live120cam13.py`、`boot_live120cam14.py`、`boot_live120cam15.py`、`temporary.py`、`controlled.py`、`follow_safe.py`、`iris_window.py`：Fastboot 临时内存引导与分区基线校验脚本（0 分区写入）。
- **macOS 原生签名中继**
  - `k70_absinthe_relay.m`（v1：Absinthe NAC）
  - `k70_absinthe_relay_v2.m`（v2：Absinthe NAC + `AMSMescalSession` FairPlay SAP）
- **内核补丁与 CoreMotion 叠加文件**
  - `patches/r2-d6-20261220-0010-live120cam13-k3-*.patch`：`live120cam13` 产生的 6 份完整内核与驱动 diff 补丁（`live120cam14`/`cam15` 复用同一内核）。
  - `coremotion-overlay/`：`build_live120cam13.py` 在 `ports/vermeer-v57ap-full/package/` 之上叠加的 8 份 CoreMotion / SSC 传感器驱动更新文件。

## 环境变量说明（脱敏配置）

以下设置适用于使用环境变量的历史入口。cam18 起，公共构建脚本从前一版证明读取 UDID。

```sh
# 40 位十六进制 USB UniqueDeviceID（用于 macOS usbmuxd 配对）
export K70_USB_UDID="<40-hex-udid>"

# 运行 k70_absinthe_relay_v2 的宿主机 Mac 局域网地址
export K70_ABSINTHE_RELAY="<YOUR_MAC_LAN_IP>:16969"
```

编译 macOS 中继参考命令（需在 macOS 宿主机运行）：

```sh
clang -fobjc-arc -framework Foundation -F/System/Library/PrivateFrameworks \
  -o k70-absinthe-relay-v2 ports/vermeer-v57ap-live120/k70_absinthe_relay_v2.m
```
