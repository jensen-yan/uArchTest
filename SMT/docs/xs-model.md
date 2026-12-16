# XS-GEM5 的 SMT2 如何分配资源

**最值得先验证的是 ROB 的两部分收益。** 默认 352 项 ROB，若对侧占用很少，固定给它留 72 项就能让本线程用到 280 项。再识别对侧的停顿、临时把预留降到 64 项，本线程最多再拿到 8 项。对比静态半切的 176 项，前一步放宽了 104 项，后一步只放宽了 8 项。这是容量差，性能收益要分别测量。

本文按 2026-12-14 的 `OpenXiangShan/GEM5` 提交 `75a728493db9849fbc2efb26d82d9e2a7af7c9b0` 静态审查。默认讨论 `configs/example/smt_idealkmhv3.py` 的普通双线程、两个上下文都活跃、没有命令行覆盖的配置。下文的 Zen 5 数字只用来标识同事截图中的待验证命题。截图没有原始代码、曲线或统计口径，不能用它校准 Zen 4，也不能由 XS 的行为推断 AMD 的内部电路。

源码行号固定在上述提交。下文省略的 C++ 路径前缀为 `src/cpu/o3/`，预测器目录为 `src/cpu/pred/btb/`。可在本地保持当前分支不变，直接复查任一段。

```bash
repo="$HOME/workspace/GEM5_review"
rev=75a728493db9849fbc2efb26d82d9e2a7af7c9b0
git -C "$repo" show "$rev:src/cpu/o3/rob.cc" | nl -ba | sed -n '360,439p'
```

## 先核对实际配置

入口先建双线程系统，应用 `idealkmhv3.py` 的通用参数，再覆盖共享队列、双路前端和按 TID 切分的预测器。最后 `Simulation.run_vanilla` 还会执行 `root.apply_config(options.param)`。复跑时要保存二进制来源、脚本版本、完整参数和 `config.ini`，特别留意 C++ 中的条件启用、回退和警告。

| 截图提出的问题 | 普通 XS SMT2 的代码行为 | 怎样理解测量 |
|---|---|---|
| 平局是否总能对半分 | 预测和取指选目标有轮转指针，后续多处同分先选 T0 | 两线程同拍均可前进时，首选次数和指令吞吐占比可以不同 |
| Rename / Dispatch 是否固定 4+4 | Decode、Rename、直接派发均为每线程最多 5，允许 5+5 | 另一路空闲时单路仍最多 5，满载时还要过资源检查 |
| ROB、SQ 是否硬切 | ROB、LQ、SQ 均按对侧占用和预留限制分配 | 要扫对侧占用和停顿类型，单个饱和点无法区分策略 |
| PRF、IQ、LQ 是否都有 70%–90% 上限 | PRF 和各 IQ 默认动态竞争，对侧低占用时 LQ 上限为总量的 55% 或 60% | 物理总量、可分配余量和指令数口径不同 |
| Scheduler 是否最老优先 | 每个发射端口在自己的就绪候选中优先选派发较早的指令 | 不同端口、寄存器冲突及重放都可能改变实际执行次序 |
| 前端是否双路，RAS 和 ITLB 如何共享 | 最多双线程预测和取目标，PairTAGE 关闭，RAS 分线程，L1 ITB 默认单核一个、48 项 | 取目标、解码和地址翻译要分别测 |
| 执行端口和 PAUSE | 普通 SMT 中，同类操作可访问同一组发射队列，配额逻辑没有 x86 PAUSE 专用条件 | 低需求循环、连续停顿、上下文停止应分别测试 |

配置出处见 `configs/example/smt_idealkmhv3.py:14–137`、`configs/example/idealkmhv3.py:30–135`、`configs/common/xiangshan.py:499–539,971–990,1053–1123,1185–1230,1284–1307` 和 `configs/common/Simulation.py:818–870`。

单线程脚本也会改变其他条件。其 ROB 默认 160 个 hybrid 压缩项，每组上限 8，SMT 默认 352 个未压缩项，每组 1。SMT 下即使脚本填了 `numRABEntries=352`，Rename 构造时仍给 RAB 传入零容量，Decode fusion compaction 也不生效。研究配额时优先在同一 SMT 配置内变更一个参数，单线程脚本适合另作整机参照。见 `rename.cc:70–75,676–683`、`decode.cc:84–103`。

[资源共享总表](matrix.md#资源共享)中的 IQ 按默认策略归类。`configs/common/xiangshan.py:1284–1307` 将 `--smt-iq-policy` 默认设为 Dynamic，三类预留默认均为零。`issue_queue.cc:1420–1451` 仅在选择 Watermark 时按 TID 查预留，普通模式仍受每个 IQ 的总量、入队端口和重放队列限制。PRF 的 Dynamic 默认值见 `BaseO3CPU.py:435` 和 `free_list.cc:168–206`。

缓存和翻译按同核两线程能否竞争条目归类。Classic 缓存见 `configs/example/idealkmhv3.py:137–189`、`configs/common/CacheConfig.py:245–342`，ITB、DTB 和可选 STB 见 `src/arch/riscv/RiscvMMU.py:51–65`。L1D 的 16 个 MSHR 共用，`src/mem/cache/mshr_queue.hh:237–257` 中的分类区分需求请求和指令预取，未按线程分配。MSHR 只跟踪缓存未命中等在途请求，不能覆盖 AMD 表中 Memory Request Buffers 可能包含的所有结构。SBuffer 也只用于对比写合并和占用限制。

## ROB、LQ、SQ 的借用究竟增加多少

假设 T0 申请资源，T1 是可能让出预留的线程，称为 donor。设队列总量为 `C`，两线程已用量为 `u0`、`u1`。当前 SMT2 的 `DynamicBorrowing` 等价于下面的分配边界，交换线程编号后仍成立。

```text
r1     = donor1 ? min(base, donorQuota) : base
limit0 = max(0, C - max(u1, r1))
free0  = max(0, limit0 - u0)
```

| 资源 | 总量 C | 对侧常规预留 | 对侧 donor 预留 | 触发时装载的保持拍数 | 对侧低占用时 T0 上限，常规 → donor | 两路均分参照 |
|---|---:|---:|---:|---:|---:|---:|
| ROB | 352 | 72 | 64 | 8 | 280 → 288 | 176 |
| LQ | 120 | 54 | 48 | 1 | 66 → 72 | 60 |
| SQ | 64 | 29 | 26 | 8 | 35 → 38 | 32 |

表中上限取 `u1 ≤ donorQuota`。以 ROB 为例，T1 占 68 项时，改变 donor 状态只能让 T0 的上限从 280 到 284。T1 占 100 项时，两种状态的上限同为 252。两线程都压满窗口时，完全可能看到约 176+176。只测这个点，很容易把动态竞争误判为硬切。

假设 T0 已用 288 项，T1 恢复供给，预留回到 72。T0 超过新上限，后续分配会暂停，已进 ROB 的指令保留。T1 最多先用 64 项，直到 T0 提交或清空若干项才有更多位置。逻辑还会遍历所有配置的线程，即使 T1 没有在跑，也不能直接推定 T0 获得全部 352 项。见 `rob.cc:298–318,343–439,722–735`、`lsq.cc:2665–2745,2846–2904`。

**什么会触发 donor？** IEW 对每线程的 ROB、LQ、SQ 队头分别分类。`smtCanDonateRobHeadroom` 使用排除表，排除 `NoStall`、ROB/寄存器满、派发带宽、就绪未发射和若干恢复原因等。其余原因默认允许，包括 `InstNotReady`、`ScalarLongExecute` 和 `LoadL1Bound`。空转、执行长依赖链和发生访存 miss 应分开测试，不能统一标成“对侧空闲”。见 `comm.hh:440–516`、`iew.cc:1655–1668,3091–3146,3198–3292`。

- **ROB** 在 Commit 端先收 Rename 送来的指令。如果本线程的输入缓冲非空，立即清零保持计数。缓冲为空时，前一拍 IEW 的三个队头只要有一个满足条件，就重新装载 8，否则每拍减一。更新后大于零才是 donor。见 `commit.cc:535,2586–2627`、`BaseO3CPU.py:221`。
- **LQ 和 SQ** 在 IEW 接收本拍新输入前，分别只看上一拍自己的队头，独立更新计数。默认 `lsqBorrowDonorSkipRenameGate=True`，即忽略已有 Rename 输入。传 `--lsq-borrow-donor-enable-rename-gate` 才启用这个门控。保持值 1 表示未继续触发的下一拍就清零。见 `configs/example/idealkmhv3.py:88–94`、`iew.cc:545,2792–2848`。

**为什么拐点可能早于表里的上限？** ROB 按最多 5 条的窗口先检查一次，再按获选顺序重新检查。剩 4 个位置时，一个 5 条窗口就可能停住。IEW 允许 Rename 继续供给的门槛更保守，LQ 和 SQ 各自的可用量都要达到 `5 + 各自上拍出队数`，连后续算术指令也会受影响。已经在 IEW 缓冲里的尾部仍能按单条访存需求继续派发。见 `commit.cc:2629–2632,2673–2680,2751–2760`、`iew.cc:1552–1577,1669–1693,1838–1877`、`lsq.cc:1518–1539,3094–3131`。

普通 SMT 的 `StoreQueueMultiple=1`，RARQ 96 项、RAWQ 56 项另按 Dynamic 共享。SQ 下游的 SBuffer 共 16 项，单线程最多占 15 项，新建条目还要检查全局空闲，同一线程同一缓存行可能合并。未发出条目总数大于 8 是一种驱逐条件，此外还有 flush、SQ 紧张和超时。扫 store 数时，应配对比较同一行与跨行的结果，结合 SQ 和 SBuffer 计数辨认限制来源。见 `lsq.cc:217–231,821–844,946–976,1842–1909`、`lsq_unit.cc:2592–2644`。

## 从取指到提交，谁先走

1. **预测和取目标。** BPU 从 `nextPredictTid` 开始扫描，跳过非活跃、重定向、已有待用预测或 FTQ 满的线程，指针移到最后一个选中者的下一位。FTQ 逻辑总量 64，按活跃线程数均分，两路活跃时各 32。取 I-cache 的目标另选，优先给 FetchQueue 较短的可选线程，同长按轮转顺序。每拍可尝试两个不同 TID，选中后即使请求失败也消耗一次尝试。若每拍两路都被选中，指针可能一拍转回原位。见 `decoupled_bpred.cc:186–250,270–315`、`ftq.cc:16–48`、`fetch.cc:3183–3216,3270–3311`。
2. **Fetch 送入 Decode。** 默认 `MultiPriority` 依次比较每线程的 `(LQ+SQ, IQ, ROB)` 占用，首个不同项较小者先走，全相同先 T0。默认 `BaseLine` 仍会对停顿或内存压力做 8 拍降优先级，所有候选都被降级时恢复原计数。普通降级不禁止第二路同时进入。见 `fetch.cc:727–739,1744–1842,1945–1973,2010`、`smt_sched.hh:106–164`。
3. **Decode、Rename、IEW 和 ROB 插入。** 各级独立筛选能前进的线程，按下式选择分数小者，随后可再选一路。TID 从小到大扫描，只有严格更小才替换，平局 T0 先。IEW 使用本拍计算的状态，Decode、Rename 和 Commit 默认读延迟 1 拍的 IEW 状态，Fetch 默认延迟 2 拍。各级的首选线程可以不同。见 `comm.hh:518–578`、`decode.cc:339,796–870`、`rename.cc:284,477–481,540–607`、`iew.cc:1655–1764`、`commit.cc:535,2673–2760`、`BaseO3CPU.py:181,193,221`。

```text
score = ROB + 2 × IQ + 4 × (LQ + SQ)
      + 2^48 × 有可触发借用的队头停顿
      + 2^49 × 有内存压力原因
```

后两项可以看作两级布尔优先级，只有两项都相同才需要比较占用分数。这里的队头停顿条件没有叠加 ROB donor 的输入缓冲门控和保持计数。单改 `--smt-decode-policy RoundRobin` 只改第 2 步，后面各级的打分仍在。

此外，Fetch 给 `smtHasMemoryPressure` 传入的数量阈值是 `(120+64)×75%=138`，比较的是单线程占用。按表中默认准入边界，单线程最多占 `72+38=110`，单靠数量到不了这个阈值。内存压力仍能由队头原因触发。后面各级的打分调用不传数量阈值。见 `BaseO3CPU.py:399–402`、`fetch.cc:217–227,1753–1756`、`lsq_unit.hh:445–448,491`、`comm.hh:505–535`。

排序对吞吐有多大影响取决于资源冲突。举例说，两个线程各需 5 个整数物理寄存器，开始时正好剩 5 个，其他资源都足够。两路都通过初检，先选中的线程分配后，另一路复查失败。若还有 10 个，两路本拍都能前进。即使同拍全都派发，先处理的一路也会获得较小的 `ageCtr`。因此对称吞吐本身不能证明使用了翻转位。

**提交要和 ROB 插入分开看。** 普通 SMT 下 `enableDispatchStage=False`，直接派发每路使用 `renameWidth=5`，配置里的 `dispWidth=[8,8,8]` 不代表有效总派发宽度。提交时 `commitInsts()` 对每个活跃线程独立取至多 8 组，再把两个窗口相加。未压缩时窗口合计理论上可到 16 条，实际还要各自队头就绪。这是短时排空能力，持续吞吐还受上游 5+5 等限制。`smtCommitPolicy=RoundRobin` 对应的 `getCommittingThread()` 在这条路径没有被调用。`commitEligibleSamples` 对未压缩路径只计恰好 8 条的拍数，观察分布应看 `numCommittedDist`。见 `iew.cc:1725–1734`、`commit.cc:1380–1385,1615–1651,2082–2088,2996–3008`、`rob.cc:460–476`。

## PRF、IQ 和发射选择

**物理寄存器。** 默认整数 224、浮点 256，`smtPregPolicy=Dynamic`，各寄存器类别内共用空闲表。扣除架构映射、未释放的旧映射等，微基准能增加的写目标数会更少。`canRename` 还会把整数、浮点、向量和 RMisc 各类需求都提升到至少 5，某一类余量过低时能阻塞其他类别的指令。默认即使出现 `pregDonorCycles` 也只说明计算过该条件。切到 `DynamicBorrowing` 才会用按活跃线程均分的基数和默认 43% 的 donor 预留比例。见 `BaseO3CPU.py:435–452`、`free_list.cc:46–86,115–183`、`rename_map.hh:150–152,291–295`、`rename.cc:444–462,595–607,704–749`。

**发射队列。** 普通 SMT 的两个线程按操作类使用同一组候选 IQ。整数有 3×18 和 3×20 项，6 个端口能执行 ALU 操作，其中 2 个也支持乘法，另 1 个支持除法。访存有 3 个 load、2 个 store address、2 个 store data 队列，浮点 4×20，向量 4×16。默认按队列排序和本批操作序号选定具体 IQ，再检查入口带宽、占用和重放队列。其他 IQ 有空位时也可能报 `iqFullEvents`。见 `configs/common/FUScheduler.py:187–295`、`FuncScheduler.py:93–104`、`issue_queue.cc:1422–1449,1787–1803,2160–2208`。

IQ 默认 `Dynamic`。显式设 `--smt-iq-policy Watermark` 并给对应类别非零水位 W，单个队列才会为对侧至少留 W 项。负值、`2W > 队列大小` 或不支持的策略会逐队列警告并回退 Dynamic。比如整数 W=10 会让 18 项队列回退，20 项队列按半切工作。FP 参数也覆盖向量队列。PRF 没有同样的专用 Watermark 实现。截图中的 x86 Mask PRF 也不能直接对应到这个 RISC-V 模型的向量寄存器。见 `issue_queue.cc:510–532,1436–1449`、`configs/example/smt_idealkmhv3.py:39–47`。

**最老优先的范围。** 默认 `ageCtr = 派发周期 × 10 + 本拍跨线程派发位置`。就绪队列按 `(ageCtr, seqNum)` 排序，默认 `BaseSelector` 从队首开始按端口选择。端口忙、寄存器读写端口优先级和重放都可能改变实际发射顺序。要验证年龄效果，需让两线程指令在同一个候选队列中同时就绪并争用同一端口，改变谁先进入队列，再观察获胜者。见 `iew.cc:1581–1593,1725–1734,1893`、`issue_queue.cc:49–55,227–232,294–300,1236–1271,2510–2531,2574–2595`。

**SpMT 改了多个变量。** `--enable-spmt` 同时切换 ROB、PRF、LSQ 及其附属队列，SBuffer 每线程最多 8 项，容量驱逐条件变成每线程未发出数大于 3。调度器按全局 IQ 下标的奇偶分线程，同时整数 IQ 变为 6×16、浮点 IQ 变为 4×18、load 队列变为 4 个。以默认 SMT 与 SpMT 直接对跑，只能报告整套配置差异。见 `configs/common/FUScheduler.py:303–413`、`configs/common/xiangshan.py:506–512`、`issue_queue.cc:1793–1799`、`lsq.cc:821–825,1863–1899,2811–2844`。

## 前端还有哪些边界

`enableTwoFetch=False` 和 PairTAGE 的 `enableTwoTaken=False` 与双线程预测和取目标的两个独立开关并存。Classic I-cache 配了 4 个 tag 读口，预测器按理想双读建模。aBTB、MicroTAGE、MBTB、TAGE、ITTAGE、MGSC 打开 `smtTidPartitioned`，uBTB 设为 64 项后分两半。仅凭分区开关不能断言所有辅助状态都隔离。`BTBRAS` 为每线程分别建 16 项栈和 32 项在途栈。见 `configs/example/smt_idealkmhv3.py:52–105`、`btb_ubtb.hh:280–289`、`src/cpu/pred/BranchPredictor.py:1028–1037`、`ras.cc:38–67,103–111`。

两个线程通过同一 `cpu->mmu` 进行取指翻译，默认有一个 48 项 L1 ITB。Trace 默认走 functional 翻译，可用 `--trace-timing-ptw` 改为 timing。检查点模式默认走 timing。即使使用 timing，M 态或 Bare 也可能绕过地址翻译。测 ITLB 之前应确认翻译已启用并实际观察到 ITB 访问和 miss。见 `fetch.cc:892`、`src/arch/riscv/RiscvMMU.py:51–55`、`src/arch/riscv/RiscvTLB.py:69–74`、`configs/common/Options.py:307,732–741`、`configs/common/xiangshan.py:533–539`、`src/arch/generic/mmu.cc:111–119`、`src/arch/riscv/tlb.cc:2783`。

## 用模型验证探针和评估 RTL 取舍

先固定总量 352、其它资源配置和双线程输入，只改 ROB 预留。以下是从源码推导的实验预期，实际启动后再核对 `config.ini` 和统计。

| 普通 SMT 的附加参数 | 低占用对侧下本线程上限 | 适合回答的问题 |
|---|---:|---|
| `--smt-rob-base-entry 176 --smt-rob-donor-entry 176` | 176 | 固定半切准入能否被探针识别 |
| `--smt-rob-donor-entry 72` | 280 | 放宽固定边界能得到多少收益 |
| 默认 | 280 或 288 | 停顿原因和保持计数额外带来多少收益 |
| `--smt-rob-base-entry 0 --smt-rob-donor-entry 0` | 352 | 只保留整核总量限制时能走多远 |

这些参数只改变准入边界，仍会计算状态和仲裁分数。不要直接把 `smtROBPolicy=Dynamic` 当作总量相同的全共享对照。该分支给每线程设上限 352，`canAllocate` 缺少 DynamicBorrowing 的总量检查，插入时另有总量断言。见 `rob.cc:171–194,420–439,523–539`。

对探针而言，先用长延迟操作阻塞队头，增加不写普通目的寄存器的填充指令，再观察第二条独立长延迟操作能否重叠。对侧分别维持低占用、制造停顿、填满窗口，并交换 TID。若 176 与 280 两档都几乎不移动，先排查填充指令是否占 ROB、两次访问是否真能并行、是否先耗尽 PRF 或 IQ。若粗粒度对照能区分，再在 280 附近逐项扫，检查对侧确实进入 donor 且占用低于 72。跨 ISA 比较曲线随参数变化的方向和拐点移动量，保留各自的指令计数口径。

联查 `ROBFull`、`smtRestEntryWhileROBFull`、`ROBBorrowingStateChange`、`smtStateHoldCycle` 和 `smtROBEntriesWhileStateChange`。ROB 初检失败会采样总剩余项，第二路复查失败也增加 `ROBFull`，却没有同样的剩余项采样。donor 切换次数也不能说明实际用到了第 281–288 项。若要直接确认，需对齐同一拍的对侧状态、两路线程占用和实际分配结果。见 `commit.cc:352–363,2693–2709,2751–2760`、`rob.cc:394–410`。

再看 `threadsDecodedPerCycle`、`threadsRenamedPerCycle`、`dispatchThreadsPerCycle` 及 `iqFullEvents`、`lsqFullEvents`，排查供给和入口限制。PRF 要同时看 `fullRegistersEvents` 和 `perThreadPregFullEvents`，后者只计全局有余量但本线程受限的情形，默认 Dynamic 下为零。Rename 第二路复查失败时只回传 `RegFull`，这两个计数都不会在该处增加。见 `decode.cc:911`、`rename.cc:136–153,485–500,595–603`、`free_list.cc:185–210`、`iew.cc:226–243,1838–1877`。

**给 RTL 的建议。** 先分开估算容量管理和跨级调度的代价。对 T0 的单次 n 项申请，边界可以化简成 `u0+n ≤ C-r1` 与 `u0+u1+n ≤ C` 两个比较。两路同时申请时，还需要检查合计请求量，仅在两路单独都可行但合计放不下时才需要二选一。可以先试固定预留加冲突时轮转，再单独加入停顿触发的 8 项弹性，记录吞吐、较慢线程的减速和恢复等待。共享 ROB 的物理组织、双路写入、按线程回收和 squash 仍需单独设计。代码里的分配公式不能直接回答时序、面积或进展保证问题。
