"""Report curated and metadata-stripped held-out Strict-F1 using the frozen scorer."""
import json
import re
import shutil
import tempfile
from pathlib import Path

import run_benchmark as rb
from fact_mcp.baseline import IndexHitBaseline
from fact_mcp.parser import Corpus
from fact_mcp.retriever import HybridRetriever
from recompute_track_b_strict_f1_ci import paired_bootstrap_f1, summarize_rows

BENCH = Path(__file__).resolve().parent


def score(root, cases, bare):
    cfg, _ = rb._build_default_public_config(root)
    cfg.governance.strict_startup = True
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir,
                         archive_suffixes=cfg.governance.archive_suffixes)
    rb._validate_cases(cases, corpus)
    retriever = HybridRetriever(corpus, cfg, use_embeddings=True)
    methods = {mode: rb._make_retriever_runner(retriever, mode) for mode in ("precise", "panoramic")}
    if not bare:
        baseline = IndexHitBaseline(corpus.index_rows, set(corpus.primary_docs))
        methods["index-hit"] = rb._make_baseline_runner(baseline, corpus)
        methods["lexical"] = rb._make_retriever_runner(HybridRetriever(corpus, cfg, use_embeddings=False), "precise")
    return {name: rb.evaluate_method(name, cases, fn) for name, fn in methods.items()}


def main():
    dataset = json.loads((BENCH / "public_benchmark.json").read_text(encoding="utf8"))
    cases = [rb._normalize_case_v2(c) for c in dataset["cases"] if c["split"] == "test"]
    with tempfile.TemporaryDirectory() as temp:
        roots = [Path(temp)/label for label in ("curated", "bare")]
        for root in roots:
            shutil.copytree(BENCH/"public_vault", root/"public_vault")
        memory = roots[1]/"public_vault/memory"
        (memory/"INDEX.md").write_text("# Index\n", encoding="utf8")
        for note in memory.glob("*.md"):
            original = note.read_text(encoding="utf8")
            plain = re.sub(r"\[\[([^\]\n]+)\]\]", lambda m: m[1].split("|")[-1], original)
            if plain != original:
                note.write_text(plain, encoding="utf8")
        curated, bare = [score(root, cases, i == 1) for i, root in enumerate(roots)]
    reference = curated["precise"][1]
    output = {}
    for name, runs in [("curated", curated), ("bare", bare)]:
        for mode, (aggregates, rows) in runs.items():
            output[f"{name}/{mode}"] = dict(**summarize_rows(rows),
                wasted_chars=aggregates["avg_wasted_chars"], full_minus_condition=paired_bootstrap_f1(reference, rows))
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
