# PL385 跨轮 RPMh 与物理驻留审查

## 现场结论

同一台 TB710FU，开盖、外接供电、RTC 15 秒、UFS 2、RPMh 1。两轮默认模式都请求 E3，来宾各原路返回一次，均无复位路径证据。两轮 APSS 驻留明显，CXSD、DDR、AOSD 在板端窗口和更长的 PM 窗口均未见增量。ADSP 驻留未知。睡眠准备时间、APSS 驻留和电池功耗应分开判读。

| 现场 | APSS 驻留 | CXSD / DDR / AOSD 次数增量 | 睡眠表 | 恢复限制 |
|---|---:|---|---|---|
| PL383 default | 84,417,209 ticks，4.397 秒 | 0 / 0 / 0 | 3 项模板 | 内置触控失效 |
| PL384 default | 88,963,720 ticks，4.634 秒 | 0 / 0 / 0 | 3 项模板 | 用户确认恢复 |
| PL384 wifi | 0 ticks | 0 / 0 / 0 | Wi-Fi 否决，未装载 | WFI 40 次，Wi-Fi 失联 |

默认两轮的 SLEEP 字均为 `0x40000000`。WAKE 来源都是模板，ACTIVE 命中数为零。表内数据和冻结的正常请求如下，十六进制值来自两轮原始账本。

| 资源 | WAKE 模板 | CPU 停放前 | USB 早期请求 |
|---|---|---|---|
| MC0 | 63fd4ff5 | 627e49f9 | 600cc253 |
| SH0 | 63e80fa0 | 627109c4 | 无记录 |
| ACV | 40000000 | 60000000 | 60000001 |

- CPU 停放、恢复批次分别为 PL383 的 1592、1593 和 PL384 的 3208、3209，均有 `irq_idle`。两轮 `normal_delta=7`，三项均与 CPU 正常请求有差异，另有 USB 两项差异。模板差异值得复核，无法单凭差异判定写错、执行过或造成阻塞。
- `shared_mask=weak_mask=5` 对应 MC0、ACV 的 USB 历史请求 17、16，回执只有 `delay`，随后可见 CPU 正常和停放请求。账本记录每个来源的末次请求，不能直接计算硬件合并结果。
- 计划外 USB 的 `xo.lvl=3`、`CN0=0x60000001`、`SN2=0x60710528` 位置最值得核对。三者来自 13–15 号早期请求，冻结的 pre 没有更晚的同址来源。ADSP 的 lcx.lvl、lmx.lvl 之后有 handoff 0。两轮 `cdc=2` 是自动策略，无法据此确定实际保留了 USB 会话。[策略分支](../package/Tb710fuInput/Tb710fuInputProbe.cpp)还会检查主机枚举。应优先取得同版、相同配置下 USB 会话实际状态和外电对照，保留唤醒与救援通路。没有安全依据直接清票或扩大撤票。
- 两轮 cmd-db 都为 142 条、16 个解析告警、9 个名称未解析的账本行。保留原始地址和告警，避免推断未知电源轨。VRM 仅汇总未覆盖行数，详细请求参见 [PL384 单轮工具](./PL384_RPMH.md)。
- Wi-Fi 轮 `veto=20 fault=4 park=-5 restore=-5`，`armed=n=at=votes=att=0`，CPU 正常、停放、恢复仍有更新。这一轮不能作为启用端点休眠后物理驻留的对照。

## 离线复核

按采集顺序给出每轮含密封 before.json 和 after.json 的目录。只读本地文件，输出 JSON 到标准输出。下例变量指向相应的取证父目录。

```sh
python3 -B tools/tb710fu_pl385_rpmh.py "$PL383/default" "$PL384/default"
python3 -B tools/tb710fu_pl385_rpmh.py "$PL383/default" "$PL384/default" "$PL384/wifi"
python3 -B tests/test_tb710fu_pl385_rpmh.py
PL385_CAPTURE_ROOT="$DEV" python3 -B tests/test_tb710fu_pl385_rpmh.py
```

`DEV` 为本机 05_Dev 目录。未指定时，跳过现场回放。退出码 0 表示各轮均可纳入对比，1 表示包含已核验的 Wi-Fi 否决，2 表示有证据不足或矛盾。任何非零结果都应检查具体轮次。离线通过仅说明证据可比较，无法验收触控、无线或整机功耗。

## 判读边界

[工具](../tools/tb710fu_pl385_rpmh.py)复用 PL381 密封端点与 PM 核对、PL384 账本边界和 VCD 复算。拒绝重复、错序、跨启动拼接和缺终值。只在同一启动内检查票号顺序。跨启动按来宾路径、票档、UFS 档、计时、Wi-Fi 模式、CDC 策略、外电及完整计划分组。每轮保留内核 UUID，跨版本重复现象仅供定位。分组中的 `indices` 从 0 开始，对应命令行目录顺序。

- `domains.masked` 取自 [Journal](../package/Tb710fuSleepLpm.cpp)，与同轮 lpm_cycle 核对 APSS、ADSP。另用 PM 起止样本复算 `domains.pm`。缺有效位保留 null。内部窗口的次数和时长不得超过外部窗口。仅外部变化时单列，避免当成 E3 驻留。
- `plan[].normal` 列出各来源的 pre 字和回执。BCM 需求比较忽略 COMMIT 位，保留 VALID 位。相同 WAKE 数值来自 ACTIVE 和模板时分组隔离。`common_normal_mismatch` 列出组内每轮都存在的来源差异。
- `outside_arc_bcm` 显示表外请求、后续同址来源以及 post 是否变化。`common_usb_candidates` 是各轮在 pre 有效或非零、未见更晚同址来源的 USB 地址及名称交集，未解析的名称排除在交集之外。保留候选不代表仍有物理需求。固件、其他驱动和中间写入可能不在账本中。
- [测试](../tests/test_tb710fu_pl385_rpmh.py)覆盖重复、密封损坏、ACTIVE 与模板分离、无效及矛盾计数、只有较长窗口发生变化、物理域正增量、Wi-Fi 否决与相矛盾的派发、票号和工作线程世代。
