"""Windows-side outbound long-poll approval daemon (authenticated + heartbeat + cancel-aware).

Polls the MCP server at http://127.0.0.1:8795/internal/approval/next with X-Approval-Token,
verifies it is running on the interactive Win32 Default desktop (failing fast on sandbox
desktops so popups are never silently hidden), maintains a 10s background heartbeat,
supervises the native Windows tkinter Diff approval dialog via non-blocking Popen with
server-synced cancellation/timeout, and POSTs decisions back to /internal/approval/respond.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

SERVER_BASE = os.environ.get("FACT_MCP_SERVER_URL", "http://127.0.0.1:8795").rstrip("/")
UI_SCRIPT = pathlib.Path(__file__).resolve().parent / "approval_ui_win.py"
DEFAULT_TOKEN_FILE = pathlib.Path(__file__).resolve().parent.parent.parent / ".index_cache" / "approval.token"
LOG_FILE = pathlib.Path(tempfile.gettempdir()) / "fact_mcp_approval_daemon.log"
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
POLL_CANCEL_INTERVAL_SEC = 1.5
DEFAULT_LOCAL_TIMEOUT_SEC = 275.0


def _log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def _get_windows_desktop_name() -> str | None:
    """Return current Win32 thread desktop name (e.g. 'Default'), or None on non-Windows."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt

        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32

        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wt.DWORD

        user32.GetThreadDesktop.argtypes = [wt.DWORD]
        user32.GetThreadDesktop.restype = wt.HANDLE

        user32.GetUserObjectInformationW.argtypes = [
            wt.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wt.DWORD,
            ctypes.POINTER(wt.DWORD),
        ]
        user32.GetUserObjectInformationW.restype = wt.BOOL

        tid = kernel32.GetCurrentThreadId()
        h_desk = user32.GetThreadDesktop(tid)
        if not h_desk:
            return None
        buf = ctypes.create_unicode_buffer(256)
        needed = wt.DWORD(0)
        ok = user32.GetUserObjectInformationW(
            h_desk,
            2,  # UOI_NAME
            buf,
            ctypes.sizeof(buf),
            ctypes.byref(needed),
        )
        if not ok:
            return None
        return str(buf.value)
    except Exception:
        return None


def _check_desktop_name(
    desktop_name: str | None, *, platform_name: str | None = None
) -> tuple[bool, str]:
    """Validate that the daemon runs on Win32 'Default' desktop unless explicitly overridden."""
    if os.environ.get("FACT_MCP_ALLOW_NON_DEFAULT_DESKTOP") == "1":
        return True, "override"
    eff_platform = platform_name if platform_name is not None else sys.platform
    if eff_platform != "win32":
        return True, "non-win32"
    if desktop_name is None or not desktop_name.strip():
        return (
            False,
            "FATAL: approval_daemon_win.py could not determine the Win32 thread desktop "
            "(APPROVAL_UNAVAILABLE). Refusing to start because Tkinter Diff dialogs cannot be "
            "confirmed visible on an interactive desktop.",
        )
    cleaned = desktop_name.strip()
    if cleaned.lower() == "default":
        return True, cleaned
    return (
        False,
        f"FATAL: approval_daemon_win.py detected non-default Win32 desktop '{cleaned}' "
        "(expected 'Default'). Refusing to start because Tkinter Diff dialogs would be "
        "invisible. Launch from a normal interactive Windows PowerShell/Terminal "
        "(never from a sandboxed IDE agent runner or Windows service).",
    )


def _assert_interactive_desktop() -> None:
    ok, detail = _check_desktop_name(_get_windows_desktop_name())
    if not ok:
        _log(detail)
        try:
            print(detail, file=sys.stderr)
        except Exception:
            pass
        sys.exit(3)


def _load_token() -> str:
    explicit = os.environ.get("FACT_MCP_APPROVAL_TOKEN", "").strip()
    if explicit:
        return explicit
    token_file = pathlib.Path(os.environ.get("FACT_MCP_TOKEN_FILE", str(DEFAULT_TOKEN_FILE)))
    try:
        return token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _auth_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    headers: dict[str, str] = {}
    token = _load_token()
    if token:
        headers["X-Approval-Token"] = token
    if extra:
        headers.update(extra)
    return headers


def _heartbeat_loop(stop_event: threading.Event) -> None:
    hb_url = f"{SERVER_BASE}/internal/approval/heartbeat"
    while not stop_event.is_set():
        try:
            req = urllib.request.Request(
                hb_url,
                data=b"{}",
                headers=_auth_headers({"Content-Type": "application/json; charset=utf-8"}),
                method="POST",
            )
            with OPENER.open(req, timeout=5) as resp:
                resp.read()
        except Exception as exc:
            _log(f"heartbeat error: {exc}")
        stop_event.wait(10.0)


def _is_request_active(req_id: str) -> tuple[bool | None, float | None]:
    """Query server whether req_id is still pending; returns (None, None) on transient error."""
    url = f"{SERVER_BASE}/internal/approval/pending/{req_id}"
    req = urllib.request.Request(url, headers=_auth_headers(), method="GET")
    try:
        with OPENER.open(req, timeout=4) as resp:
            if resp.status != 200:
                return None, None
            raw = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(raw) if raw else {}
            if not isinstance(data, dict) or "active" not in data:
                return None, None
            rem_raw = data.get("remaining_sec")
            rem = float(rem_raw) if isinstance(rem_raw, (int, float)) else None
            return bool(data["active"]), rem
    except Exception:
        return None, None


def _terminate_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except Exception:
            pass
    except OSError:
        pass


def _post_response(
    req_id: str,
    approved: bool,
    feedback: str,
    diff_sha256: str,
    reason_code: str | None = None,
) -> bool:
    if not isinstance(approved, bool):
        _log(f"refusing to send non-bool approved={approved!r} for req_id={req_id}")
        return False
    payload_obj: dict[str, object] = {
        "req_id": req_id,
        "approved": approved,
        "feedback": feedback,
        "diff_sha256": diff_sha256,
    }
    if reason_code is not None:
        payload_obj["reason_code"] = reason_code
    body = json.dumps(payload_obj, ensure_ascii=False).encode("utf-8")

    for attempt, delay in enumerate((0.5, 1.5, 3.0), start=1):
        req = urllib.request.Request(
            f"{SERVER_BASE}/internal/approval/respond",
            data=body,
            headers=_auth_headers({"Content-Type": "application/json; charset=utf-8"}),
            method="POST",
        )
        try:
            with OPENER.open(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                parsed = json.loads(raw) if raw else {}
                if resp.status == 200 and parsed.get("ok") is True:
                    return True
                if resp.status == 200 and parsed.get("ok") is False:
                    _log(
                        f"respond rejected by server (already expired/cancelled) for req_id={req_id}: {raw}"
                    )
                    return False
                _log(
                    f"respond attempt {attempt} unexpected for req_id={req_id}: "
                    f"status={resp.status} body={raw}"
                )
        except Exception as exc:
            _log(f"respond attempt {attempt} failed for req_id={req_id}: {exc}")
        time.sleep(delay)
    _log(f"ERROR: failed to deliver approval response for req_id={req_id} after 3 attempts")
    return False


def _handle_request(
    req_id: str,
    payload: dict[str, object],
    remaining_sec: float | None = None,
) -> None:
    tmp_dir = pathlib.Path(tempfile.gettempdir())
    req_file = tmp_dir / f"fact_mcp_req_{req_id}.json"
    res_file = tmp_dir / f"fact_mcp_res_{req_id}.json"
    diff_sha256 = str(payload.get("diff_sha256", ""))
    proc: subprocess.Popen[bytes] | None = None

    if remaining_sec is not None:
        local_budget = min(DEFAULT_LOCAL_TIMEOUT_SEC, max(5.0, float(remaining_sec) - 2.0))
    else:
        local_budget = DEFAULT_LOCAL_TIMEOUT_SEC

    try:
        req_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, str(UI_SCRIPT), str(req_file), str(res_file)],
            cwd=str(tmp_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        deadline = time.monotonic() + local_budget
        last_check = time.monotonic()
        cancelled_by_server = False
        timed_out = False

        while True:
            if proc.poll() is not None:
                break
            now = time.monotonic()
            if now >= deadline:
                timed_out = True
                _terminate_process(proc)
                break
            if now - last_check >= POLL_CANCEL_INTERVAL_SEC:
                last_check = now
                active, srv_rem = _is_request_active(req_id)
                if active is False:
                    cancelled_by_server = True
                    _log(
                        f"request req_id={req_id} cancelled/expired on server; terminating UI dialog"
                    )
                    _terminate_process(proc)
                    break
                if active is True and srv_rem is not None:
                    deadline = min(deadline, now + max(1.0, srv_rem - 2.0))
            time.sleep(0.2)

        if cancelled_by_server:
            return

        if timed_out:
            _post_response(
                req_id,
                False,
                f"审批超时（超过 {int(local_budget)} 秒未操作），已自动取消落盘。",
                diff_sha256,
                reason_code="APPROVAL_TIMEOUT",
            )
            return

        try:
            _stdout_bytes, stderr_bytes = proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            _terminate_process(proc)
            stderr_bytes = b""

        if proc.returncode != 0 or not res_file.exists():
            err = stderr_bytes.decode("utf-8", errors="ignore").strip()
            _post_response(
                req_id,
                False,
                f"Windows 审批窗异常退出 (code={proc.returncode}): {err or '无返回文件'}",
                diff_sha256,
                reason_code="APPROVAL_UNAVAILABLE",
            )
            return
        decision = json.loads(res_file.read_text(encoding="utf-8"))
        raw_approved = decision.get("approved")
        if not isinstance(raw_approved, bool):
            _post_response(
                req_id,
                False,
                "审批窗口返回非布尔结果，已安全拒收。",
                diff_sha256,
                reason_code="APPROVAL_UNAVAILABLE",
            )
            return
        _post_response(
            req_id,
            raw_approved,
            str(decision.get("feedback", "")),
            diff_sha256,
            reason_code="OK" if raw_approved else "USER_DENIED",
        )
    except Exception as exc:
        if proc is not None:
            _terminate_process(proc)
        _post_response(
            req_id,
            False,
            f"审批守护异常：{exc}",
            diff_sha256,
            reason_code="APPROVAL_UNAVAILABLE",
        )
    finally:
        if proc is not None and proc.poll() is None:
            _terminate_process(proc)
        req_file.unlink(missing_ok=True)
        res_file.unlink(missing_ok=True)


def main() -> None:
    _assert_interactive_desktop()

    stop_event = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop, args=(stop_event,), daemon=True, name="approval-heartbeat"
    )
    hb_thread.start()

    next_url = f"{SERVER_BASE}/internal/approval/next"
    try:
        while True:
            try:
                req = urllib.request.Request(
                    next_url, headers=_auth_headers(), method="GET"
                )
                with OPENER.open(req, timeout=35) as resp:
                    if resp.status == 204:
                        continue
                    if resp.status == 200:
                        item = json.loads(resp.read().decode("utf-8"))
                        req_id = str(item.get("req_id", ""))
                        payload = item.get("payload")
                        rem_raw = item.get("remaining_sec")
                        rem_sec = float(rem_raw) if isinstance(rem_raw, (int, float)) else None
                        if req_id and isinstance(payload, dict):
                            _handle_request(req_id, payload, remaining_sec=rem_sec)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                _log(f"poll error: {exc}")
                time.sleep(1.5)
            except Exception as exc:
                _log(f"unexpected poll error: {exc}")
                time.sleep(1.5)
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
