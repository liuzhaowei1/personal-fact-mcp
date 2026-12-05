---
name: redis-hotkey-local-cache
description: 应对单个缓存键把单分片 CPU 打满：进程内 5 秒短时 LRU 本地缓存 + singleflight 合并回源防击穿。
type: reference
---

# Redis 热Key 进程内本地缓存防击穿方案

## 架构设计
- 通过 `redis-cli --hotkeys` 或代理侧 Count-Min Sketch 识别 QPS 超过 2,000 的热点缓存键，防止单个键把单一分片 CPU 打满。
- 在应用进程内加一层 5 秒 TTL 的有界 LRU 本地缓存（上限 4,096 条），外包 `singleflight` 合并并发回源请求，彻底消除缓存失效击穿风暴。
- 仅对可变配置键开启 pub/sub 主动失效通知。
