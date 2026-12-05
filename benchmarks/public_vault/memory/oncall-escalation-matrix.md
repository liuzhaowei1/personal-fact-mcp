---
name: oncall-escalation-matrix
description: 定义 SEV-1（5 分钟认领、10 分钟拉桥）与 SEV-2（15 分钟认领）的值班告警升级矩阵。
type: reference
---

# 值班响应与故障升级矩阵

## 响应时限（SLA）
- **SEV-1（影响客户可用性）**：主值班 **5 分钟**内认领告警，**10 分钟**内拉通应急语音桥，每 30 分钟同步一次进展。
- **SEV-2（非核心链路降级）**：**15 分钟**内认领，恢复后 48 小时内按 [[incident-postmortem-guide]] 输出复盘。
