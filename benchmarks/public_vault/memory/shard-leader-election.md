---
name: shard-leader-election
description: 基于 Raft 的分片主节点发现（getShardLeader）、1500ms 租约续期与时钟偏移脑裂防护笔记。
type: reference
---

# 分片选主与租约协议（Shard Leader Election）

## 架构要点
- 控制面客户端调用 `getShardLeader(shardId)` 查询元数据环，主节点租约窗口固定为 1500ms。
- 若从节点连续丢失 3 次心跳，`triggerElectionRound()` 递增 term 并通过 fencing token 拦截旧主残留写入，彻底防止脑裂（split-brain）。
- 配套上游重试预算保护见 [[retry-budget-circuit-breaker]]。

## 踩坑记录
- 节点间时钟偏移超过 400ms 会诱发租约误过期，集群节点必须统一启用 chrony 步进同步。
