# 同为 10 宽，双路借用能否超过 5+5？

[实验提交](https://github.com/OpenXiangShan/GEM5/commit/f9b50f108478876651bd4c6010c1b0c3f53e7ec0) 在[共享 8 宽](../xs_shared8/)上增加互斥的 `--smt-shared-10`。两路都有需求时各保留 5 个位置，一路用不满时另一路可以借。比较范围从 FetchQueue 出口到直接 Dispatch，未扩大 IQ 到执行单元的 issue 或 Commit。单路宽度变化还会影响缓冲和预检，因此对照反映整套配置的效果。

[本地短测](smoke.csv)确认三个阶段均能出现 5+5、8+2、2+8、10+0、0+10。[SPEC06 SMT 0.3c A+A](https://github.com/OpenXiangShan/GEM5/actions/runs/49713957726) 以同版固定 5+5 为基线。短测只验证行为，不用于估分。
