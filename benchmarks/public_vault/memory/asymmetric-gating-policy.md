---
name: asymmetric-gating-policy
description: 在零相关轮次高静默与口语改写高召回之间取得平衡的显式门控分支设计。
type: reference
---

# 非对称门控策略

## Precise 模式零触发三条显式分支
1. `zero_trig_co_verified`：词法 BM25 与稠密语义双通道共证（`s_b >= 0.14 and s_d >= 0.36`）。
2. `zero_trig_pure_dense_rescue`：可开关、可归因的高置信纯语义救回分支（`s_d >= 0.54`）。
3. `zero_trig_graph_followup`：活跃会话种子的 1-hop 邻接追问分支。
- 上层架构见 [[hybrid-retrieval-fusion]]。
