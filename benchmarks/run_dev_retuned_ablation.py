#!/usr/bin/env python3
"""Stage-5 Dev-Retuned Single-Component Ablation Runner.

For each ablated component, re-optimizes `precise.min_score` and `precise.dropoff_ratio` on `dev`
(maximizing `by_deadline_f1` subject to `strict_silence_rate == 100.0%`), freezes those tuned
hyperparameters, and evaluates ONCE on the held-out `test` split.
This complements frozen-parameter ablations by ruling out threshold-coupling confounds.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BENCH_DIR))

from fact_mcp import __version__ as pkg_version
from fact_mcp.parser import Corpus
from fact_mcp.retriever import AblationConfig, HybridRetriever
from recompute_track_b_strict_f1_ci import paired_bootstrap_f1, summarize_rows
from run_benchmark import (
    _build_default_public_config,
    _make_retriever_runner,
    _normalize_case_v2,
    evaluate_method,
    paired_bootstrap_ci,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run dev-retuned single-component ablations.")
    parser.add_argument("--benchmark", type=str, default=str(BENCH_DIR / "public_benchmark.json"))
    parser.add_argument("--out-json", type=str, default=None)
    parser.add_argument("--out-md", type=str, default=None)
    parser.add_argument("--bootstrap-samples", type=int, default=2000)
    args = parser.parse_args()

    cfg, _ = _build_default_public_config(BENCH_DIR)
    raw_bench = json.loads(Path(args.benchmark).read_text(encoding="utf-8"))
    all_cases = [_normalize_case_v2(c) for c in raw_bench["cases"]]
    dev_cases = [c for c in all_cases if c["split"] == "dev"]
    test_cases = [c for c in all_cases if c["split"] == "test"]
    if not dev_cases or not test_cases:
        raise SystemExit("ERROR: benchmark requires both non-empty 'dev' and 'test' splits.")

    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    full_ret = HybridRetriever(corpus, cfg, use_embeddings=True)
    full_test_agg, full_test_recs = evaluate_method(
        "Hybrid-Precise (Full)", test_cases, _make_retriever_runner(full_ret, "precise")
    )

    ablation_specs = [
        ("w/o Trigger Specificity", AblationConfig(disable_trigger_specificity=True)),
        ("w/o BM25 Lexical", AblationConfig(disable_bm25=True)),
        ("w/o Dense ONNX", AblationConfig(disable_dense=True)),
        ("w/o 1-Hop Graph (All)", AblationConfig(disable_graph=True)),
    ]

    min_score_grid = [0.24, 0.28, 0.32, 0.36, 0.40, 0.44, 0.46, 0.50]
    dropoff_grid = [0.55, 0.66, 0.75]

    rows: list[dict[str, Any]] = []
    for ab_name, ab_cfg in ablation_specs:
        # 1. Frozen-parameter test score
        frozen_ret = HybridRetriever(
            corpus, cfg, use_embeddings=True, embedder=full_ret.embedder, ablation=ab_cfg
        )
        frozen_agg, frozen_recs = evaluate_method(
            f"{ab_name} (frozen)", test_cases, _make_retriever_runner(frozen_ret, "precise")
        )
        frozen_ci = paired_bootstrap_ci(full_test_recs, frozen_recs, "by_deadline_f1", args.bootstrap_samples)

        # 2. Grid search on dev ONLY (strict_silence == 100% hard constraint)
        best_tuple: tuple[float, float, float, float, float] | None = None
        best_params = (cfg.retrieval.precise.min_score, cfg.retrieval.precise.dropoff_ratio)
        for ms in min_score_grid:
            for dr in dropoff_grid:
                c_try = copy.deepcopy(cfg)
                c_try.retrieval.precise.min_score = ms
                c_try.retrieval.precise.dropoff_ratio = dr
                # Reuse pre-computed vectors & embedder via shallow retriever wrapping
                r_try = HybridRetriever(
                    corpus, c_try, use_embeddings=True, embedder=full_ret.embedder, ablation=ab_cfg
                )
                dev_agg, _ = evaluate_method(ab_name, dev_cases, _make_retriever_runner(r_try, "precise"))
                key = (
                    1.0 if dev_agg["strict_silence_rate"] >= 100.0 else 0.0,
                    float(dev_agg["by_deadline_f1"]),
                    float(dev_agg["strict_precision"]),
                    -float(dev_agg["avg_wasted_chars"]),
                    -abs(ms - cfg.retrieval.precise.min_score),
                )
                if best_tuple is None or key > best_tuple:
                    best_tuple = key
                    best_params = (ms, dr)

        # 3. Evaluate best dev-tuned params ONCE on held-out test
        c_best = copy.deepcopy(cfg)
        c_best.retrieval.precise.min_score = best_params[0]
        c_best.retrieval.precise.dropoff_ratio = best_params[1]
        tuned_ret = HybridRetriever(
            corpus, c_best, use_embeddings=True, embedder=full_ret.embedder, ablation=ab_cfg
        )
        tuned_agg, tuned_recs = evaluate_method(
            f"{ab_name} (dev-retuned)", test_cases, _make_retriever_runner(tuned_ret, "precise")
        )
        tuned_ci = paired_bootstrap_ci(full_test_recs, tuned_recs, "by_deadline_f1", args.bootstrap_samples)

        rows.append(
            {
                "variant": ab_name,
                "frozen_test": {
                    "by_deadline_recall": frozen_agg["by_deadline_recall"],
                    "strict_precision": frozen_agg["strict_precision"],
                    "by_deadline_f1": frozen_agg["by_deadline_f1"],
                    "strict_silence_rate": frozen_agg["strict_silence_rate"],
                    "delta_f1_vs_full": frozen_ci,
                },
                "dev_tuned_params": {"min_score": best_params[0], "dropoff_ratio": best_params[1]},
                "paper_strict_test": {**summarize_rows(tuned_recs), **paired_bootstrap_f1(full_test_recs, tuned_recs, args.bootstrap_samples, seed=42)},
                "dev_tuned_test": {
                    "by_deadline_recall": tuned_agg["by_deadline_recall"],
                    "strict_precision": tuned_agg["strict_precision"],
                    "by_deadline_f1": tuned_agg["by_deadline_f1"],
                    "strict_silence_rate": tuned_agg["strict_silence_rate"],
                    "avg_wasted_chars": tuned_agg["avg_wasted_chars"],
                    "delta_f1_vs_full": tuned_ci,
                },
            }
        )

    payload = {
        "version": pkg_version,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "full_test_baseline": {
            "by_deadline_recall": full_test_agg["by_deadline_recall"],
            "strict_precision": full_test_agg["strict_precision"],
            "by_deadline_f1": full_test_agg["by_deadline_f1"],
            "strict_silence_rate": full_test_agg["strict_silence_rate"],
        },
        "ablations": rows,
    }
    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    lines = [
        f"## Stage-5 Frozen vs Dev-Retuned Single-Component Ablation (`v{pkg_version}`, Held-Out `test` N={len(test_cases)})",
        "",
        "| Ablated Component | Frozen Test F1 (Δ vs Full) | Best Dev Params (`min_score`, `dropoff`) | Dev-Retuned Test Recall / Strict Prec / F1 | Dev-Retuned Silence | ΔF1 (Full − Retuned, 95% CI) |",
        "|---|---:|---|---:|---:|---:|",
    ]
    for r in rows:
        f_d = r["frozen_test"]["delta_f1_vs_full"]
        t_d = r["dev_tuned_test"]["delta_f1_vs_full"]
        p_t = r["dev_tuned_params"]
        lines.append(
            f"| {r['variant']} | {r['frozen_test']['by_deadline_f1']}% (`{f_d['delta']:+.2f}`) | "
            f"`({p_t['min_score']}, {p_t['dropoff_ratio']})` | "
            f"{r['dev_tuned_test']['by_deadline_recall']}% / {r['dev_tuned_test']['strict_precision']}% / {r['dev_tuned_test']['by_deadline_f1']}% | "
            f"{r['dev_tuned_test']['strict_silence_rate']}% | "
            f"`{t_d['delta']:+.2f}` `[{t_d['ci_low']:+.2f}, {t_d['ci_high']:+.2f}]` |"
        )
    md_text = "\n".join(lines) + "\n"
    if args.out_md:
        pm = Path(args.out_md)
        pm.parent.mkdir(parents=True, exist_ok=True)
        pm.write_text(md_text, encoding="utf-8", newline="\n")
    print(md_text)


if __name__ == "__main__":
    main()
