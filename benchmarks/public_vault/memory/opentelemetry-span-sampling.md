---
name: opentelemetry-span-sampling
description: 控制链路存储成本：报错与 >500ms 慢请求 100% 保留，健康 2xx 正常请求按 2% 概率降采样。
type: reference
---

# OpenTelemetry 尾部采样（Tail Sampling）策略

## 采样保留比例
- 全量存储正常请求成本过高；采用尾部采样策略：凡包含 HTTP 5xx、gRPC 非 OK 状态或耗时 > 500ms 的慢请求 **100% 保留**。
- 健康的 2xx 常规链路按 **2%** 概率采样留存，兼顾排障完整性与存储预算。
- 本地模拟 Collector 监听 `9120` 端口（见 [[local-port-governance]]）。
