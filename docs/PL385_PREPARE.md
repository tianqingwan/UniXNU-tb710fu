# PL385 准备时间离线核验

[工具](../tools/tb710fu_pl385_prepare.py)只读取本机存档，结果输出为 JSON。不会请求睡眠、修改系统设置、打开串口或连接设备。以每轮的目录为参数，第一轮作为对照。

```sh
python3 -B tools/tb710fu_pl385_prepare.py "$PL384/default" "$PL384/wifi" --require-logs
python3 -B tools/tb710fu_pl385_prepare.py "$PL383/default" "$PL384/default"
python3 -B tests/test_tb710fu_pl385_prepare.py
```

每个目录需有 PL381 格式带摘要的 before.json、after.json，intent.json、request.json、return.json 和 observer/first.json。若有 observer/journal-armed.json，工具还校验阶段 1、同一轮 RTC 及已发布计数。三个墙钟日志位于轮次目录的**上一级**，文件名为 pmset.txt、powerd.txt 和 slow-acks.txt。未集齐时 wall 为 null。加上 `--require-logs` 后必须能关联日志和内核记录的 powerd 响应。

退出码 0 表示成功解析。输入冲突、校验失败或缺少必需证据返回 2。退出码 0 也可包含故障和 WFI 回退。须阅读 `boot_path`、`fallback`、`veto`、`fault`、`wifi_fatal` 以及 `versus_first[].exclusions`。仅对相同请求、供电、路径、唤醒及板级配置的干净轮次计算差值。每轮都需独立验证恢复、触控、网络、物理域及电池，不能由时间对照推断。

## 两种时钟

1. [板端 CNTVCT](PL384_PREPARE.md) 原始计数以 `ticks`、`adjacent_ticks` 保存。仅相邻区间可相加。汇总 `ms` 中 `pre` 为 CPU 统计起点至 ArmCpu 开始，`prepare_entry` 为首次准备发布至 masked 入口发布。两者重叠。RTC 编程在 `board` 内，`notify` 和 `priority_arm` 合计为 `pm_to_arm`。优先标记缺失时不拆这一段，PL383 不推测新字段。ArmCpu 总时长包含准备和退出。WFI 无派发时无 `entry_dispatch`。
2. 墙钟由 pmset 的 UTC 偏移、请求至首次恢复样本时间窗、相同秒和相同原因的 Entering Sleep 关联。以唯一的 WillSleep 为零点。按断言 ID 配对 darkwakelinger，依内核响应结束时间减报告毫秒数估计 powerd 回执起点。对这些区间求并集和重复覆盖量，单列未覆盖间隔。pmset 汇总只列每个客户端最慢值，不重复计入。区间单位毫秒，日志精度与记录延迟影响估算。没有断言行只表示未观测到。
3. 若取得 armed 现场，优先通知墙钟下限用请求时刻加 start 至 priority_at 的差，因请求先于本轮统计。上限用观察者取得 armed 的时刻加 armed_at 至 priority_at 的差，并受首次恢复样本约束。假设该段无系统校时。上、下限只用于核对时间重合，不能证明因果。墙钟与 CNTVCT 的原始值不能直接相减。

## PL384 现场复核

| 项目，单位 ms | 默认 | Wi-Fi 2 |
|---|---:|---:|
| prepare 至 handoff_at | 17.771 | 0.509 |
| 其中 RTC 编程 | 0.543 | 0.493 |
| handoff_at 至 priority_at | 10596.391 | 12028.290 |
| priority_at 至 arm_start | 83.065 | 79.982 |
| darkwakelinger 创建至结束 | 5007 | 5008 |
| 断言结束至 powerd 回执估计起点 | 4 | 5090 |
| powerd 响应报告 | 5415 | 1722 |
| 断言及响应估计并集 | 10422 | 6730 |

默认轮 powerd 响应结束于 WillSleep 后 10743 ms，落在优先通知估计范围 10583.999 至 10795.339 ms 内。应用回执最长 5385 ms，缺少独立起止证据。第二轮 5090 ms 尚无明确归因，veto=20、fault=4，未派发 PSCI，WFI 回退，禁止拿来计算默认策略收益。PL384 默认比 PL383 默认的 pre 增加约 62.450 ms，单次样本不足以说明趋势。

## 哪些等待可调整

[Apple 公开的 PMConnection.m](https://github.com/apple-oss-distributions/PowerManagement/blob/d415e45501842834a280930c3eed9186544a67f0/pmconfigd/PMConnection.m#L2034-L2078) 按活动状态、睡眠原因和 linger 时长创建断言。[pmset 的 dwlinterval 实现](https://github.com/apple-oss-distributions/PowerManagement/blob/d415e45501842834a280930c3eed9186544a67f0/pmset/pmset.m#L7458-L7475) 走[持久系统设置](https://github.com/apple-oss-distributions/PowerManagement/blob/d415e45501842834a280930c3eed9186544a67f0/pmconfigd/PMConnection.m#L1048-L1087)，零值还影响[外电唤醒后的驻留条件](https://github.com/apple-oss-distributions/PowerManagement/blob/d415e45501842834a280930c3eed9186544a67f0/pmconfigd/PMConnection.m#L2702-L2710)。该源码只能指导核查，当前系统的可用性、原始设置与恢复方式需独立确认。不能把 5 秒断言等同于调整后的节时。不能依据本轮数据跳过 PM 回执、强制关闭后台服务、延后 RTC 或放宽恢复保护。
