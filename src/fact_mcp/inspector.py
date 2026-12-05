from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fact_mcp.config import AppConfig
from fact_mcp.fs_guard import (
    PathBoundaryError,
    is_archive_name,
    resolve_contained_path,
    safe_iter_markdown,
    safe_read_text,
)
from fact_mcp.parser import (
    Corpus,
    INDEX_ROW_RE,
    extract_bare_wikilinks,
    split_frontmatter,
)
from fact_mcp.renderer import (
    HEADING_RE,
    extract_sections as _extract_sections,
    render_tiered_outline,
)
from fact_mcp.retriever import SessionState

BACKTICK_INDEX_ROW_RE = re.compile(r"^\|\s*(?:⚠️\s*)?`\[\[[^\]]+\]\]`")
TABLE_SEP_RE = re.compile(r"^\|\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?$")


def normalize_target(raw_target: str) -> tuple[str, str | None]:
    """Normalize [[target#sec|alias]], ~/.claude/memory/foo.md, or bare foo."""
    s = raw_target.strip()
    if s.startswith("[[") and s.endswith("]]"):
        s = s[2:-2].strip()
    if "|" in s:
        s = s.split("|", 1)[0].strip()
    inline_sec: str | None = None
    if "#" in s:
        s, sec = s.split("#", 1)
        s = s.strip()
        inline_sec = sec.strip() or None

    for prefix in ("~/.claude/memory/", ".claude/memory/", "memory/"):
        idx = s.find(prefix)
        if idx != -1:
            s = s[idx + len(prefix) :]
            break
    if s.endswith(".md"):
        s = s[:-3]
    return s.strip("/"), inline_sec


def read_memory(
    corpus: Corpus,
    config: AppConfig,
    session: SessionState,
    target: str,
    section: str | None = None,
) -> str:
    """Resolve and read a memory pointer with tiered expansion (R3) & gate tracking (R4)."""
    clean_target, inline_sec = normalize_target(target)
    eff_section = section if section is not None else inline_sec
    if not clean_target:
        return "ERROR [INVALID_TARGET]: target 不能为空。"

    memory_dir = config.paths.memory_dir.resolve()
    try:
        candidate = resolve_contained_path(
            memory_dir, memory_dir / f"{clean_target}.md", allow_missing=True
        )
    except PathBoundaryError:
        return f"ERROR [PATH_TRAVERSAL]: 非法路径越界访问被拒绝：{target}"

    if not candidate.exists() or not candidate.is_file():
        lower_target = clean_target.lower()
        fallback = next(
            (
                p
                for p in safe_iter_markdown(memory_dir, recursive=False)
                if p.stem.lower() == lower_target
            ),
            None,
        )
        if fallback is None:
            return (
                f"ERROR [NOT_FOUND]: 未找到目标记忆文件 `{clean_target}.md`。"
                "请检查指针名称或调用 `memory_health` 排查死链。"
            )
        try:
            candidate = resolve_contained_path(memory_dir, fallback, allow_missing=False)
        except PathBoundaryError:
            return f"ERROR [PATH_TRAVERSAL]: 非法路径越界访问被拒绝：{target}"
        clean_target = candidate.stem

    try:
        raw_text = safe_read_text(memory_dir, candidate)
    except (PathBoundaryError, OSError):
        return f"ERROR [PATH_TRAVERSAL]: 非法路径越界访问被拒绝：{target}"

    raw_rules = config.paths.writing_rules_path
    try:
        rules_path_res = resolve_contained_path(
            raw_rules.parent.resolve(), raw_rules, allow_missing=False
        )
    except (PathBoundaryError, FileNotFoundError):
        rules_path_res = None
    is_rules = rules_path_res is not None and candidate == rules_path_res
    is_archive = is_archive_name(clean_target, config.governance.archive_suffixes)

    # Unlock write gate ONLY on full-file read of configured writing_rules_path
    if is_rules and (eff_section is None or eff_section.upper() == "ALL"):
        session.rules_read = True
        session.rules_read_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

    # Pre-edit reminder (exact parity with memory-gate)
    gate_note = ""
    if not is_rules and not session.rules_read and not session.reminded_on_read:
        session.reminded_on_read = True
        gate_note = (
            "\n\n---\n"
            "[memory-gate 提醒] 刚读取了记忆文件。若接下来要修改或新建记忆，"
            "动笔前必须先调用 `memory_read(target=\"memory-writing-rules\")` 完整读取写作规则；"
            "未读则 `memory_propose` 会被硬拒绝。（本提醒每会话只出一次）"
        )

    # Tier 2: Specific section requested
    if eff_section and eff_section.upper() != "ALL":
        _, body = split_frontmatter(raw_text)
        sections = _extract_sections(body)
        q = eff_section.strip().lstrip("#").strip().lower()
        matched = [
            (lvl, title, text)
            for lvl, title, text in sections
            if q in title.lower()
        ]
        if not matched:
            avail = "\n".join(
                f"- {lvl} {title} ({len(text)} 字符)"
                for lvl, title, text in sections
            )
            return (
                f"未找到包含 `{eff_section}` 的章节。`{clean_target}.md` 可用章节：\n{avail}"
                f"{gate_note}"
            )
        rendered = "\n\n".join(text for _, _, text in matched)
        return f"# {clean_target}.md（节选：{eff_section}）\n\n{rendered}{gate_note}"

    # Tier 1: Archive or oversized doc outline when no section specified (R3)
    if (
        eff_section is None
        and not is_rules
        and ((is_archive and len(raw_text) > 8000) or len(raw_text) > 16000)
    ):
        return render_tiered_outline(clean_target, raw_text) + gate_note

    # Full delivery for primary docs / rules / small archives
    if clean_target in corpus.primary_docs:
        session.injected_files[clean_target] = hashlib.sha256(
            raw_text.encode("utf-8")
        ).hexdigest()
    return raw_text + gate_note


def check_health(corpus: Corpus, config: AppConfig) -> str:
    """Audit INDEX.md contract, dead wikilinks, and orphan primary files (R10)."""
    memory_dir = config.paths.memory_dir.resolve()
    skills_dir = config.paths.skills_dir
    external_prefixes = tuple(config.governance.external_link_prefixes)

    # 1. Check INDEX.md rows (backticks AND malformed data rows)
    malformed_index_lines: list[str] = []
    seen_header_in_table = False
    for lineno, line in enumerate(corpus.index_text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            seen_header_in_table = False
            continue
        if BACKTICK_INDEX_ROW_RE.match(stripped):
            malformed_index_lines.append(
                f"L{lineno}: 首列 `[[...]]` 被反引号包裹（下游会静默丢行）"
            )
            continue
        if TABLE_SEP_RE.match(stripped):
            seen_header_in_table = True
            continue
        if not seen_header_in_table:
            # Table header row
            continue
        if not INDEX_ROW_RE.match(stripped):
            malformed_index_lines.append(
                f"L{lineno}: 不符合三列契约 `| [⚠️ ][[文件名]] | 主题 | 触发词 |`"
            )

    seen_idx: set[str] = set()
    dup_idx: list[str] = []
    dead_idx: list[str] = []
    for row in corpus.index_rows:
        if row.name in seen_idx:
            dup_idx.append(row.name)
        seen_idx.add(row.name)
        try:
            target_p = resolve_contained_path(
                memory_dir, memory_dir / f"{row.name}.md", allow_missing=True
            )
            exists = target_p.exists() and target_p.is_file()
        except PathBoundaryError:
            exists = False
        if not exists:
            dead_idx.append(row.name)

    # 2. Scan all contained .md files for bare wikilinks
    dead_links: list[str] = []
    skill_links_checked = 0
    referenced_primary: set[str] = set()

    for md_path in safe_iter_markdown(memory_dir, recursive=True):
        rel = md_path.relative_to(memory_dir).as_posix()
        if rel == "INDEX.md":
            continue
        raw = safe_read_text(memory_dir, md_path)
        _, body = split_frontmatter(raw)
        for target in extract_bare_wikilinks(body):
            try:
                t_path = resolve_contained_path(
                    memory_dir, memory_dir / f"{target}.md", allow_missing=True
                )
                if t_path.exists() and t_path.is_file():
                    if target in corpus.primary_docs:
                        referenced_primary.add(target)
                    continue
            except PathBoundaryError:
                pass
            if target.endswith("/SKILL"):
                skill_links_checked += 1
                skill_name = target[:-6]
                if skills_dir is not None and skills_dir.exists():
                    if not (skills_dir / skill_name / "SKILL.md").exists():
                        dead_links.append(f"{rel} -> [[{target}]] (skill 不存在)")
                continue
            if external_prefixes and target.startswith(external_prefixes):
                continue
            dead_links.append(f"{rel} -> [[{target}]]")

    # 3. Unindexed primary files: branch files vs true orphans
    indexed_names = {r.name for r in corpus.index_rows}
    unindexed = sorted(set(corpus.primary_docs) - indexed_names)
    branch_files = [n for n in unindexed if n in referenced_primary]
    true_orphans = [n for n in unindexed if n not in referenced_primary]

    lines = [
        "# 个人事实源指针与索引体检报告（memory_health）",
        "",
        f"- 扫描目录：`{memory_dir}`",
        f"- 总览：{len(corpus.primary_docs)} 篇主文件 | {len(corpus.archive_docs)} 篇归档件 | {len(corpus.index_rows)} 条 INDEX 行 | {skill_links_checked} 条 Skill 指针",
        "",
        "## 1. INDEX.md 契约体检",
        f"- 首列反引号/格式违规：{len(malformed_index_lines)} 处",
        f"- 重复索引条目：{len(dup_idx)} 处" + (f" ({', '.join(dup_idx)})" if dup_idx else ""),
        f"- INDEX 死链：{len(dead_idx)} 处" + (f" ({', '.join(dead_idx)})" if dead_idx else ""),
    ]
    for item in malformed_index_lines[:10]:
        lines.append(f"  - {item}")

    lines.extend([
        "",
        "## 2. 正文裸 `[[wikilink]]` 死链扫描",
        f"- 发现死链：{len(dead_links)} 条",
    ])
    for dl in dead_links[:20]:
        lines.append(f"  - `{dl}`")
    if len(dead_links) > 20:
        lines.append(f"  - ... 另有 {len(dead_links) - 20} 条")

    lines.extend([
        "",
        "## 3. 未进 INDEX 的主文件分类",
        f"- 合法分支文件（由父文件 wikilink 指向）：{len(branch_files)} 篇",
        f"- 潜在孤儿主文件（既未进 INDEX 也无父指针）：{len(true_orphans)} 篇",
    ])
    for orph in true_orphans[:15]:
        lines.append(f"  - `[[{orph}]]`")
    return "\n".join(lines) + "\n"
