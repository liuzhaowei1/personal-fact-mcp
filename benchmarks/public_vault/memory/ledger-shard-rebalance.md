---
name: ledger-shard-rebalance
description: 金融账本热点分片在线分裂步骤：逻辑复制槽、冻结纪元双写校验 verifyDoubleEntryChecksum 与切流。
type: reference
---

# 账本分片在线扩容与双写对账手册

## 实施步骤
- 在源分片与新目标分片间建立逻辑复制槽并启动双写。
- 在冻结纪元边界运行 `verifyDoubleEntryChecksum()` 核对借贷平衡，全部一致后再分批切换路由权重。
- 必须严格遵守 [[migration-freeze-rule]]，并配合 [[outbox-idempotency-keys]] 防消息重放。
