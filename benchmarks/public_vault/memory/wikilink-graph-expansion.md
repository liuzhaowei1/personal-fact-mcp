---
name: wikilink-graph-expansion
description: 基于 Markdown 裸 wikilink 的确定性 1-hop 图谱扩展，配合轮次 TTL 过期与短换题隔离。
type: reference
---

# 1-hop Wikilink 图谱扩展与种子衰减

## 运行规则
- `precise` 与 `panoramic` 两种模式均严格执行 **1-hop** 邻接扩展（仅增益系数 `gamma` 与字符预算不同）。
- 会话种子记录来源轮次，连续静默超过 `seed_ttl_turns = 2` 轮自动失效；遇到强触发新主题短问时主动清空旧种子影响，防止跨题误拉邻居。
- 关联文档：[[hybrid-retrieval-fusion]] 与 [[turn-level-eval-methodology]]。
