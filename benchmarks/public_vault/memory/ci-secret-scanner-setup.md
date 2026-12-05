---
name: ci-secret-scanner-setup
description: 在本地预提交钩子和 PR 流水线自动运行 gitleaks，阻断任何疑似真实密钥合入主干。
type: reference
---

# CI 与本地 gitleaks 密钥扫描配置

## 配置要点
- 本地 `.git/hooks/pre-commit` 执行 `gitleaks protect --staged`，PR 阶段运行全量 `gitleaks detect`。
- 仅允许对使用明确假前缀（如 `tok_test_*`）的单元测试夹具配置白名单。
- 落实 [[secret-hygiene-policy]] 的自动化防线。
