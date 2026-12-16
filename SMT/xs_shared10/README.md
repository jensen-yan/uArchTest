# 同为 10 宽，双路借用能否超过 5+5？

**本轮 A+A 略有收益。** SPEC06 SMT 0.3c 总分相对固定 5+5 提高 0.295%，29 个程序中 18 个上升，11 个下降。相对共享 8 提高 2.116%。三组都完成 148 个切片。各配置只跑一次，尚不足以确定这点增益能否重复，也没有直接测量 A+B。

[三组对比页](index.html) · [按程序下载 CSV](results/three-way.csv) · [原始配对分数](results/score-delta.csv) · [配置差异](results/config-diff.json)

| 分数 / GHz | [固定 5+5](https://github.com/OpenXiangShan/GEM5/actions/runs/49489701267) | [共享 8](https://github.com/OpenXiangShan/GEM5/actions/runs/49516303739) | [共享 10](https://github.com/OpenXiangShan/GEM5/actions/runs/49713957726) | 共享 10 对 5+5 | 共享 10 对共享 8 |
|---|---:|---:|---:|---:|---:|
| 总体 | 29.0822 | 28.5634 | 29.1679 | +0.295% | +2.116% |
| INT | 29.9203 | 29.0785 | 29.9867 | +0.222% | +3.123% |
| FP | 28.5049 | 28.2053 | 28.6034 | +0.346% | +1.412% |

## 借到的带宽去了哪里

两路都有充分需求时，固定 5+5 和共享 10 都能走 5+5。假设 T0 有 8 条就绪，T1 只有 2 条，资源充足时固定方案只能走 5+2，共享 10 可以走 8+2。若 T1 排队 5 条，预留后才发现只能走 2 条，本拍不会重新处理已走完的 T0，仍可能只走 5+2。各级单独分配，上一级的 8+2 不必原样到达下一级。

| 阶段 | 固定 → 共享 10，条/拍 | 单路超过 5 | 单路超过 5 且对侧有输出 | 5+5 | 10+0 或反向 | 单路超过 5 的部分，条/拍 |
|---|---:|---:|---:|---:|---:|---:|
| Decode | 5.455 → 5.493 | 20.06% | 1.08% | 24.89% | 17.88% | 0.942 |
| Rename | 5.380 → 5.411 | 11.36% | 1.58% | 28.31% | 7.31% | 0.460 |
| Dispatch | 5.378 → 5.409 | 8.38% | 2.48% | 19.68% | 2.58% | 0.261 |

表中所有比例均取自[共享 10 的分路计数](results/lanes/metrics.csv)，分母包括空拍。先在各程序内对切片计数加权后除以加权周期，再对 29 个程序等权平均。每个阶段的每个切片都按两路组合重建了宽度和输出线程数直方图，与统计逐桶相符。

**约七成单路超过 5 的 Dispatch 拍，另一条路恰好没有输出。** 这个比例按 1 − 2.48 / 8.38 估计。每拍平均有 0.261 条位于单路第 6 条及之后，整核平均分发仅净增 0.031 条/拍。部分指令提前到这一拍，后面可能出现更多空拍。实际发满 10 条的占比从 21.08% 增至 23.69%，空拍也从 18.48% 增至 20.09%。分发统计包含可能被冲刷的指令，不能据此计算额外退休数。

| 程序 | 分数变化 | 平均 Dispatch 条/拍 | 共享 10 单路超过 5 的周期 |
|---|---:|---:|---:|
| sjeng | +1.67% | 5.589 → 5.725 | 18.83% |
| soplex | +1.57% | 3.920 → 4.033 | 10.47% |
| milc | +1.54% | 3.770 → 3.828 | 5.69% |
| gamess | +1.07% | 8.096 → 8.185 | 6.26% |
| wrf | −0.86% | 6.611 → 6.557 | 5.46% |
| libquantum | −1.76% | 6.657 → 6.516 | 11.50% |

基线 IPC 超过 8 的 11 个切片在共享 8 下全都变慢，换成共享 10 后相对固定 5+5 全部转正，整核 IPC 增幅 0.12% 至 1.54%。但恢复总宽度不保证每个程序都改善。libquantum 在共享 10 下发满 10 条的占比从 5.41% 提到 10.15%，空拍从 2.95% 增至 5.89%，两路同时输出的拍从 79.56% 降到 76.03%。这能解释为何只看满宽占比会误判，仍无法确定造成空拍的主因。[各级统计](results/candidate/metrics.csv) · [相对基线的变化](results/metrics-delta.csv)

## 配对和适用范围

[逐点检查](results/progress.csv)显示，99 个切片两路 IPC 同升，30 个同降，19 个方向不同。任一路到 20M 重置统计，到 40M 结束。50 个切片的结束触发线程改变，统计段退休总量变化绝对值的中位数为 0.107%，3 个切片超过 1%。A+A 的两路也会因为访存、重定向与竞争出现进度差。A+B 若两路需求更互补，可能有更多机会借用，但单路变快也可能挤压另一线程。需要逐路相对单跑的速度和公平性才能判断。

共同基线为 `76ca58e81a`。[实验提交](https://github.com/OpenXiangShan/GEM5/commit/f9b50f108478876651bd4c6010c1b0c3f53e7ec0) 在[共享 8](../xs_shared8/)上增加互斥的 `--smt-shared-10`。若从基线重建，依次应用[共享 8 补丁](../xs_shared8/shared8.patch)和[增量补丁](shared10.patch)。FetchQueue 出口、Decode、Rename、ROB 写入与 IEW 直接 Dispatch 可借用，IQ 到执行单元的 issue 和 Commit 保持原配置。单路宽度也影响缓冲和预检，测得的是整套配置的变化。没有把这项实验加入默认配置。

三个归档的检查点列表、权重与 REF 清单一致，DRAM 文件路径不同，复核时内容哈希相同。处理器脚本哈希一致。取第二段统计独立复算，分数与各自 CI 记录吻合。[本地短测](smoke.csv)另确认三个阶段均能出现 5+5、8+2、2+8、10+0、0+10，短测未参与计分。

## 复现

在 SMT 目录执行。前三个分析脚本依赖原始 CI 归档与 gem5_data_proc。仅更新页面和汇总 CSV 时，可直接运行 `python3 -B xs_shared10/analysis/report.py`。使用新建的临时目录以保留仓库内的已有数据。

```bash
root=/nfs/home/share/gem5_ci/performance_data/gcc12-spec06-smt-0.3c
base=$root/20261215_154326_76ca58e81a_smt_idealkmhv3_run545
candidate=$root/20261216_120411_f9b50f1084_smt_idealkmhv3_run2751
tmp=$(mktemp -d)
mkdir "$tmp/xs_shared10"
cp -r xs_shared10/analysis "$tmp/xs_shared10/"
cp -r xs_shared8 "$tmp/"
out=$tmp/xs_shared10/results
python3 -B xs_shared8/analysis/compare.py "$base" "$candidate" --candidate-width 10 \
    --allow-config system.cpu.smtSharedPreDispatch --allow-config system.cpu.decodeWidth \
    --allow-config system.cpu.renameWidth --out "$out"
python3 -B xs_shared8/analysis/lane_split.py "$candidate" --width 10 --out "$out/lanes"
python3 -B xs_shared8/analysis/progress.py --results "$out"
python3 -B "$tmp/xs_shared10/analysis/report.py"
diff -qr xs_shared10/results "$out"
cmp xs_shared10/index.html "$tmp/xs_shared10/index.html"
```
