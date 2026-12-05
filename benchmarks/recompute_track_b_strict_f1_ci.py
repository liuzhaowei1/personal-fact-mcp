#!/usr/bin/env python3
"""One-command local script to compute Track B Strict-F1, exact numerator/denominator counts,
and paired Bootstrap 95% CI (including P1-5 w/o 1-Hop) from your private Track B benchmark JSON.

Usage (inside personal-fact-mcp repo root):
    python3 benchmarks/recompute_track_b_strict_f1_ci.py --split all --benchmark <gold-file> --config <config-file>
"""
from __future__ import annotations

import argparse
import hashlib
import tempfile
import csv
import json
import random
from pathlib import Path

from fact_mcp.baseline import IndexHitBaseline
from fact_mcp.config import load_config
from fact_mcp.parser import Corpus
from fact_mcp.retriever import AblationConfig, HybridRetriever
import run_benchmark as rb


def counted_rate(hits: int, total: int) -> str:
    if not total:
        return f"NA ({hits}/0)"
    return f"{hits/total*100:.1f}% ({hits}/{total})"


def summarize_rows(rows: list[dict]) -> dict:
    ess = sum(r["ess_tot"] for r in rows)
    by_dl = sum(r["ess_by_deadline_hit"] for r in rows)
    sw = sum(r["ess_strict_window_hit"] for r in rows)
    inj = sum(r["inj_cnt"] for r in rows)
    se = sum(r["strict_rel_cnt"] for r in rows)
    st = sum(r["tol_rel_cnt"] for r in rows)
    tinj = sum(r["turn_inj_cnt"] for r in rows)
    te = sum(r["turn_strict_rel_cnt"] for r in rows)
    tt = sum(r["turn_tol_rel_cnt"] for r in rows)
    zt = sum(r["zero_turns"] for r in rows)
    zs = sum(r["zero_silent"] for r in rows)
    rec = by_dl / ess if ess else 0.0
    sp = se / inj if inj else 0.0
    tp = st / inj if inj else 0.0
    sf1 = 2 * rec * sp / (rec + sp) * 100 if (rec + sp) else 0.0
    tf1 = 2 * rec * tp / (rec + tp) * 100 if (rec + tp) else 0.0
    return {
        "by_deadline_recall": counted_rate(by_dl, ess),
        "strict_window_recall": counted_rate(sw, ess),
        "sess_strict_prec": counted_rate(se, inj),
        "sess_tol_prec": counted_rate(st, inj),
        "turn_strict_prec": counted_rate(te, tinj),
        "turn_tol_prec": counted_rate(tt, tinj),
        "strict_f1": round(sf1, 1) if ess else None,
        "tol_f1": round(tf1, 1) if ess else None,
        "silence": counted_rate(zs, zt),
    }


def paired_bootstrap_f1(rows_a: list[dict], rows_b: list[dict], B: int = 10000, seed: int = 42) -> dict:
    rng = random.Random(seed)
    if not rows_a or [r["id"] for r in rows_a] != [r["id"] for r in rows_b]:
        raise ValueError("Bootstrap requires nonempty paired session IDs in the same order")
    if [r["ess_tot"] for r in rows_a] != [r["ess_tot"] for r in rows_b]:
        raise ValueError("Paired systems must have identical essential denominators")
    if not any(r["ess_tot"] for r in rows_a):
        return dict.fromkeys(("delta_strict_f1", "strict_ci_95", "strict_p",
                              "delta_tol_f1", "tol_ci_95", "tol_p"))
    n = len(rows_a)

    def unrounded(rows):
        ess = sum(r["ess_tot"] for r in rows)
        by_dl = sum(r["ess_by_deadline_hit"] for r in rows)
        inj = sum(r["inj_cnt"] for r in rows)
        se = sum(r["strict_rel_cnt"] for r in rows)
        st = sum(r["tol_rel_cnt"] for r in rows)
        rec = by_dl / ess if ess else 0.0
        sp = se / inj if inj else 0.0
        tp = st / inj if inj else 0.0
        sf1 = 2 * rec * sp / (rec + sp) * 100 if (rec + sp) else 0.0
        tf1 = 2 * rec * tp / (rec + tp) * 100 if (rec + tp) else 0.0
        return sf1, tf1

    sa0, ta0 = unrounded(rows_a)
    sb0, tb0 = unrounded(rows_b)
    ds, dt = [], []
    for _ in range(B):
        idxs = [rng.randrange(n) for _ in range(n)]
        sa, ta = unrounded([rows_a[i] for i in idxs])
        sb, tb = unrounded([rows_b[i] for i in idxs])
        ds.append(sa - sb)
        dt.append(ta - tb)
    ds.sort()
    dt.sort()
    lo, hi = int(0.025 * B), int(0.975 * B)

    def pval(arr, d):
        if abs(d) < 1e-9:
            return 1.0
        return min(1.0, 2.0 * sum(1 for x in arr if (x <= 0 if d > 0 else x >= 0)) / len(arr))

    return {
        "delta_strict_f1": round(sa0 - sb0, 2),
        "strict_ci_95": [round(ds[lo], 2), round(ds[hi], 2)],
        "strict_p": round(pval(ds, sa0 - sb0), 4),
        "delta_tol_f1": round(ta0 - tb0, 2),
        "tol_ci_95": [round(dt[lo], 2), round(dt[hi], 2)],
        "tol_p": round(pval(dt, ta0 - tb0), 4),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--benchmark", required=True, type=Path)
    ap.add_argument("--config", required=True, type=Path)
    ap.add_argument("--out", default=Path("track_b_strict_f1_counts_ci.csv"), type=Path)
    ap.add_argument("--split", required=True, choices=("test", "dev", "all"))
    ap.add_argument("--expect-sessions", type=int)
    ap.add_argument("--expect-primary-docs", type=int)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="track_b_cache_") as cache:
        evaluate(args, Path(cache))


def evaluate(args, cache: Path) -> None:

    cfg = load_config(args.config)
    cfg.paths.cache_dir = cache
    cfg.governance.strict_startup = True
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir,
                         archive_suffixes=cfg.governance.archive_suffixes)
    if args.expect_primary_docs is not None and len(corpus.primary_docs) != args.expect_primary_docs:
        raise ValueError(f"Expected {args.expect_primary_docs} primary docs, found {len(corpus.primary_docs)}")
    raw = json.loads(args.benchmark.read_text(encoding="utf-8"))
    all_c = raw["cases"] if isinstance(raw, dict) and "cases" in raw else raw
    cases = [rb._normalize_case_v2(raw_case) for raw_case in all_c]
    if args.split != "all":
        cases = [c for c in cases if c["split"] == args.split]
    if not cases or (args.expect_sessions is not None and len(cases) != args.expect_sessions):
        raise ValueError(f"Unexpected evaluation population: split={args.split}, sessions={len(cases)}")
    rb._validate_cases(cases, corpus)
    benchmark_hash = hashlib.sha256(args.benchmark.read_bytes()).hexdigest()

    ret_full = HybridRetriever(corpus, cfg, use_embeddings=True)
    emb = ret_full.embedder
    ret_lex = HybridRetriever(corpus, cfg, use_embeddings=False)
    ret_no_graph = HybridRetriever(corpus, cfg, use_embeddings=True, embedder=emb, ablation=AblationConfig(disable_graph=True))
    base = IndexHitBaseline(corpus.index_rows, set(corpus.primary_docs))

    runs = {
        "Baseline (index-hit)": rb.evaluate_method("Baseline", cases, rb._make_baseline_runner(base, corpus)),
        "Lexical-Only": rb.evaluate_method("Lexical-Only", cases, rb._make_retriever_runner(ret_lex, "precise")),
        "Hybrid-Precise (Full)": rb.evaluate_method("Hybrid-Precise", cases, rb._make_retriever_runner(ret_full, "precise")),
        "Hybrid-Panoramic": rb.evaluate_method("Hybrid-Panoramic", cases, rb._make_retriever_runner(ret_full, "panoramic")),
        "w/o 1-Hop Graph (All)": rb.evaluate_method("w/o 1-Hop", cases, rb._make_retriever_runner(ret_no_graph, "precise")),
    }

    rows_full = runs["Hybrid-Precise (Full)"][1]
    out_rows = []
    for name, (agg, rows) in runs.items():
        s = summarize_rows(rows)
        b = paired_bootstrap_f1(rows_full, rows) if name != "Hybrid-Precise (Full)" or s["strict_f1"] is None else {
            "delta_strict_f1": 0.0, "strict_ci_95": [0.0, 0.0], "strict_p": 1.0,
            "delta_tol_f1": 0.0, "tol_ci_95": [0.0, 0.0], "tol_p": 1.0,
        }
        out_rows.append({"system": name, "split": args.split, "sessions": len(cases),
                         "primary_docs": len(corpus.primary_docs), "benchmark_sha256": benchmark_hash,
                         "bootstrap_n": 10000, "seed": 42, **s, "avg_chars": agg["avg_chars"], "wasted_chars": agg["avg_wasted_chars"], **b})

    with args.out.open("x", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0].keys()))
        w.writeheader()
        w.writerows(out_rows)
    print(f"Done! Written to {args.out}")


if __name__ == "__main__":
    main()
