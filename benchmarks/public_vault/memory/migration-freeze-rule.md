---
name: migration-freeze-rule
description: 业务高峰期（09:00–21:00）严禁在主库直接执行 DROP COLUMN 或锁表 ALTER TABLE，必须走双写在线迁移。
type: reference
---

# 数据库表结构在线迁移与删列禁令

## Expand-and-Contract 规范
- 白天业务高峰期（09:00–21:00）绝对禁止在主库直接执行 `DROP COLUMN` 或锁表 DDL。
- 必须先上线双写代码、后台异步回填数据，确认旧列连续 7 天零读取后，才允许在凌晨窗口清理旧列。
- 账本分片实操案例见 [[ledger-shard-rebalance]]。
