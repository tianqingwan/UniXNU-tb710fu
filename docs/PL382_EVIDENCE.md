# PL382 睡眠取证

本轮检验启动盘在恢复时先在哪一步失败，首个寄存器读数与重试后的最终结果是否一致。PL381 开盖试验只留下阶段 4 和阶段 8，`undo & 4` 能指出 UFS 链路恢复失败，无法区分时钟、Hibern8 EXIT、控制寄存器和链路检查。本版在同一次 CDC ring 追加中保留 PL381 原行，紧接一行带校验的 PL382 扩展。阶段 4 先于存储恢复采样。阶段 8 即便根盘已失效，也有机会在主机留下首错。

## 外部记录

在电脑端确认板子所属的唯一 USB CDC 端口，预先启动接收，在另一个终端安排已授权的测试。不要让多个工具同时占用串口。以下命令只读，不主动请求睡眠。

```powershell
py -3 -B tools/tb710fu_pl382_evidence.py listen --port COM5 --seconds 180 --file .\trial.jsonl
```

- 依赖 pyserial。打开串口会设置 DTR，USB 接线会影响功耗。保留插线组和断线组的区别。主机仅保存合法数字帧及接收状态，逐行同步文件，新文件不得同名。断连不自动重连。
- 旧的原始串口文件可用 `listen --input .\raw.bin --file .\import.jsonl` 导入。原始日志可能包含隐私，请保密保存。导入时间不代表事件发生时间。已录制的 PL381 JSONL 可直接回放，其缺少的扩展会逐项列出。旧版接收器读取新串口时仅保留 PL381 基础行。
- 开始前将本次启动 `kern.tb710fu_lpm_journal` 的 `epoch` 和基线 `seq` 保存到电脑。启动盘或桌面恢复失败时，在电脑上独立回放下一轮。以下变量分别表示记录的启动值和基线序号加一。

```powershell
py -3 -B tools/tb710fu_pl382_evidence.py decode --cdc .\trial.jsonl --epoch $epoch --seq $next
```

- `candidate` 是指定启动与轮次的候选。另有同轮日志可传 `--prepare` 核对准备时间。冲突、短尾、丢帧和无记录均单列。孤立扩展保留在 `unpaired`，不参与本轮归因。退出码 0 仅表示 decode 找到候选或匹配记录。
- 板端起止快照沿用 [PL381 的 before 和 after](PL381_EVIDENCE.md)，替换工具名即可。两端点都有时可执行 `recover --out .\trial --cdc .\trial.jsonl`。同一启动、相邻序号、准备时间和请求均须一致。恢复端点的 `journal_ufs` 来自同轮内核日志。若终态、UFS 或域快照与 CDC 冲突，回放拒绝合并。未恢复时只需 before。独立电池组不接 CDC，不轮询，不在屏灭后写盘。
- 仅当既有 USB 消费线程继续运行时，主机才能收齐数据。64 KiB 丢旧环可能满，非阻塞锁可能丢帧，串口也可能断开。若停在故障 MMIO 内而未到达阶段 8，只能报告最后收到的阶段，不推断首错、看门狗复位或掉电。

## 协议与判读

新行以 `PL382 R=` 或 `PL382 U=` 开头，以 ` end=382` 和 LF 结束。数值均为定宽小写十六进制，高位在先，默认 32 位。公共头依次为 epoch64、seq、prepare64、前一条 PL381 行的 FNV-1a/32 校验（剔除首尾换行）。扩展自身在结束标志前附 8 位十六进制 FNV-1a/32，覆盖从 P 到最后一个数据字符，防传输损坏，不鉴权。基础行与扩展一次追加，最长 447 + 361 = 808 字节。无额外 MMIO、动态分配、轮询或落盘。

| 阶段 | 扩展与长度（含 LF） | 载荷顺序 |
| --- | --- | --- |
| 4 | R，361 字节 | wake、irq_bits、window_ticks64、dispatch64、inline_at64、reset_at64、calls，接 APSS、ADSP、CXSD、DDR、AOSD 五组 valid、count64、ticks64 |
| 5、6、7、8 | U，201 字节 | stage、undo、mode、park、unpark、hcs、parked、gated、step、lane、reg、value、expected、mask、exits、state |

`returned` 只展示已匹配的阶段 4。无效域的 count 和 ticks 显示 null，有效零驻留保留 0。时基 19.2 MHz。dispatch 是调用前时间。IRQ 位、软件判断、内联返回、复位向量、域驻留和整机功耗分别核对。仅一条阶段 4 记录无法证明设备已正常恢复。

`ufs` 按收到顺序列出恢复快照。park、unpark 为带符号结果。first_failure 为本轮第一条失败检查，重试成功后仍保留。step=0 仅表示没有记录首错。lane 0 为主机控制器，1 至 8 按 UniPro、RX0、RX1、TX0、ICE、AXI、AGGRE_AXI、AHB 排列。reg 为页内偏移。value、expected、mask 是现场值、期望与适用掩码。末次 hcs 不覆盖首错。exits 是已下发的 EXIT 次数。state 低两字节记录已完成的门控与恢复分支，其余位为累计步骤及异常标志。实测最终是否回退、是否恢复，需结合 undo、parked、gated 和最终返回码确认。

## 依据与离线验证

沿用本项目 [PL381 的日志协议](../tools/tb710fu_pl381_evidence.py)、板端 [CDC 丢旧环](../package/Tb710fuUsbCdc/CdcKernelTap.c) 及 [一加的首次返回分段思路](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/kernel/patches/xnu-12377.121.6/local/arm64-record-a-sleep-in-the-PMIC.patch)。[GT13 的 26C91 参数](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/dd73ff5d4f12fef738b4fe76d2b16618c1d16229/source/foxshuoInstaller/build_foxshuo_project_26c91.py#L36-L50) 和[底座睡眠循环](https://github.com/VoidDel/XiaoxinPad-Pro-GT13-macOS/blob/083d8be2f7db25c3c8e4c4638b223227857bd993/kernel/patches/xnu-12377.121.6/local/arm64-the-system-sleep-as-suspend-to-idle.patch#L681-L691) 用于区分进入与返回证据。其他板子的持久化地址未经本机验证，本工具不访问。

离线运行 `python3 -B tests/test_tb710fu_pl382_evidence.py`。测试用 C++17 编译真实头文件，单字节回放，覆盖最大宽度、旧日志、符号位、损坏帧、异常中断与同轮冲突。离线结果不代表平板恢复验收。
