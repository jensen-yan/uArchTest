# 从 AMD 的公开说明到可测的量

AMD 给出了相当明确的 SMT 资源分类。逆向的价值在于找出这些分类在具体指令流中如何表现，尤其是每线程能走多远、另一线程什么时候能拿走余量，以及单看吞吐会误判哪些仲裁行为。

## 核对过的原始资料

- AMD，《Software Optimization Guide for the AMD Zen4 Microarchitecture》，文档 **57647**，2023 年 4 月。[公开 PDF 镜像，第 45 页](https://www.numberworld.org/blogs/2024_8_7_zen5_avx512_teardown/57647_zen4_sog.pdf#page=45)。这份文件的封面标 1.01，正文页眉标 1.00，PDF 的 SHA-256 为 `e9f6ba2cade110c800bba94bc6f5bba457459527e0916140f671de1abdea5cc7`。
- AMD，《Software Optimization Guide for the AMD Zen5 Microarchitecture》，文档 **58455**，Rev. 1.00，2024 年 8 月。[AMD 文档入口](https://docs.amd.com/v/u/en-US/58455-Zen-5-Software-Optimization-Guide)需要加载网页应用，本次逐项核对的是[该版公开预览](https://www.scribd.com/document/830344700/58455-1-00)中的 AMD 正文。下表按这两版的印刷页码定位。
- 同事的 Zen 5 结果来自提供的单页截图，标注 EPYC 9T25、4.135 GHz。无法复核测试代码、原始样本、计数器或所用判据。本文保留其数值作比较，未在 Zen 5 实机复跑。仓库内不再分发截图和手册。

| 关注点 | Zen 4 手册 | Zen 5 手册 | 可检验的预测 |
|---|---|---|---|
| SMT 资源分类 | 第 45 页，表 4 | 第 60 页，表 10 | 两版都把 ITLB、Op Cache、Dispatch Interface 列为竞争共享，把整数和浮点调度器、两类寄存器、LQ 列为有水位上限，把 Op Queue、STQ、Retire Queue 列为静态分区 |
| 在途退休跟踪 | 第 33–34 页，§2.10.3，单线程 320、SMT 每线程 160，分发最多 6 个 macro-op/拍 | 第 42 页，§2.10.3，448、224，分发最多 8 个 macro-op/拍 | 两版都允许相邻指令的 macro-op 共用一项。预计换填充指令会移动按指令数测得的边界 |
| Load、Store | 第 39 页，最多 48 个未完成及 88 个已完成 load，64 项 STQ | 第 50 页，最多 64 个未完成 load，未给已完成 load 单设上限，104 项 STQ | 延迟 load 的地址就绪应显著改变窗口。对 store，可用地址分散度和数据依赖作对照 |
| 返回与取指翻译 | 第 20、22 页，64 项全相联 L1 ITLB，每线程 32 项 RAS | 第 24、28 页，64 项全相联 L1 ITLB，每线程 52 项 RAS | 对侧压栈与对侧占用代码页，预期对本线程造成不同影响 |
| 解码 | Zen 4 实验用 PMU 分开看 Decoder 和 Op Cache 的供给 | 第 33 页，单线程解码最多 4 条/拍，SMT 为每线程一路、两路合计最多 8 条/拍 | Zen 5 的解码管线绑定无法直接推出 Rename 或 Dispatch 每拍 4+4，更无法推出仲裁的实现 |

表里的三类策略各自限制不同。**竞争共享**允许按需使用全部资源。**水位限制**在两线程活跃时为每个线程设上限，只要未触及自身上限，仍可竞争空余项。**静态分区**在进入双线程模式后限定本线程可见的分区。静态分区可以在单个物理数组上用计数实现，实验无法辨认数组端口和布线。两版表格中的 Write Combining Buffer 都在水位列，不能用上游 STQ 的结果推断它。Zen 4 的 PDF 要按列读，原始排版中该行的 X 和 Load Queue 同列。

## Zen 4 的双预测和行边界

第 22 页给出两种 BTB 配对条件。第一条是条件分支时，两条分支的末字节可在同一条 64 B 行内。第一条是非 CALL 的直接分支时，第二条的末字节也可以在第一条的目标所在行内。目标编码空间仍会限制配对。配对支持一次预测周期预测两次取指，手册并没有据此承诺每拍退休两个 taken，也没有说明同拍服务几个 TID。

第 21、24、26–27 页分别介绍 64 B 对齐的取指地址、取指到退休的跟踪队列、传统取指和 Op Cache。传统 I-cache 路径每拍最多读 32 B，不跨 64 B 行。OC 一项最多含 9 个 macro-op，可涉及相邻两行。[按 64 B 步长平移的实测](../frontend_delivery/README.md)直接计数命中和连续命中的周期，不能把命中数等同于物理条目数。

## 三个容易混淆的口径

**窗口大小。** 截图中的 ROB 218、SQ 49 分别比 Zen 5 手册的每线程 224、整核 104 对半后的 52 少 6 和 3。仅靠截图无法知道差值来自填充方式、分配粒度、前后控制指令还是其他资源。Zen 4 的第一个慢点也有偏差。不要给各测试统一加一个修正量。

**寄存器与发射。** Zen 4 第 34 页给出 224 个整数物理寄存器，每线程最多有 38 个被架构映射或内部临时状态占用，另有独立的标志寄存器。已映射数是上界，不能用 224 减某个固定常数来校准测试。第 33 页 §2.10.1–2 说明四个整数调度器每个最多接两条，乘法能力在 ALU1。手册只承诺让等待较久的操作及时获得执行机会，没有给出跨线程全局最老优先或同龄翻转的算法。

**计数器。** [本机 Linux perf 事件快照](../data/events.txt)摘取自 Family 19h、Model 11h 上的 `LC_ALL=C perf list --details --json` 和 sysfs。具体组装方式见 [probe.c](../native/probe.c)。例如 `0x20af` 计数分发等待退休令牌的周期，`0x4843` 合并近端及远端 DRAM/IO demand fill，`0x07aa` 统计各来源派发的 op。最后一个事件可加 CMASK 和边沿条件。三者分别用于判断等待原因、冷数据来源和分发时序，不能互换。在其他家族或型号上要重新核对事件。

XS 模型的源码位置、配置和时序单列在[实现说明](xs-model.md)。相关仿真使用 RISC-V 指令，条数、分配粒度和访存延迟都与 x86 不同。

## 逐项表的补充出处

[逐项表](matrix.md)中每行的两个页码依次对应前述 Zen 4、Zen 5 版本。SMT 分类覆盖两版表中全部 18 类。竞争共享有 L1I、ITLB、Op Cache、Dispatch、L1D、DTLB、L2、L3。水位限制有整数调度器、整数寄存器、LQ、浮点寄存器、浮点调度器、Memory Request Buffers、WCB。静态分区有 Op Queue、STQ、Retire Queue。RAS 和 IBQ 的描述另见前端章节。手册给出的策略分类不等于特定水位数值或电路实现。

- [Chips and Cheese 的 Zen 4 原测](https://chipsandcheese.com/p/amds-zen-4-part-1-frontend-and-execution-engine)。参看 Branch Target Tracking、Out of Order Resources 和 AVX-512 Implementation。8 B 间隔可覆盖 3072 个目标，与 1536 项、每项可容纳两条分支相容。NOP 约 1265、整数加法约 202、Mask 约 52 都是特定指令序列的结果。本机独立 LEA、NOP 和 K 指令的布局及判据不同。
- [Chips and Cheese 的 Zen 5 移动版原测](https://chipsandcheese.com/p/amds-strix-point-zen-5-hits-mobile)，Ryzen AI 9 HX 370 的 Strix Point。参看 Branch Prediction、Instruction Fetch、Rename 和执行引擎段落。短跳转在特定布局可达两次/拍。文中观察到解码吞吐需双线程才能达到峰值。文中报告的调度器尺寸、YMM 和 ZMM 在途窗口、SMT 宽度测量只在对应范围内引用。不要把移动版向量路径和同事的 EPYC 9T25 合并。
- [AMD Hot Chips 2024 演讲](https://hc2024.hotchips.org/assets/program/conference/day2/24_HC2024.AMD.Cohen.Subramony.final.pdf)，第 4、6–10 页展示 Zen 5 预测、前端、整数执行、向量和访存结构。第 6 页列出 16K L1 BTB，第 7 页说明 SMT 每线程绑定一个解码管线，单线程解码口径按 #58455 第 33 页。第 8 页描述统一调度器的年龄矩阵和 448/224 退休项。年龄矩阵本身不能证明所有发射冲突都选全局最老。

## 香山两份源码怎样定位

XS-GEM5 用 [75a7284 的 SMT 入口](https://github.com/OpenXiangShan/GEM5/blob/75a728493db9849fbc2efb26d82d9e2a7af7c9b0/configs/example/smt_idealkmhv3.py#L48-L137)。[逐级说明](xs-model.md)列出其他符号和调用路径。缓存补查同提交的 `configs/example/idealkmhv3.py:137–150` 和 SMT 入口 118–119 行，访存 IQ 见 `configs/common/FUScheduler.py:187–295`，翻译见 `src/arch/riscv/RiscvMMU.py:51–62` 与 `RiscvTLB.py:69–74`。这些是脚本配置或类参数，非全部仿真的运行时快照。特别是 Classic 与 Ruby 路径不同。

香山 RTL 取本地 `~/workspace/xs-env/XiangShan` 的 `b2e4568f67a326e07df4b8f6857c975fee27f4d8`，只核对 Chisel 源码。未展开生成硬件，未验证 SMT 行为。这里的 RTL 与本目录的独立准入小模块无关。

| 对照项 | 同版本源码锚点 |
|---|---|
| 核心、宽度、寄存器、队列、TLB | [Parameters.scala](https://github.com/OpenXiangShan/XiangShan/blob/b2e4568f67a326e07df4b8f6857c975fee27f4d8/src/main/scala/xiangshan/Parameters.scala#L80-L242) 的 XSCoreParameters。第 789 行 StoreQueueSize 是物理项数乘以 StoreQueueMultiple，128 不能当作独立物理槽数。 |
| 前端与预测器 | [FrontendParameters.scala](https://github.com/OpenXiangShan/XiangShan/blob/b2e4568f67a326e07df4b8f6857c975fee27f4d8/src/main/scala/xiangshan/frontend/FrontendParameters.scala#L26-L42)，下级 `ftq/FtqParameters.scala:23–24`、`ibuffer/Parameters.scala:23`、`icache/Parameters.scala:29–32` 及 `bpu/{ubtb,mbtb,ras}/Parameters.scala:22–24`。 |
| 缓存覆盖 | [Configs.scala](https://github.com/OpenXiangShan/XiangShan/blob/b2e4568f67a326e07df4b8f6857c975fee27f4d8/src/main/scala/top/Configs.scala#L575-L581) 的 DefaultConfig 叠加 BaseConfig、WithNKBL1D 和 L2、末级配置。另见第 70–76、290–310 行。其他配置会覆盖相关字段。 |
| ROB 压缩 | [Rob.scala](https://github.com/OpenXiangShan/XiangShan/blob/b2e4568f67a326e07df4b8f6857c975fee27f4d8/src/main/scala/xiangshan/backend/rob/Rob.scala#L186-L212) 及第 127–145、870–875 行。入队按 valid 且 firstUop 计数，RAB 等条件也会阻塞。 |

## 双线程并行与资源划分

- [NVIDIA Vera Performance Tuning Guide，Spatial Multithreading Mode](https://docs.nvidia.com/dccpu/vera-perf-tuning-guide/vera-cpu-and-superchip.html#spatial-multithreading-mode) 描述双活时大多数管线按线程专用、每拍可并发执行，另有默认关闭的向量带宽借用模式。WFI 后可重配为单活。该条件不能套用到 AMD。
- [Chips and Cheese 的 Olympus 原测](https://chipsandcheese.com/p/nvidias-olympus-core-pushing-server) 在 Backend Execution Engine 一节报告，即使另一线程使用不同执行端口，受测执行吞吐仍降至约一半。不能据此还原每一级的端口数。
- XS-GEM5 仍按上面的 75a7284。对照 `configs/example/smt_idealkmhv3.py:25–68`、`configs/common/xiangshan.py:508–513`、`src/cpu/o3/issue_queue.cc:1793–1800`，普通 SMT 与 `--enable-spmt` 都启用双路前端。后者按 IQ 下标奇偶限制线程归属，并划分 ROB、PRF、LSQ。它还切换调度器配置，不能把性能差全归于资源均分。
- [Zen 4 计数器说明](../data/events.txt)中 `de_no_dispatch_per_slot.smt_contention` 描述因另一线程获得分发机会而损失的槽位。[宽度表](../data/summary/widths.csv)的 `smt_slots` 按周期归一。这个事件本身无法判断每拍是否绝对互斥。
- [Zen 5 双解码器外测](https://chipsandcheese.com/p/disabling-zen-5s-op-cache-and-exploring) 采用 Ryzen 9 9900X、关闭 Op Cache。4 字节 NOP 的单线程与双线程总吞吐约为 4 和 8 IPC。8 字节 NOP 每线程测得约 16 B/拍。该结果用于说明测量方法，不能代替 EPYC 的测量。
