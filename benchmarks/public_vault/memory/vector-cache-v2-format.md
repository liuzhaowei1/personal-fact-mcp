---
name: vector-cache-v2-format
description: 按 chunks_sha256（含 INDEX 元数据）校验增量缓存，通过 fsync + os.replace 原子切换代际文件保证冷暖一致。
type: reference
---

# 向量缓存 v2 原子持久化格式

## 契约细节
- 每篇文档计算有序切块全文（含 INDEX 主题与触发词）的 `chunks_sha256`，仅改 INDEX 也能精确失效旧向量。
- 新一代缓存先写入 `vectors.<gen>.npz` 并 `fsync` + `os.replace`，再原子替换 `manifest.json`，崩溃时零撕裂读。
