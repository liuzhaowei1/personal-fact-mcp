from __future__ import annotations

import re
from dataclasses import dataclass

from fact_mcp.models import IndexRow

CJK_RE = re.compile(r"[\u3400-\u9fff]")
MAX_LISTED = 8


WORD_CHAR_RE = re.compile(r"[A-Za-z0-9_]")


def build_ascii_trigger_pattern(term: str) -> re.Pattern[str]:
    """Compile case-insensitive boundary-aware regex for pure-ASCII terms (including symbols like C++, .NET)."""
    escaped = re.escape(term)
    left = r"(?<![A-Za-z0-9_])" if WORD_CHAR_RE.match(term[0]) else r"(?<![A-Za-z0-9_\+\.#/])"
    right = r"(?![A-Za-z0-9_])" if WORD_CHAR_RE.match(term[-1]) else r"(?![A-Za-z0-9_\+#])"
    return re.compile(f"{left}{escaped}{right}", re.IGNORECASE)


def trigger_hits(term: str, text: str) -> bool:
    """CJK/mixed terms match case-insensitively as substrings; ASCII terms match with boundary guards."""
    if not term:
        return False
    if CJK_RE.search(term):
        return term.lower() in text.lower()
    return bool(build_ascii_trigger_pattern(term).search(text))


@dataclass
class BaselineMatch:
    name: str
    must: bool
    matched_terms: list[str]


class IndexHitBaseline:
    """Keyword trigger baseline matching INDEX.md rows with session dedup."""

    def __init__(self, rows: list[IndexRow], valid_names: set[str] | None = None) -> None:
        self.rows = [
            r for r in rows if valid_names is None or r.name in valid_names
        ]

    def match_turn(
        self, text: str, covered: set[str]
    ) -> list[BaselineMatch]:
        found: list[BaselineMatch] = []
        for row in self.rows:
            if row.name in covered:
                continue
            matched = [t for t in row.terms if trigger_hits(t, text)]
            if matched:
                found.append(
                    BaselineMatch(
                        name=row.name,
                        must=row.must,
                        matched_terms=matched,
                    )
                )
        listed = found[:MAX_LISTED]
        for item in listed:
            covered.add(item.name)
        return listed
