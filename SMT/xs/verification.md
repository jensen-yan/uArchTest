# 对照固定提交重编的 XS-GEM5

**固定源码重编后，829 个测试点和一次额外的 Commit 审计全部复现。** [11 张表](verification.json)共 5,494 行数据，逐张与旧表字节一致。6 份输入清单除二进制摘要和标识是否为原二进制的字段外，内容相同。

这次复核同时覆盖了三种现象。对侧轻载时，[ROB 窗口](README.md) 从固定 72 预留改为 72/64 动态预留，主线程在 N=280 的相邻 LD 同驻从 0/191 上升到 191/191。对侧长期占满窗口时，[恢复线程](../xs_recovery/README.md) 在 N=66 处的第二条 LD 插入中位数从 +6 延至 +125 拍。[LSQ 实验](../xs_lsq/README.md)里，32 项 SQ 在只占 29 项时就能通过上游停供推迟第二条冷读。说明同一预留策略对持续吞吐、间歇恢复以及计时拐点的影响，需要分别测量。

原始数据用现有预编译文件生成，构建提交未知。复核时将 XS-GEM5 提交 `75a728493db9849fbc2efb26d82d9e2a7af7c9b0` 的源码单独导出编译，Git tree 为 `987a577fb15b91371c117e08f3b65d2ab04cb245`。两份可执行文件都自报 `DEVELOP-FOR-22.1`，单凭版本号无法区分。

| 模拟器 | 自报编译时间 | 可执行文件 SHA-256 |
|---|---|---|
| 原始 | 2026-12-08 15:45:15 | `c27eb8ce58ac446b5fc1cc18654aa92f1a4a994deace79d508e1a49876394360` |
| 固定提交复核 | 2026-12-15 13:26:39 | `500999f5b308dc819d9e2c54c4a1148f5df4bbe98fda9dfbd44b5d96f0726699` |

## 覆盖范围

| 组别 | 运行点 | 对照内容 |
|---|---:|---|
| ROB 主表 | 490 | 单线程容量参照、半切、固定预留、动态预留、禁用 donor、宽度干预、交换线程、双压力 |
| ROB 附加 | 62 | 扩大统计窗口 16 点、保持总圈数并延长预热 16 点、60 ns 延迟 30 点 |
| 恢复 | 96 | 4 种预留 × 4 种间歇 × 3 种工作块间距 × 2 个线程编号，共 2,304 个事件 |
| LSQ | 181 | LQ 与 SQ 配额、固定距离、跨行、对侧空队列和交换线程，共 1,448 个事件 |

[verify.py](verify.py) 从旧清单读取 ROB 各组最终扫描的 N，避免因新计时值改变加密扫描范围。脚本重解析每一批日志，核对重解析前后的表格，然后对照旧版全部 11 张 CSV，含两组逐拍审计。所有计数、相对拍数、镜像摘要和行序均在比较范围内。[核对清单](verification.json)报告每张表的行数、列数、差异行数、变化字段计数和两份文件 SHA-256。字节有差异时保留新表并返回非零状态，需结合对应逐点记录判断是否影响机制结论。

## 两版模拟器还有哪些差异

[逐点核对](trace-check.json)覆盖 830 组已保留的调试日志。按点名排序、分别解压求摘要后，两版的每一组都相同。ROB 和恢复实验保留 ROB 轨迹，额外的 Commit 审计只覆盖指定时间段，LSQ 只保留重建队列和停顿用的日志行。这项比较没有覆盖所有模块的逐拍内部状态。

同时核对每次运行 `stats.txt` 中以 `system.cpu.` 开头的同名统计项，4,757,539 项数值文本完全相同。[有变化的 195 项](trace-differences.csv)都集中在 93 次 LSQ 运行中。重编后，51 次 LQ 实验的 `dcache.mshrinsert` 各增 1，`dcache.wayPreHitTimes` 和 `dcache.totalWayPreSuccesses` 各减 1。42 次 SQ 实验只有 `dcache.mshrinsert` 变化，其中 39 次增 1，3 次增 2。重编版还多出 `fetch.splitLineJoins` 和 `fetch.splitPageJoins`，每次均为 0，没有缺失的旧统计项。

这几项 DCache 计数的差异没有改变前述入队、退休和访存重叠结果。原始构建来源未知，这次没有定位计数变化的原因。

## 复跑

从仓库根目录执行。`GEM5_ROOT` 应指向含该提交对象的 Git 仓库。SE 脚本和头文件始终通过 `git archive 75a728493db9849fbc2efb26d82d9e2a7af7c9b0 configs include` 取得。请将 `binary` 指向从同一提交构建后单独保留的带调试日志的 RISCV 可执行文件。可加 `--expect` 校验已知二进制 SHA-256。文件摘要足以标识参与运行的二进制，构建来源还需查构建记录。脚本本身不编译模拟器。

```bash
export GEM5_ROOT="$HOME/workspace/GEM5_6"
binary="$PWD/SMT/runs/vanilla-75a7284.opt"
out="$(mktemp -d)/fixed"
python3 -B SMT/xs/verify.py --plan
python3 -B SMT/xs/verify.py --out "$out" --binary "$binary" --cpus 136,176
python3 -B SMT/xs/verify.py --out "$out" --binary "$binary" --cpus 136,176 --recheck
```

按实际负载选择空闲的物理核，每个 CPU 编号启动一个低优先级工作进程。第一次运行已经包括一次日志重解析。最后一行用于事后再次独立复核，要求原来的可执行文件、输出目录和日志都还在原位置，不再运行模拟器。运行依赖 Linux `taskset`、`nice`、Python 3、Matplotlib、Git、tar 和 `riscv64-linux-gnu-` 工具链，原始输出约 2 GiB。

如另外保留了原始构建的全量运行目录，将其路径赋给 `original`，就可以额外运行 [compare_traces.py](compare_traces.py)。两侧都支持 `verify.py` 的输出布局，也支持原始分批运行布局。调试轨迹不同、同名统计项有变化或旧统计项缺失时，脚本写完报告后返回非零状态。本次两版对比因上述 DCache 计数差异返回 1。

```bash
python3 -B SMT/xs/compare_traces.py "$original" "$out" \
  --out "$out/trace-check.json" --differences "$out/trace-differences.csv"
```

`raw/` 下按批保存 ROB 原始输出。`data/{rob,long,matched,fastmem}/` 是合并后的 ROB 数据和清单。`data/{recovery,lsq}/` 同时保存对应原始输出和表格。恢复和 LSQ 的清单中 `same_binary_as_xs` 始终以仓库中最初的 `xs/data/manifest.json` 为参照。脚本检查了重编二进制摘要、配置和 guest 源码摘要、编译器标识、所有扫描点与 guest 的 `.text` 和 `.data` 镜像摘要。相同结果只能说明这些 SE 探针在给定的构建和模拟配置上可复现。
