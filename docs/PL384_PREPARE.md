# PL384 睡眠准备耗时

## PL383 现场能确定什么

开盖、USB 外电、单次 RTC 15 秒的同一轮，`lpm_journal` 与 `sleep_evidence` 用 19,200,000 Hz 计数。板端记录如下。

| 区间 | 起止计数 | 耗时 |
|---|---|---:|
| CPU 统计起点到 LPM 准备发布 | 6507805898 → 6507807914 | 0.105 ms |
| LPM 准备发布到 ArmCpu 开始 | 6507807914 → 6711995640 | 10634.777 ms |
| ArmCpu 开始到板端 entry | 6711995640 → 6712072495 | 4.003 ms |
| entry 到首次派发前 | 6712072495 → 6712151504 | 4.115 ms |

`pre_us=10634882` 截止到 ArmCpu 开始。另一种口径 `entry - prepare` 为 10638.780 ms。后者含 ArmCpu 入口和板级采样，不含随后才执行的 UFS 停放。该轮 APSS 驻留 4.396730 秒。预约时长、准备时长和物理驻留需分别报告。

同轮板端时间采用日志的 UTC−08:00。依据 PL383 的 `default/intent.json`、`return.json`、`observer/journal-armed.json` 和 PL384 专项保存的 `powerd-pl383.txt`、`pmset-pl383.txt`。

- 06:17:35.642 发起请求，35.887 powerd 收到 WillSleep，35.930 命令返回。36.105 同轮观察者已读到 `arm_done=1 armed_rc=0`。由此可排除 RTC 编程占去大部分准备时间。主机串口接收时间会受 USB 缓冲影响。
- 36.291 创建 `com.apple.powermanagement.darkwakelinger` 的 InternalPreventSleep 断言，41.296 同一断言超时，持续 **5.005 秒**。41.311 powerd 才记录 Entering Sleep。
- 46 秒出现 PM Client Acks，Bluetooth 1629 ms、WindowServer 5002 ms、dnd 5024 ms、sharingd 5061 ms、apsd 5148 ms。51 秒的 Kernel Client Acks 中同一条 powerd 5235 ms 出现两次。汇总日志可能延迟，等待也可能重叠。不能将这些时长相加、认定某个驱动超时，或由此修改系统策略。

## 新增的同轮证据

[板端实现](../package/Tb710fuSleepLpm.cpp)在既有只读 `kern.tb710fu_lpm_journal` 尾部增加以下整数。沿用 CNTVCT，按原始 ticks 保存。CDC 帧数、格式、RTC 设置点、截止余量、准入与回退规则均保持原样。

| 字段 | 取样边界 |
|---|---|
| `maps_at` | 统计、唤醒、RPMh、UFS 所需映射或初始化尝试结束，包含已缓存和跳过的情况 |
| `rtc_at` | 本轮原有的 RTC 编程前计数 `armTicks`，未尝试为 0 |
| `armed_at` | 编程尝试及结果处理结束，未预约也记录。成功需另验 `arm_done`、`armed_rc` 及原检查 |
| `handoff_at` | 第二次 Prepare 发布后、交给 LpmPrepared 前，仍有返回和解锁开销 |
| `priority_hook` | 本轮使用的优先级通知注册成功为 1。未初始化或注册失败为 0 |
| `priority_at` | 交接后首次收到优先级 WillSleep 的时间。未收到、越界或缺失为 0 |
| `masked_at` | 板端接管 masked 阶段，早于域计数和驱动状态采样 |

第一条 Prepare 清空旧值，第二条可读前三个时间点及注册状态。后三个时间点在进入 masked 或提前取消时冻结。取消无 `masked_at`。阶段 1 没有这些字段的有效值属正常情况。若板端日志因存储故障不可读，新分段不可从旧格式 CDC 还原。

先核对同一启动、epoch、序号、请求和证据中的 `arm_start`。只有时钟频率一致、非零且时间顺序合理才计算相邻差值。完整定时轮的顺序通常为

```text
start ≤ prepare ≤ maps_at ≤ rtc_at ≤ armed_at ≤ handoff_at
      ≤ priority_at ≤ arm_start ≤ masked_at ≤ entry ≤ allowed ≤ dispatch
```

按 `(后值 - 前值) × 1000 / start_hz` 换算毫秒。无定时轮跳过 `rtc_at`，没有 priority 样本时只报告 `handoff_at → arm_start` 整段。长耗时若在优先级回调前，优先核对普通通知、应用回执、系统断言。若在回调后，核对其余优先级回执、驱动降电、平台动作及副核退出。该回调只标记收到通知的瞬间，无法断定某个客户端独占某段时间。若回调出现在计数区间外，保留原始证据并停止细分。

## 来源与安全边界

- [原作者 dev 的通知顺序](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuInput/Tb710fuInputProbe.cpp#L4478-L4485)和[准备与 masked 入口](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuSleepLpm.cpp#L1051-L1089)保留原有 PM 回调和 RTC 时点。
- [一加 dev](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/9a7f8d0d2bf8971f90661f17562a81b7ce5c9727/kernel/patches/xnu-12377.121.6/local/arm64-the-system-sleep-as-suspend-to-idle.patch#L105-L122)、[一加 main](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/58fbb28c3de8e10b79753f79461ecf30169f9f17/kernel/patches/xnu-12377.121.6/local/arm64-the-system-sleep-as-suspend-to-idle.patch#L915-L926)与 [GT13 指定的底座](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/c5dc77fde55028edc6756319f3931d83e491af97/source/foxshuoInstaller/README.md#L11)的 [s2idle 补丁](https://github.com/VoidDel/XiaoxinPad-Pro-GT13-macOS/blob/083d8be2f7db25c3c8e4c4638b223227857bd993/kernel/patches/xnu-12377.121.6/local/arm64-the-system-sleep-as-suspend-to-idle.patch#L105-L122)逐字节一致。它们保留系统驱动降电和平台动作，在 SM8750 的后续入口计算唤醒定时。复用分段思路。TB710FU 需提前验证 PMIC 和闹钟所有权，不能照搬定时点。
- 锁定版 XNU 的 [RootDomain.h](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/iokit/IOKit/pwr_mgt/RootDomain.h#L148-L159) 和 [注册实现](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/iokit/Kernel/IOPMrootDomain.cpp#L960-L970)提供同类型的普通和优先级通知。[IOServicePM](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/iokit/Kernel/IOServicePM.cpp#L6327-L6376)分两次通知。板级内建驱动已成功注册普通通知后，启动期仅注册一次优先级观察者，随内核存活。回调无锁、无分配、无等待、不写通知参数、不请求异步 ACK。原子票据绑定轮次，首次记录后不被重复通知覆盖。注册失败只丢失这个观测点。
- 仅删除准备结束前的 `readSocModes(gBefore)`。该值在 masked 入口无条件重采样后才可能形成 delta，取消时 `gHaveDelta=false`。映射有效时每轮减少 9 次 32 位 MMIO 读取。新增时间戳也有开销，净节时和整机节电仍待实测。

## 离线验证

```sh
python3 -B tests/test_tb710fu_pl384_prepare.py
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_pl384_prepare.py
```

[测试](../tests/test_tb710fu_pl384_prepare.py)编译生产 LPM 代码，模拟正常、跨轮、重复、缺失、取消、注册失败及 RTC 过期。校验总长上限、真实导出顺序、通知参数原样返回、准备期统计读取次数和 masked 区间 delta。主机模型无法证明实机睡眠节时、掉电或恢复。
