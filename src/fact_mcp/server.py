from __future__ import annotations

import argparse
import hmac
import logging
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, TextContent
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from fact_mcp.approval import (
    VALID_APPROVAL_REASON_CODES,
    ApprovalBroker,
    ApprovalFn,
    ensure_approval_token,
)
from fact_mcp.config import AppConfig, load_config
from fact_mcp.fs_guard import safe_iter_markdown
from fact_mcp.inspector import check_health, read_memory, render_tiered_outline
from fact_mcp.models import RetrievalMode
from fact_mcp.parser import Corpus
from fact_mcp.retriever import HybridRetriever, SessionState
from fact_mcp.session import SessionManager, extract_core_directives
from fact_mcp.telemetry import EvalTraceSink
from fact_mcp.writer import (
    has_pending_recovery,
    propose_and_commit,
    recover_pending_commit,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IndexSnapshot:
    """Immutable, atomically swapped index generation."""

    generation: int
    corpus: Corpus
    retriever: HybridRetriever
    fingerprints: dict[str, tuple[int, int]]


def _collect_vault_fingerprints(config: AppConfig) -> dict[str, tuple[int, int]]:
    """Lightweight (mtime_ns, size) stat map for detecting external edits."""
    fps: dict[str, tuple[int, int]] = {}
    for key, p in (
        ("__directives__", config.paths.directives_path),
        ("__index__", config.paths.index_path),
        ("__rules__", config.paths.writing_rules_path),
    ):
        try:
            st = p.stat()
            fps[key] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    for md_p in safe_iter_markdown(config.paths.memory_dir, recursive=False):
        try:
            st = md_p.stat()
            fps[md_p.name] = (st.st_mtime_ns, st.st_size)
        except OSError:
            pass
    return fps


class FactSourceEngine:
    """Lock-free snapshot reader + serialized atomic snapshot builder."""

    def __init__(
        self,
        config: AppConfig,
        use_embeddings: bool = True,
        *,
        approval_fn: ApprovalFn | None = None,
        trusted_stdio_client_id: str | None = None,
        transport: str = "inproc",
    ) -> None:
        self.config = config
        self.use_embeddings = use_embeddings
        self.instance_id = uuid.uuid4().hex[:12]
        self.approval_fn = approval_fn
        self.trusted_stdio_client_id = trusted_stdio_client_id
        self.transport = transport
        self._reload_lock = threading.Lock()
        self._swap_lock = threading.Lock()
        self._last_stat_check: float = 0.0

        # Recover any crash-interrupted multi-file commit safely before loading corpus
        self.recovery_status, self.recovery_message = recover_pending_commit(
            config.paths.cache_dir,
            memory_dir=config.paths.memory_dir.resolve(),
            index_root=config.paths.index_path.parent.resolve(),
        )

        self._snapshot = self._build_snapshot(generation=1, existing_embedder=None)
        if use_embeddings and self._snapshot.retriever.embedder is not None:
            self._snapshot.retriever.embedder.embed_query("warmup")

        self.session_mgr = SessionManager(
            self._snapshot.corpus,
            bootstrap_note=config.governance.bootstrap_note,
            directives_skip_sections=config.governance.directives_skip_sections,
            behavior_section_headings=config.governance.behavior_section_headings,
            ttl_sec=config.governance.session_ttl_sec,
            max_sessions=config.governance.max_sessions,
        )
        self.approval_broker = ApprovalBroker()
        self.trace_sink = EvalTraceSink(config.governance.eval_trace_path)
        self.approval_token = (
            ensure_approval_token(
                config.paths.cache_dir, config.governance.approval_token
            )
            if config.governance.approval_mode in ("auto", "remote_daemon")
            else ""
        )

    @property
    def corpus(self) -> Corpus:
        return self.get_snapshot().corpus

    @property
    def retriever(self) -> HybridRetriever:
        return self.get_snapshot().retriever

    def get_snapshot(self) -> IndexSnapshot:
        with self._swap_lock:
            return self._snapshot

    def _build_snapshot(
        self,
        generation: int,
        existing_embedder,
    ) -> IndexSnapshot:
        fps = _collect_vault_fingerprints(self.config)
        corpus = Corpus.load(
            self.config.paths.directives_path,
            self.config.paths.index_path,
            self.config.paths.memory_dir,
            archive_suffixes=self.config.governance.archive_suffixes,
            strict_startup=self.config.governance.strict_startup,
        )
        retriever = HybridRetriever(
            corpus,
            self.config,
            use_embeddings=self.use_embeddings,
            embedder=existing_embedder,
        )
        return IndexSnapshot(
            generation=generation,
            corpus=corpus,
            retriever=retriever,
            fingerprints=fps,
        )

    def reload_index(self) -> IndexSnapshot:
        """Build a complete new IndexSnapshot outside the swap lock, then publish atomically."""
        with self._reload_lock:
            cur = self.get_snapshot()
            new_snap = self._build_snapshot(
                generation=cur.generation + 1,
                existing_embedder=cur.retriever.embedder,
            )
            with self._swap_lock:
                self._snapshot = new_snap
                self._last_stat_check = time.monotonic()
            self.session_mgr.corpus = new_snap.corpus
            return new_snap

    def refresh_if_stale(self, min_interval_sec: float = 2.0) -> IndexSnapshot:
        """Debounced stat check to automatically pick up external manual edits."""
        now = time.monotonic()
        snap = self.get_snapshot()
        if (now - self._last_stat_check) < min_interval_sec:
            return snap
        fps = _collect_vault_fingerprints(self.config)
        self._last_stat_check = now
        if fps != snap.fingerprints:
            logger.info("Detected external vault modification; hot-reloading snapshot...")
            return self.reload_index()
        return snap

    def log_startup_summary(self, transport: str, host: str, port: int) -> None:
        snap = self.get_snapshot()
        _, truncated = extract_core_directives(
            snap.corpus.directives_text,
            skip_sections=self.config.governance.directives_skip_sections,
        )
        emb_src = (
            snap.retriever.embedder.model_source
            if snap.retriever.embedder is not None
            else "disabled"
        )
        logger.info(
            "startup_summary instance_id=%s transport=%s listen=%s:%d "
            "primary_docs=%d archive_docs=%d index_rows=%d directives_chars=%d "
            "directives_truncated=%s embed_source=%s approval_mode=%s auth_tokens=%d strict=%s",
            self.instance_id,
            transport,
            host,
            port,
            len(snap.corpus.primary_docs),
            len(snap.corpus.archive_docs),
            len(snap.corpus.index_rows),
            len(snap.corpus.directives_text),
            truncated,
            emb_src,
            self.config.governance.approval_mode,
            len(self.config.auth.tokens),
            self.config.governance.strict_startup,
        )


def _tool_result(text: str, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        is_error=is_error,
    )


def _has_http_headers(ctx: Context | None) -> bool:
    if ctx is None:
        return False
    try:
        return ctx.headers is not None
    except ValueError:
        return False


def _resolve_caller_identity(
    ctx: Context | None, engine: FactSourceEngine
) -> tuple[str | None, str | None]:
    """Resolve authenticated caller identity when auth tokens or stdio --client-id are configured."""
    if engine.trusted_stdio_client_id:
        return engine.trusted_stdio_client_id, None

    tokens = engine.config.auth.tokens
    if not tokens:
        return None, None

    headers = None
    if ctx is not None:
        try:
            headers = ctx.headers
        except ValueError:
            headers = None

    if headers is None:
        # In-process call_tool without HTTP headers
        return None, "ERROR [UNAUTHORIZED]: 服务端已启用 Bearer Token 认证，但当前请求缺少 Authorization 头。"

    auth_val = ""
    for k, v in headers.items():
        if k.lower() == "authorization":
            auth_val = v.strip()
            break
    if not auth_val.lower().startswith("bearer "):
        return None, "ERROR [UNAUTHORIZED]: 缺少有效的 `Authorization: Bearer <token>` 请求头。"

    presented = auth_val[7:].strip()
    for secret_tok, mapped_client in tokens.items():
        if hmac.compare_digest(presented, secret_tok):
            return mapped_client, None
    return None, "ERROR [UNAUTHORIZED]: Bearer Token 无效。"


def _validate_session_access(
    engine: FactSourceEngine,
    session_id: str,
    auth_client_id: str | None,
) -> tuple[SessionState | None, CallToolResult | None]:
    sess = engine.session_mgr.get_session(session_id)
    if sess is None:
        return None, _tool_result(
            f"ERROR [SESSION_EXPIRED]: 会话 `{session_id}` 不存在、已过期或服务端已重启。"
            "请先重新调用 `memory_bootstrap(...)` 获取新 `session_id` 后继续。",
            is_error=True,
        )
    if sess.owner_identity is not None and auth_client_id != sess.owner_identity:
        return None, _tool_result(
            f"REJECTED [PERMISSION]: 会话 `{session_id}` 不属于当前认证身份。",
            is_error=True,
        )
    return sess, None


def _is_hard_error_text(text: str) -> bool:
    if text.startswith("APPROVED"):
        return False
    if text.startswith("REJECTED [USER_DENIED]"):
        return False
    if text.startswith("ERROR") or text.startswith("REJECTED ["):
        return True
    return False


def create_mcp_server(engine: FactSourceEngine) -> MCPServer:
    mcp = MCPServer(
        name="personal-fact-source",
        instructions=(
            "个人事实源 MCP 服务（代码驱动混合检索 + 治理门禁）。"
            "开场先调用 memory_bootstrap 获取常驻画像层与 session_id；"
            "每轮收到用户消息将用户原话原样传给 memory_sync（严禁自行编词选材）；"
            "需读指针或写前读规则调用 memory_read；拟新增/修改记忆必须走 memory_propose 经桌面 Diff 窗实时审批。"
        ),
    )

    @mcp.tool(structured_output=False)
    def memory_bootstrap(
        client_id: str = "unknown",
        mode: Literal["precise", "panoramic"] = "precise",
        ctx: Context | None = None,
    ) -> CallToolResult:
        """Initialize a session and return the R13 resident persona layer (always-on constraints)."""
        auth_cid, auth_err = _resolve_caller_identity(ctx, engine)
        if auth_err is not None:
            return _tool_result(auth_err, is_error=True)

        eff_client_id = auth_cid if auth_cid is not None else client_id
        snap = engine.refresh_if_stale()
        state, payload = engine.session_mgr.create_session(
            client_id=eff_client_id,
            mode=mode,
            corpus=snap.corpus,
            owner_identity=auth_cid,
        )
        return _tool_result(
            f"session_id: {state.session_id}\n"
            f"mode: {state.mode}\n"
            f"client_id: {state.client_id}\n\n"
            f"{payload}",
            is_error=False,
        )

    @mcp.tool(structured_output=False)
    def memory_sync(
        session_id: str,
        user_message: str,
        mode: Literal["precise", "panoramic"] | None = None,
        reset_compact: bool = False,
        ctx: Context | None = None,
    ) -> CallToolResult:
        """Pass the verbatim user message to the code-driven hybrid retriever for incremental turn recall (R5/R12)."""
        auth_cid, auth_err = _resolve_caller_identity(ctx, engine)
        if auth_err is not None:
            return _tool_result(auth_err, is_error=True)

        sess, sess_err = _validate_session_access(engine, session_id, auth_cid)
        if sess_err is not None or sess is None:
            return sess_err or _tool_result("ERROR [SESSION_EXPIRED]", is_error=True)

        snap = engine.refresh_if_stale()
        with sess.lock:
            if reset_compact:
                sess.reset_for_compact()
            turn_idx = sess.turn_index
            eff_mode: RetrievalMode = mode or sess.mode
            res = snap.retriever.recall(user_message, sess, mode=eff_mode)

        engine.trace_sink.log_sync(
            session_id=sess.session_id,
            client_id=sess.client_id,
            turn_index=turn_idx,
            generation=snap.generation,
            user_message=user_message,
            res=res,
        )

        reminder_block = ""
        if res.write_rules_reminder:
            reminder_block = (
                "\n\n[memory-gate 提醒] 本条消息涉及记忆写入或留存判断。"
                "动笔前请先调用 `memory_read(session_id=..., target=\"memory-writing-rules\")` 完整读取写作规则；"
                "未读则 `memory_propose` 会被硬拒绝。"
            )

        if not res.injected_docs:
            meta = (
                f"<!-- memory_sync mode={res.mode} added=0 "
                f"reason={res.silence_reason or 'below_threshold'} "
                f"gen={snap.generation} latency_ms={res.latency_ms} -->"
            )
            return _tool_result(f"{meta}\nNO_NEW_CONTEXT{reminder_block}", is_error=False)

        blocks: list[str] = []
        meta_line = (
            f"<!-- memory_sync mode={res.mode} added={len(res.injected_docs)} "
            f"chars={res.injected_chars} gen={snap.generation} latency_ms={res.latency_ms} -->"
        )
        blocks.append(meta_line)
        blocks.extend(res.rendered_blocks)
        return _tool_result("\n\n".join(blocks) + reminder_block, is_error=False)

    @mcp.tool(structured_output=False)
    def memory_read(
        session_id: str,
        target: str,
        section: str | None = None,
        ctx: Context | None = None,
    ) -> CallToolResult:
        """Resolve and read a [[wikilink]] memory pointer (tiered outline for large archives; unlocks write gate on full writing-rules read)."""
        auth_cid, auth_err = _resolve_caller_identity(ctx, engine)
        if auth_err is not None:
            return _tool_result(auth_err, is_error=True)

        sess, sess_err = _validate_session_access(engine, session_id, auth_cid)
        if sess_err is not None or sess is None:
            return sess_err or _tool_result("ERROR [SESSION_EXPIRED]", is_error=True)

        snap = engine.get_snapshot()
        with sess.lock:
            out = read_memory(
                corpus=snap.corpus,
                config=engine.config,
                session=sess,
                target=target,
                section=section,
            )
        is_err = _is_hard_error_text(out)
        engine.trace_sink.log_read(
            session_id=sess.session_id,
            client_id=sess.client_id,
            generation=snap.generation,
            target=target,
            section=section,
            returned_chars=len(out),
            is_error=is_err,
            delivery_kind="outline" if "分层大纲" in out else ("section" if section else "full"),
        )
        return _tool_result(out, is_error=is_err)

    @mcp.tool(structured_output=False)
    async def memory_propose(
        session_id: str,
        action: Literal["create", "update", "patch"],
        target: str,
        summary: str,
        content: str = "",
        old_text: str = "",
        new_text: str = "",
        index_domain: str = "",
        index_row: str = "",
        ctx: Context | None = None,
    ) -> CallToolResult:
        """Propose a governed write to the fact source; enforces permissions, rules gate, static checks, TOCTOU guard, and desktop Diff approval."""
        auth_cid, auth_err = _resolve_caller_identity(ctx, engine)
        if auth_err is not None:
            return _tool_result(auth_err, is_error=True)

        sess, sess_err = _validate_session_access(engine, session_id, auth_cid)
        if sess_err is not None or sess is None:
            return sess_err or _tool_result("ERROR [SESSION_EXPIRED]", is_error=True)

        # P1-1 / P1-4: Unauthenticated HTTP callers cannot escalate via self-reported client_id
        is_http_req = engine.transport == "streamable-http" or _has_http_headers(ctx)
        if (
            is_http_req
            and sess.owner_identity is None
            and not engine.config.governance.allow_unauthenticated_http_write
        ):
            return _tool_result(
                "REJECTED [PERMISSION]: HTTP 模式下未配置认证凭据（auth.tokens），"
                "匿名自报身份仅允许只读消费，禁止发起记忆写入提案；"
                "请配置 `[auth.tokens]` Bearer 凭据、改用 stdio `--client-id`，"
                "或在受控本地调试环境显式启用 `governance.allow_unauthenticated_http_write = true`。",
                is_error=True,
            )

        snap = engine.get_snapshot()
        out = await propose_and_commit(
            corpus=snap.corpus,
            config=engine.config,
            session=sess,
            action=action,
            target=target,
            summary=summary,
            content=content,
            old_text=old_text,
            new_text=new_text,
            index_domain=index_domain,
            index_row=index_row,
            on_committed=engine.reload_index,
            approval_broker=engine.approval_broker,
            approval_fn=engine.approval_fn,
        )
        is_err = _is_hard_error_text(out)
        engine.trace_sink.log_propose(
            session_id=sess.session_id,
            client_id=sess.client_id,
            action=action,
            target=target,
            outcome_prefix=out.splitlines()[0][:64] if out else "",
            is_error=is_err,
        )
        return _tool_result(out, is_error=is_err)

    @mcp.tool(structured_output=False)
    def memory_health(ctx: Context | None = None) -> CallToolResult:
        """Audit INDEX.md 3-column contract, dead [[wikilink]] pointers, and orphan primary files (R10)."""
        _auth_cid, auth_err = _resolve_caller_identity(ctx, engine)
        if auth_err is not None:
            return _tool_result(auth_err, is_error=True)

        snap = engine.refresh_if_stale(min_interval_sec=0.0)
        return _tool_result(check_health(snap.corpus, engine.config), is_error=False)

    return mcp


def _extract_host_without_port(host_header: str) -> str:
    h = host_header.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    return h.split(":", 1)[0]


def _validate_host_header(request: Request, allowed_hosts: set[str]) -> Response | None:
    host_hdr = request.headers.get("host", "")
    hostname = _extract_host_without_port(host_hdr)
    if hostname not in allowed_hosts:
        return JSONResponse({"error": "forbidden_host"}, status_code=403)
    return None


def _validate_internal_request(
    request: Request,
    expected_token: str,
    allowed_hosts: set[str],
) -> Response | None:
    # Block browser cross-origin CSRF
    if request.headers.get("origin"):
        return JSONResponse({"error": "origin_forbidden"}, status_code=403)
    host_err = _validate_host_header(request, allowed_hosts)
    if host_err is not None:
        return host_err
    presented = request.headers.get("x-approval-token", "").strip()
    if not expected_token or not hmac.compare_digest(presented, expected_token):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return None


def build_http_app(
    engine: FactSourceEngine,
    mcp: MCPServer,
    *,
    host: str = "127.0.0.1",
):
    """Build Starlette Streamable HTTP app with /healthz and authenticated /internal/approval/*."""
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        host=host,
    )
    allowed_hosts = {"127.0.0.1", "localhost", "[::1]", host.lower()}

    async def healthz(request: Request) -> Response:
        host_err = _validate_host_header(request, allowed_hosts)
        if host_err is not None:
            return host_err
        snap = engine.get_snapshot()
        return JSONResponse(
            {
                "status": "ok",
                "service": "personal-fact-mcp",
                "pid": os.getpid(),
                "instance_id": engine.instance_id,
                "generation": snap.generation,
                "recovery_required": has_pending_recovery(engine.config.paths.cache_dir),
            }
        )

    app.routes.append(Route("/healthz", healthz, methods=["GET"]))

    if engine.config.governance.approval_mode in ("auto", "remote_daemon"):
        expected_token = engine.approval_token

        async def approval_status(request: Request) -> Response:
            err = _validate_internal_request(request, expected_token, allowed_hosts)
            if err is not None:
                return err
            return JSONResponse(
                {
                    "agent_connected": engine.approval_broker.is_agent_connected(),
                    "pending": len(engine.approval_broker.waiters),
                }
            )

        async def approval_heartbeat(request: Request) -> Response:
            err = _validate_internal_request(request, expected_token, allowed_hosts)
            if err is not None:
                return err
            engine.approval_broker.mark_heartbeat()
            return JSONResponse({"ok": True})

        async def approval_next(request: Request) -> Response:
            err = _validate_internal_request(request, expected_token, allowed_hosts)
            if err is not None:
                return err
            item = await engine.approval_broker.wait_next(timeout=25.0)
            if item is None:
                return Response(status_code=204)
            return JSONResponse(item)

        async def approval_pending(request: Request) -> Response:
            err = _validate_internal_request(request, expected_token, allowed_hosts)
            if err is not None:
                return err
            req_id = str(request.path_params.get("req_id", ""))
            active, remaining_sec = engine.approval_broker.check_pending(req_id)
            return JSONResponse({"active": active, "remaining_sec": remaining_sec})

        async def approval_respond(request: Request) -> Response:
            err = _validate_internal_request(request, expected_token, allowed_hosts)
            if err is not None:
                return err
            try:
                data = await request.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)
            if not isinstance(data, dict):
                return JSONResponse({"ok": False, "error": "invalid_body"}, status_code=400)
            raw_approved = data.get("approved")
            if not isinstance(raw_approved, bool):
                return JSONResponse(
                    {"ok": False, "error": "approved_must_be_boolean"},
                    status_code=400,
                )
            req_id = str(data.get("req_id", ""))
            feedback = str(data.get("feedback", ""))
            diff_sha256 = data.get("diff_sha256")
            if diff_sha256 is not None and not isinstance(diff_sha256, str):
                return JSONResponse(
                    {"ok": False, "error": "invalid_diff_sha256"},
                    status_code=400,
                )
            raw_reason = data.get("reason_code")
            if raw_reason is not None and (
                not isinstance(raw_reason, str)
                or raw_reason not in VALID_APPROVAL_REASON_CODES
            ):
                return JSONResponse(
                    {"ok": False, "error": "invalid_reason_code"},
                    status_code=400,
                )
            ok = engine.approval_broker.resolve(
                req_id=req_id,
                approved=raw_approved,
                feedback=feedback,
                diff_sha256=diff_sha256,
                reason_code=raw_reason,  # type: ignore[arg-type]
            )
            return JSONResponse({"ok": ok})

        app.routes.extend(
            [
                Route("/internal/approval/status", approval_status, methods=["GET"]),
                Route("/internal/approval/heartbeat", approval_heartbeat, methods=["POST"]),
                Route("/internal/approval/next", approval_next, methods=["GET"]),
                Route(
                    "/internal/approval/pending/{req_id}",
                    approval_pending,
                    methods=["GET"],
                ),
                Route("/internal/approval/respond", approval_respond, methods=["POST"]),
            ]
        )

    return app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    parser = argparse.ArgumentParser(description="Personal Fact Source MCP Server")
    project_root = Path(__file__).resolve().parent.parent.parent
    default_cfg = (
        project_root / "config.local.toml"
        if (project_root / "config.local.toml").exists()
        else project_root / "config.example.toml"
    )
    parser.add_argument("--config", type=str, default=str(default_cfg))
    parser.add_argument(
        "--transport",
        choices=("streamable-http", "stdio"),
        default="streamable-http",
    )
    parser.add_argument("--host", type=str, default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--client-id", type=str, default=None)
    parser.add_argument("--no-embeddings", action="store_true")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.transport == "stdio" and cfg.governance.approval_mode == "remote_daemon":
        print(
            "ERROR: `--transport stdio` 与 `governance.approval_mode = \"remote_daemon\"` 不兼容"
            "（stdio 模式不挂载 HTTP 审批守护路由）。请改用 `local_tk` / `readonly`，或切换为 `streamable-http`。",
            file=sys.stderr,
        )
        sys.exit(2)

    host = args.host or cfg.server.listen_host
    port = args.port or cfg.server.listen_port

    engine = FactSourceEngine(
        cfg,
        use_embeddings=not args.no_embeddings,
        trusted_stdio_client_id=args.client_id if args.transport == "stdio" else None,
        transport=args.transport,
    )
    engine.log_startup_summary(args.transport, host, port)
    mcp = create_mcp_server(engine)

    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        app = build_http_app(engine, mcp, host=host)
        uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
