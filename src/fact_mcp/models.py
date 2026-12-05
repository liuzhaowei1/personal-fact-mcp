from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


RetrievalMode = Literal["precise", "panoramic"]


@dataclass(frozen=True)
class IndexRow:
    name: str
    domain: str
    must: bool
    topic: str
    terms: tuple[str, ...]
    raw_line: str = ""


@dataclass(frozen=True)
class DocChunk:
    chunk_id: str
    doc_name: str
    heading: str
    is_meta: bool
    text: str


@dataclass(frozen=True)
class MemoryDoc:
    name: str
    rel_path: str
    abs_path: str
    sha256: str
    raw_text: str
    body: str
    char_count: int
    frontmatter: dict[str, str]
    description: str
    doc_type: str
    activity: str | None  # 活跃 | 低频维护 | 停滞 | 已完结 | None
    is_archive: bool
    is_rule_file: bool
    domain: str
    must: bool
    index_topic: str
    triggers: tuple[str, ...]
    chunks: tuple[DocChunk, ...]
    wikilinks: tuple[str, ...]        # valid primary memory neighbors
    archive_links: tuple[str, ...]    # valid archive file targets


@dataclass
class ScoredDoc:
    doc_name: str
    total_score: float
    trigger_score: float
    bm25_score: float
    dense_score: float
    graph_score: float
    matched_triggers: list[str] = field(default_factory=list)
    high_specificity_trigger: bool = False
    via_graph_from: list[str] = field(default_factory=list)
    gate_branch: str = ""
    best_chunk_id: str = ""
    best_chunk_heading: str = ""
    best_chunk_excerpt: str = ""


@dataclass
class RecallResult:
    selected: list[ScoredDoc]
    injected_docs: list[MemoryDoc]
    injected_chars: int
    latency_ms: float
    mode: RetrievalMode
    write_rules_reminder: bool = False
    debug_top_candidates: list[ScoredDoc] = field(default_factory=list)
    silence_reason: str = ""
    updated_docs: set[str] = field(default_factory=set)
    oversized_doc_names: set[str] = field(default_factory=set)
    rendered_blocks: list[str] = field(default_factory=list)
    dropped_candidates: list[dict[str, object]] = field(default_factory=list)
