# 5+5 的主线基线及共享 8 宽比较

[Actions 49489701267](https://github.com/OpenXiangShan/GEM5/actions/runs/49489701267/job/152353060954) 的 `xs-dev` 提交为 `76ca58e81a5d29ded51bc9546f8ab905059829f0`。归档 `gcc12-spec06-smt-0.3c` 中 148/148 个切片正常到达指令数上限，算分覆盖全部 29 个 benchmark。用归档自带的权重重算得到 INT **29.920259**、FP **28.504863**、总体 **29.082237/GHz**，与 CI 一致。0.3c 只选取了部分 SimPoint，各 benchmark 的 coverage 见[分数表](baseline/scores.csv)。

基线在 [smt_idealkmhv3.py](https://github.com/OpenXiangShan/GEM5/blob/76ca58e81a5d29ded51bc9546f8ab905059829f0/configs/example/smt_idealkmhv3.py#L52-L66) 允许两路每拍各贡献 5 条。每个切片的 Decode、Rename 和直接 Dispatch 都出现过单拍合计 10 条。下表在各 benchmark 内先按 SimPoint 权重汇总计数，再除以加权周期数，最后对 29 个 benchmark 等权平均。

| 流水级 | 条/拍 | 无输出 | 一路有输出 | 两路有输出 | 合计 9 条 | 合计 10 条 | 合计超过 8 条 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Decode | 5.455 | 25.27% | 38.53% | 36.20% | 0.37% | 34.31% | 34.68% |
| Rename | 5.380 | 25.26% | 39.23% | 35.51% | 2.27% | 31.30% | 33.57% |
| Dispatch | 5.378 | 18.48% | 31.36% | 50.17% | 5.31% | 21.08% | 26.40% |

例如 `gamess` 的 Dispatch 有 63.49% 的周期超过 8 条，`lbm` 只有 4.41%。这个差异适合用来挑选观察对象。缩小带宽后，积压的指令可能在后续空闲拍消化，也可能继续阻塞上游。直方图看不到这些拍的顺序，无法直接预测性能变化。

## 从归档重算

在仓库根目录执行。使用本机 `gem5_data_proc` 和依赖环境，可通过 `--proc` 或 `GEM5_DATA_PROC_HOME` 指定其目录。基线验证使用的处理仓库提交为 `81d6686c5a9d838c919a3d801ffd3f4db22aad0b`，入口脚本哈希见[核查记录](baseline/audit.json)。

```bash
analysis=SMT/xs_shared8/analysis
base=/nfs/home/share/gem5_ci/performance_data/gcc12-spec06-smt-0.3c/20261215_154326_76ca58e81a_smt_idealkmhv3_run545
out=$(mktemp -d)
taskset -c 104-159 python3 -B "$analysis/compare.py" "$base" "$base" --out "$out"
```

本轮已用同一归档独立处理两次，分数、事件率、直方图差值全为零，切片表逐字节一致。只传一个路径可单独复算基线。比较真实候选时将第二个路径换成候选归档根目录，输出目录用新的空目录。

```bash
candidate=/nfs/home/share/gem5_ci/performance_data/gcc12-spec06-smt-0.3c/20261215_182530_e3596179cf_smt_idealkmhv3_run2736
out=$(mktemp -d)
taskset -c 104-159 python3 -B "$analysis/compare.py" "$base" "$candidate" --out "$out" \
    --allow-config system.cpu.smtSharedPreDispatch --allow-config system.cpu.decodeWidth \
    --allow-config system.cpu.renameWidth
```

候选默认检查三个阶段的单拍合计均不超过 8，其他带宽用 `--candidate-width` 指定。同一路径自比时按 10 检查。脚本要求两边的切片、检查点、权重、REF 和配置一致。若候选专门增加或修改了配置项，先查看输出的 `config-diff.json`，逐个用 `--allow-config system.cpu.参数名` 指定允许差异的字段。配置中 DRAM 路径不同时，比对当前可读的文件哈希，相同才自动放行。当前路径的文件无法证明历史运行时的内容。

## 如何读表

[compare.py](compare.py) 用 `gem5_data_proc/run.py -g basic --jobs 1` 加归档的 `-j cluster.json` 算分，核验指令数、周期数与第二段统计一致。后续把两路计数和直方图各桶原值交给同一套 `simpoint_cpt.compute_weighted`。每个 workload 的点权重按已选点归一化，同一 benchmark 下多个 workload 按指令数加权。分数沿用处理器的整核 IPC 和几何平均，SMT 不再乘二。

- [points.csv](baseline/points.csv) 保留每个切片的原始计数。输出中 `base/` 与 `candidate/` 各一份。`retired_t0`、`retired_t1` 是两路各自退休的指令数。仿真在任一路到达上限时结束，比较时也要看另一线程进度。
- [metrics.csv](baseline/metrics.csv) 中 `w0_pct` 至 `w10_pct` 为单拍合计 0 至 10 条的周期占比。`t0_pct`、`t1_pct`、`t2_pct` 是该级实际有输出的线程数为 0、1、2 的周期占比，不能从它们辨别具体的线程编号或推断操作系统活跃状态。`excess8_per_cycle` 统计基线超出第 8 条的平均条数，即 (9 条的拍数 + 2 × 10 条的拍数) / 周期数。
- `per_kcycle` 为每千拍两路累计事件数。基线 Dispatch 的 `iew_DispBWFull` 为 372.13，`iew_IQFull` 为 335.83，`iew_LSQFull` 为 7.51。[IEW](https://github.com/OpenXiangShan/GEM5/blob/76ca58e81a5d29ded51bc9546f8ab905059829f0/src/cpu/o3/iew.cc#L1736-L1744) 发现当前线程缓冲区有剩余指令就会报 DispBWFull，[IQFull](https://github.com/OpenXiangShan/GEM5/blob/76ca58e81a5d29ded51bc9546f8ab905059829f0/src/cpu/o3/iew.cc#L1863-L1870) 也包含调度器带宽阻塞。这些计数可能重叠。[Decode](https://github.com/OpenXiangShan/GEM5/blob/76ca58e81a5d29ded51bc9546f8ab905059829f0/src/cpu/o3/decode.cc#L796-L808) 的 not_active 包含被阻塞和没有输入两种情况。
- `score-delta.csv` 给出两边绝对分数、时间、coverage 及相对变化百分比。`metrics-delta.csv` 直接用候选减基线，百分比列的差值单位是百分点。汇总行的分数是几何平均，统计指标为各 benchmark 等权算术平均。本轮候选已完成，[查看配对结果](../README.md)和[完整复现命令](../README.md#版本与复现)。

## 共享 8 宽时两路各用了多少

只需要候选归档。脚本检查 148 个切片都采用 SMT2 直接 Dispatch，且 `smtSharedPreDispatch=true`、`decodeWidth=8`、`renameWidth=8`。它复用 [compare.py](compare.py) 的切片、配置与统计检查，读取最后一段 ROI。

```bash
out=$(mktemp -d)
taskset -c 104-159 python3 -B SMT/xs_shared8/analysis/lane_split.py "$candidate" --out "$out"
```

`smtLaneSplit::i` 的编号为 `9 × T0 + T1`，T0、T1 分别是这一拍各线程在本级输出的条数。原始向量省略零值，只记录至少有一条输出的拍。脚本把其余周期补到 `0+0`。对每级分别按 `T0 + T1` 及有输出的线程数归并，逐桶核对现有宽度和线程数直方图。这两项核对无法识别 T0 和 T1 对调或相同总宽度、相同线程数的分配互换。

`points.csv` 保存各点每级 45 个合法组合的计数，`weighted.csv` 给出 benchmark 级加权计数，`metrics.csv` 以加权总拍数为分母，包含空拍。INT、FP 及总体汇总沿用上文的 benchmark 等权口径。以下以 Dispatch 为例，Decode 和 Rename 使用相同后缀。

| 字段 | 含义 |
|---|---|
| `dispatch_4_4_pct` | 两路各 4 条的拍数占比 |
| `dispatch_8_0_pct`、`dispatch_6_2_pct` | 合并正反两种方向，`7+1` 和 `5+3` 同理 |
| `dispatch_gt4_pct`、`dispatch_gt5_pct` | 任意一路超过 4 或 5 条的拍数占比 |
| `dispatch_both_gt4_pct`、`dispatch_both_gt5_pct` | 两路同拍有输出且其中一路超过 4 或 5 条的拍数占比 |
| `dispatch_excess4_per_cycle`、`dispatch_excess5_per_cycle` | 按每路线宽 k 计算每拍 `max(T0−k, 0) + max(T1−k, 0)` 的平均值，单位为条/拍 |

例如同一拍 `6+2` 对单路 4 宽和 5 宽分别多送 2 条、1 条。缩减单路带宽后，一部分指令可能在后续周期重新分配，因此超出条数不能直接换算为 IPC 收益。

在本目录执行 `python3 -B -m unittest -v test_lane_split` 可验证稀疏桶、反向组合、空拍、异常计数、重复数据和两种直方图的核对。另已用基线 `cluster.json` 和 148 个合成切片验证提取、加权及汇总流程，独立计算的 29 个 benchmark 和总体 `4+4` 占比一致。

同一脚本也支持[共享 10 宽](../../xs_shared10/README.md)。指定 `--width 10` 时使用 `11 × T0 + T1`，每级有 66 个合法组合，满宽分成 5+5 至 10+0 六类。进度脚本可通过 `--results` 指向另一组输出。
