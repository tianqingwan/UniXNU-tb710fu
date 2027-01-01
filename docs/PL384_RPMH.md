# PL384 · RPMh 深睡投票离线复核

[审计器](../tools/tb710fu_pl384_rpmh.py) 读取同轮 [PL381 取证器](PL381_EVIDENCE.md) 生成的 `before.json` 和 `after.json`。在已复制证据的电脑运行，传入包含这两个文件的目录。只在标准输出打印 JSON，不连接平板，不读取串口，不执行 sysctl，也不写回样本或调整票值。

```sh
python3 -B tools/tb710fu_pl384_rpmh.py ./default
python3 -B tests/test_tb710fu_pl384_rpmh.py -v
```

Windows 可用 `py -3 -B`。脚本和同目录的 PL377、PL378、PL381 取证模块一起使用。使用已有轮次即可，不要求再次休眠。退出码 0 表示 `audited`，本轮可见的表和票据可交叉核对。1 表示 `incomplete`，缺端点、时序或票据证据不足、计数或语义冲突等原因见 `issues`。2 表示 `invalid`，读取、格式或校验失败。保留完整原始记录。校验和用于检测改动，不提供防伪保证。

## 读数边界

- 先检查两端的校验、同一运行号、内核、启动会话、epoch、相邻 seq 和原有 PM 解释器的完成条件。只有 E3 已调用且本轮验收过 TCS 才进入明细复核。即使报告 `audited`，仍要独立核对显示、内置触控、存储、无线、物理域驻留和电池。日志缺终值或重启时不能填零。
- `ticket_window` 按取证器采集顺序显示 trace、votes、boot 的实时票号。独立读取之间允许正常的新请求。pre 是 CPU park 后、LPM 准备时的冻结票；at 是两组表写入并读回时的序号；post 是 PM 完成通知冻结的票。按来源和地址检查行只追加、已完成回执不改变、相同票号内容稳定、快照不引用未来票。回卷或非单调情况保守返回证据不足。当前上下文只保存每个来源、地址的末次值，不能重建全部中间事件。
- `plan` 逐条列出名称、地址、VCD、单位、宽度、SLEEP 和 WAKE 字及来源。按 [内核账本规则](../package/Tb710fuRpmhLedger.h#L158-L210) 独立复算 `calculated`，包括 ACTIVE 来源、跨客户共享、弱回执、WAKE 与任意通常请求的差异、同 VCD 不连续、跨越 16 项边界和 COMMIT 位置。BCM 比较需求时忽略 bit30，检查 COMMIT 时单独核对 bit30。ACV 的宽度允许为 0。VCD=256 表示未知，ARC 无 BCM 分组。
- `summary.historical_shared` 给出在 before 已记录的共享来源及其距 pre 的票号差。票号差不是时间。delay 仅说明延时经过，irq_bit 仅观察到中断，irq_idle 还检查了空闲。回执均不能证明最终合并需求。`summary.nonzero_bus_or_arc_outside_plan` 只列计划之外的 BCM 有效请求和 ARC 非零历史请求。另有较新来源时会标记 `newer_source_seen`，不推断其抵消或替换硬件需求。
- `unplanned_history` 包含 VRM 子地址历史。无法唯一反查的行继续以 `?` 表示。`cmd_db.corrupt` 汇总目录越界、地址类型或对齐错误、BCM 辅助数据异常。它与地址反查的多义情况、投票回执失败是三类不同的记录。缺目录、溢出、计划行名称或 BCM 辅助信息不全会降低可核验性。独立的 `boot_candidates` 仅列第一次看到的寄存器内容。未启用的历史槽不算在本轮 ACTIVE 中。
- `summary.merged_demand` 和 `summary.tcs_executed` 固定为 null。表内写入读回、硬件是否触发、AOP 采用的合并需求及实际域驻留是不同问题。其他 DRV、固件、未接入的驱动和同一来源被后续请求覆盖的中间记录都可能不可见。

## PL383 首轮开盖结果

本轮为接线、外电、默认 RPMh 1，seq=1，PM 序列完整。表内三行均为模板 WAKE。内核和离线均得到 shared=weak=0x5、normal_delta=0x7、active=0、groups=3、max_group=1、bcm_sets=1，无跨组和 COMMIT 位置告警。内核读取的命令目录收录 142 项，另有 16 个解析告警，51 行来源记录中有 9 行未唯一命名。五项账本诊断计数本轮增量均为 0。

| 资源 | 地址 | VCD | SLEEP | WAKE | USB 历史票 |
|---|---|---|---|---|---|
| MC0 | 0x50000 | 0 | 0x40000000 | 0x63fd4ff5 | 17，0x600cc253，delay |
| SH0 | 0x50004 | 1 | 0x40000000 | 0x63e80fa0 | 未记录 |
| ACV | 0x50068 | 12 | 0x40000000 | 0x40000000 | 16，0x60000001，delay |

before=1590。CPU 通常票 1591 后，park 1592 三项全为 0x40000000，pre=at=1592。restore 1593 按三项逐字恢复 1591，CPU 1594 再次调整，post=1594。三路停放与恢复均记录 irq_idle。正常状态与 WAKE 数值不同，并不意味着恢复失败。USB 两项在 before、pre、post 之间没有变化。票号比 pre 分别早 1575 和 1576，不能据此确认它们仍直接控制睡眠电平。

[USB 初始化](../package/Tb710fuUsbCdc/CdcXnu.c#L430-L449) 的 xo.lvl、CN0 和 SN2 也有旧记录，未入这轮 DDR 表。ADSP 的 lcx.lvl、lmx.lvl 记录后均有 handoff 写零，物理驻留仍未知。17 个早期写入槽均未启用，其中 15 个地址不在本轮三项计划内。APSS 有驻留，而 DDR、CXSD、AOSD 有效增量为零。后续在恢复可靠并另获实机授权后，优先固定开盖、策略和无线条件，对照接线和断线两组，核对 CDC 实际保留情况及同轮驻留。不能据此直接撤销共享票、扩大 RPMh 默认档或给出耗电降幅。

## 对照依据

- [原作者 fc91a66 的表定义](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuSleepLpm.cpp#L498-L540) 相比 7103b17 本文件无变化。[CPU 的 DDR 调节窗口](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuCpuFreq.cpp#L1667-L1682) 用于运行中升降档。这里按冻结时间点区分 CPU、park 和 restore。
- [一加缓存测试](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/tests/kernel/test_rpmh_cache.c#L129-L160) 覆盖 VCD 不跨 TCS，[启动候选](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/tests/kernel/test_rpmh_cache.c#L799-L843) 与当前票分开处理。审计器仅核算分组，不重排表。
- [GT13 的旧版构建脚本](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/c5dc77fde55028edc6756319f3931d83e491af97/source/scripts/build-zhiyu.py#L2562-L2647) 将存储带宽请求与 quiesce/resume 分开记录。PL383 账本没有独立的 storage 来源，不能把缺行解释为已撤票，也不能把该构建代码当成 26C91 在机证明。未移植 SM8750 票值或寄存器地址。
