---
name: turn-level-eval-methodology
description: 区分按时召回（first_needed_turn..latest_useful_turn）、严格/宽容精确率与单组件消融置信区间的学术评测口径。
type: reference
---

# 论文级逐轮评测与 Bootstrap 置信区间方法

## 核心指标口径
- **逐轮按时召回（Timely Recall）**：必需文档必须在 `[first_needed_turn, latest_useful_turn]` 窗口内送达才记命中，杜绝最后一轮补召回掩盖延迟问题。
- **严格零相关静默率**：仅在 `essential` 与 `acceptable` 均为空的严格零相关轮次统计。
- **统计显著性**：按会话成对 Bootstrap（`B=2,000`）报告单组件消融的 95% 置信区间。
- 关联设计：[[wikilink-graph-expansion]]。
