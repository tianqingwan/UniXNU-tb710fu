# PL387 · 补齐 APPS DRV-2 的投票来源

**可验证的问题**　GPU、Iris 和相机启动或工作时向哪些地址发过请求？哪些请求在进入本轮睡眠前或恢复后仍是账本中的末次请求？MC4、SH5 能否由本机命令目录唯一定位？这份证据只覆盖已接入的 APPS 侧直接写入者。固件、其他 DRV、远端处理器和最终合并档位仍不可见。

## 采集与解读

同一开机、同一轮 PM 前后，在原有 `rpmh_trace`、`rpmh_votes`、`rpmh_boot` 后按顺序读取只读的 `kern.tb710fu_rpmh_extra`、`kern.tb710fu_rpmh_db`，去掉前缀后保存在 PL381 密封端点的 `item.raw`。所有查询只读内存快照。保持原有 E3、RPMh 1 和复原保护。勿为了采样去唤醒视频、启动相机或修改电源档位。

```sh
python3 -B tools/tb710fu_pl387_rpmh.py /path/to/round
python3 -B tests/test_tb710fu_pl387_rpmh.py -v
LPM_SANITIZE=1 python3 -B -m unittest discover -s tests -p '*rpmh*.py'
```

[离线工具](../tools/tb710fu_pl387_rpmh.py)只读单轮目录下的 before.json、after.json。退出码 0 的 `observed` 表示至少一个新增来源有可核对的请求，已呈现的行未见本轮回执异常。每一来源的缺失单列在 `unseen_sources`。目录中各资源还要分别看 `status`，硬件是否触发睡眠表需另行验证。退出码 1 的 `incomplete` 包括旧版缺记录、采样错序、身份或边界不一致、无扩展行、计数缺口和弱证据。PL386 及更早现场可继续用旧工具。此工具不替代 PL386 的 PM、RSC 及驻留核验，也不把未观察到的来源判为无需求。

## 两份账本，共用票号

[Trace 接口](../package/Tb710fuRpmhTrace.h)保留原七个来源和原回执的编号。[账本](../package/Tb710fuRpmhLedger.h)与[只读导出](../package/Tb710fuRpmhXnu.cpp)为原来源和新来源各保留 64 行，共用递增票号、同一冻结边界和非阻塞准入。旧票号之间可能夹有新来源的票。原 `rpmh_votes` 的行数上限与 `rpmh_trace` 的来源掩码仍只涵盖旧组。旧解析器仅放宽启动快照的首个观察者名称。跨组同址对照看扩展报告的 `sources_at_pre`，它列出同址历史请求，不能当作独立硬件持票名单。

- 以来源和地址为键，只保留每阶段最新一行。扩展行沿用原十段格式，并在末尾追加 pre、post、live 对应的最后一次通过本地检查的 `票号/十六进制字`。无记录为 `-`。上次成功值与最近请求可以不同，超时和异常不会把该次请求提升为成功。两次读数间的累计增长包括恢复后到读取时的请求，不重建未保存的中间交易。
- [GPU](../package/Tb710fuA750/Tb710fuA750Driver.cpp) 的 `gpu/irq_cmd` 检查 TCS0 IRQ 和两条命令状态。0x180 是查询档位的目标，实际索引来自本机 CMD-DB。与静态档 3 的 CX=6、MX=7 的差异只作为恢复风险线索，档 1 没有装载这两条轨。
- [Iris 视频](../package/Tb710fuIris/Tb710fuIrisVideo.cpp) 的 `iris` 与 [Iris 启动探针](../package/Tb710fuIris/Tb710fuIrisPower.cpp) 的 `irisboot` 分开记录。两者 `irq_idle_cmd` 要求完成中断、槽空闲及各自已有的命令状态检查。启动探针按现有 boot-arg 条件运行。视频复用已有 `v.voted` 缓存时不会伪造新票。
- [相机](../package/Tb710fuCamera/Tb710fuCamera.cpp) 的 `camera/irq_idle` 只使用既有 IRQ 和空闲判据。ARC、BCM 和 VRM 的子地址分别记账。相机关闭专用 LDO 不能推断其他共享票已清。驱动入口拒绝、未进入实际命令写入的分支不会生成票。
- 两个静态账本分别有界。读者只在原保护内复制一份，使用堆分配的 16 KiB 文本缓冲，超长返回 EOVERFLOW。中断屏蔽期间不格式化、不申请存储、不新增轮询。容量溢出、重叠、缺回执或抢占导致丢样时均保留异常计数。

## CMD-DB 和快速通道边界

`rpmh_db` 将原 corrupt 拆为 bounds、type、alignment、aux。每个监测目标依次给出名称、解析状态、候选地址、unit、width、VCD、名称命中数与地址匹配数。别名、VRM 子地址范围重叠、非规范名字、重名、错误辅助数据等均保留未知状态。VCD 256 表示未知。旧 `?` 行不被候选名称覆盖。

`tb710fu_rpmh_fast_addr(0)` 取 MC4，参数 1 取 SH5。仅当整个目录边界与容量可靠、目标名字及反向地址唯一、类型为 BCM、单位和宽度非零且 VCD 有效时才返回地址。其他情况返回 0。它只查询已经发布的不可变内存，不访问 MMIO，也不提供寄存器读写授权。上层仍需核对 DRV2 布局、槽数与每槽命令数。TCS7 的存在、命令启用、忙闲、请求值和最终带宽是独立证据。不要把 MC4/SH5 当作 MC0/SH0 别名，也不要把 CONTROL 时间戳寄存器当作第八个槽。

## 复用与验证边界

- 上游 [limingerf fc91a66 的三档表](https://github.com/limingerf/UniXNU-tb710fu/blob/fc91a667406435977af9bc670fd3874bbd55a29f/package/Tb710fuSleepLpm.cpp#L498-L535) 用于解释静态模板。本版未改变表、撤票策略或档位。
- 借鉴一加 [58fbb28 的成功后更新缓存](https://github.com/yzddmr6/onepluspad-2pro-macos/blob/58fbb28c3de8e10b79753f79461ecf30169f9f17/kernel/patches/xnu-12377.121.6/local/arm64-vote-with-the-RPMh-and-keep-the-votes-for-a-sleep.patch#L250-L275) 和 [GT13 2e8d276 分别跟踪 MX 代理和总线请求](https://github.com/liub33960-svg/xiaoxin-gt13-tb378fc-macos/blob/2e8d27654cc15a313738062c4a6d8860d9a23080/source/extra-files/third_party/sm8750/drivers-v016/soc/dp/Sm8750Dp.cpp#L72-L81) 的方法。保留本机适配器的时序和返回值，不套用 SM8750 寄存器及其特有的代理 ABI。
- [测试](../tests/test_tb710fu_pl387_rpmh.py)提取实际账本、sysctl、相机及两条 Iris 写入路径，覆盖命令目录坏项、重复、容量、原有票号顺序、故障后的历史保留、忙槽、超时及全一值。Linux 主机通过只证明程序处理与模拟读回，尚需在机核对真实票据与 TCS7 是否被使用。
