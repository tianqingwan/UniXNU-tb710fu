# PL382 UFS 恢复与首错记录

PL381 的开盖 E3 记录在普通返回后进入阶段 8，`undo & 4` 说明存储恢复报错。仅凭该位无法区分分支、参考时钟、链路或主机控制。PL382 要验证哪一步先失败，并排除把自动门控的暂时停钟误算成故障。保留原 UFS 0 / 1 / 2 档、默认 2 档、原时钟范围、入口回退和恢复失败锁止。未验证新版本的实机恢复或耗电。

## 代码路径与保护

- [Tb710fuSleepLpm.cpp](../package/Tb710fuSleepLpm.cpp) 的 `ufsPark` 复用现有 HCI/GCC 映射和掩中断单写者。检查两组门铃、HCS、CFG1、IE、AHIT，2 档另要求原 CFG1[26] 已开，预读八组 CBCR 和三个 mux。关闭 IE、暂停自动休眠后复核队列。任何不满足条件的入口均否决本轮深态。
- Hibern8 使用 UIC ENTER / EXIT、UCCS、ARG2、对应 UHES / UHXS 和 HCS.UPMCRS 检查。每段等待上限仍为 100 ms。中断状态 `0x71884` 涵盖 UIC 错误、链路丢失、设备、UTP、控制器、总线和加密引擎错误。不清除错误位。拒绝全一读数。确认拒绝且未观测到相冲突的转换完成位时才允许 EXIT 重试，间隔 1 ms，最多发令三次。重发前复核迟到的转换事件。完成未知时不重复发出原命令。若 ENTER 已获 UCCS 成功而电源事件异常，在无错误中断时保留一次 EXIT 回退，记录不确定并锁止。未新增 DME_GET、NOP、复位、排队、动态分配或休眠锁。
- 2 档等 110 µs，关设备参考时钟并核对。每条分支仅在原来软件使能时撤销 bit 0，保留 HWCG bit 1，符号 mux 仅改低两位。提交前登记受影响项，部分写失败也能按相反顺序回退。逐项检查控制位，撤票不能证明物理停钟。SM8650 符号分支按 DELAY 等 10 µs，voted 分支关时若无 HWCG 也等 10 µs。恢复时非 HWCG 的 voted 分支等 CLK_OFF 清零或 NOC_FSM 为 2，最多 1 ms。HWCG 不要求静态 CLK_OFF 为零。
- AHB 单独检查实际运行状态，包括原来没有软件使能或已开启 HWCG 的情况。仅当本次所有时钟检查通过后才访问 HCI。最多两轮分支恢复，第一轮成功位不能为第二轮放行。参考时钟最多按原值恢复两次，失败时保留停放，不发 EXIT。EXIT 成功且 HCS 有效并满足 `HCS & 0xb == 0xb` 后解除停放。IE 和 AHIT 均逐项读回。恢复失败仍置 `undo & 4` 并锁止。没有扩大到 PHY_AUX、TCSR、GDSC 或独立电源轨。
- `park=-15` 表示 ENTER 后的门控验证失败，已尝试就地回退。其余常用失败码为 `-1` 未发命令、`-2` 完成或结果不确定、`-3` UIC 拒绝、`-4` 缺电源事件、`-5` 电源状态异常、`-6` 最终 HCS 异常、`-7` 分支恢复失败、`-8` 参考时钟或控制恢复失败。结合首错、`parked`、`gated`、`undo`、`poison` 及同轮终态解读。

## 同轮八个 uint32_t

`step lane reg value expected mask exits state`。前六个字段只在首个失败观察点写一次，后两个持续更新。首错后成功重试也保留首错，最终判定以同轮恢复结果为准。每次 PM 准备重置。lane 为 0 时 reg 是 HCI 偏移，1 至 8 是 GCC UFS 页内偏移。precheck 没有寄存器。value 为原始观测，expected 和 mask 是期望位值与比较范围，mask 为 0 时仅拒绝全一。分支运行另接受 NOC_FSM 为 2。exits 为实际 EXIT 发令数，范围 0 到 3。

| lane | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| 分支 | UniPro | RX0 | RX1 | TX0 | ICE | AXI | 聚合 AXI | AHB |
| CBCR | 068 | 02c | 0cc | 028 | 074 | 018 | 0e4 | 024 |

| step | 按编号递增的含义 |
|---|---|
| 0–5 | none, precheck, queue, hcs_before, save, disable |
| 6–11 | ucrdy, stale_is, uccs, uic_result, hibernate_done, upmcrs |
| 12–17 | refclk_off, gate_mux, gate_cbcr, restore_cbcr, restore_mux, branch_ready |
| 18–23 | ahb_ready, refclk_on, restore_ahit, restore_ie, hcs_after, fatal_is |

state 是本轮累计观察记录，不能作为本次重试的放行依据。

| 位 | 按位号递增的含义 |
|---|---|
| 0–7 | lane 1–8 已读回撤去软件使能 |
| 8–15 | lane 1–8 恢复分支检查已通过，AHB 另看位 20 |
| 16–19 | enter_sent, entered, refclk_off, gated |
| 20–23 | ahb_ready, refclk_restored, exit_done, controls_restored |
| 24–27 | hcs_after_ok, uncertain, rollback, retry |
| 28–31 | hwcg_seen, fsm_on, fatal, 保留 |

## 依据和复核

核对 [SM8650 时钟定义](https://github.com/torvalds/linux/blob/master/drivers/clk/qcom/gcc-sm8650.c)、[Qualcomm 分支等待](https://github.com/torvalds/linux/blob/master/drivers/clk/qcom/clk-branch.c)、[UFSHCI 中断位](https://github.com/torvalds/linux/blob/master/include/ufs/ufshci.h) 与本机上游代码。参考 [GT13 上游时钟恢复](https://github.com/PickaxeHit/zhiyu-macos/blob/a5f9f42/third_party/sm8750/drivers/soc/ufs/UfsSleepClocks.h) 和 [一加 UFS](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/drivers/soc/ufs/UfsSleepClocks.h) 的分支分类、状态记录与逆序回退。驱动可调度阶段的队列排空、SCSI NOP、链路复位不适用于本阶段。运行时 AHIT 调优也不在本次范围内。

```sh
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_pl382_ufs.py -v
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_pl379_ufs.py -v
LPM_SANITIZE=1 python3 -B tests/test_tb710fu_lpm377.py -v
```

主机合成 MMIO 只能验证控制流和诊断。后续实机要在同一启动和序号内核对首次失败与最终恢复，包括根盘实际可读性、触控和显示。独立判定 APSS、DDR、CXSD 驻留与电池耗电。
