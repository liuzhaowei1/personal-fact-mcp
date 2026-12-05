#!/usr/bin/env python3
"""Scale profiler across 5 / 120 / 1,000 / 5,000 documents (up to ~35,000 chunks).

Methodology invariants (v0.4.0):
- Runs Cold Build, Warm Load, and Steady Query in SEPARATE isolated child processes per scale
  so VmHWM Peak RSS reflects a single production instance (never two co-resident retrievers).
- Uses REAL ONNX corpus encoding up to `--real-onnx-max-docs` (default 1,000 docs / ~6,000 chunks)
  and explicitly labels larger tiers as `synthetic doc vectors` in both JSON and Markdown.
- Reads exact single-call dense micro-timings (`query_encode_ms`, `matmul_ms`, `reduce_ms`,
  `chunk_scan_ms`) directly from `HybridRetriever.last_dense_timing_ms` (zero subtraction bias).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

from fact_mcp import __version__ as pkg_version
from fact_mcp.config import AppConfig, EmbeddingConfig, GovernanceConfig, PathsConfig
from fact_mcp.embedder import ChunkEmbedder
from fact_mcp.parser import Corpus
from fact_mcp.retriever import HybridRetriever, SessionState

DOMAINS = [
    ("Distributed Systems", ["Raft", "gRPC", "Envoy", "Kafka", "Redis", "分片", "熔断", "选主"]),
    ("Build & Runtime", ["CMake", "Docker", "BuildKit", "Node.js", "ONNX", "编译", "镜像", "代理"]),
    ("Data Engineering", ["Parquet", "Iceberg", "Debezium", "CDC", "BM25", "数仓", "血缘", "向量"]),
    ("Product & Ops", ["RFC", "SLA", "Canary", "PagerDuty", "招采", "周报", "灰度", "复盘"]),
    ("Tooling & Network", ["BGP", "mTLS", "SPIFFE", "VPC", "Tkinter", "热键", "证书", "浮窗"]),
]


def _get_rss_mib() -> tuple[float, float]:
    """Return (current_rss_mib, peak_rss_mib) on Linux/WSL, or ru_maxrss fallback."""
    cur_kb = 0.0
    peak_kb = 0.0
    proc_status = Path("/proc/self/status")
    if proc_status.exists():
        for line in proc_status.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                cur_kb = float(line.split()[1])
            elif line.startswith("VmHWM:"):
                peak_kb = float(line.split()[1])
    if peak_kb <= 0.0:
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_kb = float(ru) / (1024.0 if sys.platform == "darwin" else 1.0)
        cur_kb = peak_kb
    return round(cur_kb / 1024.0, 1), round(peak_kb / 1024.0, 1)


def _git_sha(repo_dir: Path) -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
            or "unknown"
        )
    except Exception:
        return "unknown"


def _make_config(base_dir: Path) -> AppConfig:
    mem = base_dir / "memory"
    cache = base_dir / ".cache"
    return AppConfig(
        paths=PathsConfig(
            directives_path=base_dir / "DIRECTIVES.md",
            index_path=mem / "INDEX.md",
            memory_dir=mem,
            writing_rules_path=mem / "memory-writing-rules.md",
            cache_dir=cache,
        ),
        embedding=EmbeddingConfig(),
        governance=GovernanceConfig(approval_mode="readonly"),
        clients={"default": "readonly"},
    )


def generate_synthetic_vault(base_dir: Path, n_docs: int) -> AppConfig:
    """Generate a realistic N-doc Markdown vault averaging ~6 chunks/doc with 1-hop wikilinks."""
    mem = base_dir / "memory"
    cache = base_dir / ".cache"
    mem.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)

    (base_dir / "DIRECTIVES.md").write_text(
        "# Scale Benchmark Directives\n\n## Rules\n- Synthetic benchmark corpus.\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "memory-writing-rules.md").write_text(
        "---\nname: memory-writing-rules\ndescription: Synthetic rules\ntype: reference\n---\n# Rules\n",
        encoding="utf-8",
        newline="\n",
    )

    idx_lines = [
        "# Index",
        "",
        "## Behavioral Constraints",
        "",
        "| File | Topic | Triggers |",
        "|---|---|---|",
    ]

    domain_rows: dict[str, list[str]] = {d[0]: [] for d in DOMAINS}
    for i in range(n_docs):
        dom_name, kw_pool = DOMAINS[i % len(DOMAINS)]
        doc_name = f"svc-note-{i:04d}"
        next_name = f"svc-note-{(i + 1) % n_docs:04d}" if n_docs > 1 else doc_name
        kw1 = kw_pool[i % len(kw_pool)]
        kw2 = kw_pool[(i + 3) % len(kw_pool)]
        uniq_code = f"ERR_MOD_{i:04d}"
        camel_sym = f"handleServiceNode{i:04d}"
        must = i < min(3, n_docs)
        prefix = "⚠️ " if must else ""
        trigs = f"{uniq_code},{camel_sym},{kw1}模块{i % 37}"
        row = f"| {prefix}[[{doc_name}]] | Synthetic {dom_name} guide #{i} ({kw1}/{kw2}) | {trigs} |"
        if must:
            idx_lines.append(row)
        else:
            domain_rows[dom_name].append(row)

        sections = [
            f"---\nname: {doc_name}\ndescription: Synthetic {dom_name} note {i} covering {kw1}, {kw2}, and {uniq_code}.\ntype: reference\n---\n",
            f"# {doc_name} ({dom_name})",
            "",
            f"## Architecture Overview\nService component `{camel_sym}` coordinates {kw1} and {kw2} traffic with deterministic retries and links to [[{next_name}]].",
            f"## Failure Signature {uniq_code}\nWhen upstream timeout exceeds 1500ms, `{uniq_code}` triggers fallback routing and emits structured telemetry.",
            f"## Capacity & Latency Budget\nTarget P95 stays below 45ms under 2,000 QPS with bounded memory pools and health probes on cluster shard {i % 16}.",
            f"## Rollback & Verification\nVerify canary error delta stays under 0.2% before promoting configuration revision rev-{i:04d}.",
            f"## Operational Notes\nRecord snapshot notes in UTF-8 + LF and audit cross-references across {dom_name} modules.",
        ]
        (mem / f"{doc_name}.md").write_text("\n\n".join(sections) + "\n", encoding="utf-8", newline="\n")

    idx_lines.append("")
    for dom_name, _ in DOMAINS:
        rows = domain_rows[dom_name]
        if not rows:
            continue
        idx_lines.extend([f"## {dom_name}", "", "| File | Topic | Triggers |", "|---|---|---|"])
        idx_lines.extend(rows)
        idx_lines.append("")

    (mem / "INDEX.md").write_text("\n".join(idx_lines), encoding="utf-8", newline="\n")
    return _make_config(base_dir)


class _HybridRealQuerySyntheticCorpusEmbedder(ChunkEmbedder):
    """Uses real ONNX `embed_query` at query time, and seeded 512-d synthetic unit vectors for huge corpus fill."""

    def embed_texts(self, texts: list[str], batch_size: int = 256) -> np.ndarray:
        if not texts:
            return np.zeros((0, 512), dtype=np.float32)
        rng = np.random.default_rng(42)
        mat = rng.standard_normal((len(texts), 512), dtype=np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms == 0, 1.0, norms)
        return (mat / norms).astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        trimmed = query.strip()
        if len(trimmed) > 256:
            trimmed = trimmed[:144] + "\n" + trimmed[-111:]
        prefixed = f"{self.config.query_prefix}{trimmed}"
        vecs = list(self.model.embed([prefixed]))
        arr = np.asarray(vecs[0], dtype=np.float32)
        norm = float(np.linalg.norm(arr))
        return (arr / norm).astype(np.float32) if norm > 0 else arr


def _phase_cold(vault_dir: Path, n_docs: int, use_real_corpus_onnx: bool) -> dict[str, Any]:
    cfg = generate_synthetic_vault(vault_dir, n_docs)
    t_parse0 = time.perf_counter()
    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    parse_sec = time.perf_counter() - t_parse0

    vault_key = hashlib.sha256(str(corpus.memory_dir).encode("utf-8")).hexdigest()[:10]
    emb = (
        ChunkEmbedder(cfg.embedding, cfg.paths.cache_dir, vault_key=vault_key)
        if use_real_corpus_onnx
        else _HybridRealQuerySyntheticCorpusEmbedder(cfg.embedding, cfg.paths.cache_dir, vault_key=vault_key)
    )
    t_cold0 = time.perf_counter()
    ret = HybridRetriever(corpus, cfg, use_embeddings=True, embedder=emb)
    cold_build_sec = time.perf_counter() - t_cold0
    n_chunks = len(ret.chunks)
    cur_rss, peak_rss = _get_rss_mib()
    measured_cps = (n_chunks / cold_build_sec) if (use_real_corpus_onnx and cold_build_sec > 0) else None
    return {
        "docs": n_docs,
        "chunks": n_chunks,
        "parse_sec": round(parse_sec, 3),
        "cold_build_sec": round(cold_build_sec, 2),
        "cold_onnx_measured": use_real_corpus_onnx,
        "vector_source": "real_onnx" if use_real_corpus_onnx else "synthetic_doc_vectors",
        "onnx_chunks_per_sec": round(measured_cps, 1) if measured_cps else None,
        "cold_rss_mib": cur_rss,
        "cold_peak_rss_mib": peak_rss,
        "model_revision": emb.model_revision(),
    }


def _phase_warm(vault_dir: Path, use_real_corpus_onnx: bool) -> dict[str, Any]:
    cfg = _make_config(vault_dir)
    t_warm0 = time.perf_counter()
    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    vault_key = hashlib.sha256(str(corpus.memory_dir).encode("utf-8")).hexdigest()[:10]
    emb = (
        ChunkEmbedder(cfg.embedding, cfg.paths.cache_dir, vault_key=vault_key)
        if use_real_corpus_onnx
        else _HybridRealQuerySyntheticCorpusEmbedder(cfg.embedding, cfg.paths.cache_dir, vault_key=vault_key)
    )
    _ret = HybridRetriever(corpus, cfg, use_embeddings=True, embedder=emb)
    warm_load_sec = time.perf_counter() - t_warm0
    cur_rss, peak_rss = _get_rss_mib()
    return {
        "warm_load_sec": round(warm_load_sec, 3),
        "warm_rss_mib": cur_rss,
        "warm_peak_rss_mib": peak_rss,
    }


def _phase_query(vault_dir: Path, n_docs: int, use_real_corpus_onnx: bool) -> dict[str, Any]:
    cfg = _make_config(vault_dir)
    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    vault_key = hashlib.sha256(str(corpus.memory_dir).encode("utf-8")).hexdigest()[:10]
    emb = (
        ChunkEmbedder(cfg.embedding, cfg.paths.cache_dir, vault_key=vault_key)
        if use_real_corpus_onnx
        else _HybridRealQuerySyntheticCorpusEmbedder(cfg.embedding, cfg.paths.cache_dir, vault_key=vault_key)
    )
    ret = HybridRetriever(corpus, cfg, use_embeddings=True, embedder=emb)

    # Warm up ONNX query runtime twice
    _ = ret.recall("warmup Raft gRPC query", SessionState("w1", "bench"))
    _ = ret.recall("warmup ERR_MOD_0000 故障排查", SessionState("w2", "bench"))

    queries: list[str] = []
    for q_i in range(30):
        target_idx = (q_i * max(1, n_docs // 25)) % n_docs
        if q_i % 4 == 0:
            queries.append(f"排查一下 ERR_MOD_{target_idx:04d} 超时告警怎么处理？")
        elif q_i % 4 == 1:
            queries.append(f"Check handleServiceNode{target_idx:04d} retry budget and shard latency")
        elif q_i % 4 == 2:
            queries.append(f"帮我看看 {DOMAINS[q_i % len(DOMAINS)][0]} 的容灾与回滚检查清单")
        else:
            queries.append("帮我用 Python 写一个快速排序函数并补充单元测试")

    lats: list[float] = []
    t_trig: list[float] = []
    t_bm25: list[float] = []
    t_enc: list[float] = []
    t_mat: list[float] = []
    t_red: list[float] = []
    t_scan: list[float] = []

    for idx, q in enumerate(queries):
        sess = SessionState(f"s_{idx}", "bench", mode="precise")
        res = ret.recall(q, sess, mode="precise")
        lats.append(res.latency_ms)

        # Direct in-call stage timings (zero subtraction bias)
        dt = ret.last_dense_timing_ms
        t_enc.append(float(dt.get("query_encode_ms", 0.0)))
        t_mat.append(float(dt.get("matmul_ms", 0.0)))
        t_red.append(float(dt.get("reduce_ms", 0.0)))
        t_scan.append(float(dt.get("chunk_scan_ms", 0.0)))

        t0 = time.perf_counter()
        ret._score_triggers(q)
        t_trig.append((time.perf_counter() - t0) * 1000.0)

        t1 = time.perf_counter()
        ret._score_lexical_bm25(q)
        t_bm25.append((time.perf_counter() - t1) * 1000.0)

    lats.sort()
    cur_rss, peak_rss = _get_rss_mib()
    return {
        "p50_ms": round(statistics.median(lats), 2),
        "p95_ms": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 2),
        "max_ms": round(max(lats), 2),
        "stage_triggers_ms": round(statistics.mean(t_trig), 2),
        "stage_bm25_ms": round(statistics.mean(t_bm25), 2),
        "stage_onnx_query_ms": round(statistics.mean(t_enc), 2),
        "stage_dense_matmul_ms": round(statistics.mean(t_mat), 2),
        "stage_dense_reduce_ms": round(statistics.mean(t_red), 2),
        "stage_dense_scan_ms": round(statistics.mean(t_scan), 2),
        "query_rss_mib": cur_rss,
        "query_peak_rss_mib": peak_rss,
    }


def _invoke_worker(phase: str, vault_dir: Path, n_docs: int, use_real: bool) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker-phase",
        phase,
        "--worker-dir",
        str(vault_dir),
        "--worker-scale",
        str(n_docs),
    ]
    if use_real:
        cmd.append("--real-onnx")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    json_line = [l for l in proc.stdout.splitlines() if l.strip().startswith("{")][-1]
    return json.loads(json_line)


def main() -> None:
    parser = argparse.ArgumentParser(description="Scale benchmark across 5 / 120 / 1,000 / 5,000 docs.")
    parser.add_argument("--scales", type=int, nargs="+", default=[5, 120, 1000, 5000])
    parser.add_argument(
        "--real-onnx-max-docs",
        type=int,
        default=1000,
        help="Max doc count using real ONNX document encoding (larger scales use seeded synthetic doc vectors).",
    )
    parser.add_argument("--worker-phase", choices=("cold", "warm", "query"), default=None, help=argparse.SUPPRESS)
    parser.add_argument("--worker-dir", type=str, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--worker-scale", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--real-onnx", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--out-json", type=str, default=None)
    parser.add_argument("--out-md", type=str, default=None)
    args = parser.parse_args()

    if args.worker_phase is not None:
        assert args.worker_dir is not None and args.worker_scale is not None
        vdir = Path(args.worker_dir)
        if args.worker_phase == "cold":
            res = _phase_cold(vdir, args.worker_scale, args.real_onnx)
        elif args.worker_phase == "warm":
            res = _phase_warm(vdir, args.real_onnx)
        else:
            res = _phase_query(vdir, args.worker_scale, args.real_onnx)
        print(json.dumps(res, ensure_ascii=False))
        return

    rows: list[dict[str, Any]] = []
    measured_onnx_cps: float | None = None
    for n in args.scales:
        use_real = n <= args.real_onnx_max_docs
        tmp_dir = Path(tempfile.mkdtemp(prefix=f"fact_mcp_scale_{n}_"))
        try:
            cold_r = _invoke_worker("cold", tmp_dir, n, use_real)
            warm_r = _invoke_worker("warm", tmp_dir, n, use_real)
            query_r = _invoke_worker("query", tmp_dir, n, use_real)
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

        row = {**cold_r, **warm_r, **query_r}
        if row.get("onnx_chunks_per_sec"):
            # Prefer highest real-ONNX tier throughput for projecting larger tiers
            measured_onnx_cps = float(row["onnx_chunks_per_sec"])
        row["cold_onnx_sec_or_proj"] = (
            row["cold_build_sec"]
            if use_real
            else (round(row["chunks"] / measured_onnx_cps, 1) if measured_onnx_cps else None)
        )
        rows.append(row)

    payload = {
        "provenance": {
            "version": pkg_version,
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "git_sha": _git_sha(Path(__file__).resolve().parent.parent),
            "python_version": sys.version.split()[0],
            "cpu_count": os.cpu_count(),
            "real_onnx_max_docs": args.real_onnx_max_docs,
        },
        "scales": rows,
        "notes": (
            "Cold Build, Warm NPZ Load, and Steady Query are measured in three SEPARATE isolated "
            "child processes per scale so each VmHWM Peak RSS reflects a single production instance. "
            "Dense micro-timings (ONNX-Q / MatMul / Reduce / Scan) are read directly from a single "
            "_score_dense() execution with zero subtraction bias. Scales > real_onnx_max_docs use "
            "seeded synthetic document vectors with real ONNX query encoding."
        ),
    }

    if args.out_json:
        p = Path(args.out_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")

    lines = [
        f"## Scale Benchmark (v{pkg_version} — Separate Cold / Warm / Query Isolated Processes)",
        "",
        "| Docs | Chunks | Doc Vectors | Cold ONNX Build (s) | Warm Load (s) | Query P50 / P95 / Max (ms) | Trig / BM25 / ONNX-Q / MatMul+Red+Scan (ms) | Cold / Warm / Query Peak RSS (MiB) |",
        "|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        cold_str = (
            f"{r['cold_build_sec']} (real)"
            if r["cold_onnx_measured"]
            else f"~{r['cold_onnx_sec_or_proj']}* (proj)"
        )
        vec_lbl = "real ONNX" if r["cold_onnx_measured"] else "synthetic doc vecs"
        mat_sum = round(
            r["stage_dense_matmul_ms"] + r["stage_dense_reduce_ms"] + r["stage_dense_scan_ms"], 2
        )
        lines.append(
            f"| {r['docs']} | {r['chunks']} | {vec_lbl} | {cold_str} | {r['warm_load_sec']} | "
            f"{r['p50_ms']} / {r['p95_ms']} / {r['max_ms']} | "
            f"{r['stage_triggers_ms']} / {r['stage_bm25_ms']} / {r['stage_onnx_query_ms']} / {mat_sum} | "
            f"{r['cold_peak_rss_mib']} / {r['warm_peak_rss_mib']} / {r['query_peak_rss_mib']} |"
        )
    lines.extend(["", f"> {payload['notes']}"])
    md_text = "\n".join(lines) + "\n"
    if args.out_md:
        pm = Path(args.out_md)
        pm.parent.mkdir(parents=True, exist_ok=True)
        pm.write_text(md_text, encoding="utf-8", newline="\n")
    print(md_text)


if __name__ == "__main__":
    main()
