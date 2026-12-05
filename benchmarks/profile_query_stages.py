"""Independent stage profiler with synthetic query and document vectors (Linux/WSL)."""
import argparse
import csv
import hashlib
import statistics
import sys
import tempfile
from functools import wraps
from pathlib import Path
from time import perf_counter_ns

import numpy as np
from run_scale_bench import generate_synthetic_vault, _HybridRealQuerySyntheticCorpusEmbedder
from fact_mcp.parser import Corpus
from fact_mcp.retriever import HybridRetriever, SessionState


class SyntheticEncoder(_HybridRealQuerySyntheticCorpusEmbedder):
    def embed_query(self, query):
        seed = int.from_bytes(hashlib.sha256(query.encode()).digest()[:8], "big")
        vector = np.random.default_rng(seed).standard_normal(512).astype(np.float32)
        return vector / np.linalg.norm(vector)


def captured(method, name, timings):
    @wraps(method)
    def measure(*args, **kwargs):
        start = perf_counter_ns()
        result = method(*args, **kwargs)
        timings[name] += perf_counter_ns() - start
        return result
    return measure


def profile(n):
    with tempfile.TemporaryDirectory() as temp:
        cfg = generate_synthetic_vault(Path(temp), n)
        corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
        encoder = SyntheticEncoder(cfg.embedding, cfg.paths.cache_dir, vault_key="synthetic")
        ret = HybridRetriever(corpus, cfg, use_embeddings=True, embedder=encoder)
        methods = {"triggers":"_score_triggers", "bm25":"_score_lexical_bm25", "dense_dummy":"_score_dense"}
        times = dict.fromkeys(methods, 0)
        for name, method in methods.items():
            setattr(ret, method, captured(getattr(ret, method), name, times))
        measurements = []
        for i in range(32):
            for name in times:
                times[name] = 0
            target = (i * max(1, n // 25)) % n
            query = (f"ERR_MOD_{target:04d} 告警", f"handleServiceNode{target:04d} retry budget",
                     "容灾与回滚检查清单", "Write a sorting test")[i % 4]
            start = perf_counter_ns()
            ret.recall(query, SessionState(str(i), "profiler"), mode="precise")
            total = perf_counter_ns() - start
            if i >= 2:
                measurements.append(dict(total=total, **times, remaining_recall=total-sum(times.values())))
        row = dict(docs=n, chunks=len(ret.chunks))
        for name in measurements[0]:
            samples = [r[name] / 1e6 for r in measurements]
            row[name+"_med_ms"] = round(statistics.median(samples), 3)
            row[name+"_mean_ms"] = round(statistics.mean(samples), 3)
        return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scales", type=int, nargs="+", default=[120, 1000, 5000])
    args = parser.parse_args()
    if min(args.scales) < 1:
        parser.error("scales must be positive")
    writer = None
    for n in args.scales:
        row = profile(n)
        if writer is None:
            writer = csv.DictWriter(sys.stdout, fieldnames=list(row))
            writer.writeheader()
        writer.writerow(row)
