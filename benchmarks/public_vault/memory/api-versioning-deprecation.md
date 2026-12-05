---
name: api-versioning-deprecation
description: 新增可选字段免升大版本；下线旧字段必须至少提前 90 天返回 Deprecation 与 Sunset 响应头。
type: reference
---

# 接口版本兼容与弃用下线策略

## 规则
- 纯增量可选字段无需升级大版本号。
- 任何字段删除或语义破坏性变更，必须至少提前 **90 天**在响应中挂出 `Deprecation` 与 `Sunset` HTTP 头，并通知调用方迁移。
