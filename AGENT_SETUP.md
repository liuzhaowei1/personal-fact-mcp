# Agent Self-Deployment & Onboarding Playbook (For AI Agents)

[English](AGENT_SETUP.md) | [简体中文](AGENT_SETUP_CN.md)

> You are an AI coding agent. The user gave you this repository so **you** can deploy, configure, and connect **Personal Fact Source MCP (`personal-fact-mcp`)** to your environment with minimal friction.
>
> **Golden Rules**:
> 1. **Ask before mutating**: Gather environment facts first, ask the user the setup questions below, and wait for approval before writing config files, starting background services, or modifying your Harness configuration.
> 2. **Never guess your Harness config schema**: Always consult your Harness's official documentation for remote Streamable HTTP MCP registration and global instructions file locations.
> 3. **Never touch existing user notes silently**: Point `config.local.toml` at the user's vault without rewriting their files unless they explicitly approve.

---

## Choose Your Entry Point

- **First-time setup on this machine?** Start at **Phase 1**, then continue to **Phase 2**.
- **Server already running at `http://127.0.0.1:8795/mcp` and connecting a new client?** Verify `GET http://127.0.0.1:8795/healthz` returns `{"status":"ok","service":"personal-fact-mcp",...}` and jump straight to **Phase 2**.

---

## Phase 1: Deploy Server & Guide Initial Configuration

### Step 1.1 — Inspect the Environment (Read-Only)
Before asking the user anything, quietly check:
1. OS and topology: native Windows, macOS, Linux, or **WSL + Windows** (check `WSL_DISTRO_NAME` or `/proc/version`).
2. Available Python toolchain: `uv` or `python3` / `python` (`>= 3.10`).
3. Whether port `8795` is free on `127.0.0.1`.
4. Whether this repository is already cloned locally (if given only a Git URL, ask where to clone it).

### Step 1.2 — Ask the User 4 Concise Configuration Questions
Present what you detected in 2–3 lines, then ask the user to confirm:
1. **Markdown Fact Source**: Do you already have a Markdown/Obsidian/memory directory to connect (if so, provide its path), or would you like to start with the built-in `./starter_vault` first?
   - *Note*: If pointing at an existing directory, confirm where `DIRECTIVES.md` (or `CLAUDE.md`), `INDEX.md`, and `memory-writing-rules.md` live. If missing, offer to copy the templates from `./starter_vault/` after user approval.
2. **Primary Vault Language**: Mostly Chinese / Chinese-English mixed (default `BAAI/bge-small-zh-v1.5`), or mostly English (`BAAI/bge-small-en-v1.5`)?
3. **Port & Approval Mode**: Keep default `127.0.0.1:8795`? Confirm approval topology:
   - Native Windows / macOS / Linux desktop -> `approval_mode = "auto"` (server spawns local Tkinter Diff dialog directly; no extra daemon needed).
   - WSL + Windows -> `approval_mode = "auto"` (server runs in WSL + Windows runs `scripts/approval_daemon_ctl.ps1 -Action start` for native Windows Diff popups).
   - Headless / SSH server -> `approval_mode = "readonly"` (safe read-only mode).
4. **Client Write Whitelist**: Which `client_id`s should be allowed to propose writes (`approvable_write`)? (Default: your current Harness lowercase name, e.g., `claude-code`, `opencode`, `codex`, `cursor`, `antigravity`, `reasonix`; all others remain `readonly`.)

**Wait for the user's confirmation before proceeding.**

### Step 1.3 — Install, Configure & Start
1. Create virtualenv and install package (include `[dev]` to run the built-in pytest suite):
   ```bash
   uv venv .venv && uv pip install -e ".[dev]"
   # Or with standard Python:
   # python -m venv .venv && .venv/bin/pip install -e ".[dev]"
   ```
2. Copy `config.example.toml` to `config.local.toml` and fill in the user-approved paths, embedding model, `approval_mode`, and `[clients]` whitelist.
3. Run the self-contained test suite to verify the environment:
   ```bash
   .venv/bin/pytest -v        # Windows: .venv\Scripts\pytest.exe -v
   ```
4. Start the Streamable HTTP server:
   - **Linux / macOS / WSL**: `bash scripts/server_ctl.sh start`
   - **Native Windows**: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\server_ctl.ps1" -Action start`
   - **WSL + Windows only** (for native Windows Diff popups): run on Windows PowerShell:
     ```powershell
     powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\approval_daemon_ctl.ps1" -Action start
     ```
     The daemon automatically reads `<cache_dir>/approval.token` and authenticates via `X-Approval-Token` (unauthenticated requests to `/internal/approval/*` return HTTP `401`). Verify with `approval_daemon_ctl.ps1 -Action status` -> `CONNECTED`.
     > **Important (Interactive Desktop Only)**: Always launch `approval_daemon_ctl.ps1` from a normal user Windows PowerShell/Terminal (`WinSta0\Default`) — never from a sandboxed IDE agent runner or Windows service (v0.2.1 fails fast on non-`Default` desktops to prevent invisible approval dialogs).
   - **Stdio note**: `--transport stdio` does not mount HTTP approval routes (`remote_daemon` is rejected at startup); use `local_tk` or `readonly`, and optionally pass `--client-id <name>` for trusted caller identity.

---

## Phase 2: Register MCP Server & Global Protocol on Your Harness

1. **Verify Endpoint**: Probe `GET http://127.0.0.1:<port>/healthz` and confirm `service == "personal-fact-mcp"` (do not assume; probe it).
2. **Consult Official Harness Docs**: Look up your Harness's exact config schema for registering a remote Streamable HTTP MCP server and the path of its **global** instruction file (`AGENTS.md`, `CLAUDE.md`, etc.).
3. **Prepare MCP Registration** (suggested server name: `fact-source`):
   - Transport: remote Streamable HTTP -> `http://127.0.0.1:<port>/mcp`
   - Auth: none by default on localhost (if your Harness auto-attempts OAuth, disable OAuth explicitly); if the user enabled `[auth.tokens]` in `config.local.toml`, configure `Authorization: Bearer <token>`.
   - ⚠️ **Execution Timeout MUST be >= 300 seconds (300,000 ms)**: `memory_propose` waits for the human to review and click Approve/Reject in the desktop Diff window; short default timeouts (e.g., 5s or 30s) will break write approvals mid-flight.
4. **Determine `client_id`**: Use your Harness's lowercase name (e.g. `opencode`, `claude-code`, `codex`, `cursor`, `antigravity`, `reasonix`). Note `config.example.toml` ships strictly `readonly` by default—never self-escalate write permissions without user approval.
5. **Show Proposed Changes & Get Approval**: Present the exact MCP config diff and the global instruction snippet (below, with `<client_id>` filled in) to the user. Write only after they approve.
6. **Restart & Full Smoke-Test**: Ask the user to restart/reload your Harness, then verify end-to-end:
   - Confirm all 5 tools are visible (`memory_bootstrap`, `memory_sync`, `memory_read`, `memory_propose`, `memory_health`);
   - Call `memory_bootstrap(client_id="<client_id>")` and confirm resident directives & `session_id` return cleanly;
   - Call `memory_sync(session_id, "ECONNREFUSED localhost")` (or a known vault topic) and confirm retrieval hits;
   - Call `memory_health()` to confirm 0 dead links;
   - If write permission was granted, optionally run an isolated dry-run `memory_propose` and have the user click **Reject (Esc)** to verify the desktop Diff window end-to-end without modifying the vault.

---

## Safety Boundaries

- Do **not** create a second, competing personal/project fact store inside your Harness's private memory directory.
- Do **not** directly read or edit the underlying Markdown vault files with file/shell tools—always go through the 5 MCP tools.
- Never modify files outside this repository and your Harness's own config directory.

---

## Global Agent Protocol Snippet (Write to Your Harness Global Instructions)

```markdown
# Personal Fact Source MCP Protocol

This environment is connected to the local Personal Fact Source MCP server (`fact-source`). Consume and maintain personal context, project conventions, and troubleshooting records exclusively through its tools; do not create a duplicate local fact store.

1. Session Start: On the first user message of a new session, call `memory_bootstrap(client_id="<client_id>", mode="precise")`, remember the returned `session_id`, and follow all returned resident directives and `⚠️` behavioral constraints.
2. Verbatim Per-Turn Sync: On every user turn, pass the exact verbatim user message to `memory_sync(session_id, user_message)` without inventing search keywords or deciding whether memory is needed. If it returns `NO_NEW_CONTEXT`, proceed normally. Use `mode="panoramic"` for broad exploratory synthesis, and `reset_compact=True` right after context compaction.
3. Pointer Traversal: When a recalled note contains a `[[filename]]` pointer that needs deeper inspection, call `memory_read(session_id, target="filename")` instead of guessing filesystem paths.
4. Governed Writes: Never edit memory Markdown files directly. When the user asks to remember or update a fact, first call `memory_read(session_id, target="memory-writing-rules")` (without `section`), draft according to the rules, and submit via `memory_propose(...)` for live human Diff approval.
```
