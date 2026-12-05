from __future__ import annotations

import asyncio
from pathlib import Path

from fact_mcp.baseline import IndexHitBaseline, trigger_hits
from fact_mcp.config import load_config
from fact_mcp.inspector import check_health, read_memory
from fact_mcp.parser import Corpus, extract_bare_wikilinks, parse_index_markdown
from fact_mcp.retriever import HybridRetriever, SessionState
from fact_mcp.server import FactSourceEngine, create_mcp_server
from fact_mcp.session import SessionManager, build_bootstrap_payload
from fact_mcp.writer import propose_and_commit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_CFG = PROJECT_ROOT / "config.example.toml"


def test_trigger_hits_cjk_and_ascii_word_boundary() -> None:
    assert trigger_hits("代理排查", "请帮我做一下本地代理排查") is True
    assert trigger_hits("代理排查", "今天天气不错") is False
    assert trigger_hits("mod", "check index-hit mod behavior") is True
    assert trigger_hits("mod", "switch default model config") is False
    assert trigger_hits("8795", "port 8795 is busy") is True
    assert trigger_hits("8795", "order 87950 is not a port") is False


def test_extract_bare_wikilinks_filters_false_positives() -> None:
    sample = """
Normal links [[local-dev-env]] and [[api-gateway-notes|gateway]].
Inline code `[[fake-inline]]` and double backticks ``[[fake-double]]`` must be ignored.
Placeholders [[文件名]] and [[一级/二级...]] must be ignored.

```markdown
Fenced code [[fake-fenced]] must be ignored.
```

Duplicate [[local-dev-env]] and section link [[project-alpha#Architecture]].
"""
    links = extract_bare_wikilinks(sample)
    assert links == ["local-dev-env", "api-gateway-notes", "project-alpha"]


def test_starter_vault_corpus_and_health() -> None:
    cfg = load_config(EXAMPLE_CFG)
    corpus = Corpus.load(
        cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir
    )
    assert len(corpus.primary_docs) >= 4
    assert "project-alpha-归档" in corpus.archive_docs
    assert corpus.archive_docs["project-alpha-归档"].char_count > 8000
    assert "memory-writing-rules" in corpus.docs
    assert corpus.docs["memory-writing-rules"].is_rule_file is True

    rows = parse_index_markdown(corpus.index_text)
    assert len(rows) >= 4
    assert any(r.name == "style-redline-example" and r.must for r in rows)

    health = check_health(corpus, cfg)
    assert "首列反引号/格式违规：0 处" in health
    assert "发现死链：0 条" in health
    assert "潜在孤儿主文件（既未进 INDEX 也无父指针）：0 篇" in health


def test_bootstrap_payload_uses_directives_and_constraints() -> None:
    cfg = load_config(EXAMPLE_CFG)
    corpus = Corpus.load(
        cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir
    )
    payload = build_bootstrap_payload(
        corpus, client_id="opencode", bootstrap_note="Custom team note."
    )
    assert "opencode" in payload
    assert "Evidence -> Plan -> Approve -> Execute" in payload
    assert "style-redline-example" in payload
    assert "Custom team note." in payload


def test_hybrid_recall_dedup_compact_and_baseline() -> None:
    cfg = load_config(EXAMPLE_CFG)
    corpus = Corpus.load(
        cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir
    )
    baseline = IndexHitBaseline(corpus.index_rows, set(corpus.primary_docs))
    covered: set[str] = set()
    first = baseline.match_turn("Local service fails with ECONNREFUSED on localhost", covered)
    assert any(m.name == "local-dev-env" for m in first)
    second = baseline.match_turn("Still ECONNREFUSED", covered)
    assert not any(m.name == "local-dev-env" for m in second)

    retriever = HybridRetriever(corpus, cfg, use_embeddings=False)
    mgr = SessionManager(corpus)
    sess, _ = mgr.create_session("opencode", mode="precise")

    r1 = retriever.recall("Local HTTP client fails with ECONNREFUSED", sess)
    assert "local-dev-env" in [s.doc_name for s in r1.selected]
    assert r1.write_rules_reminder is False

    r2 = retriever.recall("Still getting ECONNREFUSED", sess)
    assert "local-dev-env" not in [s.doc_name for s in r2.selected]

    assert mgr.reset_session(sess.session_id) is True
    r3 = retriever.recall("Please remember this ECONNREFUSED proxy fix", sess)
    assert "local-dev-env" in [s.doc_name for s in r3.selected]
    assert r3.write_rules_reminder is True


def test_read_memory_archive_outline_section_and_traversal_guard() -> None:
    cfg = load_config(EXAMPLE_CFG)
    corpus = Corpus.load(
        cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir
    )
    sess = SessionState(session_id="test_read", client_id="opencode", rules_read=True)

    # Path traversal must be rejected
    bad1 = read_memory(corpus, cfg, sess, "../../../etc/passwd")
    bad2 = read_memory(corpus, cfg, sess, "../DIRECTIVES")
    assert "非法路径越界访问被拒绝" in bad1
    assert "非法路径越界访问被拒绝" in bad2

    # >8K archive returns tiered outline when no section is provided
    outline = read_memory(corpus, cfg, sess, "project-alpha-归档")
    assert "分层大纲" in outline
    assert "阶段一" in outline

    # Section lookup strips leading `#` prefixes cleanly
    sec_hash = read_memory(corpus, cfg, sess, "project-alpha-归档", section="## 阶段一")
    sec_plain = read_memory(corpus, cfg, sess, "project-alpha-归档", section="阶段一")
    assert "未找到包含" not in sec_hash
    assert sec_hash.split("\n\n", 1)[1] == sec_plain.split("\n\n", 1)[1]


def test_write_gate_static_validation_and_readonly_approval_mode() -> None:
    cfg = load_config(EXAMPLE_CFG)
    # Secure default: example config ships strictly readonly
    assert cfg.clients == {"default": "readonly"}
    cfg.clients["opencode"] = "approvable_write"
    cfg.governance.approval_mode = "readonly"
    corpus = Corpus.load(
        cfg.paths.directives_path, cfg.paths.index_path, cfg.paths.memory_dir
    )
    sess = SessionState(session_id="test_write", client_id="opencode")

    # 1. Blocked by memory-writing-rules gate before reading rules
    res_gate = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="_tmp_should_not_write",
            summary="gate test",
            content="---\nname: tmp\ndescription: ok\ntype: reference\n---\nbody\n",
        )
    )
    assert res_gate.startswith("REJECTED [MEMORY_GATE]")

    # Unlock write gate via full read of memory-writing-rules
    read_memory(corpus, cfg, sess, "memory-writing-rules")
    assert sess.rules_read is True

    # 2. Blocked by static YAML reserved-char validation
    res_yaml = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="_tmp_should_not_write",
            summary="yaml test",
            content="---\nname: tmp\ndescription: **bad**\ntype: reference\n---\nbody\n",
        )
    )
    assert res_yaml.startswith("REJECTED [STATIC_VALIDATION]")

    # 3. Blocked cleanly by governance.approval_mode = "readonly" (plus soft warning echo)
    res_ro = asyncio.run(
        propose_and_commit(
            corpus=corpus,
            config=cfg,
            session=sess,
            action="create",
            target="_tmp_should_not_write",
            summary="readonly mode test",
            content="---\nname: tmp\ndescription: valid desc\ntype: reference\n---\n目前已完成部署\n",
        )
    )
    assert res_ro.startswith("ERROR [APPROVAL_UNAVAILABLE]")
    assert "readonly" in res_ro
    assert "写前体检提醒" in res_ro
    assert not (cfg.paths.memory_dir / "_tmp_should_not_write.md").exists()


def test_mcp_server_registers_five_tools() -> None:
    cfg = load_config(EXAMPLE_CFG)
    engine = FactSourceEngine(cfg, use_embeddings=False)
    mcp = create_mcp_server(engine)
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == {
        "memory_bootstrap",
        "memory_sync",
        "memory_read",
        "memory_propose",
        "memory_health",
    }
    boot = asyncio.run(mcp.call_tool("memory_bootstrap", {"client_id": "opencode"}))
    assert boot.is_error is False
    assert boot.structured_content is None
    bad_sync = asyncio.run(
        mcp.call_tool("memory_sync", {"session_id": "sess_missing", "user_message": "hello"})
    )
    assert bad_sync.is_error is True
    assert "SESSION_EXPIRED" in bad_sync.content[0].text
