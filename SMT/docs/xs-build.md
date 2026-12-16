# 如何把仿真结果落到一份可核对的源码上

先用本机已有的 RISCV `gem5.opt` 跑通 SE，再从 XS-GEM5 提交 `75a728493db9849fbc2efb26d82d9e2a7af7c9b0` 单独导出源码、重新编译，复跑最初的测量。Git tree 为 `987a577fb15b91371c117e08f3b65d2ab04cb245`。导出使用 `git archive`，没有沿用其他目录的构建缓存或未提交代码，也没有更改 XS-GEM5 工作区。**建模比较以这份提交为准。** [实现说明](xs-model.md)的行号指未打补丁的版本。

## 构建顺序

| 阶段 | 在上一步基础上的改动 | 用途 |
|---|---|---|
| `vanilla` | 原始提交 | 全部基线复核和预留扫描 |
| `arb` | [rob-admission.patch](../xs_arb/rob-admission.patch) | 同一份二进制选择原评分、仅同分轮转、所有 ROB 竞争轮转 |
| `local` | [priority.patch](../xs_local/priority.patch) | 加入 ROB 占用、粗粒度占用、停顿标志和批量轮转等对照 |
| `phase` | [first.patch](../xs_phase/first.patch) | 加入只反选第 N 次竞争，跟踪相位分叉 |
| `admit` | [admit.patch](../rtl/admit.patch) | 记录两路申请及实际放行，供独立 RTL 重放，须加 `--through admit` |

每个补丁只触及 `src/cpu/o3/commit.cc`。每次保存单独的可执行文件再做下一次增量构建。各版本源码和实际 ELF 的完整 SHA-256 见[构建清单](../data/xs/builds.json)。GCC 13.3.0，SCons 4.5.2，gold 1.16，Python 3.12.3。构建告警包括未启用 PNG、HDF5 和 backtrace。`--build-info` 在当前代码上遇到 `gem5Version` 的 AttributeError，复核使用源码树、构建日志、可执行文件摘要、实际配置和客体行为。重新编译时 ELF 含构建时间和路径，哈希可能变化。判断等价应以源码、仿真输入、观测轨迹和输出表为依据。

在 `SMT/` 下执行。`--out` 必须指向新目录。完整编译需要足够的磁盘空间。只验证补丁时，运行第一条命令即可。

```sh
python3 -B scripts/xs_build.py --repo "$HOME/workspace/GEM5_6" --out runs/patch-check --check-only
python3 -B scripts/xs_build.py --repo "$HOME/workspace/GEM5_6" --out runs/rebuild -j4
```

[复跑脚本](../scripts/xs_build.py)固定 revision，检查 tree 和每一步打补丁后的文件，保留构建日志和 `run.json`。只需原版时可加 `--through vanilla`。最初的四份二进制按同一顺序手动构建，脚本的快速路径又独立重放了四个源码阶段并核对摘要。

## 哪些结果已从源码重编核对

| 范围 | 仿真数 | 复核范围 |
|---|---:|---|
| [算术仲裁](../data/xs/fairness.json) | 10 | 3 表 57 行 |
| [应用内核短窗](../data/xs/short.json) | 36 | 2 表 99 行 |
| [应用内核长窗](../data/xs/long.json) | 16 | 2 表 44 行 |
| [ROB、恢复、LQ 和 SQ](../xs/verification.md) | 552 + 96 + 181 + 1 | 11 表 5,494 行、830 份保留的调试轨迹 |

原始二进制摘要以 `c27eb8ce` 开头，重编原版以 `500999f5` 开头。上述 18 表逐字节相同。算术测试有两个未 strip 的 ELF 带 GCC 随机临时对象名，复核程序只在内存中恢复原名，要求整个 ELF 的 SHA-256 与原文件一致。其他客体输入与配置摘要也做了核对。**全量计数没有完全一致。** 93 组 LSQ 用例的部分 DCache 统计有差异，详见[轨迹和计数器核对](../xs/verification.md)。结论只覆盖已比对的行为。

```sh
for batch in fairness short long; do
    python3 -B scripts/xs_recheck.py --batch "$batch" \
        --binary runs/rebuild/vanilla-75a7284.opt --out "runs/recheck-$batch" || exit 1
done
```

需有 `riscv64-linux-gnu-` 工具链和 `qemu-riscv64`。其余复跑入口见 [XS 复核](../xs/verification.md)、[ROB 竞争](../xs_arb/README.md)、[局部优先级](../xs_local/README.md)和[单次反选](../xs_phase/README.md)。仿真产物大，保留在 `runs/` 下供本机复查，小型数据与摘要放在各实验目录。改动仲裁的探针仅面向单 CPU、SMT2、无切核或 checkpoint 切换的 SE 实验，使用进程内独立状态。不要把探针补丁直接带入多核、切核或系统仿真。
