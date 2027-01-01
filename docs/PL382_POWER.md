# PL382 系统睡眠与电源快照

本轮只检查影响入睡的系统状态和取证条件。PL381 曾在恢复时黑屏，采集结果不放行 E3、自动唤醒、Wi-Fi 深停或关电。一次清醒快照也无法证明待机功耗。

## 使用

在 macOS 上保留脚本文件，运行一次 `python3 -B tools/tb710fu_pl382_power.py`。默认把一行 JSON 写到标准输出，`--pretty` 可选。单文件只依赖 Python 标准库和系统接口。离线回归用 `python3 -B tests/test_tb710fu_pl382_power.py`。脚本不提权、不写盘、不改配置、不申请睡眠、不打开音频流。每个子命令限时 4 秒。不要轮询，以免进程、终端、USB 或网络改变现场。

- `settings.cap` 为当前电源下列出的功能，`custom` 分开保留电池与外电设置，`live.current` 为当前生效值。键缺失表示未观察到。不能把 AC 下没列的功能填入电池配置。特别注意 `sleep`、`displaysleep` 的时间值，及 `powernap`、`tcpkeepalive`、`ttyskeepawake`、`proximitywake` 的开关值。设置为 1 不能证明已经造成唤醒。
- `assertions.system` 为系统级标志，`owners` 按类型和固定系统进程类别统计当前持有条数，其他进程合并为 `other`。`PreventUserIdleSystemSleep` 影响空闲入睡，`PreventSystemSleep` 单列。屏幕亮、终端操作或网络连接都可能改变结果。不能只凭一条 powerd 断言推断按键睡眠被拦截。
- `audio` 仅查询 CoreAudio 默认输入、输出的 [DeviceIsRunningSomewhere](https://developer.apple.com/documentation/coreaudio/kaudiodevicepropertydeviceisrunningsomewhere)。同一个双向设备可能对应两个字段，无法分辨方向，也不代表有声、其他设备均空闲或 ADSP 已停。`audio_sleep_holds_seen` 另计 coreaudiod 的睡眠断言。`pm.audio_parked_bit` 取自稳定、非零序号的 LPM 日志第 3 位，`audio_recovery_fault` 为当前恢复故障位。三种证据需要分别判断。
- `wake.pmset_counts` 为系统提供的累计值。`scheduled_seen` 只统计 `pmset -g sched` 中带索引的计划条目，按索引保留第一条。`scheduled_duplicate_indices` 表示重复索引行数。`scheduled_distinct_wake_times` 为所有 wake 和 wakeorpoweron 条目的本地日期时间文本去重数，缺失或任一格式不明时为 null。重复计划和预约时间都不等于实际唤醒次数。未读取历史活动日志。实际唤醒仍需核对 `pm.wake_trace` 和同轮驱动证据，输入驱动的序号不能单独和 `pm.journal` 拼接。
- `snapshot` 记录采样时 UTC、连续时间与清醒时间，单位毫秒。`session` 沿用 [PL378](../tools/tb710fu_pl378_report.py) 的启动会话 SHA-256，前后检查一致才输出。脚本不输出原 UUID、音频设备标识、进程参数、断言名、计划内容或设备序列号。`missing` 只列读取失败项，读取成功但字段无法确认仍保留 null 或省略。

## 电量边界

沿用 [电池驱动](../package/Tb710fuPower/Tb710fuBattery.cpp) 与 [现有区间工具](../tools/tb710fu-field/compare.m)。`battery.ma` 为电池净电流，负值表示放电。电压 mV 乘电流 mA 再除 1000 得瞬时 mW。仅用本周期 `BatteryData` 的剩余容量和满容量，拒绝沿用上周期的顶层原始容量。输入功率另列在 `supply.input_mw`。样本年龄不得超过 90 秒，自发布后的两种时钟增量差不得超过 2 毫秒，避免把跨睡眠的旧样本当作刚唤醒的数据。

| endpoint | 解释 |
| --- | --- |
| external_or_usb | 任一来源显示外电、充电、USB 接入或反向供电。即使电流为负也排除 |
| stale_or_crossed_sleep | 时间戳在未来、样本过期或两种时钟不一致 |
| unknown | 缺少证据，例如未确认 UCSI 断开、容量无效或采样未完成 |
| unverified_cycle | 无法核实同次开机或采集中日志已经变化 |
| battery_candidate | 电池单点候选，仅表示此时满足严格条件 |

要核算完整区间，另用 [tb710fu-field](../tools/tb710fu-field/README.md) 的两端及比较工具，确认同一启动会话、内核和电源模式，样本周期递增、USB 事件计数不变、时间轴一致，并独立排除期间接线。有效正容量损失 mAh 除以总小时数给出整段平均放电 mA，包含进入与恢复。零差可能低于电量计分辨率。物理域驻留和唤醒原因由同一轮硬件记录判定。

## 外部对照

[GT13 的记录](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/dd73ff5d4f12fef738b4fe76d2b16618c1d16229/README.md#L277-L280)提示应同时检查音频流、系统断言和预约唤醒。其[电源差分](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/dd73ff5d4f12fef738b4fe76d2b16618c1d16229/source/patches/zhiyu-macos-local.patch#L4111-L4120)区分输入总电流和电池净功率。本机不照搬应用、策略或 PMIC 编号。[一加的记录补丁](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/kernel/patches/xnu-12377.121.6/local/arm64-record-a-sleep-in-the-PMIC.patch)分别保留中断、唤醒原因和掉电状态。本工具复用本机已有日志接口，不写 PMIC，无法跨强制重启补回证据。
