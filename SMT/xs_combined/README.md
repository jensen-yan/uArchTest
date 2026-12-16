# 把三组探针迁移到接近 XS-GEM5 SMT 默认资源的 SE 配置

**同时允许 ROB、LQ、SQ 动态借用后，隔离实验的主要结论都保留了。** 把三个 SMT 配置函数也移进 SE 后，ROB 和热 LQ 仍能分清半切、固定预留和动态预留。热 SQ 的拐点、恢复线程偶发的长等待会随时序改变。下面记录的均为 XS-GEM5 仿真结果。

对希望简化 RTL 的人，最有用的是把两段收益分开看。N=192 时，允许超过半切就恢复了两条加载的重叠。N=280 时，固定预留 72 仍差两项，动态降低到 64 才跨过边界。换成间歇恢复的线程，同样这 8 项可能让它多等约 190 拍。要量化动态判断本身的价值，还需结合[固定预留 64 的对照](../xs/README.md)和[恢复扫描](../xs_recovery/README.md)。这些微基准没有衡量实际应用的命中频率、性能收益或 RTL 时序成本。

## 一次切一个参数

[实验脚本](matrix.py)使用[已验证的固定提交二进制](../xs/verification.md)和同一份 `75a728493db9849fbc2efb26d82d9e2a7af7c9b0` 的配置、头文件。下表每步沿用上一行设置，最后一行一次套用三个配置函数。读数是对侧轻载时，主线程每圈两条冷读平均消耗的 CPU 拍数。每点预热 24 圈后统计 96 圈。

| 组别 | 本步变化 | ROB N=192 | ROB N=280 |
|---|---|---:|---:|
| `se` | [原 ROB 探针](../xs/README.md) 的 SE 起点，动态 72/64 | 366.365 | 401.542 |
| `sq1` | `StoreQueueMultiple` 从 2 改 1 | 366.365 | 401.542 |
| `shared` | `smtLSQMode` 从 Independent 改 Shared，策略仍为 Partitioned | 366.365 | 401.542 |
| `queues` | `smtLSQPolicy` 从 Partitioned 改 DynamicBorrowing | 366.365 | 401.542 |
| `ftq` | `branchPred.smtFTQMode` 从 Independent 改 Shared，策略仍为 Partitioned | 366.365 | 401.604 |
| `rab` | `numRABEntries` 从 0 改 352 | 366.365 | 401.604 |
| `aligned` | 在 SE 系统上调用 SMT 资源、双线程前端和 TID 分区三个函数 | 361.260 | 397.146 |

[配置差异](config-delta.csv)由各组动态 72/64 的 `config.ini` 直接比较，剔除 `children` 目录、SE 进程和重定向路径。前五步各只变一个字段。七组相邻 LD 同驻都是 191/191，峰值都是 288。共享 FTQ 使 N=280 的 96 圈共多出 6 拍。`rab` 一步完全相同，源码 `src/cpu/o3/rename.cc:75` 的构造式为 `rab(params.numThreads == 1 ? params.numRABEntries : 0, renameWidth)`。这版模型的 SMT 实际关闭了 RAB，65 个点的 `rename.rabPeakOccupancy` 均为 0。

`queues` 还跑了各类对照。相比[原始 LSQ 探针](../xs_lsq/README.md)，这一组只把 ROB 的 donor 预留从 72 改为 64。对比原有隔离实验，[同名字段](comparison.csv)中 6 组 ROB、15 组 LSQ、4 组恢复的摘要，以及 120 个 LSQ 事件和 96 个恢复事件全部一致。这里的隔离条件没有掩盖三组探针在这些点上的队列行为。

## 迁移后哪些现象保留了

### ROB 的同驻边界

[ROB 表](rob.csv)中的 `overlap_pairs` 统计最终退休的相邻两条 LD 在 ROB 内是否曾同时存在。每个点有 192 条冷读和 191 对相邻关系。它不能直接说明两次访存请求实际并发。

| `aligned` 组 ROB 策略 | 峰值 | N=192 同驻对数 | N=192 拍/圈 | N=280 同驻对数 | N=280 拍/圈 |
|---|---:|---:|---:|---:|---:|
| 半切 `part352` | 176 | 0 | 686.823 | 0 | 724.125 |
| 固定 `fixed72` | 280 | 191 | 362.698 | 0 | 680.427 |
| 动态 `borrow` | 288 | 191 | 361.260 | 191 | 397.146 |

三组保持 LQ/SQ 动态借用。半切只改 `smtROBPolicy`，固定只改 ROB donor 预留。每点主线程 192 次读、L3 数据需求未命中 192 次，两线程的分支误预测各为 2 次和 0 次，IQ、LSQ 和物理寄存器满事件均为 0。N=280 时，固定和动态组的 L3 未命中延迟总和除以 ROI 时长从 0.941 升到 1.612，支持请求重叠增加的解释。

### 热 LQ 的容量与热 SQ 的提前停供

[LSQ 表](lsq.csv)和[逐圈事件](lsq-events.csv)保留了首条冷读的响应和末条冷读的发出时刻。这里的重叠要求第二次请求在第一次响应前发出。每点跑 12 圈，跳过前 4 圈。下表三列均按半切、固定、动态排列。ROB 一直用 72/64 动态预留。

| 工作块 | `queues` 重叠圈数 / 8 | `aligned` 重叠圈数 / 8 | `aligned` 队列峰值 |
|---|---|---|---|
| 65 条热 LD | 0 / 0 / 8 | 0 / 0 / 8 | 60 / 66 / 67 |
| 70 条热 LD | 0 / 0 / 8 | 0 / 0 / 8 | 60 / 66 / 72 |
| 32 条热 SD | 0 / 8 / 8 | 1 / 8 / 8 | 32 / 32 / 32 |
| 37 条热 SD | 0 / 0 / 8 | 0 / 0 / 8 | 29 / 34 / 37 |
| 39 条热 SD | 0 / 0 / 0 | 0 / 0 / 0 | 32 / 35 / 38 |

LQ 要同时容纳 N 条热读和两条冷读。N=70 时刚好达到动态上限 72。SQ 的时间拐点则受上游供给影响。`aligned` 半切 N=32 的 8 圈里，有 7 圈占到 29 项后连续 330 拍余量不足且 Rename 被挡住，第二条冷读在 +348 拍发出。第 6 圈实际占到 32 项，第二条在 +15 拍就发出，8 圈均未直接报告 SQ 满。N=37 半切时峰值反而只有 29，单靠计时或某一点的峰值很难读出分配上限。

`fixed` 同时固定 LQ/SQ donor 预留为 54 和 29。附加的 `target` 只固定受测队列，另一队列仍用 48 或 26 的动态下限。5 组摘要和 40 个事件除策略名外的每个字段都与 `fixed` 相同。这一步把 N=65、70 热读和 N=37 热写的收益缩小到受测队列本身的预留变化。

### 恢复线程的等待

[恢复表](recovery.csv)和[逐圈事件](recovery-events.csv)中，T0 在一串 `rdcycle` 之后发出两条中间隔 66 条指令的冷读。T1 持续压 ROB。计时从末条串行指令 `gate` 退休开始。每组去掉前 8 圈，统计 24 圈，相邻插入拍差达到 20 拍记为长间断。

| phase | ROB 预留 | `queues` 第二 LD 入 ROB / 块尾退休中位数 | `aligned` 第二 LD 入 ROB / 块尾退休中位数 | 长间断次数，`queues` → `aligned` |
|---:|---|---:|---:|---:|
| 16 | 固定 72 | 6 / 352 | 6 / 347 | 0 → 0 |
| 16 | 动态 72/64 | 203 / 549 | 198 / 539 | 24 → 24 |
| 36 | 固定 72 | 6 / 352 | 6 / 347 | 0 → 0 |
| 36 | 动态 72/64 | 6 / 352 | 6 / 347 | 0 → 4 |

`aligned` 动态组的 28 个长间断开始时，整核都只剩 0–4 项，且在对侧首次释放的下一拍恢复插入。phase=36 的第 11、17、22、29 圈分别在 +613、+614、+615、+601 拍才完成。这四圈表明，即使中位数一致，某些对齐关系下的长等待仍会出现。四圈来自同一段确定性仿真，不能解释成实际程序的发生概率。

## 对齐到哪一层

`aligned` 在导出的 `configs/example/se.py` 副本创建 `Root` 前调用 `configs/example/smt_idealkmhv3.py:131–133` 使用的 `setSharedLSQParams`、`setDualFrontendProbeParams` 和 `setTidPartitionedPredictorParams`。第一步内部调用 `idealkmhv3.py` 的 `setKmhV3IdealParams`。`common/xiangshan.py:971–985,1054–1123,1285–1307` 提供普通 SMT 的 ROB、LQ、SQ 和 IQ 默认参数。实测配置通过 [summarize.py](summarize.py) 校验。

- 全部组都按双线程、ROB 352 项、不压缩、双线程预测和取目标、双线程预派发、每线程 Decode/Rename 各 5、Commit 8、关闭独立 Dispatch 级运行。IQ 和物理寄存器用 Dynamic，21 个 IQ 的 watermark 均为 0，整数/浮点物理寄存器各 224/256 项。`enableTwoFetch=false`。
- `queues` 和 `aligned` 的三队列动态组中，ROB、LQ、SQ 总量分别为 352、120、64，常规 / donor 预留和保持拍数分别为 72/64 与 8 拍、54/48 与 1 拍、29/26 与 8 拍。Shared 模式下 RARQ/RAWQ 是 96/56 项，均用 Dynamic，`lsqBorrowDonorSkipRenameGate=true`。SBuffer 为 16 项，阈值 8。FTQ 和 FSQ 的容量参数均为 64，FTQ 在 `queues` 中为 Independent，在 `aligned` 中为 Shared 并按线程半切。对照组只覆盖其指定的策略和预留。
- `aligned` 还把 `iewToFetchDelay` 从 4 改为 2，启用 Decode fusion compaction、`NaiveCpt`、浮点除法流水化和 `CompositeValuePredictor`。uBTB 扩到 64 项，连同 abtb、microtage、mbtb、tage、ittage、mgsc 都启用 TID 分区，调整 TAGE 表大小与路数、训练阶段和 S3 预测。PairTAGE 保持关闭。30 个 `aligned` 点均有 2–3 个 `snapshotSquashWidth` 样本，但 `VPpredicted` 和价值预测导致的 squash 全为 0。
- 缓存采用已有 SE 的 classic 层级，上述函数打开双 L1 hit-under-block、DCache refill、SBuffer 写 bank 模型，把 DCache tag 读端口设为 100。L2 wrapper 采用双 bank、关闭 WPU、XSDRRIP、请求与响应各 2 路带宽，改变总线延迟，L3 设 4 slice。最后一步合并了多项变化，不能把时序偏移单独归因于其中某一项。

**保留的差别**包括 SE 的进程和地址翻译、100 ns SimpleMemory、8 GiB 地址空间、关闭预取器、关闭 Move Elimination 和 Constant Folding、无 GCPT 和 difftest。`--generic-rv-cpt=/dev/null` 只供参数解析器检查必填项，未进入 FS 恢复路径。FS 系统建模中 `common/xiangshan.py:706–723` 会自动启用 classic 缓存层级，这里显式传三层缓存开关。模拟器未构建 DRAMsim3，仍沿用原探针的固定延迟。SE 还保留了 `teaLastLevelCache=0`、`isDumpMisspredPC=false` 和向量关闭等设置。这里没有验证完整 FS 吞吐、真实硬件的内部算法或 RTL 可实现性。

## 复跑和检查

从仓库根运行，先选一颗空闲核替换示例中的 139。脚本在输出目录单独导出配置和头文件，不写上游 GEM5。需要 Python 3、Git、tar、Linux `taskset`/`nice` 和 `riscv64-linux-gnu-` 工具链。模拟器默认使用已复核二进制并校验 SHA-256。重建同一提交时，可用 `--binary` 和 `--expect` 显式指定新文件和可信摘要。

```bash
export GEM5_ROOT="$HOME/workspace/GEM5_6"
out="$(mktemp -d)/combined"
nice -n 15 taskset -c 139 python3 -B SMT/xs_combined/matrix.py --out "$out"
nice -n 15 taskset -c 139 python3 -B SMT/xs_combined/matrix.py --out "$out" --recheck
```

[清单](manifest.json)保存提交、配置摘要、编译器、guest 源码摘要和 65 个点名。[镜像表](images.csv)核对每个点的两个 guest 的 `.text` 和 `.data` 与隔离实验一致。原始目录含 `run.log`、`config.ini`、`stats.txt`、ROB 或 LSQ 调试日志，约 175 MiB。`--resume` 跳过已完成的模拟并重新解析，`--recheck` 只重解析并逐字节比对 8 张输出表。本次 65 点均正常退出，8 表复核通过。
