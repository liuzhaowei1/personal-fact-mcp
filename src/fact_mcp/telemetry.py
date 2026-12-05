from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from fact_mcp.models import RecallResult


def _short_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class EvalTraceSink:
    """Opt-in structured JSONL event tracer for empirical evaluation (Stage 2).

    Privacy invariant: NEVER writes raw user messages or private document bodies;
    only records SHA-256 digests, lengths, doc IDs/versions, wire char counts,
    delivery kinds, and candidate drop reasons.
    """

    def __init__(self, trace_path: Path | None = None, *, run_id: str = "") -> None:
        env_path = os.environ.get("FACT_MCP_EVAL_TRACE_PATH", "").strip()
        resolved = trace_path or (Path(env_path).expanduser() if env_path else None)
        self.path: Path | None = resolved
        self.run_id: str = run_id or os.environ.get("FACT_MCP_EVAL_RUN_ID", "").strip() or "default"
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def _emit(self, record: dict[str, Any]) -> None:
        if self.path is None:
            return
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(line)

    def log_sync(
        self,
        *,
        session_id: str,
        client_id: str,
        turn_index: int,
        generation: int,
        user_message: str,
        res: RecallResult,
        case_id: str = "",
        condition: str = "",
    ) -> None:
        if not self.enabled:
            return
        delivered: list[dict[str, Any]] = []
        for scored, doc, blk in zip(res.selected, res.injected_docs, res.rendered_blocks):
            is_over = doc.name in res.oversized_doc_names
            delivered.append(
                {
                    "doc_name": doc.name,
                    "doc_sha256": doc.sha256[:16],
                    "delivery_kind": "excerpt+outline" if is_over else "full",
                    "gate_branch": scored.gate_branch,
                    "score": scored.total_score,
                    "wire_chars": len(blk),
                    "is_updated": doc.name in res.updated_docs,
                }
            )
        self._emit(
            {
                "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "event_type": "memory_sync",
                "run_id": self.run_id,
                "case_id": case_id,
                "condition": condition,
                "session_id": session_id,
                "client_id": client_id,
                "turn_index": turn_index,
                "index_generation": generation,
                "mode": res.mode,
                "query_sha256": _short_sha(user_message),
                "query_len": len(user_message),
                "latency_ms": res.latency_ms,
                "injected_count": len(delivered),
                "injected_wire_chars": res.injected_chars,
                "silence_reason": res.silence_reason,
                "delivered": delivered,
                "dropped_candidates": res.dropped_candidates,
            }
        )

    def log_search(
        self,
        *,
        session_id: str,
        client_id: str,
        generation: int,
        query: str,
        res: RecallResult,
        case_id: str = "",
        condition: str = "",
    ) -> None:
        if not self.enabled:
            return
        hits = [
            {
                "doc_name": doc.name,
                "doc_sha256": doc.sha256[:16],
                "score": scored.total_score,
                "gate_branch": scored.gate_branch,
                "wire_chars": len(blk),
            }
            for scored, doc, blk in zip(res.selected, res.injected_docs, res.rendered_blocks)
        ]
        self._emit(
            {
                "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "event_type": "vault_search",
                "run_id": self.run_id,
                "case_id": case_id,
                "condition": condition,
                "session_id": session_id,
                "client_id": client_id,
                "index_generation": generation,
                "query_sha256": _short_sha(query),
                "query_len": len(query),
                "latency_ms": res.latency_ms,
                "hit_count": len(hits),
                "returned_wire_chars": res.injected_chars,
                "hits": hits,
            }
        )

    def log_read(
        self,
        *,
        session_id: str,
        client_id: str,
        generation: int,
        target: str,
        section: str | None,
        returned_chars: int,
        is_error: bool,
        delivery_kind: str = "read",
        case_id: str = "",
        condition: str = "",
    ) -> None:
        if not self.enabled:
            return
        self._emit(
            {
                "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "event_type": "memory_read",
                "run_id": self.run_id,
                "case_id": case_id,
                "condition": condition,
                "session_id": session_id,
                "client_id": client_id,
                "index_generation": generation,
                "target": target,
                "section": section or "",
                "delivery_kind": delivery_kind,
                "returned_chars": returned_chars,
                "is_error": is_error,
            }
        )

    def log_propose(
        self,
        *,
        session_id: str,
        client_id: str,
        action: str,
        target: str,
        outcome_prefix: str,
        is_error: bool,
    ) -> None:
        if not self.enabled:
            return
        self._emit(
            {
                "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "event_type": "memory_propose",
                "run_id": self.run_id,
                "session_id": session_id,
                "client_id": client_id,
                "action": action,
                "target": target,
                "outcome_prefix": outcome_prefix,
                "is_error": is_error,
            }
        )
