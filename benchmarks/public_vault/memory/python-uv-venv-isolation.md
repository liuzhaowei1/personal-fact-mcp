---
name: python-uv-venv-isolation
description: 使用 uv 创建项目独立 .venv 并锁定 SDK 主版本区间（如 mcp>=2.0.0,<3.0.0）的标准命令。
type: reference
---

# Python uv 虚拟环境隔离规范

## 标准命令
- 使用 `uv venv .venv --python 3.12` 建立项目专属隔离环境，通过 `uv pip install -e ".[dev]"` 安装可编辑包与测试依赖。
- 关键上游 SDK 必须锁定主版本区间（如 `mcp>=2.0.0,<3.0.0`），避免上游破坏性升级导致工具签名失效。
