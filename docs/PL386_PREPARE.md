# PL386 系统睡眠准备归因

[工具](../tools/tb710fu_pl386_prepare.py)复用 [PL385 计数及同轮校验](PL385_PREPARE.md)。默认只读已有文件。以下变量指向各版本的取证目录，PL385 的 pmrd.txt 和 assertions-384.txt 包含上一版本的回溯记录。

```sh
python3 -B tools/tb710fu_pl386_prepare.py "$PL384/default" "$PL384/wifi" "$PL385/default" "$PL385/wifi" --logs "$PL385" --strict
python3 -B tests/test_tb710fu_pl386_prepare.py
```

单轮已有封存的 before、after、请求和观察者记录后，可在同一启动的 Mac 上执行以下可选命令。目标必须是新目录。仅读取启动身份、事后统一日志和 pmset 历史，时间范围从请求前一秒至首次恢复采样所在秒之后两秒。保存筛选后的五份文本。命令不发起睡眠，不改电源配置、服务或回执。若读取受限或日志延迟，保留原文，在新目录重采。

```sh
python3 -B tools/tb710fu_pl386_prepare.py "$ROUND" --collect "$NEW_LOGS"
python3 -B tools/tb710fu_pl386_prepare.py "$ROUND" --logs "$NEW_LOGS" --strict
```

优先取轮次目录上级的 pmset.txt、powerd.txt、slow-acks.txt，缺主日志时可用 `--logs` 中的同名组。pmrd.txt 与 assertions*.txt 可跨轮存放。按 UTC 偏移、请求范围、相同原因、WillSleep UUID 与优先通知上限配对。分析需要可信墙钟、阶段 1 的 armed 样本和有效 priority_at。不能配对时返回 2。其他缺失见 `timing.missing`，严格模式下同样返回 2。退出 0 只表示取证可解析。回退、恢复异常和不适合对照的原因另见 `pairs[].exclusions`。

## 四轮复核

相对同轮 WillSleep 的墙钟毫秒，PMRD 只取首次 ON_STATE 至 SLEEP_STATE 切换以前的用户 CPU 断言位变化，另核对窗口内有 kPMCPUAssertion 阻止睡眠的记录。四轮均在该位解除后约 1 ms 开始切换。

| 轮次 | CPU 置位至解除 | 解除比 linger 到期晚 | apsd 释放比解除晚 | powerd 后段 ACK |
|---|---:|---:|---:|---:|
| PL384 默认 | 315–5324 | 0 | 5339 | 5328–10743 |
| PL384 Wi-Fi 2 | 322–10417 | 5085 | 3 | 10422–12144 |
| PL385 默认 | 337–5343 | 0 | 5133 | 5347–10739 |
| PL385 Wi-Fi 2 | 379–10478 | 5091 | 1 | 10481–12169 |

- 按进程号和断言 ID 配对 apsd-login。四轮只有 Released，故 created_ms 为空。日志中整秒 age 不能精确还原起点，也不能证明独占。时间接近仅支持继续核查。
- 内核响应结束减报告毫秒数估算 ACK 起点。后段候选须在状态切换附近或之后开始，并于优先通知估计范围内结束。多条候选或只有早期响应时留空。coverage 只对已知的 CPU、linger、powerd ACK 区间求并集，duplicate_coverage_ms 是重复计入量。pmset 客户端最慢摘要单列。墙钟不能与 CNTVCT 直接相减。
- [XNU 的 CPU 位](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/iokit/IOKit/pwr_mgt/IOPM.h#L322-L326)在[根域与内核断言合并](https://github.com/apple-oss-distributions/xnu/blob/ac9718fb1af618d5ce8678d0dc6e8a58f252216f/iokit/Kernel/IOPMrootDomain.cpp#L11918)。Apple 公开实现根据 [TCP 保活状态选择推送断言行为](https://github.com/apple-oss-distributions/PowerManagement/blob/d415e45501842834a280930c3eed9186544a67f0/pmconfigd/PMAssertions.c#L6797-L6826)，多种请求[共用 CPU 位](https://github.com/apple-oss-distributions/PowerManagement/blob/d415e45501842834a280930c3eed9186544a67f0/pmconfigd/PMAssertions.c#L5432-L5439)。公开源码不能证明本机哪一个进程单独阻塞睡眠。

两次默认均在第一次睡眠，两次模式 2 均在第二次，`mode_order_confounded=true`。PL384 第二轮还发生 WFI 回退和无线故障。下一次授权对照宜先在相同开机序号、供电、网络和 RTC 条件下重复默认模式，比较无线刚恢复与网络稳定后请求，另以独立启动反序交叉验证。若等待网络稳定，须从原始意图计入等待成本。只有 CPU 断言尾段、后段回执和端到端准备都缩短，且没有引入恢复故障，才支持改变可控请求时机。禁止以绕过断言或削减 RTC 安全余量换取表面节时。
