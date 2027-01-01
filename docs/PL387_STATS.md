# PL387 共享域统计

目标是区分可解码的全零记录、确有历史值但本轮未变、可验证的增量和失败样本。PL386 的 11 轮存档里，CXSD、DDR、AOSD 的六个端点均为有效类型和全零载荷。APSS 有增量，ADSP 临界差分无效。以上不足以确认实际断电或某个阻塞源。

## 采集

正常唤醒后至少等 0.5 秒，建议恢复稳定后约 2 秒。由现有一次性采集端依次读以下节点。在两端读取 journal 以检出跨轮。不要在睡眠中轮询。

```sh
sysctl -n kern.tb710fu_lpm_journal
sysctl -n kern.tb710fu_sleep_stats_raw
sysctl -n kern.tb710fu_sleep_ddr_raw
sysctl -n kern.tb710fu_lpm_journal
```

两个新增节点均只读，空闲时才可取样。匹配启动会话、内核版本、`epoch seq prepare stage` 和稳定的前后 journal。正常终态还须同轮恢复验收通过。忙时返回 EBUSY，缺锁返回 ENODEV，输出超限返回 EOVERFLOW。禁止把读取失败、取消或旧轮当成零值。通用字段 `v=1 seq epoch prepare stage hz=19200000 late` 中整数为十进制。时间戳是采集所在阶段的客体计时值，不能拿它减固件域绝对时间。

|标记|捕获点|
|---|---|
|p|LPM 准备完成映射后、武装 RTC 前|
|e|首次进入临界区，复用原 Entry 采样|
|r|临界返回时，复用原 Returned 采样|
|f|LPM 成功恢复，工作线程或 PM 首个完成者发布 Finished 之前|
|l|读取该 sysctl 时，限成功 Finished 后至少半秒，无定时器|

`late=none` 表示无资格，`early` 表示未满半秒，`ok` 表示已触发此次迟读。各节点独立取时，重复读取会取得新的 l，不改变 p/e/r/f。迟读成功与内容有效分别判定。两个节点的 p/f 是板级准备与恢复窗口，旧 `sleep_evidence` 的 CPUFreq PM 旁证保留原边界。各阶段都读取同一硬件来源，不能重复计算为独立证据。临界中没有新增采样轮次、内存分配、格式化、写盘、同步消息或等待。

## sleep_stats_raw

- `p/e/r/f/l=at,table,attempts,cxsd,ddr,aosd`。缺整段为 `none`。整表最多三次尝试，每次两读比对 24 字，保留实际成功的那份数据。表状态 `ok` 仅说明读稳，各类型再看 `ok missing duplicate active_boundary` 等状态。映射失败或不稳定不输出伪造的物理槽。
- 每个稳定样本有三个物理槽，例如 `e0 e1 e2` 对应 SRAM +0x48、+0x68、+0x88。值 `tag,count,enter,exit,ticks` 全部无前缀十六进制。32 位原始小端标签未经归一，次数 32 位，三项计时均 64 位，19.2 MHz。按标签匹配，不能按槽号猜名称。大小写和 DDR 尾端 NUL 或空格仅在分类时归一。
- `pm inner delayed` 分别比较 p→f、e→r、f→l，按 CXSD、DDR、AOSD 排列。内层沿用 journal 的 `window_ticks`。有效标签与两端零载荷为 `zero`，有历史值而未变为 `flat`。只有新闭合区间且时间、次数和累计相容才报 `growth`。旧版 valid 标记不改变。其余状态如 `none clock reset_or_stale out_of_range interval` 不确认新增。迟读才增长可能源自延迟发布或恢复后再次休眠，不能倒填内层。全零来源未建立活性正对照前，不能认为物理域全程清醒。
- `apss adsp` 说明既有 SMEM 内层差分是否通过。`ok` 仍需看 `lpm_journal` 的增量。`clock read empty type active_boundary regressed out_of_range stale interval` 给出首个失效条件。`apss0/1 adsp0/1` 分别保存前后端，格式 `ok|active|empty,tag,count,enter,exit,ticks`，数值全部为十六进制。无可用行则仅返回 `none no_source partition not_found size_or_map read_error unstable sentinel` 之一。本版沿用原 SMEM 读取接口，不能确认实际命中的分区与偏移。另一次门禁看到 ADSP 睡中与端点跨边界并不矛盾。

## sleep_ddr_raw

PL386 已签名 vendor_boot 的六棵候选基础 FDT 都声明 `qcom,rpmh-stats-v4`、`0x0c3f0000 + 0x400`，不能证明实时客体映射或更新能力。表偏移来自同 SoC 的 [厂商 v4 驱动](https://github.com/OnePlusOSS/android_kernel_oneplus_sm8650/blob/e39bf7032e38c547d588372a11a5dd55eb714860/drivers/soc/qcom/qcom_stats.c#L1459-L1470)。参考 [Linux DDR 编码和同步](https://github.com/torvalds/linux/blob/4282ca8931bb8199f569bb2bb46752b22b6b31f4/drivers/soc/qcom/qcom_stats.c#L146-L218)、[一加按名称配对](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/58fbb28c3de8e10b79753f79461ecf30169f9f17/kernel/patches/xnu-12377.121.6/local/arm64-take-the-votes-of-the-SoC-back-while-it-sleeps.patch#L1116-L1216) 与 [GT13 所用底座](https://github.com/VoidDel/XiaoxinPad-Pro-GT13-macOS/blob/083d8be2f7db25c3c8e4c4638b223227857bd993/kernel/patches/xnu-12377.121.6/local/arm64-take-the-votes-of-the-SoC-back-while-it-sleeps.patch#L1116-L1216)。保留 [原作者旧入口](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuSleepLpm.cpp#L961-L977) 名称和 MHz 文本，取消 +0x100 猜测扫描。

- 此表只在 p/f/l 拍摄，不在临界区读取。固定 `synced=0`，不会请求 AOP freqsync。独立 DDR 表有变化只证明该统计源更新。它和三域中的 DDR 记录用途不同，不能据此断言 DDR 断电、自刷新时长或整机节电。
- `p/f/l=at,status,magic,count`。magic 十六进制，其余数字十进制。无样本标记 `none`。+0xb8 魔数须为 a1157a75，+0xbc 条数 1–20，+0xc0 起每条 16 B。未过表头不读条目。两次全表一致并复核表头后才输出 `p_rows/f_rows/l_rows`，条目以斜线分隔，每条 `name,count,ticks` 全为十六进制。
- 仅识别低功耗名 d4、d3、11、d0，或 MHz 非零、类型 1、保留位清零的频率记录。拒绝重复名称、重复频率计划编号及全一次数或持续时间。错误标记有 `magic size map_failed unstable unsupported duplicate sentinel`。不认识的固件扩展保守拒绝。旧 `kern.tb710fu_ddr_stats` 只显示通过校验的频率行，无有效频率则为 `empty`，详细错误看新节点。
- `pm delayed` 分别按完整名称对齐 p→f、f→l。无样本、表无效、时钟异常、名称变化或回退分别为 `none invalid clock layout regressed`。相同为 `flat`，变化按类别给出 `lpm freq both`。未同步的累计可能来自此前区间，不作占比或功率推算。

## 主机回归

```sh
python3 -B tests/test_tb710fu_pl387_stats.py
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_pl387_stats.py
python3 -B tests/test_tb710fu_pl384_prepare.py
```

测试覆盖乱序标签、双读撕裂及重试、边界失效、晚发布、取消不串轮、无效表头提前停止、最大表长度、重排与重复条目、时间回退和旧接口格式。主机模拟不能验证设备上的映射、真实发布时序或电量改善。
