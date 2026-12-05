# Reproducing the v0.5.0 paper artifact

The reference environment uses Python 3.12, CPU ONNX (four encoder threads) and the public bilingual vault. Commands below use Bash on Linux or WSL from the repository root. A fresh Windows Python 3.12 environment can install the same package and run the tests. The Linux resource profiler and the real-model generated-code grader have additional platform requirements.

## Install and verify the model

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt '.[dev]'
export FASTEMBED_CACHE_PATH="$PWD/.repro/models"
python benchmarks/prepare_paper_model.py
export HF_HUB_OFFLINE=1
python -m pytest -q -rs
```

The downloader uses the public Qdrant conversion of `BAAI/bge-small-zh-v1.5`, revision `46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59`. It verifies all five file hashes in `benchmarks/model.sha256`. The optimized ONNX weight SHA-256 is `1294ea4b6331115a353d81f96b85e8c8d7fdcc284453d5b2fab5b016230aad38`. Use `--from-snapshot PATH` with a separately obtained copy of that revision for offline setup. On Windows use `.venv\Scripts\python.exe` and set `$env:FASTEMBED_CACHE_PATH` to a dedicated cache directory. Install Linux `bubblewrap` for isolated grading of model-written code. The WSL test result includes that dependency. Unprivileged Windows symlinks and Linux bubblewrap account for the two skips on the reference Windows machine.

## Paper-to-artifact map

| Paper | Public artifact and entry point | What can be checked |
|---|---|---|
| §4 implementation | `src/fact_mcp/*.py`; source inventory command below | 17 Python files, 6,170 physical lines, zero TODO/FIXME markers |
| §4 Tables 3–4 | `src/fact_mcp/server.py` (`create_mcp_server`, lines 307–508), `config.py` (`EmbeddingConfig`, `RetrievalConfig`, `GovernanceConfig`, lines 35–90), `retriever.py` (`HybridRetriever.recall`, line 585); `config.example.toml` | Five tools; verbatim turn retrieval, profile budgets, score gates and session limits |
| §4.3 tests and Figure 2 | `python -m pytest -q -rs`; `examples/`; `benchmarks/results/windows_attended.json` | WSL 34 passed; Windows 32 passed, 2 skipped. The attended Windows CLI trial verified a real two-file commit |
| §5.2 Table 6, Figure 3 | `python benchmarks/run_paper_track_a.py`; `benchmarks/public_benchmark.json`, `public_vault/` under `benchmarks/` | Held-out curated precise: 33/35 by deadline, 33/34 strict precision, 95.7% Strict-F1, zero wasted characters. Full minus index-hit: +16.96 pp |
| §5.2 bare condition | Same command, `bare/precise` and `bare/panoramic` | Historical and independently reconstructed values are distinguished below |
| §5.2 Table 7, Figure 5 | `python benchmarks/run_dev_retuned_ablation.py --bootstrap-samples 10000 --out-json .repro/retuned.json` | Use `ablations[].paper_strict_test`. Full minus retuned: BM25 +8.15 pp (p=.0084), dense +15.65 pp (p=.0002), trigger specificity −0.12 pp, one-hop +1.37 pp. The pre-existing printed table uses the tolerant metric |
| §5.2 Track B, Figure 4 | `benchmarks/results/track_b_aggregates.csv`, `benchmarks/recompute_track_b_strict_f1_ci.py` | Private-input replay: 83.3% Strict-F1; 505 versus 1,976 wasted characters for reweighted lexical retrieval. Aggregate audit only |
| §5.3 Table 8, Figures 6–7 | `benchmarks/run_scale_bench.py`; `benchmarks/profile_query_stages.py`; `benchmarks/results/scale_stage_breakdown_cloud.csv` | Historical 1,000-doc real ONNX P50 25.11 ms and query peak RSS 344.5 MiB. Document-vector source and timing boundaries below |
| §5.4 Tables 9–10, Figures 8–9 | `benchmarks/pilot/`; `benchmarks/results/*_pilot.csv` and JSON equivalents | Two models × 51 condition/task units. Both achieved 11/12 task passes and 14/14 essential facts delivered before action in C3 |

```sh
python -c "from pathlib import Path; import re; files=sorted(Path('src/fact_mcp').glob('*.py')); print(len(files), sum(len(p.read_bytes().splitlines()) for p in files), sum(len(re.findall(rb'\\b(?:TODO|FIXME)\\b',p.read_bytes())) for p in files))"
```

## Retrieval and evaluation protocol

The public corpus has 48 primary documents, 180 chunks and four archives above 8 KB. The development split has 20 sessions/29 turns and test has 30 sessions/44 turns. Strict-F1 is the harmonic mean of by-deadline recall and session-level strict precision. In-window recall is reported separately. Confidence intervals resample matched sessions, aggregate counts, then compute the metric (10,000 replicates, seed 42). A positive ablation difference is full minus ablated. The development grid and its original selection rule are preserved; strict test reporting adds no parameter selection on test.

The historical cloud summary reports 81.4% bare precise (24/35 recall, 24/24 precision, zero wasted characters) and 87.0% bare panoramic. The original conversion script and materialized bare vault were unavailable for this release. The public reconstruction empties INDEX and replaces link markup with visible text before building chunks, vectors and the graph in separate fresh caches. It produced **73.7%** precise (21/35, 21/22, 15 wasted characters) and **81.8%** panoramic (27/35, 27/31). The precise difference is 7.7 percentage points. The two transformations cannot be established as identical. The published reconstruction has its own results and does not use the historical scores as test assertions.

**Private Track B protocol**

1. The frozen configuration was replayed on 38 sessions/46 turns, 119 primary documents and 25 archives. Thresholds were held fixed in this replay.
2. Earlier development used a 30-session gold set for error analysis and examined gold scores during graph-threshold tuning.
3. Those same 30 sessions occur in the 38-session replay, as established by IDs and turn text.
4. The additional eight sessions contain no positive essential facts. In ten zero-relevance turns, precise was silent 10/10 and lexical 9/10. Recall and F1 are undefined on this subset.
5. All 34 essential-fact labels occur in the original 30 sessions. The aggregate results characterize a historical deployment replay. They cannot establish performance on a new private test set. No private queries, source text, gold labels, caches or traces are distributed.

## Scale and Pilot

```sh
python benchmarks/run_scale_bench.py --scales 5 120 1000 5000 --real-onnx-max-docs 1000 --out-json .repro/scale.json
python benchmarks/profile_query_stages.py --scales 120 1000 5000
python benchmarks/pilot/run_pilot.py --mode dry-run-retrieval-audit --include-d3 --out-dir .repro/stub
```

The first command isolates cold build, warm load and query processes. At 5,000 docs it uses synthetic document vectors and real ONNX queries. The prior 5,000-doc cold-ONNX estimate was extrapolated. The second command is an independent, synthetic-vector stage profiler with no ONNX encoding. It times the trigger, BM25 and dense methods within each call; the residual includes the rest of recall and measurement overhead. Its 30 per-size samples and synthetic query encoder are specified in source. The historical cloud result is supplied as an aggregate CSV; the original cloud timing driver was unavailable. Compare measurement boundaries, hardware and runtime when interpreting latency. WSL/Linux is the reference platform for these commands.

For real model inference supply the corresponding environment variable (`DEEPSEEK_API_KEY` or `DASHSCOPE_API_KEY`) privately on Linux/WSL, with working bubblewrap. The following commands incur the provider's fees:

```sh
python benchmarks/pilot/run_pilot.py --mode openai-compat --paper-provider deepseek --include-d3 --out-dir .repro/deepseek
python benchmarks/pilot/run_pilot.py --mode openai-compat --paper-provider qwen --include-d3 --out-dir .repro/qwen
```

The paper used temperature zero, thinking disabled, non-streamed tool calls, an output cap of 2,048 tokens and up to six tool steps per turn. Provider-managed model aliases can change. The original run interleaved conditions by task; this public entry point uses the harness's condition-major order. Network retries, latency, cache hits and model samples can vary. A dry run exercises the retrieval and grading harness with a deterministic actor. It does not estimate real-model task success. The evaluated C3 evidence-delivery metric records tool-visible context, not internal model comprehension. The four D3 rule observations come from three tasks; two observations share one contract. Frozen grading can flag quoted redlines or miss equivalent variable-based proxy configuration.

## Windows attended write and review dialog

Example Codex stdio registration (substitute the installed interpreter and public test config paths):

```toml
[mcp_servers.personal_fact]
command = "<python-executable>"
args = ["-m","fact_mcp.server","--config","<public-test-config.toml>","--client-id","codex","--transport","stdio"]
```

Use a disposable copy of the public vault, opt in `codex = "approvable_write"` under `[clients]`, and select `approval_mode = "local_tk"` on an interactive Windows desktop. Bootstrap, read the complete writing rules, then propose a public example and approve the displayed Diff. The included record measures proposal-to-visible (1.667 s), approval callback to commit function return (0.692 s) and full propose RPC (10.160 s). An observer recorded a schema-v2 journal with two entries before cleanup. This single trial used lexical-only startup for transport/governance timing. For a UI-only demo run the following from a Windows terminal. The output file contains only the dialog decision.

```powershell
python src/fact_mcp/approval_ui_win.py examples/approval_proposal.json "$env:TEMP/personal-fact-demo-decision.json"
```
