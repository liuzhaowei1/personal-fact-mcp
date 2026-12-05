---
name: parquet-compaction-job
description: 凌晨 02:30 合并流式写入产生的 5MB 小文件为 256MB 按 (tenant_id, event_ts) 排序的 Parquet 块。
type: reference
---

# 夜间 Apache Iceberg / Parquet 小文件合并作业

## 调度与参数
- 每日 02:30 UTC 对 2 小时前的分区执行合并，目标块大小 256MB，按 `(tenant_id, event_ts)` 排序。
- 将 90 天回溯查询的 Trino 计划阶段耗时从 18 秒压至 1.4 秒。
- 下游新鲜度告警监控见 [[warehouse-sla-monitoring]]。
