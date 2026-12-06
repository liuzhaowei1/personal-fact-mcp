# 个人事实源 MCP 服务（`personal-fact-mcp`）

[English](README.md) | [简体中文](README_CN.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Release v0.5.0](https://img.shields.io/badge/release-v0.5.0-0969da.svg)](https://github.com/liuzhaowei1/personal-fact-mcp/releases/tag/v0.5.0)
[![Zenodo DOI](https://img.shields.io/badge/DOI-10.5281%2Fzenodo.24865331-blue.svg)](https://doi.org/10.5281/zenodo.24865331)
[![SSRN Preprint](https://img.shields.io/badge/SSRN-Abstract%207788264-1f56b3.svg)](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7788264)

一个本地、模型无关的 **Model Context Protocol (MCP)** 服务，把你的个人 Markdown 记忆/事实库从任意单一 AI Agent 宿主（Claude Code、OpenCode、Codex、Cursor、Antigravity、Reasonix 等）中彻底解耦，让多个客户端共用同一份可检索、可受控写入的个人事实源。

---

## 论文配套视频演示（英文 · 5 分钟）

系统介绍设计动机、双层供给与五工具契约、三通道混合检索与非对称门控、Track A/B 实证结果、双模型 Pilot 及带外 Windows Diff 写入防线：

https://github.com/user-attachments/assets/72ac4300-e7a1-42c9-b7a9-b79b68feb1b9

---

## 推荐方式：直接把本仓库扔给你的 AI Agent

你**不需要**手动一步步折腾配置。直接把本仓库地址（或本地路径）和下面这句话发给你的 AI Agent（Claude Code / OpenCode / Codex / Cursor / Antigravity 等）：

> **复制发给你的 Agent：**
>
> `请阅读本仓库（<仓库链接或本地路径>）中的 AGENT_SETUP_CN.md，帮我完成个人事实源 MCP 服务的部署、配置与接入。改动任何配置文件或启动服务前，先向我确认关键配置选项。`

你的 Agent 会自动完成：
1. 探测操作系统与运行拓扑（原生 Windows / macOS / Linux，或 WSL + Windows 混合）；
2. 用 4 个简短问题向你确认偏好（已有 Markdown 记忆库还是先用自带 `starter_vault` 体验、主语言与 Embedding 模型、端口、客户端写权限白名单）；
3. 自动安装依赖、生成 `config.local.toml`、执行 `memory_health` 自检并启动服务；
4. 查阅自身宿主（Harness）的官方文档注册 `fact-source`，并在你批准后把全局接入协议写入全局指令文件。

如果你已经部署好服务端，只是想接入**第 2 / 3 个客户端**，直接把 `AGENT_SETUP_CN.md` 交给新客户端，让它只执行 **阶段二（Phase 2）** 即可。

---

## 核心设计原则

1. **Markdown 原文件始终是唯一事实源（SSOT）**
   - 本服务只做检索与写入治理层，通过 `config.local.toml` 指向你的 Markdown 目录，绝不把笔记锁进私有数据库。随时停掉或删除服务，原文件毫发无损。
2. **代码驱动混合检索 — 绝不让 LLM 充当选材器**
   - 不靠每轮往上下文里塞整张目录让大模型“猜书名”，所有相关性打分、图谱扩展与预算截断均由本地代码确定性完成（CPU 单轮约 25–35ms）：
     - **区分度加权精确触发词**（中文子串 + 英文整词边界，短通用词自动降权防误触）；
     - **章节级 BM25**（按 `##` H2 切块 + frontmatter 元数据块）；
     - **本地 CPU ONNX 向量检索**（`fastembed` + `BAAI/bge-small-zh-v1.5` / `bge-small-en-v1.5`，按实际切块内容哈希原子发布磁盘增量缓存）；
     - **1-hop `[[wikilink]]` 图谱展开**（逐行状态机过滤代码块与行内代码误匹配）；
     - **非对称门控**：强实体触发词直通、通用短词需词法/语义佐证；`precise` 模式零触发捞回包含三条校准分支（BM25+向量双通道共证、高置信纯向量救回、跨轮 1-hop 邻接文档短追问放行），兼顾改写召回与零相关静默。
3. **双层上下文供给与双档模式**
   - **常驻画像层（`memory_bootstrap`）**：新会话开场一次性注入精简行为准则（`DIRECTIVES.md`）与 `⚠️` 硬约束清单；
   - **增量事实层（`memory_sync`）**：每轮原样传入用户原话，按会话+内容哈希去重（无新增返回带原因注释的 `NO_NEW_CONTEXT`，磁盘文件更新后自动允许重注），支持上下文压缩后传 `reset_compact=True` 重置；
   - **双档模式**：`precise`（最小充分集，日常默认）与 `panoramic`（全景广度梳理，提升 1-hop 图谱权重、放宽阈值与字符预算）。
4. **带外 MCP 写入治理（即使在客户端 `yolo` / 自动批准模式下仍受控）**
   - 默认只读客户端白名单（`readonly` / 按需开放 `approvable_write`）、可选 `[auth.tokens]` Bearer Token / `stdio --client-id` 身份强绑、绑定内容哈希的 `memory-writing-rules` 全文门禁、YAML 重复键与 `INDEX.md` 整表静态校验、跨进程提交锁 + 基线哈希防 TOCTOU 覆盖 + 双文件前镜像回滚，以及由自动配对 `X-Approval-Token` 保护的**本地桌面红绿 Diff 实时审批浮窗**。
   - **安全边界**：本防线保护经由 MCP（`memory_propose`）发起的写入通道；绕开 MCP 的直接磁盘写入仍由操作系统文件权限约束。

---

## MCP 工具面（5 工具）

| 工具 | 作用 |
|---|---|
| `memory_bootstrap(client_id, mode)` | 初始化会话，返回常驻画像层与 `session_id` |
| `memory_sync(session_id, user_message, mode?, reset_compact?)` | 盲递交用户原话，由服务端代码管线返回本轮新增命中的事实文件 |
| `memory_read(session_id, target, section?)` | 解析 `[[wikilink]]` 指针，>8K 归档自动分层大纲展开；完整读取 `memory-writing-rules` 解锁写入门禁 |
| `memory_propose(session_id, action, target, summary, ...)` | 受控 `create` / `update` / `patch`，经静态校验 + 桌面 Diff 人工审批后原子落盘（UTF-8 + LF）并热刷新索引 |
| `memory_health()` | 体检 `INDEX.md` 三列契约、正文裸 `[[wikilink]]` 死链与孤儿主文件 |

---

## 论文公开复现入口（v0.5.0）

[论文与代码逐项对照、安装命令和评分口径](REPRODUCIBILITY.md) · [公开汇总结果](benchmarks/results/) · [Windows 有人值守审批证据](benchmarks/results/windows_attended.json)

Track A 公开留出集精准档严格 F1 为 95.7%。历史云端报告的裸语料结果为 81.4%，本次公开转换脚本独立复跑为 73.7%，具体差异见复现指南。Track B 仅公开聚合及协议。两款模型各运行 51 个单元，逐轮推送均通过 11/12 个主任务，动作前送达 14/14 项必需事实。

本版受支持的桌面审批界面为 Windows 原生实现，WSL 可接 Windows 前端。无头部署可用只读模式。真实模型评测的生成代码评分依赖 Linux bubblewrap。

## 手动快速启动

`config.example.toml` 开箱即指向自带的 `./starter_vault`，克隆后可直接试跑。

### Linux / macOS / WSL
```bash
uv venv .venv
uv pip install -e .
cp config.example.toml config.local.toml

# 前台运行
.venv/bin/python -m fact_mcp.server --config config.local.toml --transport streamable-http

# 或使用守护脚本后台启停
bash scripts/server_ctl.sh start
```

> **WSL + Windows 混合环境**：若服务端跑在 WSL 内，请在**普通交互式 Windows PowerShell/终端**（`WinSta0\Default`，切勿由沙箱内 IDE Agent 或 Windows 服务代启）启动单端口长轮询审批守护（无需额外开放端口，零防火墙拦截）：
> ```powershell
> powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\approval_daemon_ctl.ps1" -Action start
> ```

### 原生 Windows（PowerShell）
```powershell
uv venv .venv
uv pip install -e .
Copy-Item config.example.toml config.local.toml

# 启动后台服务（原生 Windows 直接弹本地 Tkinter Diff 窗，无需单独启动审批守护）
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\scripts\server_ctl.ps1" -Action start
```

### Stdio 模式（适用于仅支持 stdio 的 MCP 客户端）
```bash
.venv/bin/python -m fact_mcp.server --config config.local.toml --transport stdio
```

---

## 目录结构

- `src/fact_mcp/` — MCP 服务端、混合检索器、索引/指针解析、写入治理与跨平台桌面 Diff 审批窗
- `starter_vault/` — 零隐私示范库（`DIRECTIVES.md`、`INDEX.md`、`memory-writing-rules.md`、关联示例与 >8K 归档件）
- `AGENT_SETUP.md` / `AGENT_SETUP_CN.md` — 面向 AI Agent 的自助部署与接入剧本
- `scripts/` — 跨平台启停脚本（`server_ctl.sh`、`server_ctl.ps1`、`approval_daemon_ctl.ps1`）
- `tests/` — 基于 `starter_vault/` 的独立 `pytest` 测试集

## 引用（Citation）

如果在科研或工程中使用了 `personal-fact-mcp` 或公开评测基准，请引用配套 SSRN 预印本与 Zenodo 软件归档：

```bibtex
@article{liu2026markdownssot,
  title   = {Markdown as Single Source of Truth: A Local, Model-Agnostic MCP Architecture for Timely Recall and Governed Memory Evolution in Coding Agents},
  author  = {Liu, Zhaowei and Jiang, Cheng},
  year    = {2026},
  journal = {SSRN Electronic Journal},
  note    = {Preprint, Abstract ID 7788264},
  url     = {https://papers.ssrn.com/sol3/papers.cfm?abstract_id=7788264}
}

@software{liu2026personalfactmcp,
  title   = {personal-fact-mcp (v0.5.0)},
  author  = {Liu, Zhaowei and Jiang, Cheng},
  year    = {2026},
  version = {0.5.0},
  doi     = {10.5281/zenodo.24865331},
  url     = {https://doi.org/10.5281/zenodo.24865331}
}
```

## 开源协议

Apache-2.0 — 详见 [LICENSE](LICENSE)。
