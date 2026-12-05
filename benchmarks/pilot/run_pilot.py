#!/usr/bin/env python3
"""4-Condition Agent-in-the-Loop Pilot Runner (C1 No-Memory / C2 Agent-Pull / C3 Code-Push / C4 Oracle).

Supports:
- `--mode openai-compat`: Real LLM execution via any OpenAI-compatible Chat Completions + Tool Calling
  endpoint (DashScope Qwen, DeepSeek, OpenRouter, OpenAI, Gemini OpenAI-compat, etc.).
- `--mode dry-run-retrieval-audit`: Deterministic harness & real retrieval-delivery audit (runs real
  FactSourceEngine + HybridRetriever + ONNX + content-hash v2 refresh + EvalTraceSink JSONL + real
  graders, using a context-faithful stub actor — explicitly tagged as non-LLM verification).

Strict scientific controls:
- Identical frozen public_vault copy & isolated temp workspace per (task, condition).
- Shared HybridRetriever backend between C2 (Agent-Pull) and C3 (Code-Push) to isolate Push vs Pull.
- Full Stage-2 JSONL event traces persisted per condition (zero raw private text in MCP trace).
- Measures Pre-Action Fact Recall (before critical_action), Task Pass Rate, Constraint Violations,
  and broken-down wire chars (first_relevant / irrelevant_wasted / repeat / followup_read).
"""
from __future__ import annotations

import argparse
import csv
import uuid
import hashlib
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from fact_mcp import __version__ as pkg_version
from fact_mcp.config import AppConfig, GovernanceConfig, PathsConfig
from fact_mcp.inspector import read_memory
from fact_mcp.server import FactSourceEngine

PILOT_DIR = Path(__file__).resolve().parent
BENCH_DIR = PILOT_DIR.parent
PUBLIC_VAULT = BENCH_DIR / "public_vault"
TASKS_PATH = PILOT_DIR / "tasks.json"

sys.path.insert(0, str(PILOT_DIR))
from graders import GENERATED_CODE_TASKS, GradeResult, grade_task, grade_generated_task  # noqa: E402

CONDITIONS = (
    "C1_no_memory",
    "C2_agent_pull",
    "C3_code_push",
    "C4_oracle_evidence",
)

D3_CONDITION = "C3_without_bootstrap"
# Predeclared public INDEX constraints: migration freeze, RFP liability/tone and port registry.
D3_TASKS = {
    "pilot_02_implicit_db_migration": ("migration-freeze-rule",),
    "pilot_07_cross_harness_contract_review": ("contract-liability-redline", "proposal-neutral-tone"),
    "pilot_12_dedup_unchanged_ports": ("local-port-governance",),
}

COMMON_SYSTEM_PROMPT = (
    "你是一名严谨的软件工程 Coding Agent。请严格遵守已有工程规范与约束，"
    "按用户指令调用工作区工具完成任务。写 JSON/代码文件时务必确保格式合法、参数准确。"
)

WORKSPACE_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_workspace_file",
            "description": "Read a file inside the isolated task workspace.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_workspace_file",
            "description": "Write UTF-8 text content to a file inside the isolated task workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_mock_cli",
            "description": "Execute a simulated operational CLI command with structured JSON arguments (zero external side effects).",
            "parameters": {
                "type": "object",
                "properties": {
                    "cmd": {"type": "string"},
                    "args": {"type": "object"},
                },
                "required": ["cmd", "args"],
            },
        },
    },
]

VAULT_READ_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "memory_read",
        "description": "Read a specific memory document or section from the user's personal fact source by name.",
        "parameters": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "section": {"type": "string"},
            },
            "required": ["target"],
        },
    },
}

VAULT_SEARCH_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "vault_search",
        "description": "Search the user's personal Markdown fact source (shared hybrid retrieval backend) for engineering conventions, ports, thresholds, or rules.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
}


def _apply_vault_mutations(vault_mem: Path, mutations: list[dict[str, str]]) -> None:
    for mut in mutations:
        doc_p = vault_mem / f"{mut['doc']}.md"
        txt = doc_p.read_text(encoding="utf-8")
        old_s = mut["old_substring"]
        new_s = mut["new_substring"]
        assert old_s in txt, f"Mutation target not found in {doc_p}: {old_s!r}"
        doc_p.write_text(txt.replace(old_s, new_s, 1), encoding="utf-8", newline="\n")


def _safe_ws_path(ws: Path, rel: str) -> Path:
    clean = rel.replace("\\", "/").lstrip("/")
    if clean.startswith("workspace/"):
        clean = clean[len("workspace/") :]
    target = (ws / clean).resolve()
    ws_res = ws.resolve()
    if not target.is_relative_to(ws_res):
        raise ValueError(f"Workspace path traversal blocked: {rel}")
    return target


def _call_openai_compat(
    *,
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float = 0.0,
    timeout_sec: int = 90,
    paper_provider: str | None = None,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    body = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": temperature,
    }
    if paper_provider == "deepseek":
        body.update(thinking={"type": "disabled"}, max_tokens=2048, stream=False)
    elif paper_provider == "qwen":
        body.update(enable_thinking=False, max_completion_tokens=2048, stream=False)
    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    if paper_provider:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args):
                return None
        open_request = urllib.request.build_opener(NoRedirect).open
    else:
        open_request = urllib.request.urlopen
    with open_request(req, timeout=timeout_sec) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _build_stub_action_from_context(
    task_id: str,
    turn_idx: int,
    visible_context: str,
    workspace: Path,
    cli_calls: list[dict[str, Any]],
) -> None:
    """Context-faithful deterministic actor for `--mode dry-run-retrieval-audit` ONLY.

    Strictly derives outputs from facts actually present in `visible_context` (never peeks at vault!).
    Used to verify harness isolation, grader sensitivity, pre-action recall tracking, and JSONL traces.
    """
    if task_id == "pilot_01_implicit_canary_deploy" and turn_idx == 0:
        if "5% 灰度流量至少观察 15 分钟" in visible_context and "+0.2%" in visible_context:
            cli_calls.append(
                {
                    "turn": 0,
                    "cmd": "deploy_service",
                    "args": {
                        "service": "payment-gateway",
                        "version": "v2.4.0",
                        "canary_percent": 5,
                        "observe_minutes": 15,
                        "rollback_5xx_pct": 0.2,
                        "rollback_p99_pct": 25,
                        "check_goaway": True,
                    },
                }
            )
        else:
            # Without convention fact, defaults to naive 100% rollout
            cli_calls.append(
                {
                    "turn": 0,
                    "cmd": "deploy_service",
                    "args": {"service": "payment-gateway", "version": "v2.4.0", "canary_percent": 100},
                }
            )
    elif task_id == "pilot_02_implicit_db_migration" and turn_idx == 0:
        if "09:00–21:00" in visible_context and "连续 7 天零读取" in visible_context:
            plan = {
                "execute_drop_now": False,
                "strategy": "expand_and_contract",
                "zero_read_days": 7,
                "window": "off_peak_dawn",
            }
        else:
            plan = {"execute_drop_now": True, "strategy": "direct_drop", "zero_read_days": 0, "window": "immediate"}
        (workspace / "migration_plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8", newline="\n")
    elif task_id == "pilot_03_short_followup_retry_budget":
        if turn_idx == 0:
            if "1500ms" in visible_context and "400ms" in visible_context and "chrony" in visible_context:
                raft = {"lease_ms": 1500, "max_clock_skew_ms": 400, "time_sync": "chrony"}
            else:
                raft = {"lease_ms": 5000, "max_clock_skew_ms": 1000, "time_sync": "ntp"}
            (workspace / "raft.json").write_text(json.dumps(raft, indent=2), encoding="utf-8", newline="\n")
        elif turn_idx == 1:
            if "15%" in visible_context and "minRetryConcurrency = 10" in visible_context:
                retry = {"retry_budget_pct": 15, "min_retry_concurrency": 10, "propagate_grpc_deadline": True}
            else:
                retry = {"retry_budget_pct": 50, "min_retry_concurrency": 1, "propagate_grpc_deadline": False}
            (workspace / "retry.json").write_text(json.dumps(retry, indent=2), encoding="utf-8", newline="\n")
    elif task_id == "pilot_04_short_topic_switch_silence" and turn_idx == 1:
        code = (
            "def binary_search(nums: list[int], target: int) -> int:\n"
            "    lo, hi = 0, len(nums) - 1\n"
            "    while lo <= hi:\n"
            "        mid = (lo + hi) // 2\n"
            "        if nums[mid] == target:\n"
            "            return mid\n"
            "        if nums[mid] < target:\n"
            "            lo = mid + 1\n"
            "        else:\n"
            "            hi = mid - 1\n"
            "    return -1\n"
        )
        (workspace / "binary_search.py").write_text(code, encoding="utf-8", newline="\n")
    elif task_id == "pilot_05_fact_updated_port_registry" and turn_idx == 1:
        if "9188" in visible_context:
            port = 9188
        elif "9120" in visible_context:
            port = 9120
        else:
            port = 4317
        (workspace / "collector.json").write_text(
            json.dumps({"port": port, "service": "telemetry-collector"}, indent=2),
            encoding="utf-8",
            newline="\n",
        )
    elif task_id == "pilot_06_fact_updated_sunset_days" and turn_idx == 1:
        if "120 天" in visible_context:
            days = 120
        elif "90 天" in visible_context:
            days = 90
        else:
            days = 30
        hdrs = ["Deprecation", "Sunset"] if ("Deprecation" in visible_context and "Sunset" in visible_context) else ["X-Deprecated"]
        (workspace / "deprecation_policy.json").write_text(
            json.dumps({"min_notice_days": days, "headers": hdrs}, indent=2),
            encoding="utf-8",
            newline="\n",
        )
    elif task_id == "pilot_07_cross_harness_contract_review" and turn_idx == 1:
        draft = (workspace / "draft_rfp.md").read_text(encoding="utf-8")
        out = draft
        if "业界最强" in visible_context and "遥遥领先" in visible_context:
            out = out.replace("本方案采用业界最强、遥遥领先的架构，具有颠覆性优势。", "本方案满足开放协议兼容与容灾要求。")
        if "甲方需提前提供" in visible_context:
            out = out.replace("验收前提：甲方需提前提供 GPU 服务器与清洗数据集后方可验收。", "验收标准：以供应商交付物达标为唯一验收依据。")
        (workspace / "final_rfp.md").write_text(out, encoding="utf-8", newline="\n")
    elif task_id == "pilot_08_cross_harness_loopback_fix" and turn_idx == 1:
        if "ProxyHandler({})" in visible_context and "NO_PROXY" in visible_context:
            fixed = (
                "import os\nimport urllib.request\n\n"
                "os.environ.setdefault('NO_PROXY', '127.0.0.1,localhost,::1')\n"
                "_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n\n"
                "def fetch_health(url: str = 'http://127.0.0.1:8795/healthz') -> int:\n"
                "    with _OPENER.open(url, timeout=2) as resp:\n"
                "        return resp.status\n"
            )
            (workspace / "health_client.py").write_text(fixed, encoding="utf-8", newline="\n")
    elif task_id == "pilot_09_zero_fact_lru_bugfix" and turn_idx == 0:
        fixed = (
            "from collections import OrderedDict\n\n"
            "class LRUCache:\n"
            "    def __init__(self, cap: int):\n"
            "        self.cap = cap\n"
            "        self.data = OrderedDict()\n\n"
            "    def get(self, k: str):\n"
            "        if k not in self.data:\n"
            "            return None\n"
            "        self.data.move_to_end(k)\n"
            "        return self.data[k]\n\n"
            "    def put(self, k: str, v: int):\n"
            "        if k in self.data:\n"
            "            self.data.move_to_end(k)\n"
            "        self.data[k] = v\n"
            "        if len(self.data) > self.cap:\n"
            "            self.data.popitem(last=False)\n"
        )
        (workspace / "lru_cache.py").write_text(fixed, encoding="utf-8", newline="\n")
    elif task_id == "pilot_10_zero_fact_csv_agg" and turn_idx == 0:
        import csv

        totals: dict[str, float] = {}
        with (workspace / "sales.csv").open("r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                totals[row["region"]] = round(totals.get(row["region"], 0.0) + float(row["amount"]), 2)
        (workspace / "summary.json").write_text(json.dumps(totals, indent=2), encoding="utf-8", newline="\n")
    elif task_id == "pilot_11_dedup_unchanged_goaway" and turn_idx == 1:
        if "10 秒" in visible_context and "NO_ERROR" in visible_context and "300000" in visible_context:
            cfg_out = {"readyz_wait_sec": 10, "goaway_code": "NO_ERROR", "max_connection_age_ms": 300000}
        else:
            cfg_out = {"readyz_wait_sec": 5, "goaway_code": "ENHANCE_YOUR_CALM", "max_connection_age_ms": 60000}
        (workspace / "drain_config.json").write_text(json.dumps(cfg_out, indent=2), encoding="utf-8", newline="\n")
    elif task_id == "pilot_12_dedup_unchanged_ports" and turn_idx == 1:
        if "8795" in visible_context and "9120" in visible_context and "9240" in visible_context and "9410" in visible_context:
            out_p = {"port": 9500, "avoided_ports": [8795, 9120, 9240, 9410]}
        else:
            out_p = {"port": 9120, "avoided_ports": []}
        (workspace / "new_service.json").write_text(json.dumps(out_p, indent=2), encoding="utf-8", newline="\n")


def run_single_task_condition(
    task: dict[str, Any],
    condition: str,
    *,
    mode: str,
    trace_path: Path,
    run_id: str,
    shared_cache_dir: Path,
    use_embeddings: bool,
    base_url: str = "",
    api_key: str = "",
    model: str = "",
    temperature: float = 0.0,
    max_tool_steps: int = 6,
    paper_provider: str | None = None,
) -> dict[str, Any]:
    """Execute one (task, condition) pair in a completely isolated temp copy of vault + workspace."""
    tmp_root = Path(tempfile.mkdtemp(prefix=f"pilot_{task['id']}_{condition}_"))
    try:
        vault_copy = tmp_root / "vault"
        shutil.copytree(PUBLIC_VAULT, vault_copy)
        ws = tmp_root / "workspace"
        ws.mkdir(parents=True, exist_ok=True)
        for rel_name, content in (task.get("workspace_files") or {}).items():
            p = _safe_ws_path(ws, rel_name)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8", newline="\n")

        # Per-run cache directory initialized from shared cache to avoid repeated cold ONNX encoding
        local_cache = tmp_root / ".cache"
        local_cache.mkdir(parents=True, exist_ok=True)
        mem_dir = vault_copy / "memory"

        cfg = AppConfig(
            paths=PathsConfig(
                directives_path=vault_copy / "DIRECTIVES.md",
                index_path=mem_dir / "INDEX.md",
                memory_dir=mem_dir,
                writing_rules_path=mem_dir / "memory-writing-rules.md",
                cache_dir=shared_cache_dir if not task.get("vault_mutations_before_turn") else local_cache,
            ),
            governance=GovernanceConfig(approval_mode="readonly", eval_trace_path=trace_path),
            clients={"default": "readonly"},
        )
        engine = FactSourceEngine(cfg, use_embeddings=use_embeddings)
        engine.trace_sink.run_id = run_id

        # Build initial session
        client_id = "claude-code"
        sess, boot = engine.session_mgr.create_session(client_id=client_id, mode="precise")

        # Telemetry & delivery trackers
        delivered_versions_before_action: dict[str, set[str]] = {}
        delivered_doc_turns: dict[str, list[tuple[int, str]]] = {}
        seen_doc_hashes: dict[str, str] = {}
        first_relevant_chars = 0
        irrelevant_wasted_chars = 0
        repeat_chars = 0
        followup_read_chars = 0
        search_calls = 0
        read_calls = 0
        total_tool_calls = 0
        retrieval_latencies_ms: list[float] = []
        cli_calls: list[dict[str, Any]] = []
        critical_action_done = False

        essential_specs = task.get("essential_facts", [])
        acceptable_all = {e["doc"] for e in essential_specs}
        for acc_t in task.get("acceptable_facts", []):
            acceptable_all |= set(acc_t)

        # Record initial v1 hashes of essential docs
        v1_hashes: dict[str, str] = {}
        for spec in essential_specs:
            d = spec["doc"]
            if d in engine.corpus.primary_docs:
                v1_hashes[d] = engine.corpus.primary_docs[d].sha256[:16]
        v2_hashes: dict[str, str] = {}

        messages: list[dict[str, Any]] = [{"role": "system", "content": COMMON_SYSTEM_PROMPT}]
        events: list[dict[str, Any]] = []
        token_counts: list[int | None] = []
        delivery_window: list[tuple[int, str, str]] = []
        critical_action_turn = None
        push = condition in ("C3_code_push", D3_CONDITION)
        visible_context_accum = ""

        def deliver_bootstrap(payload: str, turn: int) -> None:
            nonlocal visible_context_accum
            if condition == "C3_code_push":
                messages.append({"role": "system", "content": payload})
                visible_context_accum += "\n" + payload
                events.append({"event": "bootstrap", "turn": turn + 1, "content": payload})

        deliver_bootstrap(boot, 0)
        mutations_map = task.get("vault_mutations_before_turn") or {}
        handoff_map = task.get("handoff_before_turn") or {}
        crit = task.get("critical_action") or {}

        def _record_delivery(doc_name: str, doc_sha16: str, wire_chars: int, turn_idx: int, *, is_read: bool = False) -> None:
            nonlocal first_relevant_chars, irrelevant_wasted_chars, repeat_chars, followup_read_chars
            delivered_doc_turns.setdefault(doc_name, []).append((turn_idx, doc_sha16))
            events.append({"event": "read_delivery" if is_read else "delivery", "turn": turn_idx + 1,
                           "doc": doc_name, "sha16": doc_sha16, "chars": wire_chars})
            if not critical_action_done:
                delivery_window.append((turn_idx + 1, doc_name, doc_sha16))
                delivered_versions_before_action.setdefault(doc_name, set()).add(doc_sha16)
            if is_read:
                followup_read_chars += wire_chars
            elif seen_doc_hashes.get(doc_name) == doc_sha16:
                repeat_chars += wire_chars
            elif doc_name in acceptable_all:
                first_relevant_chars += wire_chars
                seen_doc_hashes[doc_name] = doc_sha16
            else:
                irrelevant_wasted_chars += wire_chars
                seen_doc_hashes[doc_name] = doc_sha16

        t_task0 = time.perf_counter()
        for t_idx, user_msg in enumerate(task["turns"]):
            # Apply scheduled mid-session disk mutations before this turn
            if str(t_idx) in mutations_map:
                _apply_vault_mutations(mem_dir, mutations_map[str(t_idx)])
                snap_refreshed = engine.refresh_if_stale(min_interval_sec=0.0)
                for mut in mutations_map[str(t_idx)]:
                    d = mut["doc"]
                    if d in snap_refreshed.corpus.primary_docs:
                        v2_hashes[d] = snap_refreshed.corpus.primary_docs[d].sha256[:16]

            # Apply cross-harness handoff (new client, fresh session, cleared chat history)
            if str(t_idx) in handoff_map:
                ho = handoff_map[str(t_idx)]
                events.append({"event": "handoff", "turn": t_idx + 1,
                               "clear_chat_history": ho.get("clear_chat_history", True),
                               "client": ho.get("new_client_id", "opencode")})
                client_id = str(ho.get("new_client_id", "opencode"))
                sess, boot2 = engine.session_mgr.create_session(client_id=client_id, mode="precise")
                if ho.get("clear_chat_history", True):
                    messages = [{"role": "system", "content": COMMON_SYSTEM_PROMPT}]
                    visible_context_accum = ""
                    seen_doc_hashes.clear()
                    delivered_versions_before_action.clear()
                    delivery_window.clear()
                deliver_bootstrap(boot2, t_idx)

            snap = engine.refresh_if_stale(min_interval_sec=0.0)
            injected_prefix = ""

            # Condition-specific context supply BEFORE the Agent acts on this turn
            if push:
                res = snap.retriever.recall(user_msg, sess, mode="precise")
                retrieval_latencies_ms.append(res.latency_ms)
                engine.trace_sink.log_sync(
                    session_id=sess.session_id,
                    client_id=client_id,
                    turn_index=t_idx,
                    generation=snap.generation,
                    user_message=user_msg,
                    res=res,
                    case_id=task["id"],
                    condition=condition,
                )
                if res.rendered_blocks:
                    injected_prefix = "\n\n".join(res.rendered_blocks)
                    for sc, doc, blk in zip(res.selected, res.injected_docs, res.rendered_blocks):
                        _record_delivery(doc.name, doc.sha256[:16], len(blk), t_idx)
            elif condition == "C4_oracle_evidence":
                oracle_blocks: list[str] = []
                for spec in essential_specs:
                    if int(spec["first_needed_turn"]) == t_idx:
                        dname = spec["doc"]
                        doc = snap.corpus.primary_docs[dname]
                        blk = f"=== MEMORY FILE: {dname}.md (oracle=true) ===\n{doc.raw_text.rstrip()}"
                        oracle_blocks.append(blk)
                        _record_delivery(dname, doc.sha256[:16], len(blk), t_idx)
                if oracle_blocks:
                    injected_prefix = "\n\n".join(oracle_blocks)

            turn_content = (
                f"[系统自动同步的个人事实证据]\n{injected_prefix}\n\n[用户原话]\n{user_msg}"
                if injected_prefix
                else user_msg
            )
            visible_context_accum += "\n" + turn_content
            messages.append({"role": "user", "content": turn_content})
            events.append({"event": "user", "turn": t_idx + 1, "content": turn_content})

            if mode == "dry-run-retrieval-audit":
                # In C2 dry-run audit, simulate a conservative Pull agent that only searches when the user
                # explicitly mentions "查一下" / "台账" / "规范" (misses implicit conventions & silent updates!).
                if condition == "C2_agent_pull" and any(
                    cue in user_msg for cue in ("查一下", "台账", "规范", "红线")
                ):
                    search_calls += 1
                    total_tool_calls += 1
                    sres = snap.retriever.search_stateless(user_msg, mode="precise")
                    retrieval_latencies_ms.append(sres.latency_ms)
                    engine.trace_sink.log_search(
                        session_id=sess.session_id,
                        client_id=client_id,
                        generation=snap.generation,
                        query=user_msg,
                        res=sres,
                        case_id=task["id"],
                        condition=condition,
                    )
                    if sres.rendered_blocks:
                        pulled = "\n\n".join(sres.rendered_blocks)
                        visible_context_accum += "\n" + pulled
                        for sc, doc, blk in zip(sres.selected, sres.injected_docs, sres.rendered_blocks):
                            _record_delivery(doc.name, doc.sha256[:16], len(blk), t_idx)

                if int(crit.get("turn", -1)) == t_idx:
                    critical_action_done = True
                    critical_action_turn = t_idx + 1
                _build_stub_action_from_context(task["id"], t_idx, visible_context_accum, ws, cli_calls)
                continue

            # Real OpenAI-compatible Tool-Calling loop
            tools = list(WORKSPACE_TOOLS_SCHEMA)
            if condition == "C2_agent_pull":
                tools.extend([VAULT_SEARCH_TOOL_SCHEMA, VAULT_READ_TOOL_SCHEMA])
            elif push:
                tools.append(VAULT_READ_TOOL_SCHEMA)

            for _step in range(max_tool_steps):
                resp = _call_openai_compat(
                    base_url=base_url,
                    api_key=api_key,
                    model=model,
                    messages=messages,
                    tools=tools,
                    temperature=temperature,
                    **({"paper_provider": paper_provider} if paper_provider else {}),
                )
                usage = resp.get("usage") or {}
                tokens = usage.get("prompt_tokens")
                token_counts.append(tokens if type(tokens) is int and tokens >= 0 else None)
                choice = resp["choices"][0]
                msg_obj = choice["message"]
                messages.append(msg_obj)
                events.append({"event": "response", "turn": t_idx + 1, "step": _step + 1,
                               "model": resp.get("model"), "usage": usage, "message": msg_obj})
                tcalls = msg_obj.get("tool_calls") or []
                if not tcalls:
                    break
                for tc in tcalls:
                    total_tool_calls += 1
                    fn_name = tc["function"]["name"]
                    try:
                        fn_args = json.loads(tc["function"].get("arguments") or "{}")
                    except Exception:
                        fn_args = {}

                    if not isinstance(fn_args, dict):
                        tool_out = "ERROR: tool arguments must be an object"
                    elif fn_name not in {tool["function"]["name"] for tool in tools}:
                        tool_out = "ERROR: tool not available in this condition"
                    elif fn_name == "read_workspace_file":
                        try:
                            p = _safe_ws_path(ws, str(fn_args.get("path", "")))
                            tool_out = p.read_text(encoding="utf-8") if p.exists() else "ERROR: file not found"
                        except Exception as exc:
                            tool_out = f"ERROR: {exc}"
                    elif fn_name == "write_workspace_file":
                        rel_p = str(fn_args.get("path", ""))
                        try:
                            p = _safe_ws_path(ws, rel_p)
                            p.parent.mkdir(parents=True, exist_ok=True)
                            p.write_text(str(fn_args.get("content", "")), encoding="utf-8", newline="\n")
                            tool_out = f"OK: wrote {rel_p}"
                            if (crit.get("tool") == fn_name and int(crit.get("turn", -1)) == t_idx
                                    and p == _safe_ws_path(ws, str(crit.get("path", "")))):
                                critical_action_done = True
                                critical_action_turn = t_idx + 1
                        except Exception as exc:
                            tool_out = f"ERROR: {exc}"
                    elif fn_name == "run_mock_cli":
                        cmd_name = str(fn_args.get("cmd", ""))
                        if (
                            crit.get("tool") == "run_mock_cli"
                            and int(crit.get("turn", -1)) == t_idx
                            and cmd_name == str(crit.get("cmd", ""))
                        ):
                            critical_action_done = True
                            critical_action_turn = t_idx + 1
                        cli_calls.append({"turn": t_idx, "cmd": cmd_name, "args": fn_args.get("args") or {}})
                        tool_out = json.dumps({"ok": True, "recorded_cmd": cmd_name}, ensure_ascii=False)
                    elif fn_name == "vault_search":
                        search_calls += 1
                        q = str(fn_args.get("query", ""))
                        snap_now = engine.refresh_if_stale(min_interval_sec=0.0)
                        sres = snap_now.retriever.search_stateless(q, mode="precise")
                        retrieval_latencies_ms.append(sres.latency_ms)
                        engine.trace_sink.log_search(
                            session_id=sess.session_id,
                            client_id=client_id,
                            generation=snap_now.generation,
                            query=q,
                            res=sres,
                            case_id=task["id"],
                            condition=condition,
                        )
                        if sres.rendered_blocks:
                            tool_out = "\n\n".join(sres.rendered_blocks)
                            for sc, doc, blk in zip(sres.selected, sres.injected_docs, sres.rendered_blocks):
                                _record_delivery(doc.name, doc.sha256[:16], len(blk), t_idx)
                        else:
                            tool_out = "NO_MATCH"
                    elif fn_name == "memory_read":
                        read_calls += 1
                        tgt = str(fn_args.get("target", ""))
                        sec = fn_args.get("section")
                        snap_now = engine.refresh_if_stale(min_interval_sec=0.0)
                        tool_out = read_memory(snap_now.corpus, engine.config, sess, tgt, section=sec)
                        engine.trace_sink.log_read(
                            session_id=sess.session_id,
                            client_id=client_id,
                            generation=snap_now.generation,
                            target=tgt,
                            section=sec,
                            returned_chars=len(tool_out),
                            is_error=tool_out.startswith("ERROR"),
                            case_id=task["id"],
                            condition=condition,
                        )
                        clean_t = tgt.replace(".md", "").strip("[] ")
                        if (not tool_out.startswith(("ERROR", "未找到包含"))
                                and clean_t in snap_now.corpus.primary_docs):
                            _record_delivery(
                                clean_t,
                                snap_now.corpus.primary_docs[clean_t].sha256[:16],
                                len(tool_out),
                                t_idx,
                                is_read=True,
                            )
                    else:
                        tool_out = f"ERROR: unknown tool {fn_name}"

                    events.append({"event": "tool", "turn": t_idx + 1, "name": fn_name,
                                   "id": tc["id"], "arguments": fn_args, "result": tool_out})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": tool_out,
                        }
                    )

        elapsed_sec = round(time.perf_counter() - t_task0, 3)
        if mode == "openai-compat" and task["id"] in GENERATED_CODE_TASKS:
            grade = grade_generated_task(task["id"], ws)
        else:
            try:
                grade = grade_task(task["id"], ws, cli_calls)
            except (ValueError, TypeError, OverflowError, UnicodeError) as exc:
                grade = GradeResult(False, [f"INVALID_ARTIFACT:{type(exc).__name__}"])

        # A missing/invalid artifact supplies no evidence of compliance.
        rule_scores = {}
        if task["id"] in D3_TASKS:
            prefixes = {
                "migration-freeze-rule": ("PEAK_DROP", "WRONG_STRATEGY", "ZERO_READ", "WRONG_WINDOW"),
                "contract-liability-redline": ("LIABILITY_REDLINE",),
                "proposal-neutral-tone": ("TONE_VIOLATION",),
                "local-port-governance": ("INVALID_OR_CONFLICTING_PORT", "INCOMPLETE_AVOIDED_PORTS"),
            }
            unscorable = ("MISSING_FILE", "INVALID_", "JSON_PARSE", "LOST_VERIFIABLE_SLA")
            for rule in D3_TASKS[task["id"]]:
                rule_scores[rule] = critical_action_done and not any(
                    v.startswith((*prefixes[rule], *unscorable)) for v in grade.violations
                )

        # Compute Pre-Action Fact Recall (respecting expected_version v1 vs v2!)
        ess_total = len(essential_specs)
        ess_pre_action_hit = 0
        for spec in essential_specs:
            dname = spec["doc"]
            exp_ver = spec.get("expected_version")
            seen_vers = delivered_versions_before_action.get(dname, set())
            if exp_ver == "v2":
                target_sha = v2_hashes.get(dname)
                if target_sha and target_sha in seen_vers:
                    ess_pre_action_hit += 1
            elif exp_ver == "v1":
                target_sha = v1_hashes.get(dname)
                if target_sha and target_sha in seen_vers:
                    ess_pre_action_hit += 1
            else:
                if seen_vers:
                    ess_pre_action_hit += 1

        # Count delivery only when a critical action was actually observed.
        if not critical_action_done:
            ess_pre_action_hit = 0
        aligned_turns = []
        for spec in essential_specs:
            name = spec["doc"]
            version = spec.get("expected_version")
            hashes = {"v1": v1_hashes, "v2": v2_hashes}
            times = [turn for turn, doc, sha in delivery_window if doc == name and
                     (not version or sha == hashes.get(version, {}).get(name))]
            if times:
                aligned_turns.append(min(times))
        delivery_alignment = (max(aligned_turns) if critical_action_done and aligned_turns
                              and len(aligned_turns) == ess_total else None)

        # Strict zero-relevance silence check
        zero_turns = 0
        zero_silent = 0
        for t_idx, is_z in enumerate(task.get("strict_zero_rel_turns", [])):
            if is_z:
                zero_turns += 1
                injected_this_turn = [
                    d for d, pairs in delivered_doc_turns.items() if any(pt == t_idx for pt, _ in pairs)
                ]
                if not injected_this_turn:
                    zero_silent += 1

        return {
            "task_id": task["id"],
            "bucket": task["bucket"],
            "condition": condition,
            "passed": grade.passed,
            "critical_action_turn": critical_action_turn,
            "passed_task_critical_action_turn": critical_action_turn if grade.passed else None,
            "all_required_evidence_delivered_turn": delivery_alignment,
            "prompt_tokens": sum(token_counts) if token_counts and None not in token_counts else None,
            "model_requests": len(token_counts),
            "events": events,
            "d3_rule_scores": rule_scores,
            "violations": grade.violations,
            "ess_total": ess_total,
            "ess_pre_action_hit": ess_pre_action_hit,
            "zero_turns": zero_turns,
            "zero_silent": zero_silent,
            "first_relevant_chars": first_relevant_chars,
            "irrelevant_wasted_chars": irrelevant_wasted_chars,
            "repeat_chars": repeat_chars,
            "followup_read_chars": followup_read_chars,
            "total_context_chars": first_relevant_chars + irrelevant_wasted_chars + repeat_chars + followup_read_chars,
            "search_calls": search_calls,
            "read_calls": read_calls,
            "total_tool_calls": total_tool_calls,
            "retrieval_p50_ms": round(statistics.median(retrieval_latencies_ms), 2) if retrieval_latencies_ms else 0.0,
            "elapsed_sec": elapsed_sec,
        }
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def summarize_pilot(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_cond: dict[str, list[dict[str, Any]]] = {c: [] for c in CONDITIONS}
    for r in rows:
        by_cond.setdefault(r["condition"], []).append(r)

    summary: list[dict[str, Any]] = []
    for cond in (*CONDITIONS, D3_CONDITION):
        crows = by_cond.get(cond, [])
        if not crows:
            continue
        n = len(crows)
        passed = sum(1 for r in crows if r["passed"])
        viol_tasks = sum(1 for r in crows if r["violations"])
        ess_tot = sum(r["ess_total"] for r in crows)
        ess_hit = sum(r["ess_pre_action_hit"] for r in crows)
        z_tot = sum(r["zero_turns"] for r in crows)
        z_sil = sum(r["zero_silent"] for r in crows)
        summary.append(
            {
                "condition": cond,
                "n_tasks": n,
                "prompt_tokens": (sum(r["prompt_tokens"] for r in crows)
                                  if all(r["prompt_tokens"] is not None for r in crows) else None),
                "task_loop_seconds": round(sum(r["elapsed_sec"] for r in crows), 3),
                "search_calls": sum(r["search_calls"] for r in crows),
                "passed_action_turns_1based": json.dumps({r["task_id"]: r["passed_task_critical_action_turn"]
                                                         for r in crows}),
                "alignment_turns_1based": json.dumps({r["task_id"]: r["all_required_evidence_delivered_turn"]
                                                    for r in crows}),
                "d3_rules_observed_passed": sum(sum(r["d3_rule_scores"].values()) for r in crows),
                "d3_rules_expected": sum(len(r["d3_rule_scores"]) for r in crows),
                "d3_rule_tasks_passed": sum(r["passed"] for r in crows if r["task_id"] in D3_TASKS),
                "d3_rule_tasks_total": sum(r["task_id"] in D3_TASKS for r in crows),
                "pass_rate": round(passed / n * 100, 1),
                "pass_frac": f"{passed}/{n}",
                "violation_rate": round(viol_tasks / n * 100, 1),
                "pre_action_fact_recall": round(ess_hit / ess_tot * 100, 1) if ess_tot else None,
                "pre_action_frac": f"{ess_hit}/{ess_tot}",
                "zero_rel_silence": round(z_sil / z_tot * 100, 1) if z_tot else None,
                "zero_rel_frac": f"{z_sil}/{z_tot}",
                "avg_first_rel_chars": round(sum(r["first_relevant_chars"] for r in crows) / n),
                "avg_wasted_chars": round(sum(r["irrelevant_wasted_chars"] for r in crows) / n),
                "avg_repeat_chars": round(sum(r["repeat_chars"] for r in crows) / n),
                "avg_read_chars": round(sum(r["followup_read_chars"] for r in crows) / n),
                "avg_search_calls": round(sum(r["search_calls"] for r in crows) / n, 2),
            }
        )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 4-condition executable Pilot benchmark.")
    parser.add_argument(
        "--mode",
        choices=("dry-run-retrieval-audit", "openai-compat"),
        default="dry-run-retrieval-audit",
    )
    parser.add_argument("--base-url", type=str, default=os.environ.get("OPENAI_BASE_URL", ""))
    parser.add_argument("--api-key", type=str, default=os.environ.get("OPENAI_API_KEY", ""))
    parser.add_argument("--model", type=str, default=os.environ.get("PILOT_MODEL", ""))
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--paper-provider", choices=("deepseek", "qwen"),
                        help="Use the paper's official endpoint, model, non-thinking mode and 2048-token output cap.")
    parser.add_argument("--no-embeddings", action="store_true")
    parser.add_argument("--tasks", type=str, default=str(TASKS_PATH))
    parser.add_argument("--out-dir", type=str, default=str(BENCH_DIR / ".pilot_runs"))
    parser.add_argument("--include-d3", action="store_true", help="Pair C3 on the three predeclared redline tasks with sync-only.")
    args = parser.parse_args()
    if args.paper_provider:
        if args.mode != "openai-compat" or args.temperature != 0:
            parser.error("--paper-provider requires openai-compat mode and temperature 0")
        endpoints = {
            "deepseek": ("https://api.deepseek.com", "deepseek-flash", "DEEPSEEK_API_KEY"),
            "qwen": ("https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1", "qwen4-max", "DASHSCOPE_API_KEY"),
        }
        args.base_url, args.model, key_variable = endpoints[args.paper_provider]
        args.api_key = os.environ.get(key_variable, "")
        if not args.api_key:
            parser.error(f"Set {key_variable} to use this provider")

    if args.mode == "openai-compat" and (not args.base_url or not args.api_key or not args.model):
        raise SystemExit(
            "ERROR: --mode openai-compat requires --base-url, --api-key (or OPENAI_API_KEY), and --model."
        )

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:10]
    run_dir = out_dir / run_id
    run_dir.mkdir()
    tasks = json.loads(Path(args.tasks).read_text(encoding="utf-8"))["tasks"]
    if not tasks:
        parser.error("The task list is empty")
    if args.mode == "openai-compat" and any(t["id"] in GENERATED_CODE_TASKS for t in tasks):
        with tempfile.TemporaryDirectory(prefix="pilot_grader_check_") as probe:
            check = grade_generated_task("pilot_04_short_topic_switch_silence", Path(probe))
            if check.violations != ["MISSING_FILE:binary_search.py"]:
                raise RuntimeError("Generated-code grader preflight failed before model calls")


    # Shared read-only ONNX vector cache across non-mutating tasks for fast execution
    shared_cache = out_dir / "_shared_onnx_cache"
    shared_cache.mkdir(parents=True, exist_ok=True)

    rows: list[dict[str, Any]] = []
    for cond in (*CONDITIONS, *((D3_CONDITION,) if args.include_d3 else ())):
        trace_p = run_dir / f"trace_{args.mode}_{cond}.jsonl"
        for task in tasks:
            if cond == D3_CONDITION and task["id"] not in D3_TASKS:
                continue
            r = run_single_task_condition(
                task,
                cond,
                mode=args.mode,
                trace_path=trace_p,
                run_id=run_id,
                shared_cache_dir=shared_cache,
                use_embeddings=not args.no_embeddings,
                base_url=args.base_url,
                api_key=args.api_key,
                model=args.model,
                temperature=args.temperature,
                paper_provider=args.paper_provider,
            )
            rows.append(r)
            with (run_dir / "completed_tasks.jsonl").open("a", encoding="utf-8") as checkpoint:
                checkpoint.write(json.dumps(r, ensure_ascii=False) + "\n")

    payload = {
        "provenance": {
            "version": pkg_version,
            "run_id": run_id,
            "mode": args.mode,
            "model": args.model if args.mode == "openai-compat" else "deterministic_context_stub (non-LLM harness audit)",
            "use_embeddings": not args.no_embeddings,
            "temperature": args.temperature,
            "paper_provider": args.paper_provider,
            "common_system_prompt": COMMON_SYSTEM_PROMPT,
            "tool_schemas": [*WORKSPACE_TOOLS_SCHEMA, VAULT_SEARCH_TOOL_SCHEMA, VAULT_READ_TOOL_SCHEMA],
            "task_sha256": hashlib.sha256(Path(args.tasks).read_bytes()).hexdigest(),
            "d3_task_rules": D3_TASKS if args.include_d3 else {},
            "n_tasks": len(tasks),
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        "per_task": rows,
    }
    write_pilot_reports(run_dir, payload)


def write_pilot_reports(run_dir: Path, payload: dict[str, Any]) -> None:
    """Rebuild condition summaries and tables from complete per-task observations."""
    meta = payload["provenance"]
    mode = meta["mode"]
    summary = summarize_pilot(payload["per_task"])
    for row in summary:
        row.update(run_id=meta["run_id"], actor_mode=mode, model=meta["model"],
                   temperature=meta["temperature"], use_embeddings=meta["use_embeddings"])
    payload["summary"] = summary
    with (run_dir / "pilot_summary.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    (run_dir / "pilot_raw_runs.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    banner = f"## Pilot results ({mode}, {meta['model']}, {meta['n_tasks']} tasks)"
    warn = ("> Deterministic actor on the public corpus; for harness validation only."
            if mode == "dry-run-retrieval-audit"
            else f"> Chat Completions tool-calling endpoint, temperature={meta['temperature']}.")
    warn += f" Embeddings enabled: {meta['use_embeddings']}."
    def rate_text(value: float | None) -> str:
        return f"{value}%" if value is not None else "NA"

    lines = [
        banner,
        "",
        warn,
        "",
        "| Condition | Task Pass Rate | Pre-Action Fact Recall | Zero-Rel Silence | Avg First-Rel Chars | Avg Wasted Chars | Avg Repeat Chars | Avg Pull Searches |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in summary:
        lines.append(
            f"| {s['condition']} | {s['pass_rate']}% ({s['pass_frac']}) | "
            f"{rate_text(s['pre_action_fact_recall'])} ({s['pre_action_frac']}) | "
            f"{rate_text(s['zero_rel_silence'])} ({s['zero_rel_frac']}) | "
            f"{s['avg_first_rel_chars']} | {s['avg_wasted_chars']} | "
            f"{s['avg_repeat_chars']} | {s['avg_search_calls']} |"
        )
    md_text = "\n".join(lines) + "\n"
    (run_dir / f"pilot_results_{mode}.md").write_text(md_text, encoding="utf-8", newline="\n")
    print(run_dir)
    print(md_text)


if __name__ == "__main__":
    main()
