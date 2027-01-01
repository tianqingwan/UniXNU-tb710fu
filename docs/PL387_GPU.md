# PL387 A750 睡眠准入与恢复核验

PL386 的清醒态 GPU 报告显示 Adreno 750 已启动，两个代理轨的命令索引均为 7。它不能还原某一轮的停放或恢复。PL387 在原有 231 MHz 低档上增加真实的提交静默检查、每轮 HFI 事务、事后撤销和恢复验证，并将启动时两条真实请求接入 RPMh 追踪。**这一级不执行 GPU slumber，不撤除 CX/MX，不宣称物理域断电。** 低档仍对应非零带宽请求。

## 本机路径

1. [启动](../package/Tb710fuA750/Tb710fuA750Driver.cpp#L608)沿用原 DRV2 TCS0 的 CX、MX 请求和清理顺序。按 `TbRpmhGpu` 来源记录 cmd-db 地址、实际索引、IRQ 和两个命令状态。全一、未收 IRQ 或任何命令缺完成标志均不能作为成功回执。不会从这个快照推导睡前有效总票、GMU 的自主请求或其他客户端的合并电压。
2. [PM 准备](../package/Tb710fuA750/Tb710fuA750Driver.cpp#L2720)发布独立票据，保留 20 次、每次 2 ms 的等待预算。LPM 在同一 WillSleep 通知中调用 `tb710fu_a750_sleep_bind(seq)` 绑定序号。内部 epoch 还受 GPU 复位影响，不等同于 LPM 序号。绑定前若读到上轮数据和新票据交叠，读端返回 EBUSY。
3. [DCVS 工作线程](../package/Tb710fuA750/Tb710fuA750Driver.cpp#L1893)检查本轮所有权、工作线程、SMMU、复位和 GMU 健康。利用现成非阻塞围栏查询，最多五轮，在至少一次 1 ms 等待两侧确认已提交和已完成编号一致，且接受作业计数、忙计数均未推进。无法取锁、持续未完成、计数变化和全一读数都会拒绝。每次等待前后重新检查所有权，不持有提交锁睡眠。
4. 静默后只向现有 HFI 命令 30 发一次最低档请求。即使上次已在 1 档也不复用旧回执。要求交换成功、固件错误为 0、GMU/HFI 复查通过及围栏仍一致。某次 HFI 交换可能超过 PM 等待预算，线程保留原协议的有界收尾，迟到的结果无法覆盖已关闭票据。失败不在本轮重发。
5. [提交钩子](../package/Tb710fuA750/Tb710fuA750Driver.cpp#L2512)在提交锁内跟踪已接受的新作业。之后只要计数不一致，[准入函数](../package/Tb710fuA750/Tb710fuA750Driver.cpp#L2736)就会返回 0。屏蔽中断阶段只做原子读，在既有 LPM 检查点重新判定。没有强行拒收作业或中止 DMA。最后一次检查之后没有硬件提交闸门，不能据此安全断轨。逾期提交也可能发生在唤醒与 PM 释放之间，需和本轮 journal 共同判读。
6. PM 释放和实际恢复分别记录。重复通知不会重复发唤醒事务。[工作线程](../package/Tb710fuA750/Tb710fuA750Driver.cpp#L1966)先复核 epoch、SMMU、CM3、HFI、忙计数与软件队列。未决消息或中毒标记禁止报告恢复成功。正常恢复时重新建立采样基线并清除过期的忙率和渲染提示。此时允许新帧排队。硬件恢复检查失败会锁存 `fatal=1` 阻止后续深睡，正常调频仍遵循原有硬件和温控检查。恢复不额外发 HFI 探针或重建固件，健康寄存器通过不能替代实际新帧交付。
7. [状态快照](../package/Tb710fuA750/Tb710fuA750Sleep.h)由启动、PM、工作线程分别发布，读者用前后代次检查一致性，不占用硬件或提交锁。

## 只读验收

`sysctl -n kern.tb710fu_gpu_sleep_status` 只返回已采样数据。首次开机 `seq=0 epoch=0 phase=0`，此时启动代理票可能已经可用。醒后需等工作线程完成。若 EBUSY 或 phase=2，短暂等待后复读，仍未完成则记未知。若观测期间发生新睡眠，丢弃跨轮配对。

| 字段 | 解释 |
|---|---|
| `v seq epoch phase` | 格式 1。seq 与本轮 `lpm_journal` 相同。phase 0 未绑定、1 本轮持有、2 已释放待复核、3 复核通过、4 未通过 |
| `park reason late timeout` | park=1 表示低档及静默回执通过。late 为已停放后接受的作业数，末次检查内发现的活动用 1 标记。timeout=1 表示 PM 等待关闭了票据 |
| `proxy cx mx cx_addr mx_addr irq st0 st1` | 只来自启动时的 TCS0，数值十进制。7/7 只作 PL386 对照，不能当作每版固定要求 |
| `vote level bw from rc reply hdr tries us` | 本轮真实 HFI 低档回执、工作线程档位、带宽索引、起始档、交换返回值、固件错误、消息头、静默检查次数与工作线程处理微秒数。vote=0 时仅凭 rc=0 不能认定成功 |
| `fence busy` | 已提交、已完成编号，以及静默区间两次忙计数。失败时可能为部分记录 |
| `pre post resume` | 每项依次为 CM3 reset、HFI status、AO 中断和 CM3 中断原始值。按复位为 0、HFI bit0 置位且非全一、两个致命掩码均未命中判定，缺项不可解释为健康 |
| `restore fatal faults` | restore=1 只确认恢复采样通过。fatal=1 停止后续试验。faults 的位 0、1、2 为恢复时 SMMU 全局、GMU、GPU 错误，位 3、4、5 为 HFI 未决消息、HFI 队列中毒、GMU 中毒 |
| `wake_fence wake_busy wake_level` | 醒后围栏是否取到及两编号、重新采样的忙计数、工作线程当前档。该档是软件记录，不能证明固件醒后重新执行了投票 |
| `slumber rails` | 均为 0，表示未请求 slumber、未执行睡眠降轨。与实际电压是否为 0 无关 |

`reason` 数值约定为 0 无本轮停放错误，1 工作线程或故障门控，2 GMU/HFI 访问或健康异常，3 围栏不可读，4 围栏未完成，5 静默窗口有活动，6 低档投票失败，7 超时，8 晚到提交，9 票据变化或复位，10 上轮恢复未核验或缺本轮凭据，11 忙计数持续变化或全一，12 HFI 未决或协议失效。未绑定、缺证明或失败时的 0 不能单独作成功结论。

正常轮核对 `phase=3 park=1 reason=0 late=0 restore=1 fatal=0 proxy=1 vote=1 level=1 timeout=0`、非零 bw 和一致的 fence，另验同一启动会话下 E3 实际准入、RTC、UFS、显示、手指交互和新的 GPU 工作。PM 取消也会释放 GPU。仅 GPU 记录通过不能判定系统睡眠、来宾复位、共享域驻留或节电。

## 来源界限与离线验证

- [同板上游 fc91a66](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuA750/Tb710fuA750Driver.cpp#L1756)的停放后清活动、重建采样窗口及投票前检查适配到本机已有 64 位票据。保留 PL386 的超时与复位保护，未覆盖为上游的奇偶代次。
- [一加 58fbb28](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/58fbb28c3de8e10b79753f79461ecf30169f9f17/drivers/soc/gpu/Sm8750Gpu/adreno830/A830Suspend.h#L5-L26)与 [GT13 底座 a5f9f42](https://github.com/PickaxeHit/zhiyu-macos/blob/a5f9f424c9ae5cdeafd4b48fdf96b5b767e65053/third_party/sm8750/drivers-v016/soc/gpu/Sm8750Gpu/adreno830/A830Suspend.h#L5-L30)均区分作业排空、硬件停放、代理票、恢复。借鉴阶段分离和失败拒绝。A830 有独立提交闸门、PREPARE_SLUMBER、RSCC、GBIF、CX 和[完整上下电重建条件](https://github.com/PickaxeHit/zhiyu-macos/blob/a5f9f424c9ae5cdeafd4b48fdf96b5b767e65053/third_party/sm8750/drivers-v016/soc/gpu/Sm8750Gpu/adreno830/A830PowerState.cpp#L43-L56)。本板尚无等价的全链路恢复与轨所有权证明，未移植寄存器或直接清票。
- 主机回放真实休眠函数、提交钩子和 DRV2 请求，模拟 MMIO 与通知交错。不能确认实机静默窗口是否足够、HFI 实际时延、硬件节电或睡后图形可靠性。

```sh
python3 -B tests/test_tb710fu_a750.py
python3 -B tests/test_tb710fu_pl378_a750.py
python3 -B tests/test_tb710fu_pl387_a750.py
python3 -B tests/test_tb710fu_idle_stats.py
```
