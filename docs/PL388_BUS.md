# PL388 拔线与 MM0 试验边界

三档试验在同一内核中默认关闭。第 1 档只在既有 MC0、SH0、ACV 后增加 XO，第 2 档相对第 1 档只增加 MM0。第 3 档沿用这里的保护，另有独立的 GPU 条件。只有比较相邻两档且睡眠路径和外围条件相同时，差异才能归入该变量。

## 为何选 MM0

| 候选 | 本板记录 | 处理 |
|---|---|---|
| XO | 开机时 USB 以 3 请求 `0x300d0`，记录为 delay | 第 1 档 SLEEP 0，WAKE 3。仅识别本地请求和编程回读，不能把延时当作固件确认，也不能认定 USB 独占 XO |
| MM0 | PL387-MM 第 1 轮 camera 在 `0x50028` 的最近一次请求是票 29、`0x60080020`，irq_idle，检查记录一致 | 第 2 档唯一新增 BCM。SLEEP 使用 `0x40000000`，WAKE 从本次开机已核验的相机请求冻结，不固定票号或数据 |
| SH1 | 启动 TCS 里存在 `0x20000001`，当时槽位未启用 | 跨多个发起者，且缺少后续明确回执，不动 |
| CN0、SN2、SN0 | USB 曾写 CN0 和 SN2，UFS 也依赖相关配置或数据通路 | 不动 |
| MM1 | 相机与 Iris 均有记录 | 同址多用户，不动。MMCX、MXC 和 LDO 也不在本次总线试验中 |

SM8650 [MM0 与 MM1 的节点](https://github.com/torvalds/linux/blob/4282ca8931bb8199f569bb2bb46752b22b6b31f4/drivers/interconnect/qcom/sm8650.c#L1501-L1519)显示，MM0 对应高带宽多媒体出口。上游入口包括[相机和显示](https://github.com/torvalds/linux/blob/4282ca8931bb8199f569bb2bb46752b22b6b31f4/drivers/interconnect/qcom/sm8650.c#L716-L774)，所以需同时确认 GOP 停扫和相机静止。[CN0](https://github.com/torvalds/linux/blob/4282ca8931bb8199f569bb2bb46752b22b6b31f4/drivers/interconnect/qcom/sm8650.c#L1444-L1470)包含 UFS 与 USB 配置端点。[UFS 和 USB 数据入口](https://github.com/torvalds/linux/blob/4282ca8931bb8199f569bb2bb46752b22b6b31f4/drivers/interconnect/qcom/sm8650.c#L224-L248)以及 [SH1、SN0、SN2](https://github.com/torvalds/linux/blob/4282ca8931bb8199f569bb2bb46752b22b6b31f4/drivers/interconnect/qcom/sm8650.c#L1548-L1573)也说明不宜扩大试验范围。上述拓扑只用于筛选，实际地址和回执由本机核实。

本机 PL386 拔线记录显示 CDC 自动模式在主机会话为 0 时已独占停驻。PL387-MM 第 1 轮则因 GPU 拒绝回退 WFI。其历史 ACTIVE 记录用于查找本地写入者，不能证明 E3 已经执行或其他主机已释放。MM0 先前未启用槽中的 `0x62a7509f` 和传统宽表的默认唤醒值均不能替代实机回执。

## 拔线判定

1. [电池发布](../package/Tb710fuPower/Tb710fuBattery.cpp)复用同一次有效 GLINK 周期。外电状态、原始 USB online、充电、供电角色和输入测量必须均支持拔线。用板端 19.2 MHz 计数器发布最后合格时刻，在输入失效或不合格更新时撤销，不触发新读数。
2. [输入驱动](../package/Tb710fuInput/Tb710fuInputProbe.cpp)在当次 WillSleep 取电池快照，CDC 自动模式必须在停驻前主机会话为 0，停驻结果为 1。[CDC](../package/Tb710fuUsbCdc/CdcXnu.c)在让出 DWC3 前记录已确认脱离的 UCSI 代次。仅当工作线程确认独占停驻、没有 OTG 接管、没有新枚举且 UCSI 代次保持不变时放行。停驻本身会清空会话，故不能仅查停驻后的 0。
3. 在首次检查和屏蔽窗口复核同一通知序号、开盖缓存、未结束标记、供电读数不超过 90 秒及上述 CDC 条件。板级显示和盖状态仍由原有准入独立确认。屏蔽窗口只读取原子值与体系结构计数器，不取驱动锁，不读 DWC3，不访问电池服务。已上报的重插会使当前凭据作废。最后一次检查后或固件还未上报的物理变化无法由软件快照排除，试验期间须保持拔线。

## MM0 与并发

[相机](../package/Tb710fuCamera/Tb710fuCamera.cpp)探测、单拍和视频打开在操作硬件前申请同一份独占权。视频成功启动后移交给采集线程，直到停流、清理和退出确认完成。停止错误、未建立停机证据和活跃采集都会阻止试验。PM 只尝试一次预约，已在使用时不抢占，不等待。预约期间拒绝新采集，取消、回退和恢复用条件交换释放，不释放其他所有者。

[睡眠表生成](../package/Tb710fuLpmExperiment.h)和[回执检查](../package/Tb710fuRpmhExperiment.h)使用白名单。若地址、来源、WAKE 值或同一轮证据冲突，拒绝试验。禁止修改 ACTIVE 槽。受控回退只覆盖软件仍能执行的路径，不能保证硬件挂死后自动恢复。

[主机测试](../tests/test_tb710fu_pl388_bus.py)抽取生产判定代码并替换芯片计时和内核环境，覆盖断连后重插、枚举、停驻失败、过期、取消及相机互斥。需另以实机验证进入、恢复、延迟驻留和电池端点，主机回放不能证明硬件状态。
