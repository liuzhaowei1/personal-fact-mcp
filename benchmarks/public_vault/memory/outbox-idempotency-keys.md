---
name: outbox-idempotency-keys
description: 同一 ACID 事务落盘业务表与发件箱，消费端利用 72 小时唯一索引幂等键拒绝重复投递。
type: reference
---

# 事务发件箱与消费端幂等键去重

## 核心设计
- 业务状态变更与 Outbox 事件表必须在同一个数据库 ACID 事务中原子提交，避免先写库后发 MQ 丢失事件。
- 下游消费端将 `idempotency_key` 存入带唯一索引的去重表并保留 72 小时，安全拦截至少一次投递产生的重复消息。
- 关联上下游：[[ledger-shard-rebalance]] 与 [[kafka-consumer-lag-triage]]。
