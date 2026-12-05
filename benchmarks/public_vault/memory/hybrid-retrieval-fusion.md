---
name: hybrid-retrieval-fusion
description: 代码驱动的三通道确定性混合检索设计：精确触发词、切块 BM25、本地 CPU ONNX 语义向量与 1-hop 图谱增益。
type: reference
---

# 三通道混合检索融合架构

## 检索通道
1. 索引元数据精确触发词通道（带短泛词区分度降权）。
2. 切块级 BM25Okapi 词法通道（配合规模无关饱和归一化）。
3. 本地 CPU ONNX 稠密语义通道（`BAAI/bge-small-zh-v1.5`）。
- 关联核心设计：[[asymmetric-gating-policy]] 与 [[wikilink-graph-expansion]]。
