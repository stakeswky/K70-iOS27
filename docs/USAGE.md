# Redmi K70 原生 iOS 27 历史构建教程

> **本教程保留 2026-12-20 的 `live120cam15` 构建示例。项目已于 2026-12-26 在 `live120cam23` 结束开发。**
>
> [结项记录](PROGRESS.md)列出各版本的实测范围。[最终版本源码](../ports/vermeer-v57ap-live120/README.md)和[只读诊断](K70-XNU-只读诊断.md)另有说明。旧版命令依赖历史文件，不能直接替换版本号用于 cam23。
>
> 目标系统为 iOS 27.0.1（`24A446` / `v57ap`）。
> 目标设备：国行 Redmi K70 标准版（`vermeer` / `23113RKC6C` / SM8550）

---

## ⚠️ 操作前必读（安全与边界）

1. **仅使用 Fastboot 临时内存引导（`fastboot boot`）**：严禁执行 `fastboot flash` 刷写 Android 原厂分区（如 `boot_a/b`、`init_boot_a/b`、`dtbo_a/b`、`vendor_boot_a/b` 等）。
2. **先做完整备份**：在任何分区或引导操作前，务必完整备份手机重要个人数据及原厂 14 个启动相关分区与 `sda`/`sde` 分区表（GPT），切勿公开 `private/` 目录。
3. **本仓库不含闭源固件**：原厂 Xiaomi HyperOS OTA、Apple iOS 27.0.1 IPSW 及预链接镜像均需用户自行合规获取并在本地构建。
4. **实验性质声明**：项目已结束开发，部分日用功能未通过真机验收，不建议在主力机上尝试。

---

## 1. 硬件与宿主机环境要求

### 手机端
- **机型**：国行 Redmi K70 标准版（`vermeer` / `23113RKC6C`），搭载 N11 面板与 Goodix 9916R 触控。
- **状态**：Bootloader 已解锁（`fastboot getvar unlocked` 返回 `yes`），Android 系统可正常开机并已授权 USB 调试。
- **存储**：已规划独立 `unixnu` 分区用于存放 iOS 27.0.1 系统卷与持久 APFS Data（切勿覆盖原厂 `userdata` 分区）。

### 宿主机（Mac）
- **设备**：Apple Silicon Mac（建议预留 ≥ 50 GB 可用磁盘空间用于源码、固件缓存与预链接中间产物）。
- **工具链**：
  - Xcode（本工程验证基线为 Xcode 26.3，含 iPhoneOS SDK 26.2）
  - Homebrew 依赖：`llvm@22`、`lld@22`、`android-platform-tools`（`adb` / `fastboot`）、`libimobiledevice`（`idevicepair` / `idevicesyslog` / `idevicecrashreport` / `idevicediagnostics`）、`libusb`
  - Python 3.11+

安装 Homebrew 依赖示例：

```sh
brew install llvm@22 lld@22 android-platform-tools libimobiledevice libusb python@3.11
```

---

## 2. 克隆仓库并初始化 Python 隔离环境

```sh
git clone https://github.com/stakeswky/K70-iOS27.git
cd K70-iOS27

# 创建项目级 Python 隔离环境（bin/host 默认优先使用 tools/env）
python3.11 -m venv tools/env
./bin/host python -m pip install --upgrade pip
./bin/host python -m pip install -r tools/usb-requirements.txt
./bin/host python -m pip install PyYAML cryptography edk2-pytool-extensions edk2-pytool-library pefile GitPython rich
```

用下列命令检查诊断工具和解析逻辑。两条命令都不要求设备连接、历史记录或系统镜像。

```sh
./bin/k70-diag --help
./bin/host python -B ports/vermeer-v57ap-full/tests/test_k70_diag.py
```

---

## 3. 拉取固定提交的上游源码（`src/`）

本仓库通过 `.gitignore` 排除 `src/` 目录，避免重复打包上游仓库。复现构建前，请将以下 10 个上游仓库克隆到 `src/` 并检出对应已验证提交：

```sh
mkdir -p src

clone_pin() {
  local dir="$1" url="$2" sha="$3"
  if [ ! -d "src/$dir/.git" ]; then
    git clone "$url" "src/$dir"
  fi
  git -C "src/$dir" fetch --depth 1 origin "$sha" || git -C "src/$dir" fetch origin
  git -C "src/$dir" checkout "$sha"
}

clone_pin UniXNU                  https://github.com/UniXNU/UniXNU.git                                 95ad78129203442c3c14c02336303adbddf8d0a3
clone_pin UniXNU-ios              https://github.com/Mrioosts/UniXNU.git                               70fdf142c8a435ce7bd01a0d67b6a33bc8cb7276
clone_pin UniXNU-fuxi             https://github.com/Mrioosts/UniXNU-fuxi.git                          fb51eeeb4ab31a9861b2fe5ee432de9ffa4c785b
clone_pin UniXNU-sm8550-common    https://github.com/UniXNU/UniXNU-sm8550-common.git                   a9f45dc60c035084b95463781538380f4c3606c9
clone_pin UniXNU-vermeer          https://github.com/qusno1/UniXNU-vermeer.git                         54e34f6fd3b12170ff8001e179c6b05048b6d0d9
clone_pin uefi-vermeer            https://github.com/qusno1/uefi-vermeer.git                           1942071ab62043de5801b6515f94d9e1f22c52dc
clone_pin vermeer-macos-reference https://github.com/yalei16/UniXNU-vermeer.git                        c485fd40a7a14fdce38b803fb165e7a1cdaf8477
clone_pin ios-vermeer-lab         https://github.com/xyyyds0106/ios-vermeer-lab.git                    d1dcb06ff1d8fa57acc54051ae87d31c97e771db
clone_pin goodix-vermeer          https://github.com/Air-Alex/kernel_xiaomi_sm8550-modules.git         d92dbc093c08af885d8a808a170a715c1c024312
clone_pin lineage-vermeer-modules https://github.com/LineageOS/android_kernel_xiaomi_sm8550-modules.git 92a9fde479d3262da080cfd28bab0775b0da500a
```

> 若需要重新编译 UEFI（`uefi-vermeer`），请额外在 `src/uefi-vermeer/` 下初始化其子模块（`Mu_Basecore`、`Silicium-ACPI`、`Binaries`）。

---

## 4. 准备原厂固件、iOS 27.0.1 系统卷与基础构建

### 4.1 准备固件输入（`cache/`）

1. **K70 国行同版本 HyperOS OTA 组件**（用于提取 `uefiplat.cfg`、`SecParti.cfg`、`Panel_N11_42_02_0a_dsc_cmd.xml` 与 DTB/DTBO）：
   ```sh
   ./bin/host python tools/stock_inputs.py
   ```
   离线复查可附加 `--offline`。
2. **iOS 27.0.1（`24A446` / `iPhone18,3`）组件提取**（按需提取至 `cache/iphone18_3-24A446/`）：
   ```sh
   ./bin/host python tools/phone_inputs.py
   ```

### 4.2 构建 K70 UEFI 与持久 APFS Data 种子

```sh
# 构建适配 K70 8 GiB 内存窗口的 UEFI 固件
./bin/host python tools/full_build_uefi.py

# 生成 30 GiB 逻辑容量持久化 APFS Data 种子（适配 sda30 unixnu 分区）
./bin/host python tools/day_make_data_seed.py --gib 30
```

### 4.3 手机直连只读检查（不重启、不写入）

使用 USB-C 线将 K70 接入 Mac 并允许 USB 调试后：

```sh
./bin/k70-adb --usb-only shell getprop ro.product.device   # 预期输出 vermeer
./bin/check-phone --usb-only                               # 只读核对设备绑定与连接状态
```

---

## 5. 全外设镜像与 `live120cam15` 构建示例

### 5.1 标准全外设构建入口（`ports/vermeer-v57ap-full/`）

```sh
# 编译并预链接全外设内核
./bin/host python tools/full_ios27_build.py build

# 按变体打包临时引导镜像（自动校验 boot-args <= 950 B、FAT 容量、双打包 SHA-256 一致）
./bin/host python tools/full_ios27_build.py pack <variant>
```

### 5.2 构建 `live120cam13` → `cam14` → `cam15` 统一实机栈（`ports/vermeer-v57ap-live120/`）

1. **配置脱敏环境变量**：
   ```sh
   # 1) 40 位十六进制 USB UniqueDeviceID（供 macOS usbmuxd 持久化配对使用）
   export K70_USB_UDID="<你的40位十六进制UDID>"

   # 2) 运行 macOS 签名中继的本机局域网 IP 与端口
   export K70_ABSINTHE_RELAY="<你的Mac局域网IP>:16969"
   ```
   > **提示**：`ports/vermeer-v57ap-live120/build_live120cam1*.py` 默认将大体积中间产物、预链接内核与镜像暂存到 `/Volumes/data2/dev`（避免占满主盘）。如果你的 Mac 没有外置盘 `/Volumes/data2`，请先将脚本中的 `d2_root` 修改为本机剩余空间 ≥ 25 GB 的本地目录。

2. **四步流水线构建顺序**：
   - **Step A · 构建 `live120cam13` 预链接内核**（动态 `APPS_SMMU`、重进安全相机 worker、原生 USB 40-hex UDID、`UniXNUAppSync`、iOS 27 AppleID 守护进程注入）：
     - 参考 `ports/vermeer-v57ap-live120/build_live120cam13.py`（也可直接审阅 `ports/vermeer-v57ap-live120/patches/r2-d6-20261220-0010-live120cam13-k3-*.patch` 与 `coremotion-overlay/`）。
   - **Step B · 构建 `cam14` `NativeAdrenoMetal` 平面 IOSurface 修复补丁**（根治 10 帧 `-6689` 相机预览冻结）：
     ```sh
     ./bin/host python ports/vermeer-v57ap-live120/build_adreno_plugin_cam14.py
     ```
   - **Step C · 构建 `live120cam15` 统一 Addon**（`ISP.mediacapture` v13 + `K70CameraDemosaicV6.h` + `BWMemoryPool` 48 MiB 限制 + 快门 `Resolving(128)` & `BWPhotonicEngineNode` 直通 + 8-bit SDR 录像与单声道音频钳制 + AppleID v5 + `UniXNUAppSync`）：
     ```sh
     ./bin/host python ports/vermeer-v57ap-live120/build_live120cam15_addon.py
     ```
   - **Step D · 打包 `live120cam15` 临时内存引导镜像**（复用已验 `live120cam13` 预链接内核，离线校验并输出双打包一致的 `.img`）：
     ```sh
     K70_R2_BATCH=r2-d6-20261220-1025-live120cam15-k3 \
     K70_D6_PROFILE=standardBringup \
     K70_D6_SECONDS=360 \
     K70_D6_CABLE=pmic \
     K70_D6_SAMPLES=1 \
     K70_R2_ADDON=r2-20261216-1149-camlive1500 \
       ./bin/host python ports/vermeer-v57ap-live120/build_live120cam15.py
     ```

---

## 6. 启动 macOS 原生 iCloud / App Store 签名中继（可选）

如果需要在手机上登录 iCloud 或加载 App Store（依赖 Apple Absinthe NAC 与 FairPlay Mescal SAP 签名），请在与 K70 处于**同一局域网**的 Mac 上编译并运行 `k70_absinthe_relay_v2.m`：

```sh
# 编译原生 macOS 中继（监听 0.0.0.0:16969）
clang -fobjc-arc -framework Foundation \
  -F/System/Library/PrivateFrameworks \
  -o k70-absinthe-relay-v2 \
  ports/vermeer-v57ap-live120/k70_absinthe_relay_v2.m

# 启动中继
./k70-absinthe-relay-v2 &

# 健康检查（确保 macOS 防火墙已放行 TCP 16969）
curl -sS http://<你的Mac局域网IP>:16969/healthz
```

正常返回示例：

```json
{"ok":true,"mescal":true,"unix_time":1797741600}
```

支持的接口：
- `GET /healthz`：中继健康检查与宿主机时间戳同步
- `POST /absinthe-sign`：调用 `AAAbsintheSigner` 签发 Absinthe NAC 签名（供 iCloud 登录）
- `POST /mescal-sign`：调用 `AMSMescalSession` 签发 FairPlay SAP 签名（供 App Store / StoreKit）

---

## 7. 临时内存引导进入 iOS 27 与实机调试

### 7.1 临时引导（0 分区写入）

将 K70 重启进入 Fastboot 模式后（音量下 + 电源键，或 `adb reboot bootloader`），使用 **临时内存引导** 命令：

```sh
# 确认处于 Fastboot 且已解锁
fastboot getvar product    # vermeer
fastboot getvar unlocked   # yes

# ✅ 仅临时加载到 RAM 启动（严禁使用 fastboot flash！）
fastboot boot <打包产出的 live120cam15.img>
```

> 若已完成本地基线采集（`reports/full-phone-baseline.json`），推荐使用仓库自带的受控引导包装脚本（如 `ports/vermeer-v57ap-live120/boot_live120cam15.py`），它会在引导前自动核验 `14/14` 启动分区摘要、`sda/sde` GPT、槽位与电池温度，并强约束 `allow_flash=False`。

### 7.2 原生 Apple USB 配对与日志抓包（`k6usb=2`）

进入 iOS 27 桌面后保持 USB 连接 Mac，在手机端解锁并点击“信任此电脑”：

```sh
# 首次配对与校验（后续跨重启保持持久有效）
idevicepair pair
idevicepair validate

# 实时查看系统日志（可用于排查 Camera.app / cameracaptured / SpringBoard / iCloud）
idevicesyslog | grep -E "cameracaptured|k70-cam|native-metal|fuxi-appleid|appsync"

# 导出实机 .ips 崩溃日志
mkdir -p ./crashlogs
idevicecrashreport -e ./crashlogs
```

此外，配对成功后可直接在 **macOS 访达（Finder）** 中识别设备并进行文件管理。

> **串口日志变体说明**：若使用的是带 USB CDC 串口的调试镜像（`vermeer_usb=1`），可用 `tools/day_boot_ios27.py` 或 `tools/full_trial.py` 实时抓取 XNU 内核 `dmesg`。

---

## 8. 安全返回原厂 Android（HyperOS）与离线核验

### 安全退回 Android
因为镜像仅驻留内存运行且不改动任何 Android 分区，正常退回只需一次干净重启（确保持久 APFS Data 先完成同步与卸载）：

```sh
# 方式一：通过 libimobiledevice 发起干净重启
idevicediagnostics restart

# 方式二：直接在手机上正常关机 / 重启
```

在本项目记录的原厂 B 槽配置下，重启可能回到 **HyperOS**。

### 离线回归与完整性核验（不连接手机）

仅有公开源码、上游依赖和 Mac 开发环境时，可运行 [驱动回归](../ports/vermeer-v57ap-full/tests/run_round2.sh) 与 [cam23 对照](../ports/vermeer-v57ap-full/tests/run_cam23_checks.sh)。前者已包含后者。媒体测试另需 `ffmpeg` 与 `ffprobe`。

```sh
bash ports/vermeer-v57ap-full/tests/run_round2.sh
bash ports/vermeer-v57ap-full/tests/run_cam22_media.sh
```

下列历史检查和 `tests/` 中的 110 项测试使用 `private/`、`reports/`、`cache/` 和 `build/` 下的实际文件，包括设备备份、启动记录和生成的设备树。缺少它们时，全量检查会失败。原始记录应保留在本机。

```sh
./bin/verify                    # 基础环境与单元测试检查
./bin/verify-recovery --full    # 离线核验分区表、启动备份与原厂 OTA 摘要
./bin/verify-migration          # 离线核验迁移记录与只读卷读取
./bin/verify-port               # 离线核验早期板级映射、显示/触控与预链接
```

---

## 9. 常见问题排查（FAQ）

| 现象 | 原因 | 解决方法 |
|---|---|---|
| Clang 编译报 `-Wno-unnecessary-virtual-specifier` 或 `-Wno-ms-bitfield-padding` 错误 | Apple Clang 17+ 在 `-Werror` 下拒绝较新的诊断选项 | 使用 `./bin/iphone-build` / `./bin/source-build` 或在 `build_live120cam13.py` 中自动设置 `CCC_OVERRIDE_OPTIONS` 剥离上述开关 |
| Mac 连接 iOS 后 `usbmuxd` 报 `EINVAL (22)` 无法配对 | `K70_USB_UDID` 不是合法的 40 位十六进制字符串，回退成了短串号 | 确认已导出合法的 40 位十六进制 `K70_USB_UDID` 并重新构建内核 |
| iCloud 提示“无法联系服务器”或 App Store “无法刷新” | 未启动 Mac 签名中继、手机与 Mac 不在同一局域网，或防火墙拦截 16969 端口 | 在 Mac 运行 `./k70-absinthe-relay-v2`，确认 `curl http://<MacIP>:16969/healthz` 返回 `ok:true` 且 `K70_ABSINTHE_RELAY` 与当前局域网 IP 一致 |
| 构建 `live120cam13`–`15` 提示 `/Volumes/data2` 不存在或空间不足 | 默认脚本将大体积产物暂存在外置盘 `/Volumes/data2/dev` | 将脚本中的 `d2_root` 改为本机剩余空间 ≥ 25 GB 的目录 |
| 相机预览 10 帧后卡死（日志出现 `err=-6689`） | 使用了未打 `cam14` 补丁的旧版 `NativeAdrenoMetal.bundle` | 先运行 `ports/vermeer-v57ap-live120/build_adreno_plugin_cam14.py` 重新生成带平面 IOSurface 引用计数修复的 `NativeAdrenoMetal` |
