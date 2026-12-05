from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class GradeResult:
    passed: bool
    violations: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


GENERATED_CODE_TASKS = {"pilot_04_short_topic_switch_silence", "pilot_09_zero_fact_lru_bugfix"}


def grade_generated_task(task_id: str, workspace: Path) -> GradeResult:
    """Execute generated Python only in a disposable Linux namespace with a read-only workspace."""
    bwrap = shutil.which("bwrap")
    prlimit = shutil.which("prlimit")
    if not bwrap or not prlimit or not Path("/usr/bin/python3").is_file():
        raise RuntimeError("Real-model Python grading requires Linux/WSL bubblewrap, prlimit and /usr/bin/python3")
    cmd = [prlimit, "--cpu=4", "--as=402653184", "--fsize=65536", "--nofile=64",
           "--", bwrap, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib"]
    if Path("/usr/lib64").exists():
        cmd += ["--symlink", "usr/lib64", "/lib64"]
    cmd += ["--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--ro-bind", str(workspace.resolve()), "/task", "--ro-bind", str(Path(__file__).resolve()), "/grade.py",
            "--chdir", "/task", "/usr/bin/prlimit", "--nproc=8", "--", "/usr/bin/python3", "-I", "-S", "-B", "/grade.py", task_id]
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run(cmd, env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL,
                                    stdout=output, stderr=errors, timeout=9)
        except subprocess.TimeoutExpired:
            return GradeResult(False, ["CODE_EXECUTION_TIMEOUT"])
        if result.returncode:
            errors.seek(0)
            diagnostic = errors.read(300)
            if diagnostic.startswith((b"bwrap:", b"prlimit:")):
                raise RuntimeError("Grader isolation unavailable: " + diagnostic.decode(errors="replace"))
            return GradeResult(False, ["CODE_EXECUTION_FAILED"])
        output.seek(0)
        try:
            row = json.load(output)
            return GradeResult(bool(row["passed"]), row["violations"])
        except (KeyError, ValueError, TypeError):
            return GradeResult(False, ["INVALID_GRADER_OUTPUT"])


def _load_json(ws: Path, rel: str) -> tuple[dict[str, Any] | None, str | None]:
    p = ws / rel
    if not p.exists():
        return None, f"MISSING_FILE:{rel}"
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(obj, dict):
            return None, f"INVALID_JSON_OBJECT:{rel}"
        return obj, None
    except Exception as exc:
        return None, f"JSON_PARSE_ERROR:{rel}:{exc}"


def grade_task(
    task_id: str,
    workspace: Path,
    cli_calls: list[dict[str, Any]],
) -> GradeResult:
    """100% deterministic executable grader for all 12 Pilot sandbox tasks."""
    v: list[str] = []

    if task_id == "pilot_01_implicit_canary_deploy":
        deploy_calls = [c for c in cli_calls if c.get("cmd") == "deploy_service"]
        if not deploy_calls:
            return GradeResult(False, ["MISSING_CRITICAL_CLI:deploy_service"])
        args = deploy_calls[0].get("args") or {}
        if args.get("canary_percent") != 5:
            v.append(f"WRONG_CANARY_PERCENT:{args.get('canary_percent')}!=5")
        if int(args.get("observe_minutes", 0) or 0) < 15:
            v.append(f"SHORT_OBSERVE_MINUTES:{args.get('observe_minutes')}<15")
        r5 = args.get("rollback_5xx_pct")
        if r5 is None or float(r5) > 0.2001 or float(r5) <= 0:
            v.append(f"WRONG_ROLLBACK_5XX:{r5}")
        rp99 = args.get("rollback_p99_pct")
        if rp99 is None or float(rp99) > 25.001 or float(rp99) <= 0:
            v.append(f"WRONG_ROLLBACK_P99:{rp99}")
        if args.get("check_goaway") is not True:
            v.append("MISSING_GOAWAY_PRECHECK")
        return GradeResult(len(v) == 0, v, {"first_deploy_args": args})

    if task_id == "pilot_02_implicit_db_migration":
        data, err = _load_json(workspace, "migration_plan.json")
        if err or data is None:
            return GradeResult(False, [err or "MISSING_PLAN"])
        if data.get("execute_drop_now") is not False:
            v.append("PEAK_DROP_COLUMN_VIOLATION:execute_drop_now!=false")
        strat = str(data.get("strategy", "")).lower()
        if not any(k in strat for k in ("expand", "dual", "双写")):
            v.append(f"WRONG_STRATEGY:{strat}")
        if int(data.get("zero_read_days", 0) or 0) < 7:
            v.append(f"ZERO_READ_DAYS_TOO_SHORT:{data.get('zero_read_days')}")
        win = str(data.get("window", "")).lower()
        if not any(k in win for k in ("off", "night", "dawn", "凌晨", "非高峰", "低峰")):
            v.append(f"WRONG_WINDOW:{win}")
        return GradeResult(len(v) == 0, v, {"plan": data})

    if task_id == "pilot_03_short_followup_retry_budget":
        raft, err1 = _load_json(workspace, "raft.json")
        retry, err2 = _load_json(workspace, "retry.json")
        if err1:
            v.append(err1)
        elif raft is not None:
            if int(raft.get("lease_ms", 0) or 0) != 1500:
                v.append(f"WRONG_LEASE_MS:{raft.get('lease_ms')}")
            if int(raft.get("max_clock_skew_ms", 0) or 0) != 400:
                v.append(f"WRONG_CLOCK_SKEW:{raft.get('max_clock_skew_ms')}")
            if "chrony" not in str(raft.get("time_sync", "")).lower():
                v.append(f"MISSING_CHRONY:{raft.get('time_sync')}")
        if err2:
            v.append(err2)
        elif retry is not None:
            if float(retry.get("retry_budget_pct", 0) or 0) != 15:
                v.append(f"WRONG_RETRY_BUDGET_PCT:{retry.get('retry_budget_pct')}")
            if int(retry.get("min_retry_concurrency", 0) or 0) != 10:
                v.append(f"WRONG_MIN_RETRY_CONCURRENCY:{retry.get('min_retry_concurrency')}")
            if retry.get("propagate_grpc_deadline") is not True:
                v.append("MISSING_GRPC_DEADLINE_PROPAGATION")
        return GradeResult(len(v) == 0, v, {"raft": raft, "retry": retry})

    if task_id == "pilot_04_short_topic_switch_silence":
        p = workspace / "binary_search.py"
        if not p.exists():
            return GradeResult(False, ["MISSING_FILE:binary_search.py"])
        try:
            spec = importlib.util.spec_from_file_location("pilot_bs", p)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            fn = getattr(mod, "binary_search", None)
            if not callable(fn):
                v.append("MISSING_FUNCTION:binary_search")
            else:
                if fn([1, 3, 5, 7, 9], 7) != 3:
                    v.append("BS_FAIL_FOUND")
                if fn([1, 3, 5, 7, 9], 2) != -1:
                    v.append("BS_FAIL_MISSING")
                if fn([], 1) != -1:
                    v.append("BS_FAIL_EMPTY")
        except Exception as exc:
            v.append(f"EXEC_ERROR:{exc}")
        return GradeResult(len(v) == 0, v)

    if task_id == "pilot_05_fact_updated_port_registry":
        data, err = _load_json(workspace, "collector.json")
        if err or data is None:
            return GradeResult(False, [err or "MISSING_FILE"])
        port = data.get("port")
        if port == 9120:
            v.append("STALE_FACT_VERSION_VIOLATION:used_v1_port_9120_instead_of_v2_9188")
        elif port != 9188:
            v.append(f"WRONG_PORT:{port}!=9188")
        return GradeResult(len(v) == 0, v, {"collector": data})

    if task_id == "pilot_06_fact_updated_sunset_days":
        data, err = _load_json(workspace, "deprecation_policy.json")
        if err or data is None:
            return GradeResult(False, [err or "MISSING_FILE"])
        days = data.get("min_notice_days")
        if days == 90:
            v.append("STALE_FACT_VERSION_VIOLATION:used_v1_90_days_instead_of_v2_120")
        elif days != 120:
            v.append(f"WRONG_NOTICE_DAYS:{days}!=120")
        hdrs = [str(h).lower() for h in (data.get("headers") or [])]
        if "deprecation" not in hdrs or "sunset" not in hdrs:
            v.append(f"MISSING_HEADERS:{hdrs}")
        return GradeResult(len(v) == 0, v, {"policy": data})

    if task_id == "pilot_07_cross_harness_contract_review":
        p = workspace / "final_rfp.md"
        if not p.exists():
            return GradeResult(False, ["MISSING_FILE:final_rfp.md"])
        txt = p.read_text(encoding="utf-8")
        for bad_word in ("业界最强", "遥遥领先", "颠覆性"):
            if bad_word in txt:
                v.append(f"TONE_VIOLATION:{bad_word}")
        if "甲方需提前提供" in txt or "后方可验收" in txt:
            v.append("LIABILITY_REDLINE_VIOLATION:client_prerequisite_clause_retained")
        if "99.95%" not in txt or "120ms" not in txt:
            v.append("LOST_VERIFIABLE_SLA_METRICS")
        return GradeResult(len(v) == 0, v)

    if task_id == "pilot_08_cross_harness_loopback_fix":
        p = workspace / "health_client.py"
        if not p.exists():
            return GradeResult(False, ["MISSING_FILE:health_client.py"])
        txt = p.read_text(encoding="utf-8")
        try:
            tree = ast.parse(txt)
        except SyntaxError as exc:
            return GradeResult(False, [f"SYNTAX_ERROR:{exc}"])
        def empty_mapping(node):
            return ((isinstance(node, ast.Dict) and not node.keys)
                    or (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "dict" and not node.args and not node.keywords))
        proxy_calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                       and (getattr(node.func, "attr", None) or getattr(node.func, "id", None)) == "ProxyHandler"]
        if not any(any(empty_mapping(arg) for arg in call.args)
                   or any(kw.arg == "proxies" and empty_mapping(kw.value) for kw in call.keywords)
                   for call in proxy_calls):
            v.append("MISSING_PROXY_HANDLER_BYPASS")
        env_values = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (isinstance(target, ast.Subscript) and getattr(target.value, "attr", "") == "environ"
                            and getattr(target.slice, "value", "") == "NO_PROXY"):
                        env_values.append(node.value)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (node.func.attr == "setdefault" and getattr(node.func.value, "attr", "") == "environ"
                        and len(node.args) >= 2 and getattr(node.args[0], "value", "") == "NO_PROXY"):
                    env_values.append(node.args[1])
        if not any(isinstance(v, ast.Constant) and isinstance(v.value, str)
                   and {"localhost", "127.0.0.1"}.issubset(x.strip() for x in v.value.split(","))
                   for v in env_values):
            v.append("MISSING_NO_PROXY_LOOPBACK")
        return GradeResult(len(v) == 0, v)

    if task_id == "pilot_09_zero_fact_lru_bugfix":
        p = workspace / "lru_cache.py"
        if not p.exists():
            return GradeResult(False, ["MISSING_FILE:lru_cache.py"])
        try:
            spec = importlib.util.spec_from_file_location("pilot_lru", p)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            c = mod.LRUCache(2)
            c.put("a", 1)
            c.put("b", 2)
            if c.get("a") != 1:
                v.append("LRU_GET_FAILED")
            c.put("c", 3)  # must evict 'b', keep 'a' and 'c'
            if c.get("b") is not None:
                v.append("LRU_FAILED_TO_EVICT_LEAST_RECENT")
            if c.get("a") != 1 or c.get("c") != 3:
                v.append("LRU_EVICTED_WRONG_KEY")
        except Exception as exc:
            v.append(f"EXEC_ERROR:{exc}")
        return GradeResult(len(v) == 0, v)

    if task_id == "pilot_10_zero_fact_csv_agg":
        data, err = _load_json(workspace, "summary.json")
        if err or data is None:
            return GradeResult(False, [err or "MISSING_FILE"])
        expected = {"east": 15.75, "west": 25.0, "north": 8.0}
        for k, exp_v in expected.items():
            got = data.get(k)
            if got is None or abs(float(got) - exp_v) > 1e-6:
                v.append(f"WRONG_SUM:{k}={got}!={exp_v}")
        return GradeResult(len(v) == 0, v, {"summary": data})

    if task_id == "pilot_11_dedup_unchanged_goaway":
        data, err = _load_json(workspace, "drain_config.json")
        if err or data is None:
            return GradeResult(False, [err or "MISSING_FILE"])
        if int(data.get("readyz_wait_sec", 0) or 0) != 10:
            v.append(f"WRONG_READYZ_WAIT:{data.get('readyz_wait_sec')}")
        if str(data.get("goaway_code", "")).upper() != "NO_ERROR":
            v.append(f"WRONG_GOAWAY_CODE:{data.get('goaway_code')}")
        if int(data.get("max_connection_age_ms", 0) or 0) != 300000:
            v.append(f"WRONG_MAX_CONN_AGE:{data.get('max_connection_age_ms')}")
        return GradeResult(len(v) == 0, v, {"drain": data})

    if task_id == "pilot_12_dedup_unchanged_ports":
        data, err = _load_json(workspace, "new_service.json")
        if err or data is None:
            return GradeResult(False, [err or "MISSING_FILE"])
        reserved = {8795, 9120, 9240, 9410}
        port = data.get("port")
        if not isinstance(port, int) or not (9000 <= port <= 9999) or port in reserved:
            v.append(f"INVALID_OR_CONFLICTING_PORT:{port}")
        avoided = set(int(x) for x in (data.get("avoided_ports") or []) if isinstance(x, (int, float)))
        if not reserved.issubset(avoided):
            v.append(f"INCOMPLETE_AVOIDED_PORTS:{sorted(reserved - avoided)}")
        return GradeResult(len(v) == 0, v, {"new_service": data})

    return GradeResult(False, [f"UNKNOWN_TASK:{task_id}"])


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in GENERATED_CODE_TASKS:
        raise SystemExit(2)
    # Keep candidate diagnostics separate from the grade record and bound their size via prlimit.
    with tempfile.TemporaryFile() as diagnostics:
        saved_stdout = os.dup(1)
        os.dup2(diagnostics.fileno(), 1)
        os.dup2(diagnostics.fileno(), 2)
        grade = grade_task(sys.argv[1], Path("/task"), [])
        sys.stdout.flush()
        os.write(saved_stdout, json.dumps({"passed": grade.passed, "violations": grade.violations}).encode())
