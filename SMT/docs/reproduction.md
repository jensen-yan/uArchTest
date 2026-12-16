# 实验复核与历史仿真索引

[回到总览](../README.md)

## 如何复核

在仓库的 `SMT/` 目录执行。`make audit` 无需 PMU，会核对主实验整批覆盖并重新生成 CSV 到临时目录逐字节比较。`make offline` 还会编译检查 x86 循环、运行各专项的离线检查和 Verilator 重放。需要 Python 3.12、GNU 工具链、Verilator 5 和 gzip，绘图另用 matplotlib。`make smoke` 会占用本机逻辑核并采集 AMD 原始 PMU 事件。正式跑之前请先读[测量、绑核和样本筛选](method.md)。仿真使用 RISC-V SE 合成程序，[构建与基线复核](xs-build.md)记录了二进制、配置及差异，不能代表完整系统或 SPEC 收益。

```sh
make audit
make offline
make plots
# 在兼容的 Zen 4 主机上采新数据
make smoke
```

主实验的[原始记录](../data/raw)含被拒样本，[汇总表](../data/summary)和[绘图程序](../scripts/plot.py)可独立重放。下列命令复跑到新的 runs 子目录。原机 socket 1 的核号需按新机器拓扑调整。专项程序见[总览](../README.md)中的专题链接。

```sh
make all
for spec in 'coarse 4' 'rob 8' 'controls 8' 'dispatch 12' 'throughput 12' \
            'limits 8' 'pressure 6' 'schedulers 6' 'rob_tail 8' 'contention 12' 'dense 8'; do
    set -- $spec
    plan=$1
    repeats=$2
    runner=scripts/run.py
    set --
    case "$plan" in
        rob_tail) set -- --socket 1 --cores 144-159 ;;
        contention) set -- --socket 1 --cores 160-175 ;;
        dense) runner=scripts/dense.py; set -- --socket 1 --cores 144-159 ;;
    esac
    python3 "$runner" "$plan" --repeats "$repeats" --warm-ms 56 --min-ghz 3.2 \
        --output "runs/new-$plan" "$@" || exit 1
    python3 scripts/audit.py "runs/new-$plan" --check-binary || exit 1
done
```

## 历史附录 · XS-GEM5 策略实验

以下是独立的 RISC-V 模型对照，供查阅旧结果。它们不参与 Zen 4、Zen 5 的硬件判断。

[源码分析](xs-model.md)按 `75a7284` 定位。对 SMT2，T0 最多能用 `C − max(T1 实占, T1 预留)`。T1 空闲时，预留 176、72、64 分别让 T0 用到 176、280、288。对侧已经用到 100 时，后两种都只能用到 252。修改 Fetch 的 RoundRobin 开关不会同时改变 Decode、Rename、IEW 或 ROB 的选择。

**一、预留越少，稳定运行的一路可能更快，另一线程回来时可能等更久。** [双冷链校准](../xs/README.md)直接跟踪两条 LD 在 ROB 内共存的时间。N=192 时，半切、固定 72、动态 72/64 分别耗时 697、368、366 拍。N=280 时则是 734、690、402 拍。后者恰好把第二条读放在额外 8 项能覆盖的范围里。[更接近默认 SMT 配置的复测](../xs_combined/README.md)也能看到这道边界。

![持续工作量和恢复代价](../data/figures/xs_tradeoff.png)

[工作量对照](../xs_policy/README.md)中，262,144 拍内 weight 和 rng 搭配，半切完成 11,235 个 weight 样本，固定 72 完成 12,365，动态完成 12,372。配成 walk 时，固定 72 相比半切让 weight 多做约 14%，walk 少走约 11%。[恢复测试](../xs_recovery/README.md)中 N=66，第二条 LD 进入 ROB 的中位延迟从固定 72 的 6 拍变为动态的 125 拍。[预留扫描](../xs_reserve/README.md)覆盖 41,472 个恢复事件。N=72 时将预留从 72 改为 76，长间断从 95/192 降至 13/192，但部分 hash 组合仍损失约两成。另见[起始尚有空位的 265 个例外](../xs_free/README.md)。

**二、决定上限和决定最后几个空位给谁，是两个问题。** [算术对照](../xs_fairness/README.md)里总 IPC 相同也能出现 60/40 或 40/60。正常大小的 ROB 剩 7 项，两路各要 5 时，先后次序会决定下一条独立读能否及时进窗。[192/192 压力测试](../xs_arb/README.md)改用纯轮转慢约 31%，[只改第一次选择](../xs_phase/README.md)也能维持到 786,432 拍。[间隔扰动](../xs_jitter/README.md)下仍有明显退化。比较本地占用或每 16 项分档也做过对照，[密集扫描](../xs_local/README.md)已找到约 19% 的损失。上述修改仅作用于真正的 ROB 余量冲突。

**三、准入比较器可以单独验证。** [独立 SystemVerilog 模块](../rtl/README.md)把双线程准入化成总量和每线程门限两组比较，并对照 60 组仿真逐拍检查。尚缺写口、压缩、分配和回滚实现。对 [LQ、SQ](../xs_lsq/README.md) 还必须检查上游 Rename 的信用与停顿，实际峰值有时达不到配置上限。
