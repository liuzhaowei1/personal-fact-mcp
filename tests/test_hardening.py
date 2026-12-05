"""Comprehensive security, consistency, concurrency, cache, and dual-transport tests (P0/P1/P2/P3)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import anyio
import numpy as np
import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamable_http_client

from fact_mcp import approval_daemon_win as daemon_mod
from fact_mcp import writer as writer_mod
from fact_mcp.approval import ApprovalBroker, ApprovalDecision, request_windows_approval
from fact_mcp.config import (
    AppConfig,
    AuthConfig,
    EmbeddingConfig,
    GovernanceConfig,
    PathsConfig,
    ServerConfig,
)
from fact_mcp.embedder import ChunkEmbedder
from fact_mcp.inspector import check_health, read_memory
from fact_mcp.parser import Corpus, chunk_document, extract_behavior_constraints_section
from fact_mcp.retriever import HybridRetriever, SessionState
from fact_mcp.server import FactSourceEngine, _is_hard_error_text, create_mcp_server
from fact_mcp.writer import propose_and_commit, recover_pending_commit


def _make_temp_vault(tmp_path: Path, *, approval_mode: str = "auto", auth_tokens: dict[str, str] | None = None) -> AppConfig:
    vault = tmp_path / "vault"
    mem = vault / "memory"
    cache = tmp_path / ".cache"
    mem.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)

    (vault / "DIRECTIVES.md").write_text(
        "# Core Directives\n\n## Operating Rules\n- Evidence first.\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "memory-writing-rules.md").write_text(
        "---\nname: memory-writing-rules\ndescription: Rules for writing facts\ntype: reference\n---\n# Rules\nWrite carefully.\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "alpha.md").write_text(
        "---\nname: alpha\ndescription: Alpha service overview\ntype: reference\n---\n# Alpha\n\n## Overview\nOriginal alpha line.\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "beta-archive.md").write_text(
        "---\nname: beta-archive\ndescription: Archived English log\ntype: reference\n---\n# Beta Archive\n\n"
        + ("## Section One\n" + "Archive content line.\n" * 450),
        encoding="utf-8",
        newline="\n",
    )
    (mem / "INDEX.md").write_text(
        "# Index\n\n"
        "## Behavioral Constraints\n\n"
        "| File | Topic | Triggers |\n"
        "|---|---|---|\n"
        "| ⚠️ [[alpha]] | Alpha constraint | alpha_kw,alpha_service |\n\n"
        "## Projects\n\n"
        "| File | Topic | Triggers |\n"
        "|---|---|---|\n",
        encoding="utf-8",
        newline="\n",
    )

    return AppConfig(
        paths=PathsConfig(
            directives_path=vault / "DIRECTIVES.md",
            index_path=mem / "INDEX.md",
            memory_dir=mem,
            writing_rules_path=mem / "memory-writing-rules.md",
            cache_dir=cache,
        ),
        server=ServerConfig(listen_host="127.0.0.1", listen_port=0),
        auth=AuthConfig(tokens=auth_tokens or {}),
        governance=GovernanceConfig(approval_mode=approval_mode),  # type: ignore[arg-type]
        clients={"default": "readonly", "opencode": "approvable_write"},
    )


def _unlock_session(cfg: AppConfig, corpus: Corpus, client_id: str = "opencode") -> SessionState:
    sess = SessionState(session_id="sess_test", client_id=client_id)
    read_memory(corpus, cfg, sess, "memory-writing-rules")
    assert sess.rules_read is True
    assert sess.rules_read_sha256 is not None
    return sess


# 1. TOCTOU external edit during approval wait -> REJECTED [CONFLICT], external edit preserved
def test_toctou_external_edit_aborts_commit(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
    sess = _unlock_session(cfg, corpus)
    alpha_path = cfg.paths.memory_dir / "alpha.md"

    async def approve_after_external_edit(_payload: dict[str, object]) -> ApprovalDecision:
        # Simulate user editing alpha.md in Obsidian while Diff dialog is open
        alpha_path.write_text(
            "---\nname: alpha\ndescription: Alpha service overview\ntype: reference\n---\n"
            "# Alpha\n\n## Overview\nUser manual edit during popup!\n",
            encoding="utf-8",
            newline="\n",
        )
        return ApprovalDecision(approved=True, feedback="approved")

    res = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="patch",
            target="alpha",
            summary="patch alpha",
            old_text="Original alpha line.",
            new_text="Agent proposed line.",
            approval_fn=approve_after_external_edit,
        )
    )
    assert res.startswith("REJECTED [CONFLICT]")
    assert "User manual edit during popup!" in alpha_path.read_text(encoding="utf-8")


# 2. Concurrent dual proposals editing INDEX.md -> 1st commits, 2nd gets CONFLICT (zero lost rows)
def test_concurrent_dual_index_proposals_conflict(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
    sess1 = _unlock_session(cfg, corpus)
    sess2 = _unlock_session(cfg, corpus)

    gate_ready = asyncio.Event()
    release_second = asyncio.Event()

    async def sequenced_approve(payload: dict[str, object]) -> ApprovalDecision:
        if payload.get("target") == "doc_one":
            await gate_ready.wait()
            return ApprovalDecision(approved=True, feedback="first")
        gate_ready.set()
        await release_second.wait()
        return ApprovalDecision(approved=True, feedback="second")

    async def run_both() -> tuple[str, str]:
        t1 = asyncio.create_task(
            propose_and_commit(
                corpus=corpus,
                config=cfg,
                session=sess1,
                action="create",
                target="doc_one",
                summary="create doc_one",
                content="---\nname: doc_one\ndescription: first doc\ntype: reference\n---\nbody 1\n",
                index_domain="Projects",
                index_row="| [[doc_one]] | First doc | doc_one_kw |",
                approval_fn=sequenced_approve,
            )
        )
        t2 = asyncio.create_task(
            propose_and_commit(
                corpus=corpus,
                config=cfg,
                session=sess2,
                action="create",
                target="doc_two",
                summary="create doc_two",
                content="---\nname: doc_two\ndescription: second doc\ntype: reference\n---\nbody 2\n",
                index_domain="Projects",
                index_row="| [[doc_two]] | Second doc | doc_two_kw |",
                approval_fn=sequenced_approve,
            )
        )
        r1 = await t1
        release_second.set()
        r2 = await t2
        return r1, r2

    r1, r2 = asyncio.run(run_both())
    assert r1.startswith("APPROVED")
    assert r2.startswith("REJECTED [CONFLICT]")
    idx_text = cfg.paths.index_path.read_text(encoding="utf-8")
    assert "[[doc_one]]" in idx_text
    assert "[[doc_two]]" not in idx_text
    assert not (cfg.paths.memory_dir / "doc_two.md").exists()


# 3. Multi-file rollback when 2nd replacement fails + startup pending_commit recovery
def test_multifile_rollback_on_second_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_temp_vault(tmp_path)
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
    sess = _unlock_session(cfg, corpus)
    orig_index = cfg.paths.index_path.read_text(encoding="utf-8")

    real_replace = writer_mod._replace_file
    calls = {"n": 0}

    def fail_on_second(tmp_p: Path, dst_p: Path, **kwargs: object) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated disk error on INDEX.md")
        real_replace(tmp_p, dst_p, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(writer_mod, "_replace_file", fail_on_second)

    async def always_approve(_payload: dict[str, object]) -> ApprovalDecision:
        return ApprovalDecision(approved=True, feedback="ok")

    res = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="rollback_doc",
            summary="should rollback",
            content="---\nname: rollback_doc\ndescription: test rollback\ntype: reference\n---\nbody\n",
            index_domain="Projects",
            index_row="| [[rollback_doc]] | Rollback doc | rb_kw |",
            approval_fn=always_approve,
        )
    )
    assert res.startswith("ERROR [COMMIT_FAILED]")
    # Step 1 created file must be unlinked by rollback!
    assert not (cfg.paths.memory_dir / "rollback_doc.md").exists()
    assert cfg.paths.index_path.read_text(encoding="utf-8") == orig_index
    assert not (cfg.paths.cache_dir / "pending_commit.json").exists()

    # Also test startup crash recovery from a leftover v2 pending_commit.json
    import hashlib as _hl

    orphan = cfg.paths.memory_dir / "crashed_new.md"
    orphan.write_text("partial\n", encoding="utf-8", newline="\n")
    orphan_sha = _hl.sha256(orphan.read_bytes()).hexdigest()
    (cfg.paths.cache_dir / "pending_commit.json").write_text(
        json.dumps(
            {
                "schema_version": 2,
                "proposal_id": "prop_crash",
                "vault_roots": {
                    "memory_dir": str(cfg.paths.memory_dir.resolve()),
                    "index_root": str(cfg.paths.index_path.parent.resolve()),
                },
                "entries": [
                    {
                        "root_kind": "memory_dir",
                        "rel_path": "crashed_new.md",
                        "existed": False,
                        "pre_sha256": None,
                        "post_sha256": orphan_sha,
                        "pre_mode": None,
                        "pre_b64": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    status, recovered = recover_pending_commit(
        cfg.paths.cache_dir,
        memory_dir=cfg.paths.memory_dir.resolve(),
        index_root=cfg.paths.index_path.parent.resolve(),
    )
    assert status == "recovered" and recovered is not None
    assert not orphan.exists()
    assert not (cfg.paths.cache_dir / "pending_commit.json").exists()


# 4. Approval broker security: expired skip, strict bool, diff_sha256 binding, local_tk precedence
def test_approval_broker_security_and_local_tk_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = ApprovalBroker(max_pending=2)

    async def run_broker_checks() -> None:
        # Expired item is skipped by wait_next and reports APPROVAL_TIMEOUT
        task = asyncio.create_task(
            broker.request_via_broker(
                {"target": "x", "diff_sha256": "abc123"}, timeout_sec=0
            )
        )
        dec = await task
        assert dec.approved is False
        assert dec.reason_code == "APPROVAL_TIMEOUT"
        assert "超时" in dec.feedback
        # Next poll must NOT receive the expired item
        item = await broker.wait_next(timeout=0.05)
        assert item is None

        # Valid item exposes remaining_sec & check_pending, rejects non-bool and mismatched diff_sha256
        task2 = asyncio.create_task(
            broker.request_via_broker(
                {"target": "y", "diff_sha256": "good_sha"}, timeout_sec=5
            )
        )
        polled = await broker.wait_next(timeout=1.0)
        assert polled is not None
        assert float(polled["remaining_sec"]) > 0.0
        req_id = str(polled["req_id"])
        active_before, rem_before = broker.check_pending(req_id)
        assert active_before is True and rem_before > 0.0
        assert broker.resolve(req_id, "false", "bad type", diff_sha256="good_sha") is False  # type: ignore[arg-type]
        assert broker.resolve(req_id, True, "bad digest", diff_sha256="wrong_sha") is False
        assert broker.resolve(req_id, True, "legit", diff_sha256="good_sha") is True
        active_after, rem_after = broker.check_pending(req_id)
        assert active_after is False and rem_after == 0.0
        dec2 = await task2
        assert dec2.approved is True
        assert dec2.reason_code == "OK"
        assert dec2.feedback == "legit"

        # Cancelled waiter immediately flips check_pending -> (False, 0.0)
        task3 = asyncio.create_task(
            broker.request_via_broker(
                {"target": "z", "diff_sha256": "cancel_sha"}, timeout_sec=10
            )
        )
        polled3 = await broker.wait_next(timeout=1.0)
        assert polled3 is not None
        req_id3 = str(polled3["req_id"])
        assert broker.check_pending(req_id3)[0] is True
        task3.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task3
        assert broker.check_pending(req_id3) == (False, 0.0)

        # Readonly and disconnected remote_daemon return APPROVAL_UNAVAILABLE
        dec_ro = await request_windows_approval(
            cache_dir=tmp_path,
            payload={"target": "alpha"},
            broker=None,
            approval_mode="readonly",
        )
        assert dec_ro.approved is False
        assert dec_ro.reason_code == "APPROVAL_UNAVAILABLE"

        disconnected = ApprovalBroker()
        dec_off = await request_windows_approval(
            cache_dir=tmp_path,
            payload={"target": "alpha"},
            broker=disconnected,
            approval_mode="remote_daemon",
        )
        assert dec_off.approved is False
        assert dec_off.reason_code == "APPROVAL_UNAVAILABLE"

    asyncio.run(run_broker_checks())

    # local_tk MUST NOT be hijacked even if broker reports connected
    broker.mark_heartbeat()
    assert broker.is_agent_connected() is True
    local_called = {"yes": False}

    async def fake_local(_cache: Path, _payload: dict[str, object], _timeout: int = 280) -> ApprovalDecision:
        local_called["yes"] = True
        return ApprovalDecision(approved=False, feedback="local dialog invoked")

    import fact_mcp.approval as approval_mod

    monkeypatch.setattr(approval_mod, "_invoke_dialog_local_async", fake_local)
    dec_tk = asyncio.run(
        request_windows_approval(
            cache_dir=tmp_path,
            payload={"target": "alpha"},
            broker=broker,
            approval_mode="local_tk",
        )
    )
    assert local_called["yes"] is True
    assert dec_tk.feedback == "local dialog invoked"


# 5. Vector cache correctness: editing ONLY INDEX.md invalidates meta chunk vector (warm == cold)
class _DeterministicFakeEmbedder(ChunkEmbedder):
    def __init__(self, cache_dir: Path, vault_key: str) -> None:
        super().__init__(EmbeddingConfig(model_name="fake/test-embed"), cache_dir, vault_key=vault_key)
        self.embed_calls = 0

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        self.embed_calls += 1
        rows: list[np.ndarray] = []
        for t in texts:
            digest = hashlib.sha256(t.encode("utf-8")).digest()
            vec = np.frombuffer(digest[:16], dtype=np.uint8).astype(np.float32) + 1.0
            vec = vec / np.linalg.norm(vec)
            rows.append(vec)
        return np.vstack(rows) if rows else np.zeros((0, 16), dtype=np.float32)


def test_vector_cache_invalidates_on_index_only_edit_and_prunes_deleted(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    corpus1 = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)

    emb1 = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="v1")
    _, mat1 = emb1.build_or_load_chunk_index(corpus1.primary_docs)
    assert emb1.embed_calls == 1

    # Second load with no changes -> 0 embed calls (warm cache hit)
    emb2 = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="v1")
    _, mat2 = emb2.build_or_load_chunk_index(corpus1.primary_docs)
    assert emb2.embed_calls == 0
    assert np.allclose(mat1, mat2)

    # Edit ONLY INDEX.md triggers/topic for alpha (alpha.md bytes untouched!)
    idx_txt = cfg.paths.index_path.read_text(encoding="utf-8")
    cfg.paths.index_path.write_text(
        idx_txt.replace("alpha_kw,alpha_service", "brand_new_trigger,quantum_flux"),
        encoding="utf-8",
        newline="\n",
    )
    corpus2 = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)

    # Warm build must detect INDEX meta change and match a fresh cold build identically!
    emb_warm = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="v1")
    _, mat_warm = emb_warm.build_or_load_chunk_index(corpus2.primary_docs)
    assert emb_warm.embed_calls == 1

    emb_cold = _DeterministicFakeEmbedder(tmp_path / "cold_cache", vault_key="v1")
    _, mat_cold = emb_cold.build_or_load_chunk_index(corpus2.primary_docs)
    assert np.allclose(mat_warm, mat_cold)
    assert not np.allclose(mat1, mat_warm)


# 6A. Symlink containment (platform-gated when OS forbids unprivileged symlinks)
def test_symlink_containment(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    secret_outside = tmp_path / "outside_secret.md"
    secret_outside.write_text(
        "---\nname: secret\ndescription: top secret\ntype: reference\n---\nSECRET_TOKEN_XYZ\n",
        encoding="utf-8",
        newline="\n",
    )
    symlink_in_vault = cfg.paths.memory_dir / "linked_secret.md"
    try:
        os.symlink(secret_outside, symlink_in_vault)
    except (OSError, NotImplementedError):
        pytest.skip("Platform does not permit unprivileged symlinks")

    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    # External symlink must NOT be loaded into corpus or read or health-scanned
    assert "linked_secret" not in corpus.docs
    sess = _unlock_session(cfg, corpus)
    r_direct = read_memory(corpus, cfg, sess, "linked_secret")
    r_ci = read_memory(corpus, cfg, sess, "LINKED_SECRET")
    assert "SECRET_TOKEN_XYZ" not in r_direct
    assert "SECRET_TOKEN_XYZ" not in r_ci
    health = check_health(corpus, cfg)
    assert "linked_secret" not in health

    # P0-C: External INDEX.md symlink must be rejected on side-effect INDEX update (outside file untouched)
    outside_idx = tmp_path / "outside_index.md"
    orig_idx_text = cfg.paths.index_path.read_text(encoding="utf-8")
    outside_idx.write_text(orig_idx_text, encoding="utf-8", newline="\n")
    cfg.paths.index_path.unlink()
    os.symlink(outside_idx, cfg.paths.index_path)

    async def always_approve(_p: dict[str, object]) -> ApprovalDecision:
        return ApprovalDecision(approved=True, feedback="ok")

    res_idx_sym = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="sym_idx_doc",
            summary="should reject symlinked INDEX",
            content="---\nname: sym_idx_doc\ndescription: ok\ntype: reference\n---\nbody\n",
            index_domain="Projects",
            index_row="| [[sym_idx_doc]] | test | sym_kw |",
            approval_fn=always_approve,
        )
    )
    assert res_idx_sym.startswith("REJECTED [INDEX_CONTRACT]")
    assert outside_idx.read_text(encoding="utf-8") == orig_idx_text


# 6B. Non-symlink contracts (always runs on every OS, never skipped by symlink privileges)
def test_yaml_index_contracts_rules_and_english_i18n(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    corpus = Corpus.load(
        cfg.paths.directives_path,
        cfg.paths.index_path,
        cfg.paths.memory_dir,
        archive_suffixes=cfg.governance.archive_suffixes,
    )
    # English *-archive.md recognized as archive; English Behavioral Constraints extracted
    assert "beta-archive" in corpus.archive_docs
    assert "beta-archive" not in corpus.primary_docs
    beh = extract_behavior_constraints_section(
        corpus.index_text, headings=cfg.governance.behavior_section_headings
    )
    assert "Behavioral Constraints" in beh and "alpha" in beh

    sess = _unlock_session(cfg, corpus)

    # Duplicate YAML key rejected
    res_dup = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="dup_yaml",
            summary="dup key",
            content="---\nname: a\nname: b\ndescription: ok\n---\nbody\n",
        )
    )
    assert res_dup.startswith("REJECTED [STATIC_VALIDATION]")

    # Same-path INDEX + index_row rejected
    res_same = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="update",
            target="INDEX",
            summary="double edit",
            content=cfg.paths.index_path.read_text(encoding="utf-8") + "\n",
            index_domain="Projects",
            index_row="| [[alpha]] | dup | x |",
        )
    )
    assert res_same.startswith("REJECTED [INVALID_ACTION]")

    # Rules file modified mid-session invalidates rules_read_sha256 gate
    cfg.paths.writing_rules_path.write_text(
        cfg.paths.writing_rules_path.read_text(encoding="utf-8") + "\nNew rule.\n",
        encoding="utf-8",
        newline="\n",
    )
    res_stale_rules = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="after_rule_change",
            summary="test stale rules",
            content="---\nname: x\ndescription: y\n---\nbody\n",
        )
    )
    assert res_stale_rules.startswith("REJECTED [MEMORY_GATE]")

    # Fence-aware chunker ignores `## ` inside fenced code blocks
    chunks = chunk_document(
        "fence_doc",
        "",
        "",
        (),
        "desc",
        "Intro\n\n```markdown\n## Fake Heading Inside Code\nhello\n```\n\n## Real Heading\nworld\n",
    )
    headings = [c.heading for c in chunks]
    assert "Fake Heading Inside Code" not in headings
    assert "Real Heading" in headings


# 7. Real stdio & Streamable HTTP tools/call + Bearer auth + SESSION_EXPIRED + manual edit auto-refresh
def test_dual_transport_auth_session_expired_and_auto_refresh(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path, approval_mode="readonly", auth_tokens={"tok_opencode": "opencode", "tok_ro": "guest"})
    cfg_file = tmp_path / "test_cfg.toml"
    cfg_file.write_text(
        f'[paths]\n'
        f'directives_path = "{cfg.paths.directives_path.as_posix()}"\n'
        f'index_path = "{cfg.paths.index_path.as_posix()}"\n'
        f'memory_dir = "{cfg.paths.memory_dir.as_posix()}"\n'
        f'writing_rules_path = "{cfg.paths.writing_rules_path.as_posix()}"\n'
        f'cache_dir = "{cfg.paths.cache_dir.as_posix()}"\n'
        f'[governance]\napproval_mode = "readonly"\n'
        f'[clients]\ndefault = "readonly"\nopencode = "approvable_write"\n',
        encoding="utf-8",
        newline="\n",
    )

    # A. Real stdio transport tools/call with --client-id
    async def run_stdio() -> None:
        server_params = StdioServerParameters(
            command=sys.executable,
            args=[
                "-m",
                "fact_mcp.server",
                "--config",
                str(cfg_file),
                "--transport",
                "stdio",
                "--client-id",
                "opencode",
                "--no-embeddings",
            ],
        )
        async with stdio_client(server_params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                # Unknown session -> SESSION_EXPIRED with isError=True
                bad_sync = await session.call_tool(
                    "memory_sync",
                    {"session_id": "sess_nonexistent", "user_message": "alpha_kw"},
                )
                assert bad_sync.is_error is True
                assert bad_sync.structured_content is None
                assert "SESSION_EXPIRED" in bad_sync.content[0].text

                # Bootstrap (client_id overridden by trusted --client-id)
                b_res = await session.call_tool("memory_bootstrap", {"client_id": "spoofed"})
                assert b_res.is_error is False
                b_text = b_res.content[0].text
                assert "client_id: opencode" in b_text
                sid = [l.split(":", 1)[1].strip() for l in b_text.splitlines() if l.startswith("session_id:")][0]

                # Hit -> dedup (all_deduped reason) -> manual edit -> auto-refresh & re-inject!
                s1 = await session.call_tool("memory_sync", {"session_id": sid, "user_message": "check alpha_kw"})
                assert s1.is_error is False
                assert "alpha.md" in s1.content[0].text

                s2 = await session.call_tool("memory_sync", {"session_id": sid, "user_message": "again alpha_kw"})
                assert s2.is_error is False
                assert "NO_NEW_CONTEXT" in s2.content[0].text
                assert "reason=all_deduped" in s2.content[0].text

                # Modify alpha.md externally; wait >2s debounce or check health (which forces refresh)
                (cfg.paths.memory_dir / "alpha.md").write_text(
                    "---\nname: alpha\ndescription: Alpha updated\ntype: reference\n---\n"
                    "# Alpha\n\n## Overview\nExternally edited content v2.\n",
                    encoding="utf-8",
                    newline="\n",
                )
                await session.call_tool("memory_health", {})
                s3 = await session.call_tool("memory_sync", {"session_id": sid, "user_message": "check alpha_kw now"})
                assert "alpha.md" in s3.content[0].text
                assert "updated=true" in s3.content[0].text
                assert "Externally edited content v2." in s3.content[0].text

    anyio.run(run_stdio)

    # B. Incompatible stdio + remote_daemon fails fast at startup
    cfg_bad = tmp_path / "bad_stdio.toml"
    cfg_bad.write_text(
        cfg_file.read_text(encoding="utf-8").replace('approval_mode = "readonly"', 'approval_mode = "remote_daemon"'),
        encoding="utf-8",
        newline="\n",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "fact_mcp.server", "--config", str(cfg_bad), "--transport", "stdio", "--no-embeddings"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode != 0
    assert "remote_daemon" in proc.stderr

    # C. Streamable HTTP with Bearer token auth & cross-client session isolation
    cfg_auth_file = tmp_path / "auth_cfg.toml"
    cfg_auth_file.write_text(
        cfg_file.read_text(encoding="utf-8")
        + '\n[auth.tokens]\ntok_opencode = "opencode"\ntok_guest = "guest"\n',
        encoding="utf-8",
        newline="\n",
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])

    srv = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "fact_mcp.server",
            "--config",
            str(cfg_auth_file),
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-embeddings",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 15.0
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while time.monotonic() < deadline:
            try:
                with opener.open(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                time.sleep(0.15)

        async def run_http_auth() -> None:
            import httpx

            # Missing Bearer token -> UNAUTHORIZED (isError=True)
            async with streamable_http_client(f"http://127.0.0.1:{port}/mcp") as (rs, ws):
                async with ClientSession(rs, ws) as cs:
                    await cs.initialize()
                    unauth = await cs.call_tool("memory_bootstrap", {"client_id": "opencode"})
                    assert unauth.is_error is True
                    assert "UNAUTHORIZED" in unauth.content[0].text

            # Valid Bearer token for opencode -> gets session bound to opencode
            async with httpx.AsyncClient(headers={"Authorization": "Bearer tok_opencode"}) as hc1:
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=hc1) as (rs, ws):
                    async with ClientSession(rs, ws) as cs:
                        await cs.initialize()
                        b1 = await cs.call_tool("memory_bootstrap", {"client_id": "ignored_name"})
                        assert b1.is_error is False
                        assert "client_id: opencode" in b1.content[0].text
                        sid = [l.split(":", 1)[1].strip() for l in b1.content[0].text.splitlines() if l.startswith("session_id:")][0]

            # Guest token attempting to hijack opencode's session -> PERMISSION rejected!
            async with httpx.AsyncClient(headers={"Authorization": "Bearer tok_guest"}) as hc2:
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=hc2) as (rs, ws):
                    async with ClientSession(rs, ws) as cs:
                        await cs.initialize()
                        hijack = await cs.call_tool(
                            "memory_sync", {"session_id": sid, "user_message": "alpha_kw"}
                        )
                        assert hijack.is_error is True
                        assert "PERMISSION" in hijack.content[0].text

        anyio.run(run_http_auth)
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv.kill()


# 8. Typed approval error codes, Win32 desktop guard, and cancellable daemon UI supervision
def test_approval_error_codes_desktop_guard_and_cancel_supervision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import tempfile

    cfg = _make_temp_vault(tmp_path)
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
    sess = _unlock_session(cfg, corpus)

    async def _run_with_decision(dec: ApprovalDecision) -> str:
        async def _fn(_payload: dict[str, object]) -> ApprovalDecision:
            return dec

        return await propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="typed_err_doc",
            summary="check reason_code mapping",
            content="---\nname: typed_err_doc\ndescription: test\ntype: reference\n---\nbody\n",
            approval_fn=_fn,
        )

    out_denied = asyncio.run(
        _run_with_decision(ApprovalDecision(approved=False, feedback="user clicked reject", reason_code="USER_DENIED"))
    )
    assert out_denied.startswith("REJECTED [USER_DENIED]")
    assert _is_hard_error_text(out_denied) is False

    out_unavail = asyncio.run(
        _run_with_decision(ApprovalDecision(approved=False, feedback="daemon offline", reason_code="APPROVAL_UNAVAILABLE"))
    )
    assert out_unavail.startswith("ERROR [APPROVAL_UNAVAILABLE]")
    assert _is_hard_error_text(out_unavail) is True

    out_timeout = asyncio.run(
        _run_with_decision(ApprovalDecision(approved=False, feedback="timed out", reason_code="APPROVAL_TIMEOUT"))
    )
    assert out_timeout.startswith("ERROR [APPROVAL_TIMEOUT]")
    assert _is_hard_error_text(out_timeout) is True

    out_full = asyncio.run(
        _run_with_decision(ApprovalDecision(approved=False, feedback="queue full", reason_code="APPROVAL_QUEUE_FULL"))
    )
    assert out_full.startswith("ERROR [APPROVAL_QUEUE_FULL]")
    assert _is_hard_error_text(out_full) is True

    # Desktop name validation guard (distinguishes non-win32 from win32 probe failure!)
    monkeypatch.delenv("FACT_MCP_ALLOW_NON_DEFAULT_DESKTOP", raising=False)
    assert daemon_mod._check_desktop_name("Default", platform_name="win32")[0] is True
    assert daemon_mod._check_desktop_name("default", platform_name="win32")[0] is True
    assert daemon_mod._check_desktop_name(None, platform_name="linux")[0] is True
    ok_win_none, msg_win_none = daemon_mod._check_desktop_name(None, platform_name="win32")
    assert ok_win_none is False
    assert "APPROVAL_UNAVAILABLE" in msg_win_none
    ok_sandbox, msg_sandbox = daemon_mod._check_desktop_name("exebox-ABC123", platform_name="win32")
    assert ok_sandbox is False
    assert "exebox-ABC123" in msg_sandbox

    monkeypatch.setenv("FACT_MCP_ALLOW_NON_DEFAULT_DESKTOP", "1")
    assert daemon_mod._check_desktop_name("exebox-ABC123", platform_name="win32")[0] is True
    monkeypatch.delenv("FACT_MCP_ALLOW_NON_DEFAULT_DESKTOP", raising=False)

    # Cancellable UI supervision: server flips active=False -> daemon kills 30s sleeper in <4s
    state = {"pending_hits": 0, "respond_hits": 0}

    class _MockHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            if self.path == "/internal/approval/pending/req_cancel_1":
                state["pending_hits"] += 1
                active = state["pending_hits"] < 2
                body = json.dumps({"active": active, "remaining_sec": 50.0 if active else 0.0}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            if self.path == "/internal/approval/respond":
                state["respond_hits"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')
                return
            self.send_response(404)
            self.end_headers()

    sleeper = tmp_path / "sleeper_ui.py"
    sleeper.write_text("import time\ntime.sleep(30)\n", encoding="utf-8", newline="\n")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    srv_port = httpd.server_address[1]
    srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    srv_thread.start()
    try:
        monkeypatch.setattr(daemon_mod, "SERVER_BASE", f"http://127.0.0.1:{srv_port}")
        monkeypatch.setattr(daemon_mod, "UI_SCRIPT", sleeper)
        monkeypatch.setattr(daemon_mod, "POLL_CANCEL_INTERVAL_SEC", 0.2)
        monkeypatch.setenv("FACT_MCP_APPROVAL_TOKEN", "test_tok_1234567890")

        t0 = time.monotonic()
        daemon_mod._handle_request(
            "req_cancel_1",
            {"diff_sha256": "abc", "target": "typed_err_doc"},
            remaining_sec=60.0,
        )
        elapsed = time.monotonic() - t0
    finally:
        httpd.shutdown()
        httpd.server_close()

    assert elapsed < 4.0, f"Expected fast cancel termination, took {elapsed:.2f}s"
    assert state["pending_hits"] >= 2
    assert state["respond_hits"] == 0
    tmp_dir = Path(tempfile.gettempdir())
    assert not (tmp_dir / "fact_mcp_req_req_cancel_1.json").exists()
    assert not (tmp_dir / "fact_mcp_res_req_cancel_1.json").exists()


# 9. P2-1: BM25 meta-win aggregation (meta=10, body=[9,1] -> 11.35) & corpus-outlier independence
def test_p2_1_bm25_meta_win_aggregation_and_scale_stability() -> None:
    from fact_mcp.retriever import aggregate_bm25_doc_raw, normalize_bm25_score

    # Meta wins over body=[9,1]: must combine 10 + 0.15*9 = 11.35 (NOT buggy 10.15!)
    assert aggregate_bm25_doc_raw(10.0, [9.0, 1.0]) == pytest.approx(11.35, rel=1e-6)
    # Body wins over meta=4: must combine 9 + 0.15*4 = 9.60
    assert aggregate_bm25_doc_raw(4.0, [9.0, 1.0]) == pytest.approx(9.60, rel=1e-6)
    # Zero meta, single body
    assert aggregate_bm25_doc_raw(0.0, [7.0]) == pytest.approx(7.0, rel=1e-6)

    # Scale-invariant Hill normalization: depends ONLY on doc raw score, q_len, and corpus_chunks (never other docs' max)
    s1 = normalize_bm25_score(12.0, q_len=5, corpus_chunks=200)
    s2 = normalize_bm25_score(12.0, q_len=5, corpus_chunks=200)
    assert s1 == s2 and 0.0 < s1 < 1.0
    # Monotonic in raw score
    assert normalize_bm25_score(18.0, 5, 200) > normalize_bm25_score(10.0, 5, 200) > normalize_bm25_score(3.0, 5, 200)
    # Low raw noise stays well below 0.14 co-verify threshold
    assert normalize_bm25_score(2.5, q_len=6, corpus_chunks=1000) < 0.08


# 10. P2-2: Technical identifiers (camelCase/snake_case/C++/HTTP/2), mixed triggers, head+tail embed_query
def test_p2_2_tech_identifiers_mixed_triggers_and_head_tail_embed(tmp_path: Path) -> None:
    from fact_mcp.baseline import trigger_hits
    from fact_mcp.retriever import tokenize

    toks = tokenize("Fix getShardLeader and retry_budget_ms for C++ HTTP/2 .NET gateway")
    assert "shard" in toks and "leader" in toks
    assert "retry" in toks and "budget" in toks
    assert "c++" in toks and "http/2" in toks and ".net" in toks

    # Mixed CJK+ASCII trigger matches case-insensitively; symbol ASCII trigger matches cleanly
    assert trigger_hits("WSL网络", "排查 wsl网络 睡眠断网") is True
    assert trigger_hits("C++", "优化 C++ 网关内存碎片") is True
    assert trigger_hits("C++", "优化 c++ 网关内存碎片") is True
    assert trigger_hits("mod", "switch default model") is False

    # Head + tail quota in embed_query preserves opening intent AND trailing stacktrace beyond 256 chars
    captured: list[str] = []

    class _CaptureEmbedder(ChunkEmbedder):
        def embed_texts(self, texts: list[str], batch_size: int = 64) -> np.ndarray:
            captured.extend(texts)
            return np.ones((len(texts), 16), dtype=np.float32)

    emb = _CaptureEmbedder(EmbeddingConfig(query_prefix="Q: "), tmp_path)
    long_q = "HEAD_INTENT_MARKER " + ("noise_padding " * 30) + "TAIL_ERROR_CODE_XYZ99"
    assert len(long_q) > 300
    emb.embed_query(long_q)
    assert len(captured) == 1
    assert "HEAD_INTENT_MARKER" in captured[0]
    assert "TAIL_ERROR_CODE_XYZ99" in captured[0]
    assert len(captured[0]) <= len("Q: ") + 256


# 11. P2-3 & P2-4: Explicit gate_branch, pure_dense toggle, seed TTL expiry & short topic-switch guard
def test_p2_3_and_p2_4_gate_branch_seed_ttl_and_topic_switch(tmp_path: Path) -> None:
    from fact_mcp.retriever import AblationConfig

    cfg = _make_temp_vault(tmp_path)
    mem = cfg.paths.memory_dir
    (mem / "alpha_child.md").write_text(
        "---\nname: alpha_child\ndescription: Child details for alpha\ntype: reference\n---\n"
        "# Alpha Child\n\nDetailed secret knob for alpha.\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "alpha.md").write_text(
        "---\nname: alpha\ndescription: Alpha service overview\ntype: reference\n---\n"
        "# Alpha\n\nSee [[alpha_child]] for knobs.\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "gamma.md").write_text(
        "---\nname: gamma\ndescription: Unrelated gamma database\ntype: reference\n---\n"
        "# Gamma\n\nGamma specific SQL engine.\n",
        encoding="utf-8",
        newline="\n",
    )
    cfg.paths.index_path.write_text(
        "# Index\n\n## Behavioral Constraints\n\n| File | Topic | Triggers |\n|---|---|---|\n"
        "| ⚠️ [[alpha]] | Alpha service | alpha_kw |\n\n"
        "## Projects\n\n| File | Topic | Triggers |\n|---|---|---|\n"
        "| [[alpha_child]] | Alpha child | alpha_child_kw |\n"
        "| [[gamma]] | Gamma database | gamma_db_kw |\n",
        encoding="utf-8",
        newline="\n",
    )
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    ret = HybridRetriever(corpus, cfg, use_embeddings=False)
    sess = SessionState("s_ttl", "opencode", mode="precise")

    # Turn 0: strong trigger hit on alpha -> gate_branch == strong_trigger, seed alpha at turn 0
    r0 = ret.recall("check alpha_kw now", sess)
    assert any(s.doc_name == "alpha" and s.gate_branch == "strong_trigger" for s in r0.selected)
    assert ret._get_live_seeds(sess) == ["alpha"]

    # Topic switch on Turn 1: short query with strong unrelated trigger gamma_db_kw must NOT leak alpha_child
    r1 = ret.recall("查 gamma_db_kw", sess)
    names1 = [s.doc_name for s in r1.selected]
    assert "gamma" in names1
    assert "alpha_child" not in names1

    # Seed TTL expiry: after 3 silent unrelated turns (ttl=2), live seeds must expire to []
    for _ in range(3):
        ret.recall("unrelated math question 1 plus 1", sess)
    assert ret._get_live_seeds(sess) == []

    # When disable_seed_ttl=True (ablation), old seeds remain alive
    ret_no_ttl = HybridRetriever(
        corpus, cfg, use_embeddings=False, ablation=AblationConfig(disable_seed_ttl=True)
    )
    assert len(ret_no_ttl._get_live_seeds(sess)) >= 1


# 12. P2-5: Oversized doc (> char_budget) delivers matched evidence excerpt + outline within budget
def test_p2_5_oversized_doc_matched_excerpt_and_budget(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    mem = cfg.paths.memory_dir
    mega_body = (
        "---\nname: mega_manual\ndescription: Huge reference handbook\ntype: reference\n---\n\n"
        "# Mega Manual\n\n"
        + "## Section One: Filler\n" + ("Routine filler paragraph line.\n" * 350)
        + "\n## Section Two: SPIFFE mTLS Rotation\n"
        + "Always publish dual-root trust bundle old_root + new_root before rotating SPIFFE leaf SVIDs.\n"
        + ("Extra details about SPIRE workload socket renewal.\n" * 60)
        + "\n## Section Three: More Filler\n" + ("More routine filler text.\n" * 350)
    )
    (mem / "mega_manual.md").write_text(mega_body, encoding="utf-8", newline="\n")
    cfg.paths.index_path.write_text(
        cfg.paths.index_path.read_text(encoding="utf-8")
        + "| [[mega_manual]] | Huge manual | SPIFFE_MTLS_KW |\n",
        encoding="utf-8",
        newline="\n",
    )
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    assert corpus.primary_docs["mega_manual"].char_count > cfg.retrieval.precise.char_budget

    ret = HybridRetriever(corpus, cfg, use_embeddings=False)
    sess = SessionState("s_mega", "opencode", mode="precise")
    res = ret.recall("Check SPIFFE_MTLS_KW dual-root trust bundle rotation", sess)
    assert "mega_manual" in [s.doc_name for s in res.selected]
    assert "mega_manual" in res.oversized_doc_names
    assert res.injected_chars < cfg.retrieval.precise.char_budget
    scored = res.selected[0]
    assert "SPIFFE" in scored.best_chunk_heading or "SPIFFE" in scored.best_chunk_excerpt

    # Verify MCP server renders matched excerpt + tiered outline cleanly
    engine = FactSourceEngine(cfg, use_embeddings=False)
    mcp = create_mcp_server(engine)
    boot = asyncio.run(mcp.call_tool("memory_bootstrap", {"client_id": "opencode"}))
    sid = [l.split(":", 1)[1].strip() for l in boot.content[0].text.splitlines() if l.startswith("session_id:")][0]
    sync_out = asyncio.run(
        mcp.call_tool("memory_sync", {"session_id": sid, "user_message": "Check SPIFFE_MTLS_KW dual-root rotation"})
    )
    txt = sync_out.content[0].text
    assert "matched_excerpt+outline=true" in txt
    assert "命中证据节摘录" in txt
    assert "分层大纲" in txt
    assert len(txt) < cfg.retrieval.precise.char_budget


# 13. P2-6: Sparse BM25Okapi, pre-compiled trigger index, and vectorized dense parity vs naive references
def test_p2_6_sparse_bm25_trigger_and_vectorized_dense_parity(tmp_path: Path) -> None:
    from rank_bm25 import BM25Okapi
    from fact_mcp.baseline import trigger_hits
    from fact_mcp.retriever import _SparseBM25Okapi

    # A. _SparseBM25Okapi numerical parity vs rank_bm25.BM25Okapi (< 1e-6)
    docs_tok = [
        ["alpha", "service", "raft", "leader", "timeout"],
        ["beta", "cmake", "compiler", "broken", "windows"],
        ["gamma", "alpha", "cache", "redis", "singleflight"],
        ["delta", "raft", "leader", "raft", "fencing"],
        ["epsilon", "python", "sort", "algorithm"],
    ]
    ref_bm25 = BM25Okapi(docs_tok)
    fast_bm25 = _SparseBM25Okapi(docs_tok)
    for q in (["raft", "leader"], ["alpha", "raft", "raft"], ["nonexistent"], ["cmake", "broken"]):
        ref_scores = np.asarray(ref_bm25.get_scores(q), dtype=np.float64)
        fast_scores = fast_bm25.get_scores(q)
        assert np.allclose(ref_scores, fast_scores, atol=1e-6, rtol=1e-6)

    # B. Pre-compiled trigger index & vectorized dense parity vs reference loops
    cfg = _make_temp_vault(tmp_path)
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
    emb = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="parity")
    ret = HybridRetriever(corpus, cfg, use_embeddings=True, embedder=emb)

    q_str = "check alpha_kw and alpha_service"
    trig_scores, matched_map, _ = ret._score_triggers(q_str)
    for dname, doc in corpus.primary_docs.items():
        ref_hits = [t for t in doc.triggers if trigger_hits(t, q_str)]
        assert sorted(matched_map.get(dname, [])) == sorted(ref_hits)

    # Vectorized dense parity vs naive per-doc Python loop
    dense_scores, q_vec, _ = ret._score_dense(q_str)
    assert q_vec is not None and ret.chunk_vectors is not None
    sims = ret.chunk_vectors @ q_vec
    floor = cfg.embedding.cosine_floor
    ref_dense: dict[str, float] = {}
    for dname, idxs in ret.doc_chunk_indices.items():
        best = max(float(sims[i]) * (1.03 if ret.chunks[i].is_meta else 1.0) for i in idxs)
        if best > floor:
            ref_dense[dname] = min(1.0, (best - floor) / max(0.88 - floor, 0.1))
    assert set(dense_scores.keys()) == set(ref_dense.keys())
    for k in ref_dense:
        assert dense_scores[k] == pytest.approx(ref_dense[k], abs=1e-5)


# 14. v0.4.0 P0: Conditional recovery preserves 3rd manual edit, wrong vault / out-of-root rejected, rollback fail -> RECOVERY_REQUIRED, mode 0o600 preserved
def test_v040_p0_conditional_recovery_circuit_breaker_and_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64 as _b64
    import hashlib as _hl
    import stat as _stat

    cfg = _make_temp_vault(tmp_path)
    mem = cfg.paths.memory_dir
    idx_root = cfg.paths.index_path.parent.resolve()
    alpha_p = mem / "alpha.md"
    orig_bytes = alpha_p.read_bytes()
    orig_sha = _hl.sha256(orig_bytes).hexdigest()
    tx_post_bytes = b"---\nname: alpha\ndescription: v2\ntype: reference\n---\ninterrupted tx v2\n"
    tx_post_sha = _hl.sha256(tx_post_bytes).hexdigest()

    # A. User manually edited a 3rd version after crash -> recovery MUST preserve 3rd version & pause writes!
    user_v3 = "---\nname: alpha\ndescription: v3\ntype: reference\n---\nUSER_MANUAL_V3_MUST_SURVIVE\n"
    alpha_p.write_text(user_v3, encoding="utf-8", newline="\n")
    journal = cfg.paths.cache_dir / "pending_commit.json"
    journal.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "proposal_id": "prop_v3_conflict",
                "vault_roots": {
                    "memory_dir": str(mem.resolve()),
                    "index_root": str(idx_root),
                },
                "entries": [
                    {
                        "root_kind": "memory_dir",
                        "rel_path": "alpha.md",
                        "existed": True,
                        "pre_sha256": orig_sha,
                        "post_sha256": tx_post_sha,
                        "pre_mode": 0o600,
                        "pre_b64": _b64.b64encode(orig_bytes).decode("ascii"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    status, msg = recover_pending_commit(
        cfg.paths.cache_dir, memory_dir=mem.resolve(), index_root=idx_root
    )
    assert status == "recovery_required" and msg is not None
    assert "USER_MANUAL_V3_MUST_SURVIVE" in alpha_p.read_text(encoding="utf-8")
    assert journal.exists()

    # Subsequent writes are paused with ERROR [RECOVERY_REQUIRED] while journal remains unresolved
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    sess = _unlock_session(cfg, corpus)

    async def always_approve(_p: dict[str, object]) -> ApprovalDecision:
        return ApprovalDecision(approved=True, feedback="ok")

    blocked = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="blocked_by_recovery",
            summary="blocked",
            content="---\nname: blocked_by_recovery\ndescription: x\ntype: reference\n---\nbody\n",
            approval_fn=always_approve,
        )
    )
    assert blocked.startswith("ERROR [RECOVERY_REQUIRED]")

    # B. Wrong vault_roots in journal is refused without touching target
    journal.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "proposal_id": "prop_wrong_vault",
                "vault_roots": {
                    "memory_dir": str((tmp_path / "other_vault").resolve()),
                    "index_root": str(idx_root),
                },
                "entries": [
                    {
                        "root_kind": "memory_dir",
                        "rel_path": "alpha.md",
                        "existed": False,
                        "pre_sha256": None,
                        "post_sha256": _hl.sha256(alpha_p.read_bytes()).hexdigest(),
                        "pre_mode": None,
                        "pre_b64": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    st_wrong, _ = recover_pending_commit(
        cfg.paths.cache_dir, memory_dir=mem.resolve(), index_root=idx_root
    )
    assert st_wrong == "recovery_required"
    assert alpha_p.exists()
    journal.unlink()

    # C. Rollback failure preserves journal and reports ERROR [RECOVERY_REQUIRED] (never falsely claims rolled back!)
    real_replace = writer_mod._replace_file
    step = {"n": 0}

    def fail_second_replace(tmp_p: Path, dst_p: Path, **kwargs: object) -> None:
        step["n"] += 1
        if step["n"] == 2:
            raise OSError("disk full on INDEX")
        real_replace(tmp_p, dst_p, **kwargs)  # type: ignore[arg-type]

    def fail_restore(*_args: object, **_kwargs: object) -> list[str]:
        raise OSError("rollback I/O failure")

    monkeypatch.setattr(writer_mod, "_replace_file", fail_second_replace)
    monkeypatch.setattr(writer_mod, "_restore_from_journal_entries", fail_restore)

    res_rb_fail = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="rb_fail_doc",
            summary="simulate rollback failure",
            content="---\nname: rb_fail_doc\ndescription: x\ntype: reference\n---\nbody\n",
            index_domain="Projects",
            index_row="| [[rb_fail_doc]] | rb fail | rb_fail_kw |",
            approval_fn=always_approve,
        )
    )
    assert res_rb_fail.startswith("ERROR [RECOVERY_REQUIRED]")
    assert journal.exists()
    if os.name == "posix":
        assert _stat.S_IMODE(journal.stat().st_mode) == 0o600
    journal.unlink()
    (mem / "rb_fail_doc.md").unlink(missing_ok=True)
    monkeypatch.undo()

    # D. POSIX existing 0o600 note permission is preserved across update
    if os.name == "posix":
        os.chmod(alpha_p, 0o600)
        res_perm = asyncio.run(
            propose_and_commit(
                corpus=corpus,
                config=cfg,
                session=sess,
                action="patch",
                target="alpha",
                summary="preserve 0600 mode",
                old_text="USER_MANUAL_V3_MUST_SURVIVE",
                new_text="PRESERVED_MODE_600",
                approval_fn=always_approve,
            )
        )
        assert res_perm.startswith("APPROVED")
        assert _stat.S_IMODE(alpha_p.stat().st_mode) == 0o600


# 15. v0.4.0 P1: Internal HTTP 401/403 negative auth, HTTP anon write downgrade, mid-approval rule change, local_tk cancel
def test_v040_p1_internal_http_auth_anon_write_downgrade_rules_recheck_and_local_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.testclient import TestClient
    from fact_mcp.server import build_http_app

    cfg = _make_temp_vault(tmp_path, approval_mode="remote_daemon")
    cfg.governance.approval_token = "tok_internal_secret_999"
    engine = FactSourceEngine(cfg, use_embeddings=False, transport="streamable-http")
    mcp = create_mcp_server(engine)
    app = build_http_app(engine, mcp, host="127.0.0.1")

    # A. Internal approval HTTP routes: bad token -> 401, Origin -> 403, bad Host -> 403, valid -> 200
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/internal/approval/status").status_code == 401
        assert client.get(
            "/internal/approval/status", headers={"X-Approval-Token": "wrong"}
        ).status_code == 401
        assert client.get(
            "/internal/approval/status",
            headers={"X-Approval-Token": "tok_internal_secret_999", "Origin": "https://evil.example"},
        ).status_code == 403
        assert client.get(
            "/internal/approval/status",
            headers={"X-Approval-Token": "tok_internal_secret_999", "Host": "evil.example"},
        ).status_code == 403
        ok_resp = client.get(
            "/internal/approval/status",
            headers={"X-Approval-Token": "tok_internal_secret_999"},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["pending"] == 0

        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json()["recovery_required"] is False

    # B. Unauthenticated HTTP caller self-reporting client_id="opencode" MUST be downgraded to readonly on memory_propose
    boot = asyncio.run(mcp.call_tool("memory_bootstrap", {"client_id": "opencode"}))
    sid = [l.split(":", 1)[1].strip() for l in boot.content[0].text.splitlines() if l.startswith("session_id:")][0]
    asyncio.run(mcp.call_tool("memory_read", {"session_id": sid, "target": "memory-writing-rules"}))
    prop_anon = asyncio.run(
        mcp.call_tool(
            "memory_propose",
            {
                "session_id": sid,
                "action": "create",
                "target": "anon_should_fail",
                "summary": "should fail",
                "content": "---\nname: anon_should_fail\ndescription: x\ntype: reference\n---\nbody\n",
            },
        )
    )
    assert prop_anon.is_error is True
    assert "REJECTED [PERMISSION]" in prop_anon.content[0].text

    # C. Rules file modified WHILE waiting for approval -> aborted BEFORE commit under lock
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir)
    sess = _unlock_session(cfg, corpus)

    async def approve_after_rule_change(_p: dict[str, object]) -> ApprovalDecision:
        cfg.paths.writing_rules_path.write_text(
            cfg.paths.writing_rules_path.read_text(encoding="utf-8") + "\nRule updated mid-approval.\n",
            encoding="utf-8",
            newline="\n",
        )
        return ApprovalDecision(approved=True, feedback="ok")

    res_rule_race = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="rule_race_doc",
            summary="rule changes mid approval",
            content="---\nname: rule_race_doc\ndescription: x\ntype: reference\n---\nbody\n",
            approval_fn=approve_after_rule_change,
        )
    )
    assert res_rule_race.startswith("REJECTED [MEMORY_GATE]")
    assert not (cfg.paths.memory_dir / "rule_race_doc.md").exists()

    # D. local_tk async cancellation terminates child subprocess promptly
    import fact_mcp.approval as approval_mod

    sleeper = tmp_path / "local_tk_sleeper.py"
    sleeper.write_text("import time\ntime.sleep(30)\n", encoding="utf-8", newline="\n")
    monkeypatch.setattr(approval_mod, "UI_SCRIPT", sleeper)
    monkeypatch.setattr(approval_mod, "_resolve_local_python", lambda: sys.executable)

    async def _run_and_cancel() -> float:
        t0 = time.monotonic()
        task = asyncio.create_task(
            approval_mod.request_windows_approval(
                cache_dir=cfg.paths.cache_dir,
                payload={"proposal_id": "prop_cancel_local", "diff_sha256": "abc"},
                approval_mode="local_tk",
                timeout_sec=30,
            )
        )
        await asyncio.sleep(0.35)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return time.monotonic() - t0

    elapsed = asyncio.run(_run_and_cancel())
    assert elapsed < 3.5


# 16. v0.4.0 P1/P2: Cache deleted-doc cleanup + concurrent publishers, dense rescue toggle, full graph ablation, reseed direct score & BM25 scale
def test_v040_cache_gc_dense_rescue_graph_ablation_reseed_and_bm25_scale(tmp_path: Path) -> None:
    from fact_mcp.retriever import AblationConfig

    cfg = _make_temp_vault(tmp_path)
    mem = cfg.paths.memory_dir
    (mem / "extra_del.md").write_text(
        "---\nname: extra_del\ndescription: Temporary doc to delete\ntype: reference\n---\n# Temp\n",
        encoding="utf-8",
        newline="\n",
    )
    cfg.paths.index_path.write_text(
        cfg.paths.index_path.read_text(encoding="utf-8") + "| [[extra_del]] | Temp | temp_del_kw |\n",
        encoding="utf-8",
        newline="\n",
    )
    corpus1 = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    emb1 = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="v040_gc")
    _ = HybridRetriever(corpus1, cfg, use_embeddings=True, embedder=emb1)
    man1 = json.loads(emb1._manifest_path().read_text(encoding="utf-8"))
    assert "extra_del" in man1["docs"]
    assert "model_revision" in man1

    # Delete doc -> cache republishes without deleted doc
    (mem / "extra_del.md").unlink()
    corpus2 = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    emb2 = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="v040_gc")
    _ = HybridRetriever(corpus2, cfg, use_embeddings=True, embedder=emb2)
    man2 = json.loads(emb2._manifest_path().read_text(encoding="utf-8"))
    assert "extra_del" not in man2["docs"]

    # Concurrent multi-publisher publish leaves a readable manifest & valid NPZ
    def _pub_worker(i: int) -> None:
        e = _DeterministicFakeEmbedder(cfg.paths.cache_dir, vault_key="v040_gc")
        e._atomic_publish_cache(
            man2["docs"],
            {k: np.ones((v["chunk_count"], 16), dtype=np.float32) for k, v in man2["docs"].items()},
            16,
        )

    threads = [threading.Thread(target=_pub_worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    final_man = json.loads(emb2._manifest_path().read_text(encoding="utf-8"))
    final_vec = cfg.paths.cache_dir / final_man["vectors_file"]
    assert final_vec.exists()
    with np.load(final_vec) as npz:
        assert set(npz.files) == set(man2["docs"].keys())

    # Controlled dense embedder for testing pure_dense_rescue toggle & full graph ablation
    class _TargetedDenseEmbedder(ChunkEmbedder):
        def __init__(self, cache_dir: Path) -> None:
            super().__init__(EmbeddingConfig(cosine_floor=0.58), cache_dir, vault_key="targeted_dense")

        def embed_texts(self, texts: list[str], batch_size: int = 64) -> np.ndarray:
            out = np.zeros((len(texts), 4), dtype=np.float32)
            for idx, txt in enumerate(texts):
                if "ALPHA_PURE_SEMANTIC_DOC" in txt or "pure semantic query" in txt:
                    out[idx] = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
                else:
                    out[idx] = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
            return out

    (mem / "alpha.md").write_text(
        "---\nname: alpha\ndescription: ALPHA_PURE_SEMANTIC_DOC\ntype: reference\n---\n"
        "# Alpha\n\nSee [[alpha_child]].\n",
        encoding="utf-8",
        newline="\n",
    )
    (mem / "alpha_child.md").write_text(
        "---\nname: alpha_child\ndescription: Child note\ntype: reference\n---\n"
        "# Child\n\nDedicated knob detail_knob_xyz.\n",
        encoding="utf-8",
        newline="\n",
    )
    cfg.paths.index_path.write_text(
        "# Index\n\n## Behavioral Constraints\n\n| File | Topic | Triggers |\n|---|---|---|\n"
        "| ⚠️ [[alpha]] | Alpha | alpha_only_trig |\n"
        "| [[alpha_child]] | Child | child_only_trig |\n",
        encoding="utf-8",
        newline="\n",
    )
    corpus_d = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    emb_d = _TargetedDenseEmbedder(cfg.paths.cache_dir)

    # Pure dense rescue ON -> rescues alpha via zero_trig_pure_dense_rescue
    ret_on = HybridRetriever(corpus_d, cfg, use_embeddings=True, embedder=emb_d)
    r_on = ret_on.recall("pure semantic query", SessionState("sd1", "opencode"))
    assert any(s.doc_name == "alpha" and s.gate_branch == "zero_trig_pure_dense_rescue" for s in r_on.selected)
    assert "matmul_ms" in ret_on.last_dense_timing_ms

    # Pure dense rescue OFF -> alpha is NOT rescued (falls into zero_trig_penalized)
    ret_off = HybridRetriever(
        corpus_d,
        cfg,
        use_embeddings=True,
        embedder=emb_d,
        ablation=AblationConfig(disable_pure_dense_rescue=True),
    )
    r_off = ret_off.recall("pure semantic query", SessionState("sd2", "opencode"))
    assert "alpha" not in [s.doc_name for s in r_off.selected]

    # disable_graph=True cuts prev_seed_neighbors too (no zero_trig_graph_followup)
    ret_no_graph = HybridRetriever(
        corpus_d, cfg, use_embeddings=True, embedder=emb_d, ablation=AblationConfig(disable_graph=True)
    )
    sess_g = SessionState("sg", "opencode")
    ret_no_graph.recall("check alpha_only_trig", sess_g)
    r_follow = ret_no_graph.recall("detail_knob_xyz?", sess_g)
    assert not any(s.gate_branch == "zero_trig_graph_followup" for s in r_follow.selected)

    # BM25 corpus-expansion scale stability: adding 80 unrelated docs preserves target doc recall & rank #1
    for i in range(80):
        (mem / f"filler_{i:02d}.md").write_text(
            f"---\nname: filler_{i:02d}\ndescription: Unrelated filler {i}\ntype: reference\n---\n"
            f"# Filler {i}\n\nRoutine notes about gardening and cooking item {i}.\n",
            encoding="utf-8",
            newline="\n",
        )
    corpus_big = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    ret_big = HybridRetriever(corpus_big, cfg, use_embeddings=False)
    r_big = ret_big.recall("detail_knob_xyz", SessionState("sbig", "opencode"))
    assert r_big.debug_top_candidates[0].doc_name == "alpha_child"
    assert r_big.debug_top_candidates[0].bm25_score >= 0.45


# 17. v0.4.0 P2: Unified hard budget under 200 headings + 2 oversized docs, true O(N) backticks, benchmark dual timely recall & empty split fail-fast
def test_v040_unified_hard_budget_linear_backticks_and_benchmark_scorer(tmp_path: Path) -> None:
    from fact_mcp.parser import strip_inline_code_spans

    # A. True O(N) strip_inline_code_spans on pathological unmatched backticks
    t0 = time.perf_counter()
    pathological = ("`a ``b ```c ````d " * 4000) + "[[real-link]]"
    stripped = strip_inline_code_spans(pathological)
    assert (time.perf_counter() - t0) < 0.5
    assert "[[real-link]]" in stripped
    assert "[[hidden]]" not in strip_inline_code_spans("ok `[[hidden]]` and ``[[hidden2]]`` visible")

    # B. Hard wire-rendered budget under 200 headings + 2 oversized docs + small budget (2400 chars)
    cfg = _make_temp_vault(tmp_path)
    cfg.retrieval.precise.char_budget = 2400
    mem = cfg.paths.memory_dir
    for name, kw in (("mega_a", "MEGA_A_KW"), ("mega_b", "MEGA_B_KW")):
        secs = [f"## Section {i:03d}: Heading {kw}\nDetails for {kw} item {i}.\n" for i in range(200)]
        (mem / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Massive doc {name}\ntype: reference\n---\n# {name}\n\n"
            + "\n".join(secs),
            encoding="utf-8",
            newline="\n",
        )
    cfg.paths.index_path.write_text(
        cfg.paths.index_path.read_text(encoding="utf-8")
        + "| [[mega_a]] | Mega A | MEGA_A_KW |\n"
        + "| [[mega_b]] | Mega B | MEGA_B_KW |\n",
        encoding="utf-8",
        newline="\n",
    )
    corpus = Corpus.load(cfg.paths.directives_path, cfg.paths.index_path, mem)
    ret = HybridRetriever(corpus, cfg, use_embeddings=False)
    res = ret.recall("Check MEGA_A_KW and MEGA_B_KW together", SessionState("sb", "opencode"))
    assert len(res.selected) >= 1
    wire_text = "\n\n".join(res.rendered_blocks)
    assert len(wire_text) == res.injected_chars
    assert res.injected_chars <= cfg.retrieval.precise.char_budget

    # C. Benchmark scorer distinguishes strict_window_timely_recall vs by_deadline_recall on early delivery (pub_test_12 pattern)
    bench_script = Path(__file__).resolve().parent.parent / "benchmarks" / "run_benchmark.py"
    if bench_script.exists():
        import importlib.util

        spec = importlib.util.spec_from_file_location("run_benchmark_mod", bench_script)
        assert spec and spec.loader
        bm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bm)

        case = {
            "id": "early_case",
            "bucket": "multi_turn_graph",
            "turns": ["turn 0", "turn 1"],
            "turn_essential": [
                {"doc": "d0", "first_needed_turn": 0, "latest_useful_turn": 0},
                {"doc": "d1", "first_needed_turn": 1, "latest_useful_turn": 1},
            ],
            "turn_acceptable": [{"d1"}, set()],
            "strict_zero_rel_turns": [False, False],
        }
        # d1 injected early on turn 0 (acceptable on turn 0, essential on turn 1)
        turn_outs = [
            {"docs": ["d0", "d1"], "doc_chars": {"d0": 100, "d1": 100}, "delivered_chars": 200, "latency_ms": 1.0, "branches": {}},
            {"docs": [], "doc_chars": {}, "delivered_chars": 0, "latency_ms": 1.0, "branches": {}},
        ]
        rec = bm._evaluate_session_records(case, turn_outs)
        assert rec["ess_by_deadline_hit"] == 2
        assert rec["ess_strict_window_hit"] == 1
        assert len(rec["early_deliveries"]) == 1


# 18. v0.5.0 Batch 6: Stage-2 JSONL EvalTraceSink privacy/drop reasons, stateless search, and 12-task Pilot harness audit
def test_v050_eval_trace_sink_stateless_search_and_pilot_harness(tmp_path: Path) -> None:
    cfg = _make_temp_vault(tmp_path)
    trace_file = tmp_path / "eval_trace.jsonl"
    cfg.governance.eval_trace_path = trace_file

    engine = FactSourceEngine(cfg, use_embeddings=False)
    mcp = create_mcp_server(engine)
    boot = asyncio.run(mcp.call_tool("memory_bootstrap", {"client_id": "opencode"}))
    sid = [l.split(":", 1)[1].strip() for l in boot.content[0].text.splitlines() if l.startswith("session_id:")][0]

    secret_msg = "check alpha_kw SECRET_USER_PHRASE_DO_NOT_LOG"
    s1 = asyncio.run(mcp.call_tool("memory_sync", {"session_id": sid, "user_message": secret_msg}))
    assert "alpha.md" in s1.content[0].text
    s2 = asyncio.run(mcp.call_tool("memory_sync", {"session_id": sid, "user_message": secret_msg}))
    assert "NO_NEW_CONTEXT" in s2.content[0].text
    asyncio.run(mcp.call_tool("memory_read", {"session_id": sid, "target": "alpha"}))

    assert trace_file.exists()
    raw_trace = trace_file.read_text(encoding="utf-8")
    # Privacy invariant: raw user query text and private note body must NEVER appear in JSONL trace
    assert "SECRET_USER_PHRASE_DO_NOT_LOG" not in raw_trace
    assert "Original alpha line" not in raw_trace

    events = [json.loads(line) for line in raw_trace.splitlines() if line.strip()]
    assert len(events) == 3
    assert events[0]["event_type"] == "memory_sync" and events[0]["injected_count"] == 1
    assert events[1]["event_type"] == "memory_sync" and events[1]["silence_reason"] == "all_deduped"
    assert any(d["drop_reason"] == "all_deduped_same_version" for d in events[1]["dropped_candidates"])
    assert events[2]["event_type"] == "memory_read" and events[2]["target"] == "alpha"

    # Shared-backend stateless search does not mutate or depend on session dedup
    r_stateless = engine.retriever.search_stateless("check alpha_kw")
    assert any(s.doc_name == "alpha" for s in r_stateless.selected)

    # 12-task executable Pilot harness + deterministic graders self-audit (no embeddings for fast unit run)
    pilot_script = Path(__file__).resolve().parent.parent / "benchmarks" / "pilot" / "run_pilot.py"
    if pilot_script.exists():
        import importlib.util

        spec = importlib.util.spec_from_file_location("run_pilot_mod", pilot_script)
        assert spec and spec.loader
        pm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pm)

        tasks = json.loads((pilot_script.parent / "tasks.json").read_text(encoding="utf-8"))["tasks"]
        assert len(tasks) == 12
        out_rows = []
        for cond in ("C1_no_memory", "C3_code_push", "C4_oracle_evidence"):
            tr = tmp_path / f"pilot_{cond}.jsonl"
            for t in tasks:
                out_rows.append(
                    pm.run_single_task_condition(
                        t,
                        cond,
                        mode="dry-run-retrieval-audit",
                        trace_path=tr,
                        run_id="pytest_audit",
                        shared_cache_dir=tmp_path / "pcache",
                        use_embeddings=False,
                    )
                )
        summary = {s["condition"]: s for s in pm.summarize_pilot(out_rows)}
        # Oracle passes 12/12; No-Memory passes ONLY the 3 pure-coding tasks (pilot_04 topic-switch + pilot_09/10 zero-fact)
        assert summary["C4_oracle_evidence"]["pass_frac"] == "12/12"
        assert summary["C1_no_memory"]["pass_frac"] == "3/12"
        assert summary["C3_code_push"]["avg_repeat_chars"] == 0
        assert summary["C3_code_push"]["pre_action_fact_recall"] >= 80.0
