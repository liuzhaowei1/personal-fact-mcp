---
name: warehouse-sla-monitoring
description: 跟踪核心财务与经营宽表每日 06:00 产出截止线，超时按血缘责任人自动触发 P2 告警。
type: reference
---

# 数仓产出新鲜度 SLA 告警监控

## 违约阈值
- Tier-1 核心宽表必须在当地时间 **06:00** 前完成产出，超时即算违约并向数仓值班触发 P2 告警。
- 上游 Parquet 文件布局优化见 [[parquet-compaction-job]]。
