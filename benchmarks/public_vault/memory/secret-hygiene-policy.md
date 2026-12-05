---
name: secret-hygiene-policy
description: 安全红线：禁止把 API Key、Bearer Token、个人邮箱或真实内网路径提交进 Git 仓库。
type: reference
---

# 仓库零密钥与脱敏政策

## 不可突破红线
- 严禁提交 `.env`、`approval.token` 或真实 Bearer Token 到版本库。
- 所有公开评测基准必须使用合成脱敏实体，提交前须跑完自动化密钥与 PII 正则扫描。
- 配套预提交钩子见 [[ci-secret-scanner-setup]]。
