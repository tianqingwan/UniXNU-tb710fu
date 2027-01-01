# PL384 唤醒后触控恢复

PL383 的现场记录中，亮屏后约 93 秒内 `frames` 从 24034 增至 29506，但 `contacts=316` 和 `delivered=153` 均未变化。用户实划无响应。读到 SPI 帧或固件版本无法证明控制器已经开始扫描手指。

## 移植范围

- 移植 [limingerf 的 NT36532 修复 1894612](https://github.com/limingerf/UniXNU-tb710fu/commit/18946121c93463d100581099e846597802cdb289) 中的输入驱动、协议、固件分区预检、状态和配套测试。GOP 接入本机 `TbGopSleep::Cycle`，保留 PL383 的唤醒分发、合盖判断及双路显示校验。未合并整个 dev。
- [一加 TouchWake](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/f54fbf6c57a8a744725562eb211d82712d6c9869/drivers/common/touch/TouchWake.h#L68-L102) 和 [GT13 依赖的 ZhiyuTouchWake](https://github.com/PickaxeHit/zhiyu-macos/blob/a5f9f424c9ae5cdeafd4b48fdf96b5b767e65053/third_party/sm8750/drivers/board/zhiyu/touch/ZhiyuTouchWake.h#L102-L137) 用作交叉对照。未引入其他机型的 GPIO、供电或面板复位操作。
- 将 SPI 排空放在可阻塞的 WillSleep 通知里。只有双路 DCS 应答、时序引擎停下且两路帧计数均停止时，GOP 才累计一次停扫。即使随后取消睡眠也要恢复。普通黑屏和无人触摸均不触发重载。
- 背光亮起后工作线程等待 35 ms，核对轮次并处理尚未恢复的停扫。重载后要求同一事件页具有有效版本和 `0xA1..0xAF` 复位状态。失败时禁止笔命令和触点上报，2 秒后检查迟到的启动或至多补一次重载。每次重载沿用下载器原有的最多 3 次内部尝试。失败后只允许对已释放的控制器做就绪检查，等待新一轮恢复。

## 实机验收

同一启动、同一触控模式下，在睡前、亮屏后、手指实际划动后分别读取下列状态。

```sh
sysctl kern.tb710fu_sleep_scanout kern.tb710fu_standby_status kern.tb710fu_touch_status
```

1. 确认 `fw_addon=1`。单次正常停扫后看 `fw_stops`、`fw_loads`、`fw_ok` 各增加 1，`fw_cause=1`、`fw_rc=0`、`fw_reset=161..175`。多次暗唤醒可以合并处理。仅 `fw_stops` 增加表示尝试过，不能证明启动成功。
2. 实划后对比 `raw_contacts`、`contacts` 和 `delivered` 的增量，核对 `hid_failures` 没有增加，并确认窗口接受手势。没有实划时保留待验状态。重试、版本和前缀分类见 [字段说明](INPUT_TOUCH_KEYS.md#nt36532-wake-recovery)。
3. 若重复失败，停止后续睡眠试验，记录上述状态并由机主重启恢复。此处未验证实机触摸效果，也不据此推断待机功耗。

## 离线覆盖

`tests/test_tb710fu_pl384_touch.py` 运行实际恢复事务和失败分支，可用 `TB710FU_NVT_FIRMWARE` 显式指定固件。PL383 镜像中的 245760 字节固件已通过头部、DLM CRC 和下载分区检查。对应 SHA-256 为 `c44a90b10f86989d35e099d344250b7108f97361651c25fc517101c3c52bb19f`。配套运行 `scripts/check-tb710fu-input-host.py`、`test_tb710fu_standby_status.py`、`test_tb710fu_panel_edges.py` 和 `test_tb710fu_pl378_display.py`。
