---
name: kafka-consumer-lag-triage
description: 排查下游单批处理超时触发 Kafka 消费组反复 rebalance 风暴的调优手册。
type: reference
---

# Kafka 消费积压与 Rebalance 风暴排查

## 根因与修复
- 当单批消息处理耗时超过 `max_poll_interval_ms`（默认 300s），Broker 会踢出消费者并触发全组 Stop-the-World rebalance 风暴，导致积压雪球越滚越大。
- 调优手段：将 `max_poll_records` 从 500 降至 64，分配器切换为 `CooperativeStickyAssignor`，并重点盯控 `records-lag-max`。
- 偏移量重置后防重见 [[outbox-idempotency-keys]]。
