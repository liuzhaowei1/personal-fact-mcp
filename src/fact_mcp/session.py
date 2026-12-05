from __future__ import annotations

import threading
import time
import uuid
from typing import Sequence

from fact_mcp.models import RetrievalMode
from fact_mcp.parser import (
    Corpus,
    DEFAULT_BEHAVIOR_HEADINGS,
    extract_behavior_constraints_section,
)
from fact_mcp.retriever import SessionState

MAX_DIRECTIVES_CHARS = 2400


def extract_core_directives(
    directives_text: str,
    skip_sections: Sequence[str] = (),
) -> tuple[str, bool]:
    """Extract operational directives with optional H2 section filtering; returns (text, truncated)."""
    cleaned = directives_text.strip()
    if not cleaned:
        return "", False

    skip_set = {s.strip() for s in skip_sections if s.strip()}
    if skip_set:
        keep_sections: list[str] = []
        current_header = ""
        current_lines: list[str] = []
        preamble_lines: list[str] = []
        for line in cleaned.splitlines():
            if line.startswith("## "):
                if current_header:
                    if current_header not in skip_set:
                        keep_sections.append("\n".join(current_lines).strip())
                elif preamble_lines:
                    keep_sections.append("\n".join(preamble_lines).strip())
                current_header = line.strip()
                current_lines = [line]
            else:
                if current_header:
                    current_lines.append(line)
                else:
                    preamble_lines.append(line)
        if current_header and current_header not in skip_set:
            keep_sections.append("\n".join(current_lines).strip())
        elif not current_header and preamble_lines:
            keep_sections.append("\n".join(preamble_lines).strip())
        cleaned = "\n\n".join(s for s in keep_sections if s)

    if len(cleaned) <= MAX_DIRECTIVES_CHARS:
        return cleaned, False
    return cleaned[:MAX_DIRECTIVES_CHARS].rstrip() + "\n...(truncated)", True


def build_bootstrap_payload(
    corpus: Corpus,
    client_id: str,
    bootstrap_note: str = "",
    directives_skip_sections: Sequence[str] = (),
    behavior_section_headings: Sequence[str] = DEFAULT_BEHAVIOR_HEADINGS,
) -> str:
    """Assemble R13 resident persona layer (always-on, compact, non-retrieved)."""
    adapter_lines = [
        f"【个人事实源 MCP 接入适配（客户端：{client_id}）】",
        "1. 记忆库中的所有事实文件与 `[[wikilink]]` 指针请统一通过本 MCP 工具消费与维护，勿绕过工具直接读写底层 Markdown 文件。",
        "2. 每轮收到用户新消息时，须将用户原话原样传给 `memory_sync`，由服务端代码管线返回本轮新增命中的事实文件（严禁自行编词选材）；拟新增或修改记忆前，须先调用 `memory_read(target='memory-writing-rules')`。",
    ]
    if bootstrap_note.strip():
        adapter_lines.append(f"3. {bootstrap_note.strip()}")
    adapter_header = "\n".join(adapter_lines)

    directives_block, _truncated = extract_core_directives(
        corpus.directives_text, skip_sections=directives_skip_sections
    )
    behavior_table = extract_behavior_constraints_section(
        corpus.index_text, headings=behavior_section_headings
    )

    parts = [adapter_header]
    if directives_block:
        parts.append(directives_block)
    if behavior_table:
        parts.append(behavior_table)
    return "\n\n".join(parts) + "\n"


class SessionManager:
    """Thread-safe, TTL + LRU bounded in-memory session registry."""

    def __init__(
        self,
        corpus: Corpus,
        bootstrap_note: str = "",
        *,
        directives_skip_sections: Sequence[str] = (),
        behavior_section_headings: Sequence[str] = DEFAULT_BEHAVIOR_HEADINGS,
        ttl_sec: int = 7200,
        max_sessions: int = 128,
    ) -> None:
        self.corpus = corpus
        self.bootstrap_note = bootstrap_note
        self.directives_skip_sections = tuple(directives_skip_sections)
        self.behavior_section_headings = tuple(behavior_section_headings)
        self.ttl_sec = max(60, int(ttl_sec))
        self.max_sessions = max(4, int(max_sessions))
        self._lock = threading.Lock()
        self._sessions: dict[str, SessionState] = {}

    def _evict_locked(self, now: float) -> None:
        expired = [
            sid
            for sid, st in self._sessions.items()
            if (now - st.last_active) > self.ttl_sec
        ]
        for sid in expired:
            self._sessions.pop(sid, None)
        while len(self._sessions) >= self.max_sessions:
            oldest_sid = min(
                self._sessions, key=lambda sid: self._sessions[sid].last_active
            )
            self._sessions.pop(oldest_sid, None)

    def create_session(
        self,
        client_id: str,
        mode: RetrievalMode = "precise",
        *,
        corpus: Corpus | None = None,
        owner_identity: str | None = None,
    ) -> tuple[SessionState, str]:
        now = time.monotonic()
        sid = f"sess_{uuid.uuid4().hex[:12]}"
        state = SessionState(
            session_id=sid,
            client_id=client_id,
            mode=mode,
            owner_identity=owner_identity,
            last_active=now,
        )
        with self._lock:
            self._evict_locked(now)
            self._sessions[sid] = state
            active_corpus = corpus or self.corpus
        payload = build_bootstrap_payload(
            active_corpus,
            client_id=client_id,
            bootstrap_note=self.bootstrap_note,
            directives_skip_sections=self.directives_skip_sections,
            behavior_section_headings=self.behavior_section_headings,
        )
        return state, payload

    def get_session(self, session_id: str) -> SessionState | None:
        now = time.monotonic()
        with self._lock:
            state = self._sessions.get(session_id)
            if state is None:
                return None
            if (now - state.last_active) > self.ttl_sec:
                self._sessions.pop(session_id, None)
                return None
            state.last_active = now
            return state

    def reset_session(self, session_id: str) -> bool:
        state = self.get_session(session_id)
        if state is None:
            return False
        with state.lock:
            state.reset_for_compact()
        return True
