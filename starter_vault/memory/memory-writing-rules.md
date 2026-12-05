---
name: memory-writing-rules
description: Governance rules for creating or updating files in the personal fact source. Must be read in full before calling memory_propose.
type: reference
---

# Memory Writing Rules

Before proposing any new file or modification via `memory_propose`, verify all four rules below:

## 1. Three-Question Quality Bar
1. **Reader Test**: Will this fact actually change a future decision, avoid a repeated pitfall, or save lookup time? Skip ephemeral chat logs or one-off debugging noise.
2. **Time Snapshot**: Any time-sensitive or status claim (e.g., "currently", "deployed", "latest", "目前", "已完成") MUST carry a standalone snapshot line:
   `> 快照 YYYY-MM-DD: <verified observation>`
3. **Lifecycle Activity**: Project notes should declare one of four activity levels near the top: `活跃` (Active), `低频维护` (Low-maintenance), `停滞` (Paused), or `已完结` (Completed).

## 2. YAML Frontmatter Contract
- Every memory file must start with `---` and include `name`, `description`, and `type` (`reference`, `project`, `constraint`, or `profile`).
- Never start an unquoted YAML value with reserved characters (`` ` * & ! % @ | > - ? # , [ ] { } ``) — wrap in quotes or rephrase so Markdown/Obsidian parsers do not break.

## 3. Bare Wikilink & Index Contract
- Link internal memory files with bare `[[filename]]` (no `.md`, no backticks).
- Keep `INDEX.md` strictly in the 3-column format `| [[filename]] | Topic | triggers |`.
- Keep primary files concise (< 8,000 chars); move historical logs into `*-归档.md` or `*-archive.md` and link from the primary file.

## 4. Encoding
- Always write UTF-8 (no BOM) with Unix LF (`\n`) line endings.
