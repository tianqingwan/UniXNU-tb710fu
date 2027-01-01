# PL381 · APPS DRV2 投票追踪

这是一份本次启动内的只读记录。它观察已发起的请求、最早可得的寄存器内容，以及 LPM 读回成功的 SLEEP / WAKE 表。保留原档位、原投票内容、原 COMMIT 顺序与回退策略。没有给系统增加深睡放行条件，也不跨重启保存。读取接口不会访问外设或要求额外启动参数。

```sh
sysctl -n kern.tb710fu_rpmh_trace
sysctl -n kern.tb710fu_rpmh_votes
sysctl -n kern.tb710fu_rpmh_boot
```

以同一启动会话、相同的 `seq` 关联 `kern.tb710fu_lpm_journal`。不要在睡眠期间轮询。独立 sysctl 读取不构成一个原子事务。检查 `seq` 和 `serial` 是否变化，`EBUSY` 表示本次没有取得一致副本。避免把上一轮的票解释成本轮的新请求。

## 观察点

- `rpmh_boot` 在 CPU、ADSP、USB CDC 或 WCN 首个取得已映射 RSC 的观察点做一次有限读取。只查 7 个 TCS 的掩码和状态、3 组各 16 个 ACTIVE 槽，复读写命令及组状态。不会向寄存器写入任何值。没有调用时 `sample=0`。当 `sample=1`，`source` 标明调用者，`preceding` 和 `after` 是前后记录的请求次数。两者均为零也不能排除更早的固件或其他驱动写入。
- `tN=enable/wait/status` 使用十六进制。`sN=组:槽:启用位:名称:地址:数据` 只收录可辨认的写命令，地址、数据为十六进制。未启用槽可能保留启动命令或历史残值，仅作候选。不要据此重建升压值或撤票。`invalid` 统计异常读取，`unstable` 的位号对应复读变化的 TCS。
- `rpmh_votes` 将 CPU 运行、临时降档、恢复分别记录成 cpu、park、restore，ADSP 升降与交接撤票分为 adsp、handoff，USB CDC 和蓝牙共享提供者为 usb、wcn。保存各来源、各地址的最近请求和累计异常摘要。VRM 模式、级别、使能按独立子地址记录。未接入 GPU、相机、Iris、Pogo、固件及其他 DRV 的所有写入者，没有持票者全量清单。部分归档以弱引用调用，缺行不代表设备未投票。
- `vN=来源:资源:地址:子偏移:尝试次数:异常次数:最后异常票号:准备:结束:当前`。三个端点格式为 `票号/数据/回执`，缺失为 `-`。地址、数据为十六进制。准备端点位于 CPU park 之后，结束端点在 PM 完成通知时冻结。保留每个来源在该时点的最后值，即使它来自更早一轮。用票号和 `pre/at/post` 辨别新旧，票号按观察到的请求起始顺序递增，不表示硬件完成顺序。
- 回执 pending 为尚无终态，delay 只知道固定延时已过，irq_bit 是 ADSP 观察到中断位，irq_idle 为 CPU 同时观察到中断和空闲并完成原有清理。timeout、cleanup、refused、invalid_irq 分别为等待超时、清理失败、ADSP 构造或启动失败、中断状态出现全一异常值。ADSP 的原始返回和硬件行为保持不变。即使回执完整也不能直接推断最终的合并需求或物理电源状态。

## 按轮诊断

`rpmh_trace` 中 `prepare/armed/complete` 分别标记 LPM 准备、写表并读回成功、收到终态。写表成功后仍可能再被阻止，检查 `veto/undo` 与当轮 journal。仅在 `armed=1` 时使用表。每行 `pN=名称:地址:VCD:单位:宽度:SLEEP:WAKE:来源`，地址及两种数据为十六进制。active 为实际捕获的有效 ACTIVE 写，template 为预设值。VCD 256 表示未知或不适用，资源名 ? 表示不可唯一解析。cmd-db 由 CPU 或 LPM 在现有内存副本中读取，使用本机 BCM 辅助数据格式。解析错误与超量由 corrupt、db_overflow 指示。

以下位图按 pN 序号编码，采用十六进制。

| 字段 | 用法 |
|---|---|
| active_mask | 见上。与 active、template 数量相互核对 |
| shared_mask | 准备快照中同一地址有多个客户的历史记录。CPU 三种来源按一个客户计算，ADSP 两种来源也合并计算 |
| normal_delta / weak_mask | WAKE 与任一非 park、非 restore 的历史请求不同，或该来源回执弱于 irq_idle。对 BCM 比较时去除 COMMIT 位。历史值可能早已失效，仅用于找待核对项 |
| unknown_vcd / split / nonadjacent | BCM 域未知、同域跨越 16 项边界、同域条目不连续 |
| commit_s / commit_w | 与每域仅末条带 COMMIT 的影子规则不一致。查询时按首次出现的域顺序估算 bcm_sets，未计未知域与 ARC，oversize 单列超过 16 项的域。不会据此修改硬件表 |

每个 sysctl 返回 `dropped/overflow/overlap/orphan/phase_miss`。分别表示并发抢占丢样、容量或参数异常、同地址同来源在途重叠、孤立回执和阶段错配。发现异常时降低记录置信度。写入者不等待读者，掩中断阶段只尝试一次认领并复制不超过 32 条已验收的载荷，不分配内存或格式化字符串。sysctl 在释放认领后格式化，输出过长会明确拒绝。

## 参考和测试

直接使用本项目原来的 qcom_rsc_layout、CPU 现有投票表、ADSP 与 USB/WCN 的请求参数、LPM 的 ACTIVE 复读和验收结果。参考一加 [缓存测试](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/tests/kernel/test_rpmh_cache.c)的启动遗留候选和 VCD 不拆组思路。未移植 SM8750 寄存器地址、固定票值或外部内核补丁。

```sh
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_pl381_rpmh.py -v
```

该测试使用实际账本、格式化器、布局和合成寄存器。覆盖未启用槽、撕裂读、错误 cmd-db、跨组和不连续域、预设和实测来源、延时和超时、陈旧记录、容量、只读保护和并发。主机测试无法证明板上供电变化或整机节电。
