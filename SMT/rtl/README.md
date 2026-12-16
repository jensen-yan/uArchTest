# 双线程 ROB 准入的独立 RTL 验证

[Admission.sv](Admission.sv) 实现未压缩 ROB 的两窗口容量判断和冲突选择，可直接在 SMT 目录执行 `make rtl`。只需 Verilator、C++ 编译器、make 和 gzip。本次用 Verilator 5.052，测试程序为 [test.cc](test.cc)。没有修改 XiangShan RTL，也没有做综合、布局布线或时序评估。

## 能化简到什么程度

[XS-GEM5 的 borrowingLimit](../docs/xs-model.md) 给 T0 留出的上限是 `C - max(r1, u1)`。这里 `u` 是插入前已有占用，`r` 是每线程保留量，`n` 是请求的窗口大小。以两线程为限，T0 的非空申请通过需要同时满足

```text
en0 && n0 != 0
u0 + n0 <= C - r1
u0 + u1 + n0 <= C
```

T1 对称。第一项包含异常、清空等外部允许条件。固定预留只需要常数门限，动态预留需要上游提供当前有效的 r。处于借出状态时，另一线程可能已经用过新上限。切回原预留只阻止继续增长，不能撤销已入队指令。模块要求 `0 ≤ r ≤ C`、总占用不超过 C、单路申请至多 5 项，以及 `0 ≤ a ≤ n`。实例 C=352，默认计数宽度 9 位，加法显式扩位。

两边单独都能过时，先选优先线程，再判断它实际写入的 a 项加另一边的申请 n 是否放得下。例子取自 192/192 第一次分叉。245+100 已用，余 7，两边各申请 5。两边都能单独进，先放行 5 后另一边必须等。若第一路有 3 条被 squash，只写 2，第二路也能进，轮转位不翻转。无 squash 时直接比较两路申请之和即可。只在实际二次检查失败且采用轮转决胜时更新外部指针。

模式 0 使用外部原评分比较结果，1 为 RR，2 为占用少者优先，3 比较 `used >> 4`，4 仅原评分相同才轮转。2、3 同分时也轮转。模式选择用于测试，各候选可在实例化时接常量。模块输出的是放行掩码，双放行时不重排指令，不生成 ROB 地址。`prefer1` 和 `equal_score` 是外部输入，重放原评分时未在模块里实现 IQ、LSQ 或停顿计分。

## 验证覆盖

- [60 组实测轨迹](data/summary.csv) 包含预热和空闲拍，共 4,423,740 次调用。两路都通过 323,865 次，只有一路通过 426,077 次，发生二检失败 103,544 次。每次放行掩码、二检失败和相邻调用间轮转位均与记录吻合。每组末尾的下一位没有后续观测，只与软件参考比对。16 组在旧网格有相同输入，去掉新增日志后其余 ROB 日志 SHA-256 全部匹配。
- 这批流没有被 squash 的窗口。另以独立串行参考模型检查 22,493,160 组完整窗口，穷举合法占用、0–5 两路请求、两种优先顺序、64/72 的四种预留组合和 176/176。另测一百万组余量 0–10、带 squash、上下游门控与五种策略的确定性伪随机输入。没有做形式证明。
- [向量](data/vectors.bin.gz) 按表格顺序每组 73,729 条，每条小端 `<HH14B`。前两项为占用，随后依次是两路 n、a、en、r，turn、prefer1、equal_score、mode、grant、retry。上游 donor、评分和阶段使能来自轨迹，不能用它验证这些状态的生成逻辑。

按[构建说明](../docs/xs-build.md)加 `--through admit` 生成第 5 版，在 SMT 下复跑。相对于 phase 仅增加[调试输出](admit.patch)。

```sh
python3 -B xs_local/run_local.py --out runs/admit --binary runs/rebuild/admit-75a7284.opt \
  --modes orig,rr,local,bucket,tie --policies fixed,borrow,half --cycles 65536 \
  --pairs a192-b192,a154-b154,a188-b188,a194-b192 -j5
python3 -B rtl/extract.py runs/admit runs/new-vectors
cmp runs/new-vectors/vectors.bin.gz rtl/data/vectors.bin.gz
make rtl
```

[提取脚本](extract.py)会在同级 `local-grid` 存在时核对相同配置的旧轨迹。重新生成时 gzip 实现可能不同，可比较解压后的字节。固定预留 176/176 使用相同的借用框架。

## 移到香山时还缺什么

本地 `~/workspace/xs-env/XiangShan` 的 `b2e4568f67a326e07df4b8f6857c975fee27f4d8`，XSCache 为 `a041f0750e8aa2a831298977e3fac3fbdde7c93b`。`src/main/scala/xiangshan/Parameters.scala:82–84,115–117` 默认 RenameWidth 和 CommitWidth 为 8，RobSize 为 160，RabSize 为 352。Configs 可能覆盖，未对具体配置 elaboration。**不要把模型 ROB 的 352 项直接套到这份 RTL。**

`backend/rob/Rob.scala:127–145,186–212,870–875` 看到的是一组 enqPtr/deqPtr，按 valid 且 firstUop 计数，指针距离产生有效占用。allowEnqueue 和 allowEnqueueForDispatch 是寄存信号，用已有占用加 dispatchNum，分别留一拍、两拍 RenameWidth 余量。最终还受 RAB、VtypeBuffer 和异常条件约束。若直接寄存本模块结果，在途授权尚未反映进占用时可能重复发出信用。需计入所有已授权未落地的项，并对取消和释放只记一次。

模型两路可各进 5，本模块也允许合计 10。实际若只有 8 个写口，哪怕空位充足也要解决合计超宽、能否拆窗口和两路反馈。静态分区可用两套指针和各自回滚，动态共享还需解决空洞回收、按线程退休和 squash 后地址复用。上述成本都没有包含在本次比较器测试中。
