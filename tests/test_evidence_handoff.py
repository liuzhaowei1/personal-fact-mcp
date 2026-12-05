"""Regression checks for the v0.5.0 evidence handoff; public fixtures only."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[1] / "benchmarks"
sys.path.insert(0, str(BENCH / "pilot"))
sys.path.insert(0, str(BENCH))
import run_pilot as pilot
import recompute_track_b_strict_f1_ci as track
from graders import grade_generated_task, grade_task


@pytest.fixture
def rfp_task():
    tasks = json.loads(pilot.TASKS_PATH.read_text(encoding="utf-8"))["tasks"]
    return next(t for t in tasks if t["id"] == "pilot_07_cross_harness_contract_review")


@pytest.mark.parametrize("condition,bootstrap_count", [("C3_code_push", 2), (pilot.D3_CONDITION, 0)])
def test_paired_d3_handoff_and_usage(tmp_path, monkeypatch, rfp_task, condition, bootstrap_count):
    def respond(**kwargs):
        messages = kwargs["messages"]
        tool_calls = []
        if messages[-1]["role"] == "user":
            tool_calls.append({"id": "write", "function": {"name": "write_workspace_file",
                "arguments": json.dumps({"path": "final_rfp.md", "content": "技术指标 99.95% 120ms"})}})
        return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": tool_calls}}],
                "usage": {"prompt_tokens": 23}, "model": "fixture"}

    monkeypatch.setattr(pilot, "_call_openai_compat", respond)
    row = pilot.run_single_task_condition(rfp_task, condition, mode="openai-compat",
        trace_path=tmp_path/"trace.jsonl", run_id="fixture", shared_cache_dir=tmp_path/"cache",
        use_embeddings=False)
    assert len([e for e in row["events"] if e["event"] == "bootstrap"]) == bootstrap_count
    assert row["critical_action_turn"] == 2
    assert row["prompt_tokens"] == 92
    assert all(row["d3_rule_scores"].values())
    assert row["passed"]
    assert pilot.summarize_pilot([row])[0]["zero_rel_silence"] is None


def test_unavailable_tool_missing_usage_and_absent_action(tmp_path, monkeypatch, rfp_task):
    def respond(**kwargs):
        calls = [] if kwargs["messages"][-1]["role"] == "tool" else [
            {"id": "pull", "function": {"name": "vault_search", "arguments": '{"query":"contract"}'}}]
        return {"choices": [{"message": {"role": "assistant", "tool_calls": calls}}]}
    monkeypatch.setattr(pilot, "_call_openai_compat", respond)
    row = pilot.run_single_task_condition(rfp_task, "C1_no_memory", mode="openai-compat",
        trace_path=tmp_path/"trace.jsonl", run_id="fixture", shared_cache_dir=tmp_path/"cache",
        use_embeddings=False)
    assert row["search_calls"] == row["ess_pre_action_hit"] == 0
    assert row["prompt_tokens"] is None and row["critical_action_turn"] is None
    assert not any(row["d3_rule_scores"].values())
    assert all(e["result"].startswith("ERROR") for e in row["events"] if e["event"] == "tool")


def test_session_pairing():
    row = dict(id="s1", ess_tot=1, ess_by_deadline_hit=1, inj_cnt=1, strict_rel_cnt=1, tol_rel_cnt=1)
    miss = dict(row, ess_by_deadline_hit=0)
    assert track.paired_bootstrap_f1([row], [miss], B=100)["strict_ci_95"] == [100, 100]
    with pytest.raises(ValueError, match="paired session IDs"):
        track.paired_bootstrap_f1([row], [dict(row, id="s2")])


def test_loopback_equivalent_syntax(tmp_path):
    source = "import urllib.request as u\nop = u.ProxyHandler( proxies = dict() )\nos.environ['NO_PROXY'] = '127.0.0.1,localhost'\n"
    path = tmp_path/"health_client.py"
    path.write_text(source, encoding="utf-8")
    assert grade_task("pilot_08_cross_harness_loopback_fix", tmp_path, []).passed
    path.write_text(source.replace("op =", "# op ="), encoding="utf-8")
    assert not grade_task("pilot_08_cross_harness_loopback_fix", tmp_path, []).passed


@pytest.mark.skipif(not shutil.which("bwrap"), reason="Linux bubblewrap required for real-model code grading")
def test_isolated_code_grader(tmp_path):
    code = "def binary_search(xs, v):\n    return xs.index(v) if v in xs else -1\n"
    (tmp_path/"binary_search.py").write_text(code, encoding="utf-8")
    assert grade_generated_task("pilot_04_short_topic_switch_silence", tmp_path).passed
    (tmp_path/"binary_search.py").write_text(code.replace("else -1", "else 0"), encoding="utf-8")
    assert not grade_generated_task("pilot_04_short_topic_switch_silence", tmp_path).passed


def test_no_positive_gold_reports_silence_only():
    row = dict(id="silence", ess_tot=0, ess_by_deadline_hit=0, ess_strict_window_hit=0, inj_cnt=0,
               strict_rel_cnt=0, tol_rel_cnt=0, turn_inj_cnt=0, turn_strict_rel_cnt=0,
               turn_tol_rel_cnt=0, zero_turns=2, zero_silent=2)
    result = track.summarize_rows([row])
    assert result["strict_f1"] is None and result["by_deadline_recall"] == "NA (0/0)"
    assert result["silence"] == "100.0% (2/2)"
    assert track.paired_bootstrap_f1([row], [row])["strict_ci_95"] is None
