# Agent 自助部署与接入剧本（给 AI Agent 阅读）

[English](AGENT_SETUP.md) | [简体中文](AGENT_SETUP_CN.md)

> 你是一个 AI 编程 Agent。用户把本仓库交给你，希望由**你**自动完成 **个人事实源 MCP 服务（`personal-fact-mcp`）** 的部署、初始化引导与客户端接入。
>
> **三条铁律**：
> 1. **先问再改**：先静默探测环境，再向用户确认下方的关键配置选项；未获用户批准前，绝不擅自改配置文件、启后台进程或修改你的宿主（Harness）配置。
> 2. **绝不凭印象写 Harness 配置**：必须查阅你所在 Harness 的官方文档，确认远程 Streamable HTTP MCP 注册格式与全局指令文件路径。
> 3. **绝不静默改动用户已有笔记**：接入已有目录时只配置路径指向，未经明确批准不改写用户任何现有 Markdown 文件。

---

## 选择入口

- **本机首次部署**：从 **阶段一（Phase 1）** 开始，完成后顺接 **阶段二（Phase 2）**。
- **服务端已在 `http://127.0.0.1:8795/mcp` 运行，只需接入新客户端**：先探测 `GET http://127.0.0.1:8795/healthz` 返回 `{"status":"ok","service":"personal-fact-mcp",...}`，再直接跳到 **阶段二（Phase 2）**。

---

## 阶段一：首次部署服务端与交互式配置引导

### 1.1 静默环境体检（只读）
向用户提问前，先自行检查 4 件事：
1. 操作系统与运行拓扑：原生 Windows、macOS、Linux，还是 **WSL + Windows 混合**（检查 `WSL_DISTRO_NAME` 或 `/proc/version`）；
2. 本地 Python 工具链：`uv` 或 `python3` / `python`（要求 `>= 3.10`）；
3. `127.0.0.1:8795` 端口是否空闲；
4. 本仓库是否已克隆到本地（若用户只给了 Git 链接，需询问打算克隆到哪个目录）。

### 1.2 向用户确认 4 个核心配置项
用 2–3 行汇报你的体检结果，然后请用户一次性拍板这 4 项：
1. **事实源目录**：你是想对接**已有的 Markdown / Obsidian / 记忆目录**（请提供路径），还是先用仓库自带的 `./starter_vault` 跑通体验？
   - *说明*：若对接已有目录，确认其中是否已有 `DIRECTIVES.md`（或 `CLAUDE.md`）、`INDEX.md` 和 `memory-writing-rules.md`；如缺失，可征得同意后从 `./starter_vault/` 复制模板。
2. **笔记主语言与向量模型**：以中文或中英混合为主（默认 `BAAI/bge-small-zh-v1.5`），还是纯英文为主（可选 `BAAI/bge-small-en-v1.5`）？
3. **端口与审批模式**：沿用默认端口 `8795` 吗？确认桌面审批拓扑：
   - 原生 Windows / macOS / Linux 桌面：`approval_mode = "auto"`（服务端直接弹本地 Tkinter Diff 窗，无需额外守护进程）；
   - WSL + Windows 混合：`approval_mode = "auto"`（WSL 跑服务端 + Windows 跑 `scripts/approval_daemon_ctl.ps1 -Action start` 长轮询守护，支持原生 Windows 弹窗）；
   - 无桌面 / SSH 服务器：`approval_mode = "readonly"`（安全只读降级）。
4. **客户端写入白名单**：哪些 `client_id` 允许发起写入提案（`approvable_write`）？（默认加入你当前宿主的小写名，如 `claude-code`、`opencode`、`codex`、`cursor`、`antigravity`、`reasonix`；其余客户端默认 `readonly`。）

**停下来等用户拍板，再执行下一步。**

### 1.3 安装依赖、生成配置并启动
1. 创建虚拟环境并安装（如需运行内置 pytest 测试套件请加 `[dev]`）：
   ```bash
   uv venv .venv && uv pip install -e ".[dev]"
   # 或标准 Python：
   # python -m venv .venv && .venv/bin/pip install -e ".[dev]"
   ```
2. 复制 `config.example.toml` 为 `config.local.toml`，填入用户确认后的路径、Embedding 模型、`approval_mode` 与 `[clients]` 白名单。
3. 运行内置测试验证环境无误：
   ```bash
   .venv/bin/pytest -v        # Windows: .venv\Scripts\pytest.exe -v
   ```
4. 启动 Streamable HTTP 服务：
   - **Linux / macOS / WSL**：`bash scripts/server_ctl.sh start`
   - **原生 Windows**：`powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\server_ctl.ps1" -Action start`
   - **仅 WSL + Windows 混合环境**（为获得原生 Windows Diff 弹窗）：在 Windows PowerShell 运行：
     ```powershell
     powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\approval_daemon_ctl.ps1" -Action start
     ```
     守护进程会自动读取 `<cache_dir>/approval.token` 并携带 `X-Approval-Token` 鉴权（未鉴权访问 `/internal/approval/*` 会返回 HTTP `401`）。用 `approval_daemon_ctl.ps1 -Action status` 确认返回 `CONNECTED`。
     > **重要（仅限交互桌面）**：务必从普通用户 Windows PowerShell/终端（`WinSta0\Default`）启动 `approval_daemon_ctl.ps1`，切勿由 IDE 沙箱内的 Agent 工具或 Windows 服务代启（v0.2.1 会在非 `Default` 桌面快速失败，防止弹窗不可见）。
   - **Stdio 模式说明**：`--transport stdio` 不挂载 HTTP 审批路由（启动时若配置了 `remote_daemon` 会直接报错退出）；stdio 模式请使用 `local_tk` 或 `readonly`，并可传 `--client-id <名称>` 指定受信调用身份。

---

## 阶段二：注册 MCP 服务与写入全局接入协议

1. **验证端点可达**：探测 `GET http://127.0.0.1:<port>/healthz` 确认 `service == "personal-fact-mcp"`（勿靠猜，实测一下）。
2. **查阅所在 Harness 官方文档**：确认注册远程 Streamable HTTP MCP 的官方配置格式，以及**全局**指令文件位置（如全局 `AGENTS.md` / `CLAUDE.md`）。
3. **准备 MCP 注册项**（建议名称 `fact-source`）：
   - 传输协议：远程 Streamable HTTP → `http://127.0.0.1:<port>/mcp`
   - 鉴权：本地默认免鉴权（若 Harness 会自动尝试 OAuth，请显式关闭）；若用户在 `config.local.toml` 中启用了 `[auth.tokens]`，则配置 `Authorization: Bearer <token>`。
   - ⚠️ **工具执行超时必须 ≥ 300 秒（300,000 ms）**：`memory_propose` 会挂起等待用户在桌面 Diff 浮窗中审阅并点击批准/驳回，默认的短超时（如 5 秒或 30 秒）会导致审批中途断连。
4. **确定 `client_id`**：使用你所在 Harness 的小写名称（如 `opencode`、`claude-code`、`codex`、`cursor`、`antigravity`、`reasonix`）。注意 `config.example.toml` 默认全只读，未经用户同意不得自行提权。
5. **展示拟改内容并获批准**：把完整的 MCP 配置变更与下方「全局接入协议」（将 `<client_id>` 替换为实际值）展示给用户过目，获批后再落盘。
6. **重启并全链路自检**：提示用户重启/重载你的 Harness，按序实测验证：
   - 确认 `fact-source` 已连接并列出全部 5 个工具；
   - 调用 `memory_bootstrap(client_id="<client_id>")`，确认正常返回常驻画像与 `session_id`；
   - 调用 `memory_sync(session_id, "ECONNREFUSED localhost")`（或库中已知主题），确认混合检索命中；
   - 调用 `memory_health()` 确认零死链；
   - 若已开放写权限，可发起一次隔离提案并请用户在桌面 Diff 窗点**驳回（Esc）**，零改动验证审批通道全链路畅通。

---

## 安全边界

- **不要**在你自己的私有记忆区另建第二套个人或业务事实库。
- **不要**用文件/Shell 工具直接读写底层 Markdown 事实库，一切读写必须走 5 个 MCP 工具。
- 除本仓库目录与你所在 Harness 的配置目录外，不修改任何其他文件。

---

## 全局接入协议（获批后写入 Harness 全局指令文件）

```markdown
# 个人事实源 MCP 接入协议

本环境已接入本地个人事实源 MCP 服务（fact-source）。个人背景、项目口径、排障记录均通过其工具消费与受控维护，本地不另建第二套事实库。

1. 会话开场：收到新会话首条用户消息时，先调用 memory_bootstrap(client_id="<client_id>", mode="precise")，记住返回的 session_id，遵守返回的常驻画像与行为约束。
2. 每轮盲递交：每轮收到用户消息，严禁自行提炼搜索词或判断是否需要查记忆，必须把用户原话原样传给 memory_sync(session_id, user_message)。返回 NO_NEW_CONTEXT 即无新增背景，正常作答。发散性讨论可传 mode="panoramic"；上下文刚被压缩时传 reset_compact=True。
3. 指针阅读：遇到正文中的 [[文件名]] 指针需要深入时，调用 memory_read(session_id, target="文件名")，不要自行拼接路径。
4. 受控写入：禁止用文件工具直接修改记忆。用户要求记住或更新事实时，先调用 memory_read(session_id, target="memory-writing-rules") 完整读取写作规则（不传 section），按规则起草后调用 memory_propose 提交，等待用户在桌面 Diff 窗口审批。
```
