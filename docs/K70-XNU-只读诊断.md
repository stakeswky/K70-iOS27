# K70 XNU 只读诊断

适用于 vermeer 的 cam21、cam21diag、cam22 和 cam23。最后一次真机记录见[项目结项记录](PROGRESS.md)。运行命令时使用项目根目录。下列采集命令不会启动应用、打开摄像头或麦克风，也不会控制屏幕或改系统设置。

## 从 cam22 起默认保留诊断

[统一版本规则](../tools/k70_diag_policy.py)适用于 cam21diag 和编号大于等于 22 的所有 live120cam 版本。新版本沿用[公共构建脚本](../ports/vermeer-v57ap-live120/build_live120cam18.py)和[临时启动流程](../ports/vermeer-v57ap-live120/temporary.py)。

1. 编译时注册 K70HealthV1，确认回调已经链接。公共打包器拒绝缺少属性标记的内核。
2. 重启之前校验构建证明、版本、镜像摘要和绑定设备。按原有流程只做临时内存引导。
3. 临时引导被接受后，最多等待 240 秒发现配对 USB 并检查服务，随后自动做 8 秒只读采样，检查时间戳推进，结果写入本次测试标签对应的 `-usb-health.json` 文件。若自检未通过，保留引导记录和已有样本，只排查 USB 与诊断接口，不重复发起引导。
4. `bin/k70-diag` 默认依据最近一次已接受的引导回执选版本。已构建但未启动的版本不参与选择。需要指定版本时可以传 `--profile live120cam22`。

自检只覆盖设备连通性和快照更新。手动移动镜头、改变环境光、验证相册保存和实际画质仍需对应的使用场景。

以下命令不会切换手机系统。第一条需要本地 cam23 镜像、构建证明和历史回执，公开仓库未附带这些文件。后两条使用 Mac 本地测试环境，详见[环境说明](../ports/vermeer-v57ap-live120/README.md)。

```sh
bin/host python -B ports/vermeer-v57ap-live120/boot_live120cam23.py
bash ports/vermeer-v57ap-full/tests/run_round2.sh
bash ports/vermeer-v57ap-full/tests/run_cam22_media.sh
```

缓冲池恢复、超时、拍照请求缺少编号及入队失败会归入事件计数。同一类缓冲池事件经过限频，日志命中行数不能当作实际重试总数。

## cam22 实机记录与 cam23 复查

cam22 首次等待 USB 连接超时，稍后恢复。cam23 在约 135.9 秒后发现 USB 设备并取得 3 次连续更新的内核快照。cam23 无参数[校验入口](../ports/vermeer-v57ap-live120/boot_live120cam23.py)只检查本机构建，复用 cam22 的引导基线。可用 `bash ports/vermeer-v57ap-full/tests/run_cam23_checks.sh` 比较两个版本的曝光取帧、CoreMedia 交付及自动控制状态处理。

只读查询失败会重新绑定设备再重试一次，范围限于身份字段、指定 IORegistry 服务和进程列表。设备不匹配时终止对应查询。超时报告保留首次发现 USB 的毫秒数 `first_usb_ms` 和服务探测次数 `readiness_attempts`，没有发现 USB 时前者为空。诊断失败后可在当前会话用下面的限时命令单独检查，不要重复提交启动镜像。

`window` 汇总同一段采集内的增量。只有一个样本、时钟断点或对应计数回退时省略相应增量。比较 `auto_at_start`、`auto_at_end` 和 `als_reports`，区分环境光上报与自动调光开关。cam23 另记 `automatic_startup_*` 和 `automatic_setter_*` 区分启动同步和系统确认的设置。没有日志时不能由零计数推断传感器状态。GPU 的等待计数属于全局，包括短超时探测，应用画面仍要看单独的完成与显示回调。

## 从当前手机读取

```sh
bin/k70-diag
bin/k70-diag --seconds 15 --interval 2 --out reports/k70-sample.json
```

默认仅读取一次。计时采集持续 1 至 180 秒，注册表读取间隔 1 至 10 秒。采集结束或被取消时关闭本次启动的日志进程。输出路径必须是新文件，默认权限为仅本机用户可读写。输出只保留指定进程是否可见、计数、时间和测量值。日志行、进程号、设备序列号、媒体路径和照片不会写入诊断结果。设备连接中断时检查退出状态和 `complete`，即使已有部分数据也不能算完成。

工具先读取本地构建证明和临时引导回执，核对摘要、零分区写入记录、唯一 USB 设备、机型和系统版本。每个命令都指定同一台设备。`expected_from_receipt` 表示预期版本，USB 的系统版本本身无法证明当前内核的哈希。普通 cam21 的 `observed_snapshot` 应为空。

## 回放一个本机故障窗口

命令中的日志与崩溃报告来自同一次本地测试。仓库不附带这些文件，回放时可替换为自己的日志。没有崩溃报告时省略 `--ips` 参数。

```sh
logdir=reports/p1-20261221-2327-cam20
bin/k70-diag --replay "$logdir/live-03.log" \
  --ips "$logdir/crash-check/cameracaptured-2026-12-21-233604.ips"
```

回放不连接手机。可选的 IPS 仅提取所列进程的崩溃时间、异常类型和信号。对比时看报告内的崩溃时间，文件名可能晚几秒。日志里进程号变化只提示服务发生过切换。结合崩溃报告才能确认具体异常。日志计数表示命中行数，同一故障可以产生多行。

## 诊断版和验证方法

[诊断版入口](../ports/vermeer-v57ap-live120/build_live120cam21diag.py)复用 cam21 启动参数和 GPU、ISP 组件。只在诊断版的背光编译单元启用 `K70_DIAGNOSTIC_SNAPSHOT`，同时对该版的 IrisSession.c 采用 -Oz 以满足内核代码段限制。普通 cam21 不注册额外属性。主机可用下面的命令离线复算镜像和 FAT 摘要、检查基线与硬件配置。

```sh
bin/host python -B ports/vermeer-v57ap-live120/boot_live120cam21diag.py
```

默认只校验。显式的 `--ram-boot` 会进入原项目临时启动流程，只在确定切换测试版本并回到 Android 后使用。该流程会复核设备、基线和分区状态。镜像禁止永久刷写。

临时引导获得独立回执后，先跑短窗口，确认每份 `health.uptime_ms32` 向前变化，然后按需要延长到覆盖开始录像、停录和回放的窗口。

```sh
bin/k70-diag --profile live120cam21diag --seconds 12
bin/k70-diag --profile live120cam21diag --seconds 95 --interval 1 --out reports/k70-camera-trial.json
```

[内核回调](../ports/vermeer-v57ap-full/package/K70DiagnosticSnapshot.inc)通过 AppleARMBacklight 的 `K70HealthV1` 属性返回固定 128 字节。前四字节为 K7D1，接下来是总字节数、连续时间毫秒低 32 位、标志和指定计数。协议按小端排列。[主机工具](../tools/k70_diag.py)会拒绝错误版本、错误尺寸及不认识的状态。回调在被读取时才取值，复制亮度策略后释放锁，再读取其他子系统的计数，各子系统的值可能有短暂时间差。没有新增可写命令、内存读写接口或常驻日志任务。

| 排查项 | 观察字段 | 如何判读 |
| --- | --- | --- |
| 亮度回弹 | display.sliders、selected、filtered_mlux、target、dsi_level、errors | 滑块输入、策略目标、成功发送的 DCS 码分开看。面板实际亮度还要看真机或用仪表测量。 |
| 传感器 | sensor.stage、indications、方向和照度事件 | SSC 指示计数覆盖多种传感器。单独看方向事件和照度是否随动作变化。 |
| 预览 | camera.state、worker、sequence、delta.ready_fps、new_fps | 持续 streaming 时比较内核帧序号与用户态新帧率。流停止或重开时不跨区间计算，静止的序号在空闲状态正常。帧率不能排除画面撕裂。 |
| 拍照 | still_resources_failed、error_-16808、persistence_error、still_render_us | 依次确认请求、单帧处理和持久化。日志没有失败也需要在相册独立核对成片。 |
| 录像 | encoder_pixels、video.irq、buffers、recoveries、graph_stop_timeout、recording_unfinished | 核对压缩配置与停录的时间关系。Iris 全局活动不能单独证明录像由硬件编码或已保存。 |
| GPU | gpu.submits、waits、timeouts、pairlab_gpu_completed、pairlab_frame_reported | Adreno 全局计数可由桌面增加。PairLab 的 Metal 完成回调与应用报告显示应分别确认，画面质量仍需实际查看。 |

## 历史记录与测试范围

- cam20 的一次故障回放记录到 29 个帧率窗口。23:35:11 出现拍照资源初始化错误，23:35:57 出现压缩器停止超时提示和 cameracaptured 的 EXC_BREAKPOINT，下一秒进程号改变。
- 普通 cam21 的短采样得到 6 次背光读数及环境光信息，采样期间没有打开相机或 PairLab。cam21diag 单独构建，通过主机序列化和解码测试。
- cam22 的多个观测窗口共得到 94 个快照。cam23 的最后一次真机自检仅验证启动后的状态和计数更新，见[最终实测记录](PROGRESS.md)。
- [C++ 测试](../ports/vermeer-v57ap-full/tests/test_k70_diag_snapshot.cpp)覆盖锁、分配和序列化失败路径。[Python 测试](../ports/vermeer-v57ap-full/tests/test_k70_diag.py)覆盖解析、时钟回绕、USB 绑定和异常中断。二者均纳入 [run_round2.sh](../ports/vermeer-v57ap-full/tests/run_round2.sh)。

断点、启动应用和界面自动化需要各自的开发及测试服务。cam21 的一次应用启动尝试未能连接 debugserver，驱动快照无法确认应用实际显示的画面。
