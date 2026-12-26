# Redmi K70 原生 iOS 27 移植（`vermeer` / SM8550）

> **项目已于 2026 年 12 月 26 日结束开发。最终实验版本为 `live120cam23`。**
>
> 12 月 22 日，国行 Redmi K70 标准版通过临时内存引导启动 iOS 27.0.1（`24A446` / `V57AP`）。配对 USB 读到了持续更新的内核快照，SpringBoard、backboardd 和 cameracaptured 均在运行。采样时相机空闲，实际调光、运动预览、拍照入相册和连续 60 秒有声录像仍未完成真机验收。

[最终实测与限制](docs/PROGRESS.md) · [cam23 源码入口](ports/vermeer-v57ap-live120/README.md) · [XNU 只读诊断](docs/K70-XNU-只读诊断.md) · [历史构建教程](docs/USAGE.md)

本仓库保存 Redmi K70（`vermeer` / `23113RKC6C` / SM8550）移植 iOS 27.0.1（`iPhone18,3` / `v57ap`）的板级驱动、内核补丁、相机 ISP、Adreno 740 Metal 适配、USB 配对与临时引导工具。

最后一次 `fastboot boot` 回执记录分区写入为 0。引导前核对了原厂 Android B 槽、14 个受保护分区和两份 GPT。重启后可能回到 HyperOS。iOS 的持久数据卷仍会保存应用和用户数据。仓库不提供可刷写镜像、闭源固件、设备身份文件或原始日志。

## 实机演示（早期版本）

<p align="center">
  <img src="assets/k70-ios27-demo.gif" width="300" alt="Redmi K70 原生 iOS 27.0.1 实机演示" />
</p>

<p align="center">
  国行 Redmi K70 运行原生 iOS 27.0.1（关于本机 / 返回桌面手势 / 机身背面展示） · <a href="assets/k70-ios27-demo.mp4">原视频（MP4）</a> · <a href="assets/k70-ios27-demo.gif">动图（GIF）</a>
</p>

---

## 结项时的功能状态

表中保留各版本的实测结果。cam23 的最后一次真机检查只覆盖启动、USB 和只读诊断。

| 功能 | 已有证据 | 尚未验证或仍有限制 |
|---|---|---|
| 引导与存储 | 原生 UFS 根分区 `unixnu` 和持久 APFS Data，曾进入 SpringBoard 桌面。cam23 临时引导成功 | 未验证永久安装、双系统切换或 OTA 保留 |
| 显示与触控 | N11 面板 60 / 120 Hz、Goodix 9916R 触控和锁屏唤醒已有实测。cam18 横屏及回正正常 | cam23 的滑块保持、遮光与照亮后的实际亮度、长时流畅度 |
| GPU / Metal | Adreno 740 经 NativeAdrenoMetal 和 Turnip 运行桌面。cam14 处理双平面 IOSurface 引用泄漏 | 部分专有着色器和推理路径受限，未确认 PairLab 在 K70 上的实际画面 |
| 摄像头硬件 | 12 月 17 日在隔离测试中，超广角 IMX355、前摄 OV16A1Q、微距 GC02M1、主摄 OVX8000 均连续读出 RAW10 | 系统相机仍以 IMX355 为主，未完成四摄切换 |
| 系统相机 | cam23 将预览和拍照的读帧位置分开，修正备用队列尺寸和序号。Mac 合成输入对照通过 | cam20 曾出现拍照未保存和停录超时。cam23 未确认预览无撕裂、照片入库和有声录像保存回放 |
| USB 与诊断 | cam23 回读 `27.0.1 / 24A446 / V57AP`，3 次 `K70HealthV1` 快照的运行时间递增 | USB 版本字段无法单独证明运行中的内核哈希 |
| 传感器 | CoreMotion 加速度计、陀螺仪、TCS3720 环境光有真机读数。cam23 自动亮度开启，背光目标与 DSI 码均为 984 | 数值为控制码，未实测屏幕亮度。QMC630x 磁力计未完成验证 |
| 应用与账户 | 集成 UniXNUAppSync，cam21 有应用升级及版本回读记录。iCloud 和 App Store 使用局域网 Mac 中继 | 应用兼容性、独立登录与授权下载未全面验收 |
| 网络与音频 | 早期实测 Wi-Fi 联网、蓝牙音频、扬声器外放、震动与音量键 | 未验证长期回连、外放稳定性与 cam23 麦克风录制 |
| 指纹、充电与基带 | 保留 Goodix 固件检查和 PMIC 诊断工具 | 原生 Touch ID 缺少 Apple SEP，快充功率与基带功能未验收 |

---

## 仓库目录结构

```text
.
├── assets/                       # 实机演示视频（MP4）与动图（GIF）
├── bin/                          # 宿主机入口、构建包装、USB 只读检测与离线校验脚本
├── docs/                         # 移植可行性文档、M6 硬件指南、使用教程与最新进度报告
│   ├── USAGE.md                  # 环境搭建、上游拉取、构建打包、临时引导、中继与退回教程
│   ├── PROGRESS.md               # cam23 结项记录与历次实测
│   ├── K70-XNU-只读诊断.md       # USB 诊断、历史回放和字段说明
│   └── REPAIR_PLAN.md            # 12 月 20 日的历史计划
├── ports/
│   ├── vermeer-v57ap/            # 早期 K70 国行板级 DTS、内存布局、APFS/卷只读校验
│   ├── vermeer-v57ap-input/      # Goodix 9916R 触控与 SPI 寄存器模型适配
│   ├── vermeer-v57ap-night/      # 早期夜间 UFS/USB/XNU Bringup 探索
│   ├── vermeer-v57ap-day/        # 首个桌面点亮与持久化 APFS Data 引导实验
│   ├── vermeer-v57ap-full/       # 全外设板级驱动（Wi-Fi/BT/Audio/Camera/Sensors/GPU/USB）
│   └── vermeer-v57ap-live120/    # live120 至 cam23 的相机、Metal、背光、传感器与构建脚本
├── tests/                        # 主机端单元测试与回归验证脚本
└── tools/                        # 构建编排、预链接校验、直接 USB/ADB 通道与打包工具
```

> 以下本地目录由 `.gitignore` 严格排除，**不会上传至 GitHub**：  
> `private/`（本机原厂分区备份与设备串号）、`cache/`（Xiaomi OTA / Apple IPSW）、`build/`（预链接内核与打包镜像）、`logs/`、`reports/`（原始实机日志与崩溃转储）、`src/`（上游仓库克隆）、`tools/env/`（本地 Python 虚拟环境）。

---

## 阅读和验证源码

- **相机**　[客户端 V7](ports/vermeer-v57ap-live120/K70CameraClientV7.h)分别记录预览和拍照读过的曝光。[cam23 ISP](ports/vermeer-v57ap-live120/cam23_isp.py)按拍照请求设置尺寸和时间戳，并拒绝已替换队列和已停止会话的输出。
- **亮度**　[自动亮度同步](ports/vermeer-v57ap-live120/K70AutoBrightness23.inc)在启动时读取系统偏好，后续以成功设置的开关为准。[背光策略](ports/vermeer-v57ap-full/package/K70BacklightPolicy.h)处理面板控制。
- **只读诊断**　[内核快照](ports/vermeer-v57ap-full/package/K70DiagnosticSnapshot.inc)和 [Mac 采集工具](tools/k70_diag.py)提供显示、传感器、相机、视频和 GPU 计数。cam22 起打包器会检查诊断标记。

在已按[历史教程](docs/USAGE.md)准备好 Python 环境、Xcode 和上游源码的 Apple Silicon Mac 上，可从仓库根目录运行以下离线检查。媒体测试另需 `ffmpeg` 和 `ffprobe`。这些命令不连接手机。

```sh
bash ports/vermeer-v57ap-full/tests/run_round2.sh
bash ports/vermeer-v57ap-full/tests/run_cam22_media.sh
```

`run_round2.sh` 已包含 cam22 与 cam23 对照测试。只跑该对照可用 `bash ports/vermeer-v57ap-full/tests/run_cam23_checks.sh`。媒体脚本用 Mac 合成图像和测试音，不读取个人相册。`tests/` 中的 110 项历史测试另需本机备份、固件缓存、构建产物和设备回执。

[构建教程](docs/USAGE.md)中的打包示例保留在 cam15。cam23 脚本依赖先前版本的本地构建证明、设备基线和引导回执，单独克隆仓库无法直接生成或启动该镜像。详见 [live120 目录说明](ports/vermeer-v57ap-live120/README.md)。

---

## 上游依赖与致谢

本工程基于并参考了以下开源上游（本地 `src/` 对应精确提交）：

| 上游仓库 | 固定提交（Commit SHA） |
|---|---|
| [UniXNU/UniXNU](https://github.com/UniXNU/UniXNU) | `95ad78129203442c3c14c02336303adbddf8d0a3` |
| [Mrioosts/UniXNU](https://github.com/Mrioosts/UniXNU)（`ios-27.0.1-24A446-v57ap`） | `70fdf142c8a435ce7bd01a0d67b6a33bc8cb7276` |
| [Mrioosts/UniXNU-fuxi](https://github.com/Mrioosts/UniXNU-fuxi) | `fb51eeeb4ab31a9861b2fe5ee432de9ffa4c785b` |
| [UniXNU/UniXNU-sm8550-common](https://github.com/UniXNU/UniXNU-sm8550-common) | `a9f45dc60c035084b95463781538380f4c3606c9` |
| [qusno1/UniXNU-vermeer](https://github.com/qusno1/UniXNU-vermeer) | `54e34f6fd3b12170ff8001e179c6b05048b6d0d9` |
| [qusno1/uefi-vermeer](https://github.com/qusno1/uefi-vermeer) | `1942071ab62043de5801b6515f94d9e1f22c52dc` |
| [yalei16/UniXNU-vermeer](https://github.com/yalei16/UniXNU-vermeer) | `c485fd40a7a14fdce38b803fb165e7a1cdaf8477` |
| [xyyyds0106/ios-vermeer-lab](https://github.com/xyyyds0106/ios-vermeer-lab) | `d1dcb06ff1d8fa57acc54051ae87d31c97e771db` |
| [Air-Alex/kernel_xiaomi_sm8550-modules](https://github.com/Air-Alex/kernel_xiaomi_sm8550-modules) | `d92dbc093c08af885d8a808a170a715c1c024312` |
| [LineageOS/android_kernel_xiaomi_sm8550-modules](https://github.com/LineageOS/android_kernel_xiaomi_sm8550-modules) | `92a9fde479d3262da080cfd28bab0775b0da500a` |

---

## 免责声明

本项目仅供学习、研究与个人硬件移植实验使用。仓库内不包含任何 Apple 或 Xiaomi 闭源固件、系统镜像或私有密钥；复现者需自行持有合规获取的原厂固件与测试设备，并务必做好全量启动分区与数据备份。
