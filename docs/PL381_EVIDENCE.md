# PL381 睡眠取证

工具 `tools/tb710fu_pl381_evidence.py` 只读采集。脚本不会发起睡眠、重启、改变 sysctl 或向 CDC 写命令。它复用本项目 PL378 的原子文件保存、会话标识、睡眠解析和 journal 核对，以及[原作者的电池对照工具](../tools/tb710fu-field/README.md)。采样按一加的[睡眠里程碑设计](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/kernel/patches/xnu-12377.121.6/local/arm64-record-a-sleep-in-the-PMIC.patch)区分放行、首次返回和收尾。小新板端没有经过强制重启验证的独占存储区。PL381 只使用已有 CDC 环及外部主机收到的字节，不占用 PMIC、ramoops 或 NVRAM。

## 断线电池组

在平板本机使用 Python 3.13。准备 PL381 代码中的工具及其同目录 PL377 / PL378 依赖。任选一个尚不存在的单轮目录，勿使用临时内存盘。拔掉外部供电和 USB，等待新电池周期。以下命令分两次执行，两次之间只进行一轮已获授权的休眠活动。固定开盖、附件、无线状态和电源模式，不在睡眠中轮询。

```sh
PY=/opt/homebrew/bin/python3.13
TOOL=tools/tb710fu_pl381_evidence.py
OUT="$HOME/pl381-battery-001"
"$PY" -B "$TOOL" before --out "$OUT"
```

醒后等显示、输入和网络恢复，并等到新电池周期再运行第二段。若设备已重启，按相同路径重新设置变量，在下一次睡眠前记录第二端点。

```sh
"$PY" -B "$TOOL" after --out "$OUT"
"$PY" -B "$TOOL" recover --out "$OUT"
```

- 如已构建可信的 `tb710fu-check` 和 `tb710fu-compare`，在 **before 与 after** 两条命令后都追加 `--field /path/to/field-bin`。前后各读一次 `--power`，同一启动且相邻轮次才执行 `--idle`。目录由运行者提供，请只用自己核验过的本地二进制。
- 可选的 `whole_interval` 给出端点间的电量损失、时长、清醒时间和样本年龄。其平均值包含前后清醒开销，不等于睡眠功率。样本过旧、USB 事件变化或连接外部电源时，不可用作断线电池组。整数百分比变化不能换算为精确瓦数。没有原生工具时保留内核睡眠电池记录与 pmset 读数。
- 目录应保持私有。原生电池档案包含启动 UUID。不要公开原始文件。无论读到何种结果，先保留原样，不覆盖同名端点。在 Windows 复制目录后可用 `py -3 -B tools/tb710fu_pl381_evidence.py recover --out .\pl381-battery-001` 做离线分析。

## 接线诊断组

使用另一轮目录，在电脑端先打开已确认属于本机的 CDC 串口。以下示例使用 COM5。PC 的串口读取依赖 pyserial。不要同时打开其他串口接收程序。

```powershell
py -3 -B tools/tb710fu_pl381_evidence.py listen --port COM5 --seconds 180 --file .\pl381-usb-001.jsonl
```

1. 平板上用另一目录做 before、after。保持主机接收。CDC 默认按 USB 会话状态决定保留，连接会改变睡眠条件。此组不作断线耗电基准。
2. 主机每收到完整数值帧即保存并同步，不记录其他串口内容。失联停止，不自动重连。打开串口会设置控制线。超时、读错与手动中止单独记录。若已有串口原始日志，可在 PC 用 `listen --input raw.log --file new.jsonl` 离线筛选。此时接收时间只表示导入时刻。
3. 在 PC 复制板端目录后运行以下命令。仅有 before 也可回放。重启后新出现的 `seq=0` 不能填补旧事件。串口的 EPOCH 来自引导期，不能作为身份凭据。

```powershell
py -3 -B tools/tb710fu_pl381_evidence.py recover --out .\pl381-usb-001 --cdc .\pl381-usb-001.jsonl
```

## 读结果

- `before.json` 和 `after.json` 绑定一次随机运行号、内核 UUID、启动会话哈希及 epoch，并为每份记录校验 SHA-256。断电留下未完成的临时文件时不把它当作成功采集。另存可用的 `wifi_sleep_status`、`rpmh_trace`、`rpmh_votes`、`rpmh_boot`，缺字段列入 missing。除非其自身轮次也能匹配，旁路读数只表示端点状态。
- `wifi` 单独核对起止代号、奇数请求、工作线程确认、超时和恢复。仅 mode 2 按完整步骤掩码 1023 计算 `endpoint_cycle`，其他模式的该项为 null。恢复阶段与网络可用性需分别验证。读到恢复中、失败或 unavailable 时不把无线端点算作已恢复。
- `rpmh_trace` 单独核对准备、完成、序号、冻结票据版本和回退结果。`diagnostic_delta` 报告两端之间丢失、重叠及其他诊断计数变化。弱确认和模板不等于持票者已撤票。实时值可能在两次读取之间变化。任何证据缺口都会限制归因。
- `paired` 只表示两端点同次开机、序号相邻、通过 PM / journal 一致性检查。它不要求 Wi-Fi 端点、RPMh 账本、电量、CDC 均有有效样本。另看未知项和各项恢复证据。对照 dispatch、inline_at、reset_at、calls 与同轮 PSCI 计数及返回窗口。dispatch 是调用前的时间戳，不能独立证明进入固件。常规 E3 请求保留来宾上下文，不能只凭某个返回计数确认启动核掉电。
- `missing_after`、`interrupted_after`、`unchanged`、`nonadjacent`、`new_boot`、`identity_conflict` 分别表示缺终值、终值未写完、序号不变、非相邻、另一次开机、标识冲突。发现新开机不能推断是看门狗、人工复位还是电源故障。`vetoed`、`cancelled`、`recovery_fault`、`incomplete` 需保留现场并排查。open_at_read 是读取时状态。
- CDC 只关联匹配 epoch 及下一序号的帧。没有同次启动的终值时标记为 candidate。有同次启动的 prepare 时间戳、请求值及相邻序号时才标记 correlated。冲突不合并。接收文件按校验正确的前缀恢复，截断和损坏另列。所有外录帧均是辅助观察，不会把端点状态改成 paired。
- 阶段 1 准备，2 屏蔽入口，3 最终放行，4 返回，5 恢复，6 完成，7 取消，8 恢复失败。内核只尝试把小帧写入现有环。USB 输送依赖调度和链路，可能延迟、溢出或全程无输出。主机只证明已收到的阶段。没有阶段 4 不能判定卡在固件。跨重启保留范围仅限已落盘和已收到的数据。
- recover 返回 0 表示 paired，1 表示证据不足或故障。listen 未收到标记也返回 1。输入、读写或校验错误返回 2。上机验收需另行确认。运行 `python3 -B -m unittest discover -s tests -p test_tb710fu_pl381_evidence.py` 可离线回归。
