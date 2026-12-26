# Redmi K70 原生 iOS 27 移植进度日志

> **2026-12-26 结项 · `live120cam23` · 最后一次真机检查为 2026-12-22（北京时间）**
>
> 目标设备：国行 Redmi K70 标准版（`vermeer` / `23113RKC6C` / Qualcomm SM8550）  
> 目标系统：iOS 27.0.1（Build `24A446` / `iPhone18,3` / `v57ap`）

---

## 最终版本的实测范围

`live120cam23` 是最后一个通过临时内存引导的实验版本。真机检查覆盖系统启动、USB 和内核只读诊断。采样时相机空闲，没有进行拍照、录像或屏幕亮度的人工操作。项目于 12 月 26 日结束开发，保留源码、测试和下列结果。

### 12 月 22 日 · K70 真机

| 检查 | 观察结果 |
|---|---|
| 引导前核对 | 设备身份、B 槽、14/14 个受保护分区摘要、`sda` 与 `sde` 分区表均与基线一致 |
| 23:32:58 临时引导 | `fastboot boot` 返回成功，回执为 `flash=false`、`partition_writes=0`。镜像摘要与本机构建证明相符，重启后可能返回 HyperOS |
| USB 连接 | 等待约 135.9 秒后发现设备。系统回报 `iOS 27.0.1 / 24A446 / V57AP`，SpringBoard、backboardd、cameracaptured 均在运行 |
| 只读诊断 | `K70HealthV1` 的 3 个运行时间依次为 149656、153318、155738 毫秒。自动亮度开启，目标值和 DSI 控制码均为 984，背光错误计数为 0 |
| 相机 | 3 次均为 `idle`，没有采集帧。仅凭服务运行状态无法确认取景、拍照或录像可用 |

版本归属依据本机构建证明和引导回执。USB 返回的系统版本无法独立确认正在运行的内核哈希。背光控制码也不能换算成实测亮度。原始证据涉及设备信息，只保留在本机。

### 12 月 26 日 · Mac 离线复核

| 检查 | 结果 |
|---|---|
| [cam23 离线检查](../ports/vermeer-v57ap-live120/boot_live120cam23.py) | 未传引导参数。已保存的 IMG 与 FAT 摘要、构建证明和 cam22 基线通过核对 |
| [cam22 / cam23 对照](../ports/vermeer-v57ap-full/tests/run_cam23_checks.sh) | 交错读取 300 次合成曝光，cam22 预览与拍照各读到 150 次，cam23 各读到 300 次。两版都只暂存 300 次，结果不能换算成真机帧率 |
| CoreMedia 备用队列 | 10 次出队，cam22 为 1280×720、末序号 1，cam23 为请求的 4032×3024、末序号 10。cam23 的拍摄 ID 互异，时间戳递增，换队列及停流后的旧请求被拒绝 |
| [媒体回归](../ports/vermeer-v57ap-full/tests/run_cam22_media.sh) | 10 张合成 HEIC 编解码成功。两段 HEVC 各 61 秒、30 fps、1830 帧，实时段逐秒检出 48 kHz 单声道 AAC 测试音 |
| [驱动与诊断回归](../ports/vermeer-v57ap-full/tests/run_round2.sh) | 脚本通过，含 17 项诊断测试。另用 [k70-diag](K70-XNU-只读诊断.md) 回放了 cam20 的真实故障日志和崩溃报告 |
| [项目检查](../bin/verify)与[迁移检查](../bin/verify-migration) | 两个入口均通过，各自运行同一套 110 项单元测试 |

全量检查使用已有本地依赖和构建产物。另将待提交文件导出到独立目录，只接入上游源码和 Python 环境，驱动回归、cam23 对照、媒体回归与 17 项诊断测试均通过。该目录缺少未公开的设备历史、缓存、回执和构建文件，运行 `tests/` 全量检查时报告 1 个断言失败和 55 个缺文件错误。具体依赖见[历史教程](USAGE.md)。

本次没有重新引导手机，也没有从公开仓库全新构建镜像。

---

## 一、阶段里程碑总览（2026-12-14 至 2026-12-26）

| 日期 | 阶段 | 核心成果 |
|---|---|---|
| **12-14** | 早期 UEFI 与卷迁移 | 实机点亮国行 K70 UniXNU / UEFI 菜单；逐块核对 4,028,928 个 APFS 系统卷块（15.49 GiB OS + SystemOS）；建立原厂 14 个受保护分区与 GPT 完整性校验基线 |
| **12-15** | XNU 启动、桌面点亮与全外设架构 | 打通 XNU 真机启动与原生 UFS 根分区（`unixnu`）+ 持久 APFS Data；完成 N11 显示、Goodix 9916R 触控、Wi-Fi、蓝牙、音频、传感器、GPU 电源、电池/热管理等 `ports/vermeer-v57ap-full/` 板级驱动 |
| **12-16** | 第二轮联合修复与实机验收 | 实机验证音量/震动/锁屏唤醒、Wi-Fi 联网、蓝牙播放、扬声器外放、照片应用截图浏览；定位 `lockdownd` 阻塞与相机/传感器/图形路径关键问题 |
| **12-17（下午）** | 四摄 RAW10 全部打通 + CoreMotion 实测 | 隔离 iOS 实机实现 **4/4 摄像头连续真实 RAW10**；CoreMotion 加速度计与陀螺仪首次实机读出并修正 Apple `CMAcceleration` 符号；`TCS3720` 环境光 20 Hz 连续输出；禁用 `fairplayd.H2` 解除 `lockdownd` 阻塞；实测 `60 Hz` 面板模式切换 |
| **12-17（夜）– 12-18** | `live120` → `live120cam6` 统一 120 Hz 实机栈 | 合并 120 Hz + 持久 APFS Data + 原生 Apple USB 40 位十六进制 UDID 配对（跨重启免重复信任）+ 实机相机守护进程三重崩溃/560 MB Jetsam OOM 修复（`cameracaptured` 内存压至 ~21–34 MB，0 崩溃）+ macOS 原生 `AAAbsintheSigner` 中继 |
| **12-19** | `live120cam7` → `live120cam12` 相机、App Store 与 AppSync | 修复 `BWGraph -666`（恢复原生 `scheme=5`）；实现动态 `APPS_SMMU` 分配与 `96` 项 GIC SPI 表；修复 `ValidBufferRect`/`TotalSensorCropRect` 像素坐标；升级 `k70_absinthe_relay_v2.m` + `fuxi-anisetted` v5（`127.0.0.1:8099` FairPlay Mescal SAP 代理）；集成完整 V57AP `UniXNUAppSync` |
| **12-20** | `live120cam13` → `live120cam15` | **`live120cam13`**（已上机）：全分辨率 4 核 `DemosaicV4` + 重进安全相机 worker + 良性 RX IRQ 修复。<br>**`live120cam14`**（09:39 已上机）：修补 `NativeAdrenoMetal` 按 `NBCommandBuffer` 追踪双平面 IOSurface `useCount`，根治 10 帧 `-6689` 预览冻结；加入 NEON + LDC 畸变校正 + 数码变焦。<br>**`live120cam15`**（10:25 离线校验通过，18:51 临时引导成功）：`ISP.mediacapture` v13 + `K70CameraDemosaicV6.h`（work-stealing NEON + 2×2 quad-Bayer 快速预览）、修复 `BWMemoryPool` MB 单位 48 MiB 限制、修复快门 `Resolving (128)` + `BWPhotonicEngineNode` 单帧直通、强制 8-bit SDR 录像与单声道麦克风钳制 |
| **12-21** | `cam16` 至 `cam20` | 增加真实新帧计数，调整旋转、取帧、缓冲、音频和背光。cam18 横屏及回正通过，cam20 复现亮度回弹、照片未保存和停录超时 |
| **12-22** | `cam21` 至 `cam23` | 增加 XNU 只读诊断，调整亮度、预览和静态拍照队列。cam23 启动后通过 USB 和快照检查 |
| **12-26** | 项目结项 | 复核既有引导证据并重跑 Mac 离线测试，保留未验收项目 |

---

## 二、四颗摄像头硬件实机成像记录（隔离 iOS，2026-12-17）

| 镜头 | 传感器型号 / ID | 物理接口与链路 | 分辨率与格式 | 实机核实结果 | 备注 |
|---|---|---|---|---|---|
| **后置超广角** | IMX355 (`0x0355`) | D-PHY `CSIPHY2` → `CSID0/RDI0` → `IFE0/WM23` | `3280 × 2464` RAW10 | ✅ 连续 `30 × 2` 帧停启严格通过，60/60 CRC，`30.0044 fps`（±1 tick），内存与映射回收干净 | 当前 `live120cam*` 系统相机实时管线主力镜头 |
| **前置镜头** | OV16A1Q (`0x5616`) | D-PHY → `CSID0` → `IFE0/WM23` | `2304 × 1728` RAW10 | ✅ 连续 `30 + 30` 帧，60/60 CRC，`29.933 fps`，2160/1728 行对齐证明通过 | 次轮重启流存在 1 个 WM23 影子槽待清理 |
| **后置微距** | GC02M1 (`0x02e0`) | 单通道 D-PHY `CSIPHY3` | `1600 × 1200` RAW10 | ✅ 单轮 `30/30` 帧，30/30 CRC，`30.2217 fps` | `0x3e` 帧边界影子锁存致停流收尾待微调 |
| **后置主摄** | OVX8000 / 光影猎人 800 (`0x5650`) | 3-lane C-PHY `CSIPHY5` (`2.704 Gsps`) + `CAMNOC_AXI=400 MHz` / `FAST_AHB=300 MHz` / `PLL3=594 MHz` | `2880 × 2160`（行距 3600）RAW10 | ✅ 连续 `30 + 30` 帧，60/60 CRC，`30.0000 fps` 零抖动，`2704` 包/帧，`freed=4 closed=1` | 物理层、解包、带宽与回收全部清零 |

---

## 三、`live120` 迭代演进明细（2026-12-17 至 2026-12-22）

| 版本 | 对应源码 | 关键改动与解决的问题 | 状态 |
|---|---|---|---|
| `live120` | `build_live120`（历史基线） | 统一不限时 120 Hz + 持久 APFS Data + 原生 USB 设备模式 | 已实机 |
| `live120cam1`–`cam5` | `K70CameraDemosaicV2.h`、`build_live120cam{1..5}_addon.py`、`k70_absinthe_relay.m` | 40 位十六进制 USB UDID 解决 `usbmuxd EINVAL`；连环根治 `cameracaptured` 三道崩溃/OOM（`CIContext` Metal SIGSEGV、`AudioRemixSessionManager`/BNNS SIGSEGV、560 MB 后台预热 Jetsam OOM → 稳定 21–34 MB）；搭建 macOS Absinthe NAC 中继 | 已实机（USB 与守护进程稳定通过） |
| `live120cam6`–`cam9` | `build_live120cam{6..9}_addon.py` | 回退 Path B1、恢复原生 V57AP `stillImageNoiseReductionAndFusionScheme=5`，根治 `BWGraph.m:1397` `-666`；增强 iCloud 守护进程注入与回环代理 | 已实机 |
| `live120cam10` | `build_live120cam10_addon.py`、`k70_absinthe_relay_v2.m` | **动态 `APPS_SMMU` 分配**（解决共享环境硬编码 Bank 冲突）；`fuxi-anisetted` v5 增加 `127.0.0.1:8099` FairPlay Mescal SAP 代理转发至 macOS `AMSMescalSession`，扩展 `amsengagementd`/`storekitd`/`appstorecomponentsd` | 已实机 |
| `live120cam11` | `K70CameraDemosaicV3.h`、`build_live120cam11_addon.py` | 修复 `FuxiIspCapture.m` `ValidBufferRect` / `TotalSensorCropRect` 像素坐标畸变；`DemosaicV3` 行缓存加速 | 离线打包 |
| `live120cam12` | `build_live120cam12_addon.py` | 集成完整 iOS 27.0.1 (`24A446`) **`UniXNUAppSync`** 适配器与 owner trustcache | 已实机 |
| `live120cam13` | `build_live120cam13.py`、`K70CameraDemosaicV4.h`、`patches/*live120cam13*.patch` | 4 核全分辨率 `DemosaicV4`（消除 WC 回读）；修复良性 RX IRQ 与**重进安全相机 worker**（`live13-reopen-safe`） | 已实机 |
| `live120cam14` | `build_adreno_plugin_cam14.py`、`K70CameraDemosaicV5.h`、`build_live120cam14*.py` | **修补 `NativeAdrenoMetal`** 按 `NBCommandBuffer` 追踪多平面 `IOSurfaceUseCount`，根治 10 帧后 `-6689` 预览冻结；NEON + LDC 畸变校正 + 数码变焦 | 已实机（2026-12-20 09:39 引导） |
| **`live120cam15`** | `K70CameraDemosaicV6.h`、`K70CameraClientV6.h`、`build_live120cam15*.py` | 复用已验 `cam13` 内核与 `cam14` `NativeAdrenoMetal`；`ISP.mediacapture` v13 集成 `DemosaicV6`（4 核大核 work-stealing + 2×2 quad-Bayer 快速预览）、修复 `BWMemoryPool` MB 单位 48 MiB 限制、修复快门 `Resolving (128)` + `BWPhotonicEngineNode` 直通、强制 8-bit SDR 录像与单声道音频钳制 | 12-20 18:51 临时引导成功 |
| `cam16` | `K70CameraClientV6.h`、`coremotion-overlay/` | 按内核帧号分开统计新帧与重复帧，调整方向事件 | 12-21 已引导，仍有转屏延迟和相机卡顿 |
| `cam17` | `K70CameraClientV7.h`、`K70CameraDemosaicV7.h`、`K70CameraHalPolicy.h` | 缩短取帧持锁时间，丢弃旧会话回调，分开预览和拍照队列 | 12-21 已引导，仍有内存压力和横屏缓冲分配失败 |
| `cam18` | `K70CameraBudget18.h`、`K70PanelBridge18.inc`、`build_cam18_bridge.py` | 限制缓冲预算，调整横屏平面布局，接入亮度控制 | 12-21 确认横屏及回正正常。录像预览冻结，保存报 `-11819`，拍照报 `-16808` |
| `cam19` | `K70AudioRoutes19.h`、`build_live120cam19_addon.py` | 调整本地音频路由 | 仅离线构建 |
| `cam20` | `K70PanelHandle20.inc`、`K70Movie20.inc`、`K70Preview20.h` | 接入带显示器句柄的亮度接口，调整录像尺寸与缓冲隔离 | 12-21 实测亮度可调但回弹。拍照未保存，停录时压缩器超时且 cameracaptured 崩溃 |
| `cam21` / `cam21diag` | `K70AmbientPolicy.h`、`K70Preview21.h`、`K70Still21.inc`、`K70DiagnosticSnapshot.inc` | 记录手动亮度偏好，调整预览、拍照与编码，增加独立诊断版 | 普通版已引导，USB 读回系统信息。诊断版仅离线校验 |
| `cam22` | `K70Pool22.h`、`K70StillMetadata22.inc`、`tools/k70_diag_policy.py` | 限制缓冲池重试时间，绑定拍照请求编号。从本版起默认保留 `K70HealthV1` | 12-22 首次 USB 等待超时，随后连接成功，累计读取 94 个快照。相机空闲 |
| **`cam23`** | [相机 ISP](../ports/vermeer-v57ap-live120/cam23_isp.py)、[亮度同步](../ports/vermeer-v57ap-live120/cam23_panel.py) | `v20-cam23` 为预览与拍照分别保留已读帧号，允许两路各读取一次 40 毫秒内的同一曝光。备用队列按请求尺寸递增序号，启动时复查自动亮度设置 | 12-22 已临时引导，通过只读诊断。实测范围见本页开头 |

---

## 四、结项时仍未确认的功能

- **相机和相册**　cam23 未确认快速移动时的预览流畅度和撕裂情况、照片保存后重新打开、连续 60 秒有声录像的保存与回放、停录后切回拍照。隔离测试已读出四摄 RAW10，系统相机仍以 IMX355 为主。
- **显示与传感器**　手动亮度保持、遮光和照亮后的屏幕响应、长时滑动表现以及 QMC630x 磁力计仍缺实测。cam18 的转屏结果仅代表当时的测试。
- **应用与外设**　应用升级已有记录，PairLab 在 K70 上的实际 GPU 画面、完整 App Store 登录与下载、低电量快充及基带功能仍缺验收。原生 Touch ID 受 Apple SEP 硬件条件限制。

[12 月 20 日修复计划](REPAIR_PLAN.md)保留当时的目标和建议测试条件。项目结束时的结果以本页实测记录为准。
