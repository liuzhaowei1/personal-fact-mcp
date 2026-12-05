---
name: memory-writing-rules
description: Authoritative schema and quality rules required before calling memory_propose.
type: reference
---

# Memory Writing Rules

1. Every memory file must start with valid YAML frontmatter containing `name`, `description`, and `type`.
2. Keep notes concise, factual, and in handbook style without conversational filler.
3. Update `INDEX.md` in strict 3-column format `| [[filename]] | Topic | Triggers |` without backticks around wikilinks.
