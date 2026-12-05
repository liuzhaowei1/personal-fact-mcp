from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Literal

UI_SCRIPT = Path(__file__).resolve().parent / "approval_ui_win.py"
MAX_PENDING_APPROVALS = 8

ApprovalReasonCode = Literal[
    "OK",
    "USER_DENIED",
    "APPROVAL_UNAVAILABLE",
    "APPROVAL_TIMEOUT",
    "APPROVAL_QUEUE_FULL",
]
VALID_APPROVAL_REASON_CODES: frozenset[str] = frozenset(
    {
        "OK",
        "USER_DENIED",
        "APPROVAL_UNAVAILABLE",
        "APPROVAL_TIMEOUT",
        "APPROVAL_QUEUE_FULL",
    }
)


@dataclass(frozen=True)
class ApprovalDecision:
    approved: bool
    feedback: str
    reason_code: ApprovalReasonCode = "USER_DENIED"

    def __post_init__(self) -> None:
        if self.approved and self.reason_code == "USER_DENIED":
            object.__setattr__(self, "reason_code", "OK")


ApprovalFn = Callable[[dict[str, object]], Awaitable[ApprovalDecision]]


def ensure_approval_token(cache_dir: Path, configured_token: str = "") -> str:
    """Return configured token or persist an auto-generated local secret (0600 on POSIX)."""
    explicit = configured_token.strip()
    if explicit:
        return explicit

    cache_dir.mkdir(parents=True, exist_ok=True)
    token_path = cache_dir / "approval.token"
    if token_path.exists():
        existing = token_path.read_text(encoding="utf-8").strip()
        if len(existing) >= 16:
            return existing

    token = secrets.token_urlsafe(32)
    tmp_path = cache_dir / f".approval.token.tmp.{os.getpid()}.{secrets.token_hex(4)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(tmp_path), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(token + "\n")
            f.flush()
            os.fsync(f.fileno())
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, token_path)
    finally:
        tmp_path.unlink(missing_ok=True)
    return token


class ApprovalBroker:
    """Bounded, deadline-enforced long-poll broker for outbound approval daemons."""

    def __init__(self, max_pending: int = MAX_PENDING_APPROVALS) -> None:
        self.queue: asyncio.Queue[tuple[str, dict[str, object], float]] = asyncio.Queue(
            maxsize=max_pending
        )
        # req_id -> (future, expected_diff_sha256, deadline_monotonic)
        self.waiters: dict[str, tuple[asyncio.Future[ApprovalDecision], str, float]] = {}
        self.last_poll_ts: float = 0.0
        self.last_heartbeat_ts: float = 0.0
        self._active_pollers: int = 0

    def mark_polled(self) -> None:
        self.last_poll_ts = time.monotonic()

    def mark_heartbeat(self) -> None:
        self.last_heartbeat_ts = time.monotonic()

    def is_agent_connected(self) -> bool:
        now = time.monotonic()
        last_seen = max(self.last_poll_ts, self.last_heartbeat_ts)
        return self._active_pollers > 0 or (last_seen > 0.0 and (now - last_seen) < 35.0)

    def _prune_expired_waiters(self) -> None:
        now = time.monotonic()
        expired = [rid for rid, (_f, _sha, dl) in self.waiters.items() if now >= dl]
        for rid in expired:
            self.waiters.pop(rid, None)

    def check_pending(self, req_id: str) -> tuple[bool, float]:
        """Return (is_active, remaining_sec) for an in-flight approval request."""
        self._prune_expired_waiters()
        entry = self.waiters.get(req_id)
        if entry is None:
            return False, 0.0
        fut, _sha, deadline = entry
        remaining = deadline - time.monotonic()
        if fut.done() or remaining <= 0.0:
            self.waiters.pop(req_id, None)
            return False, 0.0
        return True, round(remaining, 2)

    async def wait_next(self, timeout: float = 25.0) -> dict[str, object] | None:
        self._active_pollers += 1
        self.mark_polled()
        end_at = time.monotonic() + timeout
        try:
            while True:
                remaining = end_at - time.monotonic()
                if remaining <= 0.0:
                    return None
                req_id, payload, deadline = await asyncio.wait_for(
                    self.queue.get(), timeout=remaining
                )
                now = time.monotonic()
                # Skip expired or already-cancelled items so stale dialogs never pop up
                waiter = self.waiters.get(req_id)
                if waiter is None or waiter[0].done() or now >= deadline:
                    continue
                return {
                    "req_id": req_id,
                    "payload": payload,
                    "remaining_sec": round(max(1.0, deadline - now), 2),
                }
        except asyncio.TimeoutError:
            return None
        finally:
            self._active_pollers = max(0, self._active_pollers - 1)
            self.mark_polled()

    def resolve(
        self,
        req_id: str,
        approved: bool,
        feedback: str,
        diff_sha256: str | None = None,
        reason_code: ApprovalReasonCode | None = None,
    ) -> bool:
        if not isinstance(approved, bool):
            return False
        self._prune_expired_waiters()
        entry = self.waiters.get(req_id)
        if entry is None:
            return False
        fut, expected_sha, deadline = entry
        if fut.done() or time.monotonic() > deadline:
            self.waiters.pop(req_id, None)
            return False
        if expected_sha and (
            not isinstance(diff_sha256, str)
            or not hmac.compare_digest(diff_sha256, expected_sha)
        ):
            return False
        self.waiters.pop(req_id, None)
        eff_reason: ApprovalReasonCode
        if approved:
            eff_reason = "OK"
        elif (
            reason_code is not None
            and reason_code in VALID_APPROVAL_REASON_CODES
            and reason_code != "OK"
        ):
            eff_reason = reason_code
        else:
            eff_reason = "USER_DENIED"
        fut.set_result(
            ApprovalDecision(
                approved=approved,
                feedback=feedback,
                reason_code=eff_reason,
            )
        )
        return True

    async def request_via_broker(
        self, payload: dict[str, object], timeout_sec: int = 280
    ) -> ApprovalDecision:
        self._prune_expired_waiters()
        loop = asyncio.get_running_loop()
        req_id = uuid.uuid4().hex[:12]
        diff_sha256 = str(payload.get("diff_sha256", ""))
        deadline = time.monotonic() + timeout_sec
        fut: asyncio.Future[ApprovalDecision] = loop.create_future()
        self.waiters[req_id] = (fut, diff_sha256, deadline)
        try:
            self.queue.put_nowait((req_id, payload, deadline))
        except asyncio.QueueFull:
            self.waiters.pop(req_id, None)
            return ApprovalDecision(
                approved=False,
                feedback="审批队列已满，请先处理当前待审窗口后再重试。",
                reason_code="APPROVAL_QUEUE_FULL",
            )
        try:
            return await asyncio.wait_for(fut, timeout=timeout_sec)
        except asyncio.TimeoutError:
            self.waiters.pop(req_id, None)
            return ApprovalDecision(
                approved=False,
                feedback=f"审批超时（超过 {timeout_sec} 秒未操作），已自动取消落盘。",
                reason_code="APPROVAL_TIMEOUT",
            )
        except asyncio.CancelledError:
            self.waiters.pop(req_id, None)
            raise


def _is_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/version").read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False


def _resolve_local_python() -> str:
    if sys.platform == "win32":
        pyw = Path(sys.executable).with_name("pythonw.exe")
        if pyw.exists():
            return str(pyw)
    return sys.executable


def _parse_dialog_result(res_file: Path) -> ApprovalDecision:
    data = json.loads(res_file.read_text(encoding="utf-8"))
    raw_approved = data.get("approved")
    if not isinstance(raw_approved, bool):
        return ApprovalDecision(
            approved=False,
            feedback="审批窗口返回了非布尔决定字段，已安全拒收。",
            reason_code="APPROVAL_UNAVAILABLE",
        )
    return ApprovalDecision(
        approved=raw_approved,
        feedback=str(data.get("feedback", "")),
        reason_code="OK" if raw_approved else "USER_DENIED",
    )


async def _run_cancellable_dialog_proc(
    cmd: list[str],
    *,
    cwd: str,
    env: dict[str, str] | None,
    res_file: Path,
    timeout_sec: int,
) -> ApprovalDecision:
    """Run a local/WSL-interop Tkinter dialog subprocess and terminate it on cancel or timeout."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _stdout, stderr_bytes = await asyncio.wait_for(
            proc.communicate(), timeout=timeout_sec
        )
    except asyncio.TimeoutError:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        return ApprovalDecision(
            approved=False,
            feedback=f"审批超时（超过 {timeout_sec} 秒未操作），已自动取消落盘。",
            reason_code="APPROVAL_TIMEOUT",
        )
    except asyncio.CancelledError:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
        raise

    if proc.returncode != 0 or not res_file.exists():
        err = (stderr_bytes or b"").decode("utf-8", errors="ignore").strip()
        return ApprovalDecision(
            approved=False,
            feedback=f"审批窗口异常退出 (code={proc.returncode}): {err or '无返回文件'}",
            reason_code="APPROVAL_UNAVAILABLE",
        )
    return _parse_dialog_result(res_file)


async def _invoke_dialog_local_async(
    cache_dir: Path,
    payload: dict[str, object],
    timeout_sec: int = 280,
) -> ApprovalDecision:
    """Spawn cancellable local desktop Tkinter Diff approval dialog (Windows/macOS/Linux)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    req_id = uuid.uuid4().hex[:12]
    req_file = cache_dir / f"approval_req_{req_id}.json"
    res_file = cache_dir / f"approval_res_{req_id}.json"

    try:
        req_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return await _run_cancellable_dialog_proc(
            [_resolve_local_python(), str(UI_SCRIPT), str(req_file), str(res_file)],
            cwd=str(cache_dir),
            env=None,
            res_file=res_file,
            timeout_sec=timeout_sec,
        )
    finally:
        req_file.unlink(missing_ok=True)
        res_file.unlink(missing_ok=True)


def _invoke_dialog_local(
    cache_dir: Path,
    payload: dict[str, object],
    timeout_sec: int = 280,
) -> ApprovalDecision:
    """Synchronous wrapper kept for backward compatibility."""
    return asyncio.run(_invoke_dialog_local_async(cache_dir, payload, timeout_sec))


def _wsl_to_win(path: Path) -> str:
    return subprocess.check_output(
        ["wslpath", "-w", str(path.resolve())],
        text=True,
    ).strip()


def _find_freshest_wsl_interop() -> str | None:
    """Scan /run/WSL/*_interop for the newest regular socket to recover from stale env."""
    run_wsl = Path("/run/WSL")
    if not run_wsl.exists():
        return None
    candidates: list[tuple[float, str]] = []
    for p in run_wsl.glob("*_interop"):
        if p.is_symlink():
            continue
        try:
            candidates.append((p.stat().st_mtime, str(p)))
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


async def _invoke_dialog_wsl_interop_async(
    cache_dir: Path,
    payload: dict[str, object],
    timeout_sec: int = 280,
) -> ApprovalDecision:
    win_pyw = shutil.which("pythonw.exe")
    if not win_pyw:
        return ApprovalDecision(
            approved=False,
            feedback=(
                "WSL 环境下未检测到已连接的 Windows 审批守护，且 PATH 中未找到 pythonw.exe。"
                "请在 Windows 交互终端运行 `scripts/approval_daemon_ctl.ps1 -Action start` 后重试。"
            ),
            reason_code="APPROVAL_UNAVAILABLE",
        )

    cache_dir.mkdir(parents=True, exist_ok=True)
    req_id = uuid.uuid4().hex[:12]
    req_file = cache_dir / f"approval_req_{req_id}.json"
    res_file = cache_dir / f"approval_res_{req_id}.json"

    try:
        req_file.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        win_script = _wsl_to_win(UI_SCRIPT)
        win_req = _wsl_to_win(req_file)
        win_res = _wsl_to_win(res_file)

        env = os.environ.copy()
        freshest = _find_freshest_wsl_interop()
        if freshest:
            env["WSL_INTEROP"] = freshest

        return await _run_cancellable_dialog_proc(
            [win_pyw, win_script, win_req, win_res],
            cwd="/mnt/c",
            env=env,
            res_file=res_file,
            timeout_sec=timeout_sec,
        )
    finally:
        req_file.unlink(missing_ok=True)
        res_file.unlink(missing_ok=True)


async def request_windows_approval(
    cache_dir: Path,
    payload: dict[str, object],
    timeout_sec: int = 280,
    broker: ApprovalBroker | None = None,
    approval_mode: str = "auto",
    approval_fn: ApprovalFn | None = None,
) -> ApprovalDecision:
    """Route desktop Diff approval across native desktop, remote daemon, or readonly mode."""
    if approval_mode == "readonly":
        return ApprovalDecision(
            approved=False,
            feedback="服务端 governance.approval_mode 已设为 readonly，写入提交已禁用。",
            reason_code="APPROVAL_UNAVAILABLE",
        )

    if approval_fn is not None:
        return await approval_fn(payload)

    # local_tk MUST always spawn the local dialog and never be hijacked by broker
    if approval_mode == "local_tk":
        return await _invoke_dialog_local_async(cache_dir, payload, timeout_sec)

    if broker is not None and broker.is_agent_connected():
        return await broker.request_via_broker(payload, timeout_sec=timeout_sec)

    if approval_mode == "remote_daemon":
        return ApprovalDecision(
            approved=False,
            feedback=(
                "未检测到已连接的桌面审批守护（approval_mode=remote_daemon）。"
                "请在桌面交互终端运行 `scripts/approval_daemon_ctl.ps1 -Action start` 后重试。"
            ),
            reason_code="APPROVAL_UNAVAILABLE",
        )

    if not _is_wsl():
        return await _invoke_dialog_local_async(cache_dir, payload, timeout_sec)

    return await _invoke_dialog_wsl_interop_async(cache_dir, payload, timeout_sec)
