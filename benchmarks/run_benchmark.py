#!/usr/bin/env python3
"""Reproducible turn-level benchmark, controlled ablation, and paired E2E MCP latency runner.

Key methodology invariants (v0.4.0):
- Fails fast on empty split or invalid schema (never silently falls back to full dataset).
- Reports BOTH Strict Window Timely Recall (`first_needed <= inj_t <= latest_useful`) AND
  By-Deadline Recall (`inj_t <= latest_useful`), plus explicit Mean Delay denominator.
- Reports BOTH Session-Union Precision and Turn-Level Precision.
- Measures delivered_chars and wasted_chars in one identical wire-rendered text unit across all systems.
- Computes Paired Session-Level Bootstrap 95% CIs on unrounded floats with strict case_id alignment,
  comparing Full vs Baseline AND Full vs Reweighted Lexical-Only.
- Splits 1-hop graph ablation into `w/o 1-Hop Graph (All)` vs `w/o Graph Boost Only`.
- Runs Streamable HTTP MCP E2E latency over the exact same sessions & turns as in-process evaluation.
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
import random
import socket
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable

from fact_mcp.baseline import IndexHitBaseline
from fact_mcp.config import AppConfig, GovernanceConfig, PathsConfig, load_config
from fact_mcp.models import RetrievalMode
from fact_mcp.parser import Corpus
from fact_mcp.retriever import HybridRetriever, SessionState


def _git_sha(repo_dir: Path) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or "unknown"
    except Exception:
        return "unknown"


def _normalize_case_v2(raw: dict[str, Any]) -> dict[str, Any]:
    """Support both native v2 turn-level cases and legacy v1 session-level cases."""
    turns: list[str] = list(raw["turns"])
    n_turns = len(turns)
    if "turn_essential" in raw:
        turn_ess = list(raw["turn_essential"])
        turn_acc = [set(x) for x in raw.get("turn_acceptable", [[] for _ in range(n_turns)])]
        zero_flags = list(raw.get("strict_zero_rel_turns", [False] * n_turns))
    else:
        ess_list = list(raw.get("essential", []))
        acc_list = list(raw.get("acceptable", []))
        turn_ess = [
            {"doc": d, "first_needed_turn": 0, "latest_useful_turn": max(0, n_turns - 1)}
            for d in ess_list
        ]
        turn_acc = [set(acc_list) for _ in range(n_turns)]
        is_zero = (len(ess_list) == 0) and (len(acc_list) == 0)
        zero_flags = [is_zero for _ in range(n_turns)]
    return {
        "id": str(raw["id"]),
        "split": str(raw.get("split", "all")),
        "bucket": str(raw.get("bucket", "unknown")),
        "turns": turns,
        "turn_essential": turn_ess,
        "turn_acceptable": turn_acc,
        "strict_zero_rel_turns": zero_flags,
    }


def _validate_cases(cases: list[dict[str, Any]], corpus: Corpus) -> None:
    """Validate benchmark schema & corpus referential integrity before scoring."""
    seen_ids: set[str] = set()
    for c in cases:
        cid = c["id"]
        if cid in seen_ids:
            raise ValueError(f"Duplicate case id: {cid}")
        seen_ids.add(cid)
        n_turns = len(c["turns"])
        if n_turns == 0:
            raise ValueError(f"Case {cid} has 0 turns")
        if len(c["turn_acceptable"]) != n_turns:
            raise ValueError(f"Case {cid}: turn_acceptable length mismatch ({len(c['turn_acceptable'])} != {n_turns})")
        if len(c["strict_zero_rel_turns"]) != n_turns:
            raise ValueError(
                f"Case {cid}: strict_zero_rel_turns length mismatch ({len(c['strict_zero_rel_turns'])} != {n_turns})"
            )
        ess_turns: set[int] = set()
        for spec in c["turn_essential"]:
            doc = str(spec["doc"])
            if doc not in corpus.primary_docs:
                raise ValueError(f"Case {cid}: essential doc '{doc}' not found in corpus.primary_docs")
            first_t = int(spec["first_needed_turn"])
            latest_t = int(spec["latest_useful_turn"])
            if not (0 <= first_t <= latest_t < n_turns):
                raise ValueError(
                    f"Case {cid}: invalid turn window [{first_t}, {latest_t}] for doc '{doc}' (n_turns={n_turns})"
                )
            for t in range(first_t, latest_t + 1):
                ess_turns.add(t)
        for t_idx, is_zero in enumerate(c["strict_zero_rel_turns"]):
            if is_zero and (t_idx in ess_turns or bool(c["turn_acceptable"][t_idx])):
                raise ValueError(
                    f"Case {cid} turn {t_idx}: marked strict_zero_rel_turns=True but has essential/acceptable labels"
                )


def _evaluate_session_records(
    case: dict[str, Any],
    turn_outputs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute per-session turn-level and session-level metrics using unified wire-rendered chars."""
    turn_ess: list[dict[str, Any]] = case["turn_essential"]
    turn_acc: list[set[str]] = case["turn_acceptable"]
    zero_flags: list[bool] = case["strict_zero_rel_turns"]
    n_turns = len(case["turns"])

    essential_all = {e["doc"] for e in turn_ess}
    acceptable_all = set(essential_all)
    for s in turn_acc:
        acceptable_all |= s

    # Per-turn essential & acceptable sets for turn-level precision
    ess_by_turn: list[set[str]] = [set() for _ in range(n_turns)]
    for spec in turn_ess:
        doc = spec["doc"]
        for t in range(int(spec["first_needed_turn"]), int(spec["latest_useful_turn"]) + 1):
            ess_by_turn[t].add(doc)
    acc_by_turn: list[set[str]] = [ess_by_turn[t] | turn_acc[t] for t in range(n_turns)]

    first_injected_turn: dict[str, int] = {}
    all_injected_set: set[str] = set()
    delivered_chars = 0
    wasted_chars = 0
    turn_inj_cnt = 0
    turn_strict_rel_cnt = 0
    turn_tol_rel_cnt = 0
    zero_turns = 0
    zero_silent = 0
    latencies: list[float] = []
    branch_hits: list[tuple[str, bool, bool]] = []

    for t_idx, tout in enumerate(turn_outputs):
        latencies.append(float(tout["latency_ms"]))
        docs_t: list[str] = list(tout["docs"])
        doc_chars_t: dict[str, int] = dict(tout.get("doc_chars", {}))
        delivered_chars += int(tout["delivered_chars"])
        if zero_flags[t_idx]:
            zero_turns += 1
            if not docs_t:
                zero_silent += 1
        branches_t: dict[str, str] = dict(tout.get("branches", {}))
        for d in docs_t:
            if d not in first_injected_turn:
                first_injected_turn[d] = t_idx
            all_injected_set.add(d)
            turn_inj_cnt += 1
            if d in ess_by_turn[t_idx]:
                turn_strict_rel_cnt += 1
            if d in acc_by_turn[t_idx]:
                turn_tol_rel_cnt += 1
            if d not in acceptable_all:
                wasted_chars += int(doc_chars_t.get(d, 0))
            br = branches_t.get(d, "unknown")
            branch_hits.append((br, d in essential_all, d in acceptable_all))

    ess_tot = len(turn_ess)
    ess_session_hit = 0
    ess_by_deadline_hit = 0
    ess_strict_window_hit = 0
    early_deliveries: list[dict[str, Any]] = []
    delay_turns: list[int] = []
    late_count = 0

    for spec in turn_ess:
        doc = spec["doc"]
        first_t = int(spec["first_needed_turn"])
        latest_t = int(spec["latest_useful_turn"])
        if doc in first_injected_turn:
            ess_session_hit += 1
            inj_t = first_injected_turn[doc]
            if inj_t <= latest_t:
                ess_by_deadline_hit += 1
                if inj_t >= first_t:
                    ess_strict_window_hit += 1
                else:
                    early_deliveries.append(
                        {"doc": doc, "injected_turn": inj_t, "first_needed": first_t, "latest_useful": latest_t}
                    )
                delay_turns.append(max(0, inj_t - first_t))
            else:
                late_count += 1
                delay_turns.append(inj_t - latest_t)

    inj_cnt = len(all_injected_set)
    strict_rel_cnt = len(all_injected_set & essential_all)
    tol_rel_cnt = len(all_injected_set & acceptable_all)

    return {
        "id": case["id"],
        "bucket": case["bucket"],
        "ess_tot": ess_tot,
        "ess_session_hit": ess_session_hit,
        "ess_by_deadline_hit": ess_by_deadline_hit,
        "ess_strict_window_hit": ess_strict_window_hit,
        "early_deliveries": early_deliveries,
        "delay_turns": delay_turns,
        "late_count": late_count,
        "inj_cnt": inj_cnt,
        "strict_rel_cnt": strict_rel_cnt,
        "tol_rel_cnt": tol_rel_cnt,
        "turn_inj_cnt": turn_inj_cnt,
        "turn_strict_rel_cnt": turn_strict_rel_cnt,
        "turn_tol_rel_cnt": turn_tol_rel_cnt,
        "delivered_chars": delivered_chars,
        "wasted_chars": wasted_chars,
        "zero_turns": zero_turns,
        "zero_silent": zero_silent,
        "latencies": latencies,
        "branch_hits": branch_hits,
        "missing": sorted(essential_all - all_injected_set),
        "noise": sorted(all_injected_set - acceptable_all),
        "injected": sorted(all_injected_set),
        "first_injected_turn": first_injected_turn,
    }


def _aggregate_raw(records: list[dict[str, Any]]) -> dict[str, float]:
    """Compute unrounded float metrics (used internally for unbiased Bootstrap CIs)."""
    ess_tot = sum(r["ess_tot"] for r in records)
    ess_sess = sum(r["ess_session_hit"] for r in records)
    ess_deadline = sum(r["ess_by_deadline_hit"] for r in records)
    ess_window = sum(r["ess_strict_window_hit"] for r in records)
    delays = [d for r in records for d in r["delay_turns"]]
    inj_cnt = sum(r["inj_cnt"] for r in records)
    strict_rel = sum(r["strict_rel_cnt"] for r in records)
    tol_rel = sum(r["tol_rel_cnt"] for r in records)
    t_inj_cnt = sum(r["turn_inj_cnt"] for r in records)
    t_strict_rel = sum(r["turn_strict_rel_cnt"] for r in records)
    t_tol_rel = sum(r["turn_tol_rel_cnt"] for r in records)
    deliv_chars = sum(r["delivered_chars"] for r in records)
    wasted_chars = sum(r["wasted_chars"] for r in records)
    zero_turns = sum(r["zero_turns"] for r in records)
    zero_silent = sum(r["zero_silent"] for r in records)

    by_deadline_rec = (ess_deadline / ess_tot) if ess_tot else 1.0
    strict_win_rec = (ess_window / ess_tot) if ess_tot else 1.0
    sess_rec = (ess_sess / ess_tot) if ess_tot else 1.0
    strict_prec = (strict_rel / inj_cnt) if inj_cnt else 1.0
    tol_prec = (tol_rel / inj_cnt) if inj_cnt else 1.0
    turn_strict_prec = (t_strict_rel / t_inj_cnt) if t_inj_cnt else 1.0
    turn_tol_prec = (t_tol_rel / t_inj_cnt) if t_inj_cnt else 1.0
    util_f1 = (2 * sess_rec * tol_prec / (sess_rec + tol_prec)) if (sess_rec + tol_prec) > 0 else 0.0
    by_deadline_f1 = (
        (2 * by_deadline_rec * tol_prec / (by_deadline_rec + tol_prec))
        if (by_deadline_rec + tol_prec) > 0
        else 0.0
    )
    strict_win_f1 = (
        (2 * strict_win_rec * turn_tol_prec / (strict_win_rec + turn_tol_prec))
        if (strict_win_rec + turn_tol_prec) > 0
        else 0.0
    )
    silence_rate = (zero_silent / zero_turns) if zero_turns else 1.0
    n = max(1, len(records))
    return {
        "by_deadline_recall": by_deadline_rec * 100.0,
        "strict_window_timely_recall": strict_win_rec * 100.0,
        "session_recall": sess_rec * 100.0,
        "mean_delay_turns": (sum(delays) / len(delays)) if delays else 0.0,
        "strict_precision": strict_prec * 100.0,
        "tolerant_precision": tol_prec * 100.0,
        "turn_strict_precision": turn_strict_prec * 100.0,
        "turn_tolerant_precision": turn_tol_prec * 100.0,
        "utility_f1": util_f1 * 100.0,
        "by_deadline_f1": by_deadline_f1 * 100.0,
        "strict_window_f1": strict_win_f1 * 100.0,
        "strict_silence_rate": silence_rate * 100.0,
        "avg_files": inj_cnt / n,
        "avg_chars": deliv_chars / n,
        "avg_wasted_chars": wasted_chars / n,
    }


def _aggregate_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    raw = _aggregate_raw(records)
    ess_tot = sum(r["ess_tot"] for r in records)
    ess_deadline = sum(r["ess_by_deadline_hit"] for r in records)
    ess_window = sum(r["ess_strict_window_hit"] for r in records)
    delays = [d for r in records for d in r["delay_turns"]]
    late_count = sum(r["late_count"] for r in records)
    zero_turns = sum(r["zero_turns"] for r in records)
    zero_silent = sum(r["zero_silent"] for r in records)
    lats = sorted(lat for r in records for lat in r["latencies"])
    p50 = statistics.median(lats) if lats else 0.0
    p95 = lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0.0

    branch_summary: dict[str, dict[str, int]] = {}
    for r in records:
        for br, is_ess, is_acc in r["branch_hits"]:
            bs = branch_summary.setdefault(br, {"total": 0, "ess": 0, "acc": 0})
            bs["total"] += 1
            if is_ess:
                bs["ess"] += 1
            if is_acc:
                bs["acc"] += 1

    bucket_summary: dict[str, dict[str, int]] = {}
    for r in records:
        bk = bucket_summary.setdefault(
            r["bucket"],
            {
                "ess_tot": 0,
                "by_deadline": 0,
                "strict_window": 0,
                "sess": 0,
                "inj": 0,
                "tol": 0,
                "zero_t": 0,
                "zero_s": 0,
                "wasted": 0,
            },
        )
        bk["ess_tot"] += r["ess_tot"]
        bk["by_deadline"] += r["ess_by_deadline_hit"]
        bk["strict_window"] += r["ess_strict_window_hit"]
        bk["sess"] += r["ess_session_hit"]
        bk["inj"] += r["inj_cnt"]
        bk["tol"] += r["tol_rel_cnt"]
        bk["zero_t"] += r["zero_turns"]
        bk["zero_s"] += r["zero_silent"]
        bk["wasted"] += r["wasted_chars"]

    early_cases = [
        {"id": r["id"], "early": r["early_deliveries"]}
        for r in records
        if r["early_deliveries"]
    ]

    return {
        "by_deadline_recall": round(raw["by_deadline_recall"], 1),
        "by_deadline_frac": f"{ess_deadline}/{ess_tot}",
        "strict_window_timely_recall": round(raw["strict_window_timely_recall"], 1),
        "strict_window_frac": f"{ess_window}/{ess_tot}",
        "session_recall": round(raw["session_recall"], 1),
        "mean_delay_turns": round(raw["mean_delay_turns"], 3),
        "delay_denom": len(delays),
        "late_count": late_count,
        "strict_precision": round(raw["strict_precision"], 1),
        "tolerant_precision": round(raw["tolerant_precision"], 1),
        "turn_strict_precision": round(raw["turn_strict_precision"], 1),
        "turn_tolerant_precision": round(raw["turn_tolerant_precision"], 1),
        "utility_f1": round(raw["utility_f1"], 1),
        "by_deadline_f1": round(raw["by_deadline_f1"], 1),
        "strict_window_f1": round(raw["strict_window_f1"], 1),
        "strict_silence_rate": round(raw["strict_silence_rate"], 1),
        "strict_silence_frac": f"{zero_silent}/{zero_turns}",
        "avg_files": round(raw["avg_files"], 2),
        "avg_chars": round(raw["avg_chars"]),
        "est_tokens_div2p2": round(raw["avg_chars"] / 2.2),
        "avg_wasted_chars": round(raw["avg_wasted_chars"]),
        "p50_ms": round(p50, 2),
        "p95_ms": round(p95, 2),
        "branches": branch_summary,
        "buckets": bucket_summary,
        "early_deliveries": early_cases,
        "misses": [
            {"id": r["id"], "bucket": r["bucket"], "missing": r["missing"], "noise": r["noise"]}
            for r in records
            if r["missing"] or r["noise"]
        ],
    }


def paired_bootstrap_ci(
    records_a: list[dict[str, Any]],
    records_b: list[dict[str, Any]],
    metric_key: str,
    n_resamples: int = 2000,
    seed: int = 42,
) -> dict[str, float]:
    """Compute paired session-level Bootstrap 95% CI on unrounded floats with strict case_id check."""
    if len(records_a) != len(records_b):
        raise ValueError(f"Mismatched record lengths: {len(records_a)} vs {len(records_b)}")
    ids_a = [r["id"] for r in records_a]
    ids_b = [r["id"] for r in records_b]
    if ids_a != ids_b:
        raise ValueError("Paired bootstrap records are not aligned by case id")

    n = len(records_a)
    rng = random.Random(seed)
    deltas: list[float] = []
    for _ in range(n_resamples):
        idxs = [rng.randrange(n) for _ in range(n)]
        sub_a = [records_a[i] for i in idxs]
        sub_b = [records_b[i] for i in idxs]
        m_a = _aggregate_raw(sub_a)[metric_key]
        m_b = _aggregate_raw(sub_b)[metric_key]
        deltas.append(m_a - m_b)
    deltas.sort()
    point = _aggregate_raw(records_a)[metric_key] - _aggregate_raw(records_b)[metric_key]
    lo = deltas[int(0.025 * n_resamples)]
    hi = deltas[min(n_resamples - 1, int(0.975 * n_resamples))]
    return {"delta": round(point, 2), "ci_low": round(lo, 2), "ci_high": round(hi, 2)}


def evaluate_method(
    name: str,
    cases: list[dict[str, Any]],
    runner: Callable[[list[str]], list[dict[str, Any]]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    records: list[dict[str, Any]] = []
    for c in cases:
        t_out = runner(c["turns"])
        records.append(_evaluate_session_records(c, t_out))
    agg = _aggregate_records(records)
    agg["method"] = name
    return agg, records


def _render_baseline_wire_block(doc_name: str, raw_text: str) -> str:
    """Render baseline injected file in the identical wire envelope used by memory_sync."""
    return f"=== MEMORY FILE: {doc_name}.md (branch=baseline_trigger) ===\n{raw_text.rstrip()}"


def _make_baseline_runner(baseline: IndexHitBaseline, corpus: Corpus):
    def _run(turns: list[str]) -> list[dict[str, Any]]:
        covered: set[str] = set()
        out: list[dict[str, Any]] = []
        for t in turns:
            t0 = time.perf_counter()
            hits = baseline.match_turn(t, covered)
            lat = (time.perf_counter() - t0) * 1000.0
            names = [h.name for h in hits if h.name in corpus.primary_docs]
            blocks = [
                _render_baseline_wire_block(n, corpus.primary_docs[n].raw_text)
                for n in names
            ]
            doc_chars = {n: len(b) for n, b in zip(names, blocks)}
            total_chars = sum(len(b) for b in blocks) + (2 * max(0, len(blocks) - 1))
            out.append(
                {
                    "docs": names,
                    "doc_chars": doc_chars,
                    "delivered_chars": total_chars,
                    "latency_ms": lat,
                    "branches": {n: "baseline_trigger" for n in names},
                }
            )
        return out

    return _run


def _make_retriever_runner(ret: HybridRetriever, mode: RetrievalMode):
    def _run(turns: list[str]) -> list[dict[str, Any]]:
        sess = SessionState("eval", "eval", mode=mode)
        out: list[dict[str, Any]] = []
        for t in turns:
            res = ret.recall(t, sess, mode=mode)
            names = [s.doc_name for s in res.selected]
            branches = {s.doc_name: getattr(s, "gate_branch", "") or mode for s in res.selected}
            doc_chars = {
                s.doc_name: len(blk)
                for s, blk in zip(res.selected, res.rendered_blocks)
            }
            out.append(
                {
                    "docs": names,
                    "doc_chars": doc_chars,
                    "delivered_chars": res.injected_chars,
                    "latency_ms": res.latency_ms,
                    "branches": branches,
                }
            )
        return out

    return _run


def measure_paired_e2e_mcp_latency(
    cfg_path: Path, cases: list[dict[str, Any]]
) -> dict[str, Any]:
    """Measure real localhost Streamable HTTP MCP memory_sync over the EXACT same sessions/turns."""
    import anyio
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "fact_mcp.server",
            "--config",
            str(cfg_path),
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.2)

        lats: list[float] = []

        async def _probe() -> None:
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (rs, ws):
                async with ClientSession(rs, ws) as cs:
                    await cs.initialize()
                    # Warm up once
                    w_boot = await cs.call_tool("memory_bootstrap", {"client_id": "bench", "mode": "precise"})
                    w_sid = [
                        l.split(":", 1)[1].strip()
                        for l in w_boot.content[0].text.splitlines()
                        if l.startswith("session_id:")
                    ][0]
                    await cs.call_tool("memory_sync", {"session_id": w_sid, "user_message": "warmup query 预热查询"})

                    for c in cases:
                        boot = await cs.call_tool("memory_bootstrap", {"client_id": "bench", "mode": "precise"})
                        sid = [
                            l.split(":", 1)[1].strip()
                            for l in boot.content[0].text.splitlines()
                            if l.startswith("session_id:")
                        ][0]
                        for msg in c["turns"]:
                            t0 = time.perf_counter()
                            await cs.call_tool(
                                "memory_sync",
                                {"session_id": sid, "user_message": msg},
                            )
                            lats.append((time.perf_counter() - t0) * 1000.0)

        anyio.run(_probe)
        lats.sort()
        return {
            "n_sessions": len(cases),
            "n_calls": len(lats),
            "p50_ms": round(statistics.median(lats), 2) if lats else 0.0,
            "p95_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 2) if lats else 0.0,
            "max_ms": round(max(lats), 2) if lats else 0.0,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _supports_ablation() -> bool:
    sig = inspect.signature(HybridRetriever.__init__)
    return "ablation" in sig.parameters


def _build_default_public_config(bench_dir: Path) -> tuple[AppConfig, Path]:
    vault = bench_dir / "public_vault"
    mem = vault / "memory"
    cache = bench_dir / ".bench_cache"
    cache.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
        paths=PathsConfig(
            directives_path=vault / "DIRECTIVES.md",
            index_path=mem / "INDEX.md",
            memory_dir=mem,
            writing_rules_path=mem / "memory-writing-rules.md",
            cache_dir=cache,
        ),
        governance=GovernanceConfig(approval_mode="readonly"),
        clients={"default": "readonly"},
    )
    cfg_toml = cache / "public_bench.toml"
    cfg_toml.write_text(
        f'[paths]\n'
        f'directives_path = "{cfg.paths.directives_path.as_posix()}"\n'
        f'index_path = "{cfg.paths.index_path.as_posix()}"\n'
        f'memory_dir = "{cfg.paths.memory_dir.as_posix()}"\n'
        f'writing_rules_path = "{cfg.paths.writing_rules_path.as_posix()}"\n'
        f'cache_dir = "{cfg.paths.cache_dir.as_posix()}"\n'
        f'[governance]\napproval_mode = "readonly"\n'
        f'[clients]\ndefault = "readonly"\n',
        encoding="utf-8",
        newline="\n",
    )
    return cfg, cfg_toml


def main() -> None:
    parser = argparse.ArgumentParser(description="Run reproducible turn-level benchmark & ablations.")
    bench_dir = Path(__file__).resolve().parent
    parser.add_argument("--config", type=str, default=None, help="Optional TOML config path")
    parser.add_argument(
        "--benchmark",
        type=str,
        default=str(bench_dir / "public_benchmark.json"),
        help="Turn-level benchmark JSON path",
    )
    parser.add_argument("--split", choices=("all", "dev", "test"), default="test")
    parser.add_argument("--out-json", type=str, default=None)
    parser.add_argument("--out-md", type=str, default=None)
    parser.add_argument("--run-ablations", action="store_true")
    parser.add_argument("--measure-e2e-mcp", action="store_true")
    parser.add_argument("--bootstrap-samples", type=int, default=2000)
    args = parser.parse_args()

    if args.config:
        cfg_path = Path(args.config).resolve()
        cfg = load_config(cfg_path)
    else:
        cfg, cfg_path = _build_default_public_config(bench_dir)

    raw_bench = json.loads(Path(args.benchmark).read_text(encoding="utf-8"))
    all_cases = [_normalize_case_v2(c) for c in raw_bench["cases"]]
    cases = [c for c in all_cases if args.split == "all" or c["split"] == args.split]
    if not cases:
        available = sorted({c["split"] for c in all_cases})
        raise SystemExit(
            f"ERROR: split='{args.split}' matched 0 cases in {args.benchmark} (available splits: {available})"
        )

    t_init = time.perf_counter()
    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    _validate_cases(cases, corpus)

    baseline = IndexHitBaseline(corpus.index_rows, set(corpus.primary_docs))
    lexical_only = HybridRetriever(corpus, cfg, use_embeddings=False)
    hybrid = HybridRetriever(corpus, cfg, use_embeddings=True)
    init_sec = round(time.perf_counter() - t_init, 2)

    # Warm up ONNX runtime once
    _ = hybrid.recall("warmup query 预热查询", SessionState("warmup", "eval"))

    systems: list[tuple[str, Any]] = [
        ("Baseline (index-hit)", _make_baseline_runner(baseline, corpus)),
        ("Lexical-Only (re-weighted)", _make_retriever_runner(lexical_only, "precise")),
        ("Hybrid-Precise (Full)", _make_retriever_runner(hybrid, "precise")),
        ("Hybrid-Panoramic", _make_retriever_runner(hybrid, "panoramic")),
    ]

    sys_results: list[dict[str, Any]] = []
    sys_records: dict[str, list[dict[str, Any]]] = {}
    for m_name, runner in systems:
        agg, recs = evaluate_method(m_name, cases, runner)
        sys_results.append(agg)
        sys_records[m_name] = recs

    full_recs = sys_records["Hybrid-Precise (Full)"]
    base_recs = sys_records["Baseline (index-hit)"]
    lex_recs = sys_records["Lexical-Only (re-weighted)"]

    bootstrap_vs_base = {
        "by_deadline_recall": paired_bootstrap_ci(full_recs, base_recs, "by_deadline_recall", args.bootstrap_samples),
        "strict_window_timely_recall": paired_bootstrap_ci(
            full_recs, base_recs, "strict_window_timely_recall", args.bootstrap_samples
        ),
        "strict_precision": paired_bootstrap_ci(full_recs, base_recs, "strict_precision", args.bootstrap_samples),
        "by_deadline_f1": paired_bootstrap_ci(full_recs, base_recs, "by_deadline_f1", args.bootstrap_samples),
        "strict_window_f1": paired_bootstrap_ci(full_recs, base_recs, "strict_window_f1", args.bootstrap_samples),
        "avg_chars": paired_bootstrap_ci(full_recs, base_recs, "avg_chars", args.bootstrap_samples),
    }
    bootstrap_vs_lexical = {
        "by_deadline_recall": paired_bootstrap_ci(full_recs, lex_recs, "by_deadline_recall", args.bootstrap_samples),
        "strict_window_timely_recall": paired_bootstrap_ci(
            full_recs, lex_recs, "strict_window_timely_recall", args.bootstrap_samples
        ),
        "strict_precision": paired_bootstrap_ci(full_recs, lex_recs, "strict_precision", args.bootstrap_samples),
        "turn_tolerant_precision": paired_bootstrap_ci(
            full_recs, lex_recs, "turn_tolerant_precision", args.bootstrap_samples
        ),
        "by_deadline_f1": paired_bootstrap_ci(full_recs, lex_recs, "by_deadline_f1", args.bootstrap_samples),
        "avg_chars": paired_bootstrap_ci(full_recs, lex_recs, "avg_chars", args.bootstrap_samples),
    }

    ablation_results: list[dict[str, Any]] = []
    if args.run_ablations and _supports_ablation():
        from fact_mcp.retriever import AblationConfig

        ablation_specs = [
            ("w/o Trigger Specificity", AblationConfig(disable_trigger_specificity=True)),
            ("w/o BM25 Lexical", AblationConfig(disable_bm25=True)),
            ("w/o Dense ONNX (frozen weights)", AblationConfig(disable_dense=True)),
            ("w/o Pure-Dense Rescue", AblationConfig(disable_pure_dense_rescue=True)),
            ("w/o 1-Hop Graph (All)", AblationConfig(disable_graph=True)),
            ("w/o Graph Boost Only", AblationConfig(disable_graph_boost_only=True)),
            ("w/o Seed TTL Decay", AblationConfig(disable_seed_ttl=True)),
            ("w/o Topic-Switch Guard", AblationConfig(disable_topic_switch_guard=True)),
        ]
        for ab_name, ab_cfg in ablation_specs:
            ret_ab = HybridRetriever(
                corpus,
                cfg,
                use_embeddings=True,
                embedder=hybrid.embedder,
                ablation=ab_cfg,
            )
            agg_ab, recs_ab = evaluate_method(
                ab_name, cases, _make_retriever_runner(ret_ab, "precise")
            )
            agg_ab["delta_vs_full"] = {
                "by_deadline_recall": paired_bootstrap_ci(
                    full_recs, recs_ab, "by_deadline_recall", args.bootstrap_samples
                ),
                "strict_window_timely_recall": paired_bootstrap_ci(
                    full_recs, recs_ab, "strict_window_timely_recall", args.bootstrap_samples
                ),
                "by_deadline_f1": paired_bootstrap_ci(
                    full_recs, recs_ab, "by_deadline_f1", args.bootstrap_samples
                ),
                "strict_silence_rate": paired_bootstrap_ci(
                    full_recs, recs_ab, "strict_silence_rate", args.bootstrap_samples
                ),
            }
            ablation_results.append(agg_ab)

    e2e_mcp: dict[str, Any] | None = None
    if args.measure_e2e_mcp:
        e2e_mcp = measure_paired_e2e_mcp_latency(cfg_path, cases)
        e2e_mcp["inproc_p50_ms"] = sys_results[2]["p50_ms"]
        e2e_mcp["inproc_p95_ms"] = sys_results[2]["p95_ms"]
        e2e_mcp["protocol_delta_p50_ms"] = round(e2e_mcp["p50_ms"] - sys_results[2]["p50_ms"], 2)

    from fact_mcp import __version__ as pkg_version

    summary = {
        "provenance": {
            "version": pkg_version,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "git_sha": _git_sha(bench_dir.parent),
            "python_version": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            "benchmark": str(Path(args.benchmark).name),
            "split": args.split,
            "n_sessions": len(cases),
            "n_turns": sum(len(c["turns"]) for c in cases),
            "primary_docs": len(corpus.primary_docs),
            "archive_docs": len(corpus.archive_docs),
            "chunks": len(hybrid.chunks),
            "model_name": cfg.embedding.model_name,
            "model_revision": hybrid.embedder.model_revision() if hybrid.embedder else "disabled",
            "init_sec": init_sec,
            "ablation_supported": _supports_ablation(),
        },
        "systems": sys_results,
        "bootstrap_full_vs_baseline": bootstrap_vs_base,
        "bootstrap_full_vs_lexical": bootstrap_vs_lexical,
        "ablations": ablation_results,
        "e2e_mcp_latency": e2e_mcp,
    }

    if args.out_json:
        out_p = Path(args.out_json)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    md_lines = [
        f"## Benchmark Summary (`{summary['provenance']['benchmark']}`, split=`{args.split}`, N={len(cases)} sessions / {summary['provenance']['n_turns']} turns)",
        "",
        f"- Version: `v{pkg_version}` | Commit: `{summary['provenance']['git_sha']}` | Corpus: **{len(corpus.primary_docs)}** primary docs (**{len(hybrid.chunks)}** chunks), **{len(corpus.archive_docs)}** archives | Model: `{cfg.embedding.model_name}` (`rev={summary['provenance']['model_revision']}`) | Init: `{init_sec}s`",
        "",
        "| System | By-Deadline Recall | Strict-Window Recall | Mean Delay (n) | Sess Strict / Tol Prec | Turn Strict / Tol Prec | By-Deadline F1 | Strict Zero-Rel Silence | Avg Wire Chars (~Tok) | Wasted Wire Chars | P50 / P95 (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sys_results:
        md_lines.append(
            f"| {r['method']} | {r['by_deadline_recall']}% ({r['by_deadline_frac']}) | "
            f"{r['strict_window_timely_recall']}% ({r['strict_window_frac']}) | "
            f"{r['mean_delay_turns']} (n={r['delay_denom']}) | "
            f"{r['strict_precision']}% / {r['tolerant_precision']}% | "
            f"{r['turn_strict_precision']}% / {r['turn_tolerant_precision']}% | "
            f"{r['by_deadline_f1']}% | {r['strict_silence_rate']}% ({r['strict_silence_frac']}) | "
            f"{r['avg_chars']} (~{r['est_tokens_div2p2']}) | {r['avg_wasted_chars']} | {r['p50_ms']} / {r['p95_ms']} |"
        )

    b_drec = bootstrap_vs_base["by_deadline_recall"]
    b_wrec = bootstrap_vs_base["strict_window_timely_recall"]
    b_df1 = bootstrap_vs_base["by_deadline_f1"]
    l_drec = bootstrap_vs_lexical["by_deadline_recall"]
    l_sprec = bootstrap_vs_lexical["strict_precision"]
    l_chars = bootstrap_vs_lexical["avg_chars"]
    md_lines.extend(
        [
            "",
            f"- **Paired Bootstrap (B={args.bootstrap_samples}, seed=42, unrounded) Full vs Baseline**: "
            f"ΔBy-Deadline Recall = `{b_drec['delta']:+.2f} pp` `[{b_drec['ci_low']:+.2f}, {b_drec['ci_high']:+.2f}]`, "
            f"ΔStrict-Window Recall = `{b_wrec['delta']:+.2f} pp` `[{b_wrec['ci_low']:+.2f}, {b_wrec['ci_high']:+.2f}]`, "
            f"ΔBy-Deadline F1 = `{b_df1['delta']:+.2f} pp` `[{b_df1['ci_low']:+.2f}, {b_df1['ci_high']:+.2f}]`.",
            f"- **Paired Bootstrap (Full vs Reweighted Lexical-Only)**: "
            f"ΔBy-Deadline Recall = `{l_drec['delta']:+.2f} pp` `[{l_drec['ci_low']:+.2f}, {l_drec['ci_high']:+.2f}]`, "
            f"ΔStrict Prec = `{l_sprec['delta']:+.2f} pp` `[{l_sprec['ci_low']:+.2f}, {l_sprec['ci_high']:+.2f}]`, "
            f"ΔAvg Wire Chars = `{l_chars['delta']:+.1f}` `[{l_chars['ci_low']:+.1f}, {l_chars['ci_high']:+.1f}]`.",
        ]
    )

    if ablation_results:
        md_lines.extend(
            [
                "",
                "### Controlled Single-Component Ablation (Frozen Parameters, One Switch Removed at a Time)",
                "",
                "| Variant | By-Deadline Recall | Strict-Window Recall | Strict / Tol Prec | By-Deadline F1 | Strict Silence | Wasted Wire | ΔBy-Deadline F1 (Full − Variant, 95% CI) |",
                "|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        full_row = sys_results[2]
        md_lines.append(
            f"| **Hybrid-Precise (Full)** | **{full_row['by_deadline_recall']}%** | **{full_row['strict_window_timely_recall']}%** | "
            f"**{full_row['strict_precision']}% / {full_row['tolerant_precision']}%** | **{full_row['by_deadline_f1']}%** | "
            f"**{full_row['strict_silence_rate']}% ({full_row['strict_silence_frac']})** | **{full_row['avg_wasted_chars']}** | baseline (0.00) |"
        )
        for ab in ablation_results:
            d = ab["delta_vs_full"]["by_deadline_f1"]
            md_lines.append(
                f"| {ab['method']} | {ab['by_deadline_recall']}% | {ab['strict_window_timely_recall']}% | "
                f"{ab['strict_precision']}% / {ab['tolerant_precision']}% | {ab['by_deadline_f1']}% | "
                f"{ab['strict_silence_rate']}% ({ab['strict_silence_frac']}) | {ab['avg_wasted_chars']} | "
                f"`{d['delta']:+.2f}` `[{d['ci_low']:+.2f}, {d['ci_high']:+.2f}]` |"
            )

    if e2e_mcp:
        md_lines.extend(
            [
                "",
                f"- **Paired Localhost Streamable HTTP MCP `memory_sync` E2E Latency** "
                f"(identical {e2e_mcp['n_sessions']} sessions / {e2e_mcp['n_calls']} turns): "
                f"HTTP P50/P95 = `{e2e_mcp['p50_ms']} / {e2e_mcp['p95_ms']} ms` (Max `{e2e_mcp['max_ms']} ms`) vs "
                f"In-Process P50/P95 = `{e2e_mcp['inproc_p50_ms']} / {e2e_mcp['inproc_p95_ms']} ms` "
                f"(Protocol + JSON-RPC delta P50 = `{e2e_mcp['protocol_delta_p50_ms']:+.2f} ms`).",
            ]
        )

    md_text = "\n".join(md_lines) + "\n"
    if args.out_md:
        out_m = Path(args.out_md)
        out_m.parent.mkdir(parents=True, exist_ok=True)
        out_m.write_text(md_text, encoding="utf-8", newline="\n")
    print(md_text)


if __name__ == "__main__":
    main()
