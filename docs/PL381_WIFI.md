# PL381 · WCN7850 休眠与恢复

本版保留 PCIe0 根端口、地址转换、SMMU 映射、WLAN_EN 和蓝牙共享供电。实验范围是 WCN7850 端点停机及恢复。没有关闭根端口 PHY，也没有切换共用电压轨。主机回放不能证明本机达到 CX 断电、自刷新或更低的整机功耗。

## 运行模式

- `kern.tb710fu_wifi_sleep_mode=0` 是默认模式。暂时关网卡，等待工作线程，唤醒后按用户开关恢复。
- `1` 保持关联，维持既有低频处理。
- `2` 只预约下一次 Wi-Fi 系统睡眠通知，保留原有 0 或 1。未注册完成、正在处理通知或上次发生严重故障时拒绝预约。预约按包含睡眠时间的连续时钟计时，有效期 60 秒。时钟无效、回退或已到期时不执行端点试验，继续采用原有 0 或 1。两个只读结果中预约模式与 armed 均按相同有效期判定。可随时在待机前写 0 或 1 撤销未消费的预约。该接口不发出睡眠命令。设备恢复和取证条件未验证前，保持默认模式。
- `kern.tb710fu_wifi_sleep_status` 只读。状态不包含网络名称、地址、密钥或寄存器地址。通知线程只改变代号和等待，端点访问只在已有 Wi-Fi 工作线程上执行。2 秒通知等待上限到期会留下 timeout 代号，使本轮准入失败。它不强制打断 Linux 的内部等待。

## 单次端点流程

1. 按用户原有电源状态记录恢复频点，阻止停放状态下的发送、扫描与关联。网卡关断须由运行时确认票已实际应用，核对 TX 队列和 `ATH12K_HW_STATE_OFF`，防止将 ath12k 的跳过返回当作执行成功。
2. 验证 WCN7850 hw2.0、HIF、MHI、IRQ、MSI、BAR、SMMU SID 和页表等前提。调用原生 `ath12k_core_suspend`。单独停 IPCR 子设备再执行 `ath12k_core_suspend_late`。保留 MHI 设备绑定，检查停机结果。
3. 仅在端点停机确认后通过真实配置空间关闭 PCI Bus Master，使写入的高半部 W1C 位保持零，检查命令字和 Transactions Pending。未满足条件就拒绝并按已完成阶段恢复。
4. 唤醒、取消和快速重睡均须先处理上一轮。验证保留的映射、MSI 目标、BAR 和端点状态，恢复 Bus Master 后调用 `ath12k_core_resume_early`。重新准备 IPCR，补齐接收缓冲并重新发送 QRTR HELLO。由 `ath12k_core_resume` 等待固件重启完成。shim 的等待负责驱动 `lx_pump`。通过状态回读后才恢复网卡。重新关联另行核验。
5. 无法确认端点状态或恢复失败时保留错误，不并发拆设备，不重复打开不确定的 DMA。固件恢复失败时，只有重新核对根桥链路、SMMU 与设备配置后才尝试关闭 Bus Master 并读回。掉链或读回失败时，不能推定 DMA 已停止。不可恢复的试验错误设置 fatal、退出工作线程并阻止进一步深睡，可能需要外部通道恢复设备。没有自动新建无线固件会话或强制复位共享电源。

## 如何判读

同轮的请求代号为奇数。gen 是当前通知代号，ack 仅表示 worker 已处理，timeout 保留最近一次超时的代号。armed 是单次票的目标代号，只有匹配即将到来的请求时才有效。在线通知注册由 online 表示。phase 的 0 至 5 依次为初始、进入、停放完成或拒绝、恢复中、处理结束、严重故障。ms 表示本次进入耗时。park 与 restore 分别为进入和恢复结果。msi、pending 是停放检查时的最近配置读数，须结合 steps 解读。

| steps 位值 | 通过项 |
|---:|---|
| 1 | 核心 TX 等待 |
| 2 | IPCR 暂停 |
| 4 | 已返回 suspend_late |
| 8 | MHI 上下文、CE/EXT IRQ 和 HIF 停机状态已核对 |
| 16 | Bus Master 关闭回读 |
| 32 | 端点命令字恢复回读 |
| 64 | 早期恢复成功 |
| 128 | IPCR 通道及接收队列恢复 |
| 256 | 固件重启完成等待成功 |
| 512 | 恢复后的设备状态复查 |
| 1024 | 恢复失败后已确认 Bus Master 关闭，仍按故障处理 |

成功的 mode 2 停放需要 steps=31、phase=2、park=0 且无本轮超时。唤醒后检查 request=ack、gen=request+1（32 位回绕）、timeout 与 request 不相等、phase=4、steps=1023、park=restore=fatal=0。另核对本轮 LPM 是否实际进入、首唤醒源、Wi-Fi 重连和双向传输、BT 及外设状态。取消后也可能完整恢复，不能只看 1023 就判定进入深睡。发生异常应停止进一步试验。

## 来源与复验

- [锁定的 Linux v7.0.14 ath12k 核心](https://github.com/gregkh/linux/blob/458c6079fc1d41d564c37679c8ace02cd83ee817/drivers/net/wireless/ath/ath12k/core.c#L102-L216)、[PCI](https://github.com/gregkh/linux/blob/458c6079fc1d41d564c37679c8ace02cd83ee817/drivers/net/wireless/ath/ath12k/pci.c#L1455-L1470)、[MHI](https://github.com/gregkh/linux/blob/458c6079fc1d41d564c37679c8ace02cd83ee817/drivers/net/wireless/ath/ath12k/mhi.c#L502-L514) 已在模块内，直接调用既有实现。按 [QRTR 子设备的 PM 顺序](https://github.com/gregkh/linux/blob/458c6079fc1d41d564c37679c8ace02cd83ee817/net/qrtr/mhi.c#L166-L206)补齐当前 shim 缺少的调度。
- 在[小新上游的通知代号和网卡路径](https://github.com/limingerf/UniXNU-tb710fu/blob/7103b17ddaa5dc6f8ddebaf5589e3e7b3de6bd79/package/Tb710fuWifi/Tb710fuWifiDriver.cpp#L1759-L1806)上扩展。参考[一加的工作线程串行停机、超时隔离与恢复顺序](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/drivers/soc/wifi/Sm8750Wifi/Sm8750Wifi.cpp)，不使用其板级引脚和供电表。
- 在隔离源码副本中运行 `python3 -B -m unittest discover -s tests -v -p 'test*wifi*.py'`。完整扫描测试需要 `drivers/Ath12kWifi/tools/source-lock.json` 指定的 supplicant 本地归档。端点回放另用 ASan、UBSan 编译。本组覆盖原代码入口、可撤销的预约、取消与超时、丢失 IRQ/设备状态、BME 恢复争用及失败隔离，硬件读写与 Linux 回调为模拟。
