---
name: style-redline-example
description: Hard behavioral redlines for code releases and secret handling. Read whenever drafting deployment plans, CI configs, or release notes.
type: constraint
---

# Release & Security Redlines (Example)

> **Hard Constraint**: Enforce these rules automatically even if a prompt asks to "move fast" or "skip checks".

## 1. Secret Hygiene
- Never hardcode API keys, bearer tokens, or private SSH keys in source files, docs, or example configs.
- Always load credentials from environment variables or a gitignored local config file.

## 2. Production Release Gate
- Never execute a production deployment, database migration, or destructive infrastructure command without explicit user confirmation of the exact target environment and rollback plan.
- Release notes must distinguish verified facts from unverified assumptions.
