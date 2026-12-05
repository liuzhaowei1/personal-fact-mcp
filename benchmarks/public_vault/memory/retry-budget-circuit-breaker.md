---
name: retry-budget-circuit-breaker
description: 通过令牌桶重试预算（上限 15% QPS）和 gRPC 截止时间透传，防止微服务扇出引发级联重试风暴。
type: reference
---

# 自适应重试预算与熔断保护

## 核心机制
- 每个上游连接池将重试流量限制在稳态 QPS 的 15% 以内；超出额度立即抛出 `RetryBudgetExceeded` 熔断，严禁无界重试放大故障。
- 跨跳 RPC 必须透传 `grpc_deadline_ms`，一旦调用方预算耗尽，下游立即取消在途任务。
- 协同组件：[[shard-leader-election]] 与 [[http2-goaway-drain]]。

## 调优经验
- 务必设置 `minRetryConcurrency = 10`，保证低流量灰度实例在单次抖动时仍可正常重试恢复。
