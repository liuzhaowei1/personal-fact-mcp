from __future__ import annotations

import re

from fact_mcp.models import MemoryDoc, ScoredDoc
from fact_mcp.parser import _fence_marker, split_frontmatter

HEADING_RE = re.compile(r"^(#{2,3})\s+(.+?)\s*$")


def extract_sections(body: str) -> list[tuple[str, str, str]]:
    """Return [(level, title, content)] for ## and ### headings, ignoring headings inside fenced code."""
    sections: list[tuple[str, str, str]] = []
    cur_level = "##"
    cur_title = "概览"
    cur_lines: list[str] = []
    in_fence_ch: str | None = None
    in_fence_len = 0

    for line in body.splitlines():
        marker = _fence_marker(line)
        if in_fence_ch is None:
            if marker is not None:
                in_fence_ch, in_fence_len = marker
                cur_lines.append(line)
                continue
            m = HEADING_RE.match(line)
            if m:
                joined = "\n".join(cur_lines).strip()
                if joined or cur_title != "概览":
                    sections.append((cur_level, cur_title, joined))
                cur_level = m.group(1)
                cur_title = m.group(2).strip()
                cur_lines = [line]
            else:
                cur_lines.append(line)
        else:
            cur_lines.append(line)
            if marker is not None and marker[0] == in_fence_ch and marker[1] >= in_fence_len:
                if not line.lstrip(" ")[marker[1] :].strip():
                    in_fence_ch = None
                    in_fence_len = 0
    tail = "\n".join(cur_lines).strip()
    if tail:
        sections.append((cur_level, cur_title, tail))
    return sections


def render_tiered_outline(
    clean_target: str,
    raw_text: str,
    *,
    max_sections: int = 36,
    max_chars: int | None = 2600,
) -> str:
    """Render bounded tiered outline for oversized primary or archive docs."""
    fm, body = split_frontmatter(raw_text)
    sections = extract_sections(body)
    shown_sections = sections[: max(1, max_sections)]
    outline_lines = [
        f"- `{lvl} {title}`（约 {len(text)} 字符）"
        for lvl, title, text in shown_sections
    ]
    omitted = len(sections) - len(shown_sections)
    if omitted > 0:
        outline_lines.append(
            f"- ...（其余 {omitted} 节已省略，可传 `section=\"关键词\"` 或 `section=\"ALL\"` 按需展开）"
        )
    outline = "\n".join(outline_lines)
    desc = fm.get("description", "")[:240]
    intro = (sections[0][2] if sections else body)[:480]
    rendered = (
        f"# {clean_target}.md（分层大纲，全文 {len(raw_text)} 字符）\n\n"
        f"> 描述：{desc}\n\n"
        f"## 开头摘要\n{intro}\n\n"
        f"## 章节目录（请传 `section=\"章节名\"` 按需展开，或传 `section=\"ALL\"` 读取全文）\n"
        f"{outline}"
    )
    if max_chars is not None and len(rendered) > max_chars:
        suffix = "\n...（目录已按预算截断，请调用 `memory_read` 按章节展开）"
        keep = max(0, max_chars - len(suffix))
        if keep <= 0:
            return rendered[:max_chars]
        trimmed = rendered[:keep].rstrip()
        rendered = trimmed + suffix
    return rendered


def render_injected_doc_block(
    scored: ScoredDoc,
    doc: MemoryDoc,
    *,
    is_updated: bool = False,
    is_oversized: bool = False,
    max_chars: int | None = None,
) -> str:
    """Single canonical wire renderer shared by HybridRetriever, MCP server, and benchmarks."""
    reason_parts = [f"score={scored.total_score:.2f}"]
    if scored.gate_branch:
        reason_parts.append(f"branch={scored.gate_branch}")
    if scored.matched_triggers:
        reason_parts.append(f"triggers={','.join(scored.matched_triggers)}")
    if scored.via_graph_from:
        reason_parts.append(f"graph_from={','.join(scored.via_graph_from)}")
    if is_updated:
        reason_parts.append("updated=true")
    if is_oversized:
        reason_parts.append("matched_excerpt+outline=true")

    header = f"=== MEMORY FILE: {doc.name}.md ({' | '.join(reason_parts)}) ===\n"
    if not is_oversized:
        block = f"{header}{doc.raw_text.rstrip()}"
        if max_chars is not None and len(block) > max_chars:
            # Caller can switch to is_oversized=True when full block exceeds budget
            return block[:max_chars]
        return block

    body_budget = None if max_chars is None else max(80, max_chars - len(header))
    if scored.best_chunk_excerpt:
        sec_label = scored.best_chunk_heading or "命中段落"
        excerpt_header = f"### 命中证据节摘录（{sec_label}）\n"
        excerpt_raw = scored.best_chunk_excerpt.rstrip()
        if body_budget is not None:
            # Reserve at least ~40% of body_budget for the outline when space allows
            max_ex_body = max(120, int(body_budget * 0.58) - len(excerpt_header))
            if len(excerpt_raw) > max_ex_body:
                excerpt_raw = excerpt_raw[: max(0, max_ex_body - 1)].rstrip() + "…"
            excerpt_part = f"{excerpt_header}{excerpt_raw}"
            sep = "\n\n---\n"
            rem_for_outline = body_budget - len(excerpt_part) - len(sep)
            if rem_for_outline >= 180:
                outline_txt = render_tiered_outline(
                    doc.name, doc.raw_text, max_chars=rem_for_outline
                )
                body_out = f"{excerpt_part}{sep}{outline_txt}"
            else:
                body_out = excerpt_part[:body_budget]
        else:
            outline_txt = render_tiered_outline(doc.name, doc.raw_text)
            body_out = f"{excerpt_header}{excerpt_raw}\n\n---\n{outline_txt}"
    else:
        body_out = render_tiered_outline(
            doc.name, doc.raw_text, max_chars=body_budget
        )

    block = f"{header}{body_out}"
    if max_chars is not None and len(block) > max_chars:
        suffix = "\n...（已按预算截断）"
        if max_chars <= len(suffix):
            return block[:max_chars]
        block = block[: max_chars - len(suffix)].rstrip() + suffix
    return block
