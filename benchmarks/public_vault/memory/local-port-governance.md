---
name: local-port-governance
description: 本机开发端口唯一事实台账，起新服务前必须先查表避免冲突。
type: reference
---

# 本机开发端口分配台账

## 已登记端口
- `8795`：个人事实源 MCP Streamable HTTP 服务（仅限 `127.0.0.1`）
- `9120`：本地 Telemetry Collector 链路收集模拟服务
- `9240`：本地向量检索调试面板 UI
- `9410`：内部 OAuth 本地联调桩服务

## 约束规则
- 起任何新的本地 Web/API 服务前，必须先核对本台账并避开已占用端口。
- 若请求 `127.0.0.1` 出现 502 或 ECONNREFUSED，请对照 [[proxy-loopback-bypass]] 排查代理劫持。
