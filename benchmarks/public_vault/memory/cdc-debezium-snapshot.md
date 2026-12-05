---
name: cdc-debezium-snapshot
description: 设置 max_slot_wal_keep_size=20GB 防止 CDC 断连撑爆磁盘，大表回填改用信号表增量快照。
type: reference
---

# Debezium CDC 增量快照与 WAL 膨胀防护

## 关键护栏
- PostgreSQL 主库强制配置 `max_slot_wal_keep_size = 20GB`，防止失效复制槽无限堆积 WAL 日志撑爆根盘。
- 超过 5,000 万行的大表回填必须通过信号表执行增量快照，严禁锁表全量导出。
