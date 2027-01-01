# PL386 逐轮核对 RPMh 请求、RSC 回读与物理驻留

## 要回答的问题

睡眠计划写入前，APPS RSC 上是否还有启用的 ACTIVE 槽？表内资源对应已启用的写请求、清票，还是只使用了 WAKE 模板？写入后和每次 PSCI 调用前，睡眠与唤醒表是否都通过回读？退出后四组启用位是否已清，等待位是否已还原？

[核验器](../tools/tb710fu_pl386_rpmh.py)读取同一轮的密封 before.json 和 after.json，分别输出请求、配置和驻留。它不打开端口，不执行 sysctl，不改变投票。它复用 [PL384 单轮账本](PL384_RPMH.md)和 [PL385 跨轮判据](PL385_RPMH.md)。

```sh
python3 -B tools/tb710fu_pl386_rpmh.py "$CAPTURE/default" "$CAPTURE/wifi"
python3 -B tests/test_tb710fu_pl386_rpmh.py
python3 -B tests/test_tb710fu_pl386_readback.py
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_pl386_readback.py
PL385_CAPTURE_ROOT="$DEV" python3 -B tests/test_tb710fu_pl386_rpmh.py
```

每轮一个目录，按采集顺序传入。可以只给一轮。输出为 JSON，退出码如下。

| 退出码 | 结果 | 含义 |
|---|---|---|
| 0 | verified | 所有纳入的 E3 轮次都通过了寄存器回读核对。物理域和整机功耗仍需独立判定 |
| 1 | limited | 包含旧版未记录 RSC 的样本或装表前的 Wi-Fi 否决。保留这些轮次，不能补零 |
| 2 | incomplete | 至少一项证据缺失、矛盾或无法安全配对。查看对应轮次的 reason |

## 证据层次

| 查看位置 | 可确定的事实 | 限制 |
|---|---|---|
| `requests.changed_rows` | 同一来源、同一地址在两个采集端点间的请求数，以及 pre、post、live 三个位置的末次请求、票号、回执 | 一个批次可写多个地址。行数、请求数和批次数不同。中间值可能没有保存 |
| `plan[].normal` | 常规请求与 WAKE 数据的差异、是否早于本轮、post 是否变化 | delay 仅经过等待。irq_bit 看到中断，irq_idle 还看到空闲。它们不能证明睡眠指令已执行 |
| `rsc.active_enable`、`plan[].active_observation` | 快照时的三组启用位，以及能映射到计划的有效写入和清票 | 未启用的残留槽不参与判定。未命中计划的槽可能为其它地址、重复项或非写操作。禁用槽无法反推历史请求是否还在生效 |
| `rsc.enable`、`wait`、`payload_passes`、`armed_passes` | 表配置和完整有效载荷回读成功的次数 | WAKE 等待位表示请求等待完成。没有读取硬件完成回执，`tcs_execution_ack`、`merged_hardware_vote` 保留 null |
| `domains.masked`、`domains.pm` | 板端窗口和完整 PM 窗口内的驻留计数、时间和有效性 | APSS、ADSP、CXSD、DDR 和 AOSD 独立解释。外接供电短测不能证明电池节省量 |

## 读回判据

[板端](../package/Tb710fuSleepLpm.cpp)的 lpm_journal 新增 19 项十进制字段。两个端点都不含扩展时保留历史证据。只有一端缺失、字段不全、重复或未知版本时拒绝比较。首次 Entry 时仍未采票，后续的阶段内刷新也可能未发布新读数。只在完整终值上核对次数，避免把中间零值当成硬件状态。同一启动的下一轮 before 应保留上一轮的冻结值，live 允许继续增加。进入前的空基线及 Wi-Fi 提前否决应只有 `rsc_v=1`，其它 18 项为零。

1. `rsc_snap=1` 表示采完 ACTIVE 0–2。各 `rsc_a0..2` 最多启用 16 槽。`rsc_seen` 与账本的 active_mask 相等。`rsc_clear` 只能指向 BCM 行，和 seen 互斥。命中的不同计划行数不超过启用槽总数。清票本身不提供恢复电平，所以对应行仍需使用模板。
2. `rsc_en0..3`、`rsc_wait0..3` 按 SLEEP 3/4 和 WAKE 5/6 排列。按计划条数重算每组掩码。三项计划的预期值分别为 7、0、7、0 与 0、0、7、0。
3. 完整放行的 E3 轮次应有 `checks=calls=att>0`。启用前、启用后及每次放行前校验指令、地址与数据，故 `rsc_payload=checks+2`。启用后及每次放行前核对启用位和等待位，故 `rsc_armed=checks+1`。
4. `rsc_unwind` 为 1 或 2 次。以最后一次清理的 `rsc_restored=15` 和 undo=0 核实四组读回。重试通过仍保留次数。
5. `physical_groups` 只对相同计划及运行配置做物理计数比较。旧版可纳入该比较，任何硬件回读判断都要逐轮核对 `rsc.status`。Wi-Fi 2 另需本轮预检、关网及恢复调用完成，10 个步骤齐全、无未完成 PCIe 事务位和方向错误。

## 已有实录回放

下表来自 PL385 FSR 修正版同次开机的两个短睡端点，RTC 15 秒、外接供电、CDC 自动。两轮均经 PSCI 原路返回。ADSP 驻留未知。两轮均无 PL386 RSC 扩展，`coverage.not_recorded=2`。

| 轮次 | CPU 常规 / 停放 / 恢复票号 | pre / 装表 / post / live | APSS | CXSD / DDR / AOSD 增量 |
|---|---|---|---:|---|
| 默认 | 4203 / 4204 / 4205 | 4204 / 4204 / 4206 / 4206 | 5.089450 秒 | 0 / 0 / 0 |
| Wi-Fi 2 | 5786 / 5787 / 5788 | 5787 / 5787 / 5789 / 5795 | 3.408142 秒 | 0 / 0 / 0 |

第二轮 live 比 post 又增加 6 个票号。CPU 每个地址在采集区间内有 8 次请求，冻结及实时末值可见 3 次，另外 5 次无法从账本重建。不能把票号 5795 当作入睡票。两轮都记录 3 条模板，未记录任何有效 ACTIVE 来源。仅凭旧版记录，无法区分没有启用槽、其它资源占槽或命中清票。

两轮历史 USB 请求 13–17 仍为 delay。计划外同址未见后续来源的候选包括 CN0、SN2、xo.lvl。接口预检通过和自动联网恢复不能证明 USB 或 Wi-Fi 的物理用电水平。两轮均未取得可定位单个阻塞者的合并投票或硬件执行回执。

[测试](../tests/test_tb710fu_pl386_rpmh.py)可从 `PL385_CAPTURE_ROOT` 指定的 05_Dev 读取上述两轮原始证据。缺少该变量时只跳过现场回放。其余用例使用内存构造的密封样本，覆盖 ACTIVE、清票、同址冲突、表跨组、旧版、错误票号、错误计数、否决及回滚。模拟不能替代 PL386 上机记录。

[读回与回滚测试](../tests/test_tb710fu_pl386_readback.py)由 Lpm.run_mock 提取生产 C++，只替换底层 MMIO 与时钟。它检查 ACTIVE 采样次数、内联重入时的冻结值、实际导出的错误掩码、启用前丢写、撤票失败后重试、永久失败的阶段 8 与锁止、下一轮 Prepare 清零及离线字段兼容性。
