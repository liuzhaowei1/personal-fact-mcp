from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Sequence

import yaml

from fact_mcp.fs_guard import (
    DEFAULT_ARCHIVE_SUFFIXES,
    is_archive_name,
    is_symlink_or_reparse,
    safe_iter_markdown,
    safe_read_text,
)
from fact_mcp.models import DocChunk, IndexRow, MemoryDoc

# 3-column INDEX.md table parser: | [[file]] | Topic | Triggers |
INDEX_ROW_RE = re.compile(
    r"^\|\s*(⚠️\s*)?\[\[([^\]]+)\]\][^|]*\|\s*([^|]*?)\s*\|\s*([^|]+?)\s*\|\s*$"
)
DOMAIN_HEADER_RE = re.compile(r"^##\s+(.+?)\s*$")
ACTIVITY_RE = re.compile(r"^>\s*\*\*活跃度：\s*(活跃|低频维护|停滞|已完结)\*\*", re.MULTILINE)
WIKILINK_RE = re.compile(r"\[\[([^\[\]\n]+)\]\]")

RULE_FILES = frozenset({"memory-writing-rules", "skill-writing-rules"})
DEFAULT_BEHAVIOR_HEADINGS: tuple[str, ...] = (
    "行为约束",
    "Behavioral Constraints",
    "Hard Constraints",
)


def _fence_marker(line: str) -> tuple[str, int] | None:
    """Detect Markdown code fence opening/closing marker (``` or ~~~) in O(len(line))."""
    s = line.lstrip(" ")
    if len(line) - len(s) > 3:
        return None
    if s.startswith("```") or s.startswith("~~~"):
        ch = s[0]
        count = 0
        while count < len(s) and s[count] == ch:
            count += 1
        if count >= 3:
            return ch, count
    return None


def strip_fenced_code_blocks(text: str) -> str:
    """Linear O(N) fenced code block stripper (zero regex backtracking)."""
    out: list[str] = []
    in_fence_ch: str | None = None
    in_fence_len = 0
    for line in text.splitlines():
        marker = _fence_marker(line)
        if in_fence_ch is None:
            if marker is not None:
                in_fence_ch, in_fence_len = marker
                continue
            out.append(line)
        else:
            if marker is not None and marker[0] == in_fence_ch and marker[1] >= in_fence_len:
                rest = line.lstrip(" ")[marker[1] :].strip()
                if not rest:
                    in_fence_ch = None
                    in_fence_len = 0
    return "\n".join(out)


def strip_inline_code_spans(text: str) -> str:
    """True O(N) inline code span stripper (no regex backtracking, no O(L^2) unmatched scan)."""
    out_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        if "`" not in line:
            out_lines.append(line)
            continue
        # 1. Single pass: collect all backtick runs (start, end, tick_len)
        runs: list[tuple[int, int, int]] = []
        by_len: dict[int, list[int]] = {}
        i = 0
        n = len(line)
        while i < n:
            if line[i] == "`":
                j = i + 1
                while j < n and line[j] == "`":
                    j += 1
                r_idx = len(runs)
                tlen = j - i
                runs.append((i, j, tlen))
                by_len.setdefault(tlen, []).append(r_idx)
                i = j
            else:
                i += 1

        # 2. Single pass: consume matched pairs in amortized O(1) using per-length cursor
        cursors: dict[int, int] = {tlen: 0 for tlen in by_len}
        parts: list[str] = []
        pos = 0
        r_idx = 0
        num_runs = len(runs)
        while r_idx < num_runs:
            start, end, tlen = runs[r_idx]
            if start < pos:
                r_idx += 1
                continue
            parts.append(line[pos:start])
            idxs = by_len[tlen]
            c = cursors[tlen]
            while c < len(idxs) and idxs[c] <= r_idx:
                c += 1
            if c < len(idxs):
                close_r = idxs[c]
                cursors[tlen] = c + 1
                pos = runs[close_r][1]
                r_idx = close_r + 1
            else:
                cursors[tlen] = c
                parts.append(line[start:end])
                pos = end
                r_idx += 1
        if pos < n:
            parts.append(line[pos:])
        out_lines.append("".join(parts))
    return "".join(out_lines)


def parse_index_markdown(text: str) -> list[IndexRow]:
    """Parse INDEX.md keeping domain context and exact index-hit row semantics."""
    rows: list[IndexRow] = []
    current_domain = ""
    for line in text.splitlines():
        stripped = line.strip()
        h_match = DOMAIN_HEADER_RE.match(stripped)
        if h_match:
            current_domain = h_match.group(1).strip()
            continue
        m = INDEX_ROW_RE.match(stripped)
        if not m:
            continue
        must = bool(m.group(1))
        name = m.group(2).strip()
        topic = m.group(3).strip()
        terms_raw = m.group(4)
        terms = tuple(t.strip() for t in re.split(r"[,，]", terms_raw) if t.strip())
        rows.append(
            IndexRow(
                name=name,
                domain=current_domain,
                must=must,
                topic=topic,
                terms=terms,
                raw_line=stripped,
            )
        )
    return rows


def extract_behavior_constraints_section(
    index_text: str,
    headings: Sequence[str] = DEFAULT_BEHAVIOR_HEADINGS,
) -> str:
    """Extract the behavior constraints section verbatim for the resident persona layer."""
    normalized_targets = tuple(h.strip().lower() for h in headings if h.strip())
    lines = index_text.splitlines()
    out: list[str] = []
    in_section = False
    for line in lines:
        if line.startswith("## "):
            heading_text = line[3:].strip().lower()
            if not in_section and any(heading_text.startswith(t) for t in normalized_targets):
                in_section = True
                out.append(line)
                continue
            if in_section:
                break
        elif in_section:
            out.append(line)
    return "\n".join(out).strip()


def split_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    """Parse YAML frontmatter safely without crashing on malformed YAML."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        return {}, normalized
    end_idx = normalized.find("\n---\n", 4)
    if end_idx == -1:
        if normalized.endswith("\n---"):
            end_idx = len(normalized) - 4
        else:
            return {}, normalized
    fm_str = normalized[4:end_idx]
    body = normalized[end_idx + 5 :] if end_idx + 5 <= len(normalized) else ""
    parsed: dict[str, str] = {}
    try:
        loaded: Any = yaml.safe_load(fm_str)
        if isinstance(loaded, dict):
            for k, v in loaded.items():
                if v is not None:
                    parsed[str(k)] = str(v).strip()
    except yaml.YAMLError:
        for line in fm_str.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parsed[k.strip()] = v.strip()
    return parsed, body.lstrip("\n")


def extract_bare_wikilinks(body: str) -> list[str]:
    """Extract bare [[wikilink]] targets, filtering fenced code & inline code spans in O(N)."""
    cleaned = strip_inline_code_spans(strip_fenced_code_blocks(body))
    targets: list[str] = []
    seen: set[str] = set()
    for m in WIKILINK_RE.finditer(cleaned):
        raw_target = m.group(1).strip()
        target = raw_target.split("|", 1)[0].split("#", 1)[0].strip()
        if not target:
            continue
        if any(tok in target for tok in ("...", "<", ">", "文件名", "名称", "wikilink")):
            continue
        if target not in seen:
            seen.add(target)
            targets.append(target)
    return targets


def _split_long_section(text: str, max_chars: int = 1200, overlap: int = 120) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    pieces: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(buf) + len(para) + 2 <= max_chars:
            buf = f"{buf}\n\n{para}" if buf else para
        else:
            if buf:
                pieces.append(buf)
            if len(para) <= max_chars:
                buf = para
            else:
                start = 0
                while start < len(para):
                    pieces.append(para[start : start + max_chars])
                    start += max_chars - overlap
                buf = ""
    if buf:
        pieces.append(buf)
    return pieces or [text[:max_chars]]


def chunk_document(
    doc_name: str,
    domain: str,
    index_topic: str,
    triggers: tuple[str, ...],
    description: str,
    body: str,
) -> tuple[DocChunk, ...]:
    """Build Chunk 0 (Meta Chunk) + Section Chunks split by H2 headings (fence-aware)."""
    chunks: list[DocChunk] = []

    meta_parts = [f"文档: {doc_name}"]
    if domain:
        meta_parts.append(f"领域: {domain}")
    if index_topic:
        meta_parts.append(f"主题: {index_topic}")
    if triggers:
        meta_parts.append(f"触发词: {', '.join(triggers)}")
    if description:
        meta_parts.append(f"描述: {description}")
    chunks.append(
        DocChunk(
            chunk_id=f"{doc_name}::meta",
            doc_name=doc_name,
            heading="__meta__",
            is_meta=True,
            text="\n".join(meta_parts),
        )
    )

    # Split body by H2 (`## `) while ignoring headings inside fenced code blocks
    sections: list[tuple[str, str]] = []
    current_heading = "概览"
    current_lines: list[str] = []
    in_fence_ch: str | None = None
    in_fence_len = 0
    for line in body.splitlines():
        marker = _fence_marker(line)
        if in_fence_ch is None:
            if marker is not None:
                in_fence_ch, in_fence_len = marker
                current_lines.append(line)
                continue
            if line.startswith("## "):
                content = "\n".join(current_lines).strip()
                if content:
                    sections.append((current_heading, content))
                current_heading = line[3:].strip()
                current_lines = []
            else:
                current_lines.append(line)
        else:
            current_lines.append(line)
            if marker is not None and marker[0] == in_fence_ch and marker[1] >= in_fence_len:
                if not line.lstrip(" ")[marker[1] :].strip():
                    in_fence_ch = None
                    in_fence_len = 0
    tail = "\n".join(current_lines).strip()
    if tail:
        sections.append((current_heading, tail))

    idx = 0
    for heading, content in sections:
        for piece in _split_long_section(content, max_chars=1200):
            idx += 1
            chunks.append(
                DocChunk(
                    chunk_id=f"{doc_name}::s{idx}",
                    doc_name=doc_name,
                    heading=heading,
                    is_meta=False,
                    text=f"{doc_name} > {heading}\n{piece}",
                )
            )
    return tuple(chunks)


class Corpus:
    """In-memory structured representation of the markdown fact source."""

    def __init__(
        self,
        directives_text: str,
        index_text: str,
        index_rows: list[IndexRow],
        docs: dict[str, MemoryDoc],
        memory_dir: Path | None = None,
    ) -> None:
        self.directives_text = directives_text
        self.index_text = index_text
        self.index_rows = index_rows
        self.docs = docs
        self.memory_dir = memory_dir
        self.primary_docs: dict[str, MemoryDoc] = {
            k: v
            for k, v in docs.items()
            if not v.is_archive and not v.is_rule_file
        }
        self.archive_docs: dict[str, MemoryDoc] = {
            k: v for k, v in docs.items() if v.is_archive
        }
        self.graph_neighbors: dict[str, set[str]] = {
            k: set() for k in self.primary_docs
        }
        for name, doc in self.primary_docs.items():
            for target in doc.wikilinks:
                if target in self.primary_docs and target != name:
                    self.graph_neighbors[name].add(target)
                    self.graph_neighbors[target].add(name)

    @classmethod
    def load(
        cls,
        directives_path: Path,
        index_path: Path,
        memory_dir: Path,
        *,
        archive_suffixes: Sequence[str] = DEFAULT_ARCHIVE_SUFFIXES,
        strict_startup: bool = False,
    ) -> "Corpus":
        if strict_startup:
            if not directives_path.exists():
                raise FileNotFoundError(f"strict_startup: directives_path 不存在：{directives_path}")
            if not index_path.exists():
                raise FileNotFoundError(f"strict_startup: index_path 不存在：{index_path}")
            if not memory_dir.exists():
                raise FileNotFoundError(f"strict_startup: memory_dir 不存在：{memory_dir}")

        directives_text = ""
        if directives_path.exists() and not is_symlink_or_reparse(directives_path):
            directives_text = directives_path.read_text(encoding="utf-8")

        index_text = ""
        if index_path.exists() and not is_symlink_or_reparse(index_path):
            index_text = index_path.read_text(encoding="utf-8")

        index_rows = parse_index_markdown(index_text)
        index_map: dict[str, IndexRow] = {r.name: r for r in index_rows}

        # Collect top-level .md files strictly inside memory_dir (no symlink escape)
        md_files = safe_iter_markdown(memory_dir, recursive=False)
        all_names = {p.stem for p in md_files if p.name != "INDEX.md"}
        archive_names = {
            n for n in all_names if is_archive_name(n, archive_suffixes)
        }
        primary_names = all_names - archive_names - RULE_FILES

        docs: dict[str, MemoryDoc] = {}
        for p in md_files:
            if p.name == "INDEX.md":
                continue
            name = p.stem
            raw_text = safe_read_text(memory_dir, p)
            sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            fm, body = split_frontmatter(raw_text)
            act_m = ACTIVITY_RE.search(body[:600])
            activity = act_m.group(1) if act_m else None

            is_archive = name in archive_names
            is_rule_file = name in RULE_FILES
            idx_row = index_map.get(name)

            domain = idx_row.domain if idx_row else ""
            must = idx_row.must if idx_row else False
            index_topic = idx_row.topic if idx_row else ""
            triggers = idx_row.terms if idx_row else ()
            description = fm.get("description", "")
            doc_type = fm.get("type", "")

            raw_links = extract_bare_wikilinks(body)
            valid_primary_links = tuple(
                t for t in raw_links if t in primary_names and t != name
            )
            valid_archive_links = tuple(
                t for t in raw_links if t in archive_names
            )

            chunks = (
                chunk_document(
                    doc_name=name,
                    domain=domain,
                    index_topic=index_topic,
                    triggers=triggers,
                    description=description,
                    body=body,
                )
                if not is_archive and not is_rule_file
                else ()
            )

            docs[name] = MemoryDoc(
                name=name,
                rel_path=p.name,
                abs_path=str(p),
                sha256=sha,
                raw_text=raw_text,
                body=body,
                char_count=len(raw_text),
                frontmatter=fm,
                description=description,
                doc_type=doc_type,
                activity=activity,
                is_archive=is_archive,
                is_rule_file=is_rule_file,
                domain=domain,
                must=must,
                index_topic=index_topic,
                triggers=triggers,
                chunks=chunks,
                wikilinks=valid_primary_links,
                archive_links=valid_archive_links,
            )

        return cls(
            directives_text=directives_text,
            index_text=index_text,
            index_rows=index_rows,
            docs=docs,
            memory_dir=memory_dir.resolve() if memory_dir.exists() else memory_dir,
        )
