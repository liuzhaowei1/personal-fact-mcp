---
name: cpp-allocator-arena-tuning
description: 解决 C++ RPC 网关突发流量后 RSS 降不下来与内存碎片问题：jemalloc decay 与每请求 Arena 分配。
type: reference
---

# C++ 网关内存调优（jemalloc & Protobuf Arena）

## 调优参数
- C++ 网关二进制统一链接 `jemalloc`，并设置 `MALLOC_CONF=dirty_decay_ms:5000,muzzy_decay_ms:10000`，消除突发流量后 RSS 居高不下的内存碎片问题。
- 每请求 Protobuf 对象统一分配在 `google::protobuf::Arena` 内，可将 `malloc/free` 锁竞争降低 62%。
- 连接级内存回收见 [[http2-goaway-drain]]。
