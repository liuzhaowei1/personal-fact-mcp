---
name: http2-goaway-drain
description: 滚动发版期间通过 /readyz 摘流 + HTTP/2 GOAWAY 帧实现长连接零 502 优雅下线。
type: reference
---

# HTTP/2 GOAWAY 优雅下线流程

## 摘流顺序
1. 先将 `/readyz` 置为不健康并等待 10 秒让 Envoy 摘除后端端点，再进入连接排空。
2. 服务端下发带 `NO_ERROR` 的 HTTP/2 `GOAWAY` 帧，允许在途 RPC 流自然结束，同时引导新请求建立新连接。
3. C++ gRPC 服务端需配置 `GRPC_ARG_MAX_CONNECTION_AGE_MS=300000`，让扩容后的新副本均匀承接长连接。
- 关联笔记：[[retry-budget-circuit-breaker]] 与 [[cpp-allocator-arena-tuning]]。
