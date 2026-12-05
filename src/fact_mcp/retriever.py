from __future__ import annotations

import hashlib
import math
import re
import threading
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import jieba
import numpy as np

from fact_mcp.baseline import CJK_RE, build_ascii_trigger_pattern
from fact_mcp.config import AppConfig, ModeProfile
from fact_mcp.embedder import ChunkEmbedder
from fact_mcp.models import DocChunk, MemoryDoc, RecallResult, RetrievalMode, ScoredDoc
from fact_mcp.parser import Corpus
from fact_mcp.renderer import render_injected_doc_block

jieba.setLogLevel(20)  # Quiet jieba init logs

TOKEN_CLEAN_RE = re.compile(r"^[0-9a-zA-Z_\-\.\+#/\u4e00-\u9fff]+$")
_TECH_SYMBOL_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z][A-Za-z0-9]*(?:\+\+|#|\.[A-Za-z][A-Za-z0-9]*|/[0-9]+)|\.[A-Za-z][A-Za-z0-9]{1,})",
    re.ASCII,
)
_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{2,}", re.ASCII)
_CAMEL_BOUNDARY_1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL_BOUNDARY_2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_PLAIN_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9_]+$", re.ASCII)
_QUERY_ASCII_WORDS_RE = re.compile(r"[A-Za-z0-9_]+", re.ASCII)

STOPWORDS = frozenset(
    {
        "的", "了", "是", "在", "我", "有", "和", "就", "不", "人", "都", "一",
        "一个", "上", "也", "很", "到", "说", "要", "去", "你", "会", "着", "没有",
        "看", "好", "自己", "这", "那", "吗", "呢", "吧", "啊", "把", "给", "帮",
        "一下", "什么", "怎么", "可以", "这个", "那个", "现在", "目前", "需要",
        "the", "and", "for", "with", "this", "that", "from", "have", "are", "is",
    }
)

# Trigger pre-write reminder when user explicitly asks to remember or save facts
MEMORY_ASK_RE = re.compile(
    r"记住|记下|存起来|该不该记|memory|记忆|remember\b|save this\b", re.IGNORECASE
)

# Short generic terms that frequently cause false positives in unrelated queries
GENERIC_SHORT_TRIGGERS = frozenset(
    {
        "报告", "方案", "汇报", "填表", "端口", "字体", "配音", "音色",
        "备份", "回滚", "同步", "升级", "监控", "合同", "简历", "求职",
        "面试", "选题", "本地服务", "工作文档", "评审材料", "历史会话",
        "config", "setup", "deploy", "notes", "report", "plan",
    }
)

MAX_SCAN_MESSAGE_CHARS = 8000
MAX_HISTORY_ENTRY_CHARS = 1000
MAX_EXCERPT_CHARS = 1500


def _bound_query_text(text: str, limit: int = MAX_SCAN_MESSAGE_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = (limit * 3) // 4
    tail = limit - head
    return text[:head] + "\n" + text[-tail:]


def _extract_tech_subtokens(raw_text: str) -> list[str]:
    """Extract symbol-bearing tech terms (C++, .NET, HTTP/2) and camelCase/snake_case subtokens before lowercasing."""
    extra: list[str] = []
    for m in _TECH_SYMBOL_RE.finditer(raw_text):
        sym = m.group(0).lower()
        if sym and sym not in STOPWORDS:
            extra.append(sym)
    for m in _IDENT_RE.finditer(raw_text):
        ident = m.group(0)
        split_camel = _CAMEL_BOUNDARY_2.sub(r"\1 \2", _CAMEL_BOUNDARY_1.sub(r"\1 \2", ident))
        parts = [p.lower() for p in re.split(r"[_\-\s]+", split_camel) if p]
        if len(parts) >= 2:
            low_full = ident.lower()
            if "_" in ident or "-" in ident:
                extra.append(low_full)
            for p in parts:
                if len(p) >= 2 and p not in STOPWORDS and p != low_full:
                    extra.append(p)
    return extra


def tokenize(text: str, tokenizer: jieba.Tokenizer | None = None) -> list[str]:
    cut_fn = tokenizer.cut if tokenizer is not None else jieba.cut
    tokens: list[str] = []
    for raw in cut_fn(text.lower(), cut_all=False):
        tok = raw.strip()
        if not tok or tok in STOPWORDS:
            continue
        if len(tok) == 1 and not CJK_RE.match(tok):
            continue
        if TOKEN_CLEAN_RE.match(tok):
            tokens.append(tok)
    tokens.extend(_extract_tech_subtokens(text))
    return tokens


def trigger_specificity(
    term: str,
    must: bool,
    generic_triggers: frozenset[str] = GENERIC_SHORT_TRIGGERS,
) -> float:
    """Compute specificity weight in [0.40, 1.0] for a matched INDEX trigger."""
    t = term.strip()
    if t in generic_triggers:
        return 0.55 if must else 0.42
    has_cjk = bool(CJK_RE.search(t))
    if not has_cjk:
        if " " in t or len(t) >= 5 or t.isdigit():
            return 1.0
        if len(t) >= 3:
            return 0.85
        return 0.65
    if len(t) >= 4:
        return 1.0
    if len(t) == 3:
        return 0.82
    return 0.68 if must else 0.58


def aggregate_bm25_doc_raw(best_meta: float, sec_scores: list[float]) -> float:
    """Aggregate weighted meta chunk + body section BM25 scores without skipping sec_scores[0] when meta wins."""
    cands = [s for s in sec_scores if s > 0.0]
    if best_meta > 0.0:
        cands.append(best_meta)
    if not cands:
        return 0.0
    cands.sort(reverse=True)
    top1 = cands[0]
    top2 = cands[1] if len(cands) > 1 else 0.0
    return top1 + 0.15 * top2


def normalize_bm25_score(raw: float, q_len: int, corpus_chunks: int = 180) -> float:
    """Scale-invariant Hill (p=2) saturation with sqrt(ln(N_chunks)) IDF compensation."""
    if raw <= 0.0:
        return 0.0
    idf_scale = max(1.0, math.sqrt(math.log(max(corpus_chunks, 20)) / 5.2))
    k_sat = idf_scale * (8.5 + 0.45 * min(max(q_len, 1), 12))
    r2 = raw * raw
    return r2 / (r2 + k_sat * k_sat)


class _SparseBM25Okapi:
    """Inverted-index BM25Okapi mathematically identical to rank_bm25.BM25Okapi (k1=1.5, b=0.75, epsilon=0.25)."""

    def __init__(
        self,
        corpus: list[list[str]],
        k1: float = 1.5,
        b: float = 0.75,
        epsilon: float = 0.25,
    ) -> None:
        self.corpus_size = len(corpus)
        self.k1 = k1
        self.b = b
        self.epsilon = epsilon
        self.postings: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        if self.corpus_size == 0:
            return

        doc_lens = np.array([len(doc) for doc in corpus], dtype=np.float64)
        total_len = float(doc_lens.sum())
        avgdl = total_len / self.corpus_size if self.corpus_size else 1.0
        if avgdl <= 0.0:
            avgdl = 1.0

        nd: dict[str, int] = defaultdict(int)
        term_doc_tfs: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for doc_idx, doc in enumerate(corpus):
            if not doc:
                continue
            freqs = Counter(doc)
            for term, tf in freqs.items():
                nd[term] += 1
                term_doc_tfs[term].append((doc_idx, tf))

        idf_map: dict[str, float] = {}
        idf_sum = 0.0
        negative_idfs: list[str] = []
        for term, df in nd.items():
            idf = math.log(self.corpus_size - df + 0.5) - math.log(df + 0.5)
            idf_map[term] = idf
            idf_sum += idf
            if idf < 0.0:
                negative_idfs.append(term)
        avg_idf = idf_sum / len(idf_map) if idf_map else 0.0
        eps_val = epsilon * avg_idf
        for term in negative_idfs:
            idf_map[term] = eps_val

        # Precompute per-posting score contribution for O(|postings|) query accumulation
        for term, entries in term_doc_tfs.items():
            idf_val = idf_map[term]
            cids = np.array([e[0] for e in entries], dtype=np.int32)
            tfs = np.array([e[1] for e in entries], dtype=np.float64)
            dls = doc_lens[cids]
            contrib = idf_val * (tfs * (k1 + 1.0)) / (tfs + k1 * (1.0 - b + b * dls / avgdl))
            self.postings[term] = (cids, contrib.astype(np.float64))

    def score_sparse(self, q_tokens: list[str]) -> dict[int, float]:
        """Return {chunk_idx: raw_bm25_score} via vectorized posting accumulation."""
        if self.corpus_size == 0 or not q_tokens:
            return {}
        q_counts = Counter(q_tokens)
        buf = np.zeros(self.corpus_size, dtype=np.float64)
        hit_any = False
        for tok, mult in q_counts.items():
            posting = self.postings.get(tok)
            if posting is None:
                continue
            hit_any = True
            cids, contribs = posting
            if mult == 1:
                buf[cids] += contribs
            else:
                buf[cids] += contribs * mult
        if not hit_any:
            return {}
        nz = np.flatnonzero(buf)
        return dict(zip(nz.tolist(), buf[nz].tolist()))

    def get_scores(self, q_tokens: list[str]) -> np.ndarray:
        scores = np.zeros(self.corpus_size, dtype=np.float64)
        for cid, val in self.score_sparse(q_tokens).items():
            scores[cid] = val
        return scores


@dataclass(frozen=True)
class AblationConfig:
    """Explicit single-component ablation toggles (all False = production behavior)."""

    disable_trigger_specificity: bool = False
    disable_bm25: bool = False
    disable_dense: bool = False
    disable_pure_dense_rescue: bool = False
    disable_graph: bool = False  # Disables ALL 1-hop graph usage (boost + prev_seed_neighbors)
    disable_graph_boost_only: bool = False  # Skips Step-5 explicit graph boost while keeping neighbor follow-up
    disable_seed_ttl: bool = False
    disable_topic_switch_guard: bool = False
    legacy_bm25_norm: bool = False


@dataclass
class SessionState:
    session_id: str
    client_id: str
    mode: RetrievalMode = "precise"
    owner_identity: str | None = None
    last_active: float = field(default_factory=time.monotonic)
    turn_index: int = 0
    turn_history: list[str] = field(default_factory=list)
    injected_files: dict[str, str] = field(default_factory=dict)  # doc_name -> sha256
    active_seeds: list[tuple[str, int]] = field(default_factory=list)  # (doc_name, origin_turn)
    last_direct_hits: list[str] = field(default_factory=list)
    last_query_vec: np.ndarray | None = None
    rules_read: bool = False
    rules_read_sha256: str | None = None
    reminded_on_read: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def reset_for_compact(self) -> None:
        self.injected_files.clear()
        self.active_seeds.clear()
        self.last_direct_hits.clear()
        self.turn_history.clear()
        self.last_query_vec = None
        self.rules_read = False
        self.rules_read_sha256 = None
        self.reminded_on_read = False


class HybridRetriever:
    """Deterministic, code-driven hybrid retrieval pipeline (R5, R11, R12, R14)."""

    def __init__(
        self,
        corpus: Corpus,
        config: AppConfig,
        use_embeddings: bool = True,
        embedder: ChunkEmbedder | None = None,
        ablation: AblationConfig | None = None,
    ) -> None:
        self.corpus = corpus
        self.config = config
        self.use_embeddings = use_embeddings
        self.ablation = ablation or AblationConfig()
        self.last_dense_timing_ms: dict[str, float] = {}
        self.primary_docs: dict[str, MemoryDoc] = corpus.primary_docs
        self._generic_triggers: frozenset[str] = GENERIC_SHORT_TRIGGERS | frozenset(
            t.strip() for t in config.retrieval.extra_generic_triggers if t.strip()
        )

        # Snapshot-private jieba tokenizer so hot reloads never mutate process-global dictionary
        self._tokenizer = jieba.Tokenizer()
        for doc in self.primary_docs.values():
            self._tokenizer.add_word(doc.name.lower())
            for term in doc.triggers:
                if len(term) >= 2:
                    self._tokenizer.add_word(term.lower())

        # Flatten chunks in deterministic order + build vectorized dense lookup tables
        self.chunks: list[DocChunk] = []
        self._doc_names_ordered: list[str] = sorted(self.primary_docs)
        self._doc_name_to_idx: dict[str, int] = {
            name: idx for idx, name in enumerate(self._doc_names_ordered)
        }
        self.doc_chunk_indices: dict[str, list[int]] = defaultdict(list)
        self._doc_chunk_slices: list[tuple[int, int]] = []
        chunk_doc_ids: list[int] = []
        chunk_meta_mult: list[float] = []

        for doc_idx, doc_name in enumerate(self._doc_names_ordered):
            doc = self.primary_docs[doc_name]
            start = len(self.chunks)
            for ch in doc.chunks:
                cidx = len(self.chunks)
                self.chunks.append(ch)
                self.doc_chunk_indices[doc_name].append(cidx)
                chunk_doc_ids.append(doc_idx)
                chunk_meta_mult.append(1.03 if ch.is_meta else 1.0)
            self._doc_chunk_slices.append((start, len(self.chunks)))

        self._chunk_doc_ids = np.array(chunk_doc_ids, dtype=np.int32)
        self._chunk_meta_mult = np.array(chunk_meta_mult, dtype=np.float32)

        # Pre-compiled O(1) word-dict + deduplicated CJK/regex trigger index (P2-6)
        self._ascii_word_triggers: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
        cjk_grouped: dict[str, list[tuple[str, str, float]]] = defaultdict(list)
        regex_grouped: dict[str, list[tuple[str, str, float]]] = defaultdict(list)

        for doc_name in self._doc_names_ordered:
            doc = self.primary_docs[doc_name]
            for term in doc.triggers:
                t_clean = term.strip()
                if not t_clean:
                    continue
                spec = (
                    0.70
                    if self.ablation.disable_trigger_specificity
                    else trigger_specificity(t_clean, doc.must, self._generic_triggers)
                )
                if CJK_RE.search(t_clean):
                    cjk_grouped[t_clean.lower()].append((doc_name, t_clean, spec))
                elif _PLAIN_ASCII_WORD_RE.match(t_clean):
                    self._ascii_word_triggers[t_clean.lower()].append((doc_name, t_clean, spec))
                else:
                    regex_grouped[t_clean.lower()].append((doc_name, t_clean, spec))

        self._cjk_triggers: list[tuple[str, list[tuple[str, str, float]]]] = list(
            cjk_grouped.items()
        )
        self._regex_triggers: list[tuple[re.Pattern[str], list[tuple[str, str, float]]]] = [
            (build_ascii_trigger_pattern(entries[0][1]), entries)
            for entries in regex_grouped.values()
        ]

        # Build sparse inverted-index BM25Okapi over all chunks (P2-6)
        tokenized_chunks = [tokenize(ch.text, self._tokenizer) for ch in self.chunks]
        self._bm25 = _SparseBM25Okapi(tokenized_chunks) if tokenized_chunks else None

        # Build or load local chunk embeddings
        self.embedder: ChunkEmbedder | None = None
        self.chunk_vectors: np.ndarray | None = None
        if use_embeddings:
            vault_key = (
                hashlib.sha256(str(corpus.memory_dir).encode("utf-8")).hexdigest()[:10]
                if corpus.memory_dir is not None
                else "default"
            )
            self.embedder = embedder or ChunkEmbedder(
                config.embedding,
                config.paths.cache_dir,
                vault_key=vault_key,
                strict_offline=config.governance.strict_startup,
            )
            emb_chunks, matrix = self.embedder.build_or_load_chunk_index(
                self.primary_docs
            )
            if len(emb_chunks) != len(self.chunks):
                raise RuntimeError(
                    f"Chunk count mismatch between retriever ({len(self.chunks)}) and embedder ({len(emb_chunks)})"
                )
            self.chunk_vectors = matrix

    def _score_lexical_bm25(
        self, query: str
    ) -> tuple[dict[str, float], dict[str, tuple[int, float]]]:
        if not self._bm25 or self.ablation.disable_bm25:
            return {}, {}
        q_tokens = tokenize(query, self._tokenizer)
        if not q_tokens:
            return {}, {}
        sparse_scores = self._bm25.score_sparse(q_tokens)
        if not sparse_scores:
            return {}, {}

        per_doc_meta: dict[str, float] = {}
        per_doc_secs: dict[str, list[float]] = defaultdict(list)
        best_body_chunk: dict[str, tuple[int, float]] = {}

        for cidx, val in sparse_scores.items():
            if val <= 0.0:
                continue
            ch = self.chunks[cidx]
            if ch.is_meta:
                w_val = val * 1.25
                if w_val > per_doc_meta.get(ch.doc_name, 0.0):
                    per_doc_meta[ch.doc_name] = w_val
            else:
                per_doc_secs[ch.doc_name].append(val)
                prev = best_body_chunk.get(ch.doc_name)
                if prev is None or val > prev[1]:
                    best_body_chunk[ch.doc_name] = (cidx, val)

        doc_raw: dict[str, float] = {}
        touched_docs = set(per_doc_meta) | set(per_doc_secs)
        for doc_name in touched_docs:
            combined = aggregate_bm25_doc_raw(
                per_doc_meta.get(doc_name, 0.0),
                per_doc_secs.get(doc_name, []),
            )
            if combined > 0.0:
                doc_raw[doc_name] = combined

        if not doc_raw:
            return {}, {}
        if self.ablation.legacy_bm25_norm:
            denom = max(max(doc_raw.values()), 11.0)
            return {k: min(1.0, v / denom) for k, v in doc_raw.items()}, best_body_chunk

        q_len = len(q_tokens)
        n_chunks = len(self.chunks)
        return (
            {k: normalize_bm25_score(v, q_len, n_chunks) for k, v in doc_raw.items()},
            best_body_chunk,
        )

    def _score_dense(
        self, query: str, prev_vec: np.ndarray | None = None, blend_prev: float = 0.0
    ) -> tuple[dict[str, float], np.ndarray | None, dict[str, tuple[int, float]]]:
        if (
            not self.use_embeddings
            or self.ablation.disable_dense
            or self.embedder is None
            or self.chunk_vectors is None
            or len(self._doc_names_ordered) == 0
        ):
            return {}, None, {}
        if not query.strip():
            return {}, None, {}
        t_enc0 = time.perf_counter()
        q_vec = self.embedder.embed_query(query)
        t_enc1 = time.perf_counter()
        eff_vec = q_vec
        if prev_vec is not None and blend_prev > 0.0:
            blended = (1.0 - blend_prev) * q_vec + blend_prev * prev_vec
            norm = float(np.linalg.norm(blended))
            if norm > 0.0:
                eff_vec = (blended / norm).astype(np.float32)

        t_mat0 = time.perf_counter()
        raw_sims = self.chunk_vectors @ eff_vec
        t_mat1 = time.perf_counter()
        adj_sims = raw_sims * self._chunk_meta_mult
        doc_max = np.full(len(self._doc_names_ordered), -1.0, dtype=np.float32)
        np.maximum.at(doc_max, self._chunk_doc_ids, adj_sims)
        t_red1 = time.perf_counter()

        floor = self.config.embedding.cosine_floor
        denom = max(0.88 - floor, 0.1)
        hit_indices = np.flatnonzero(doc_max > floor)

        doc_scores: dict[str, float] = {}
        best_body_chunk: dict[str, tuple[int, float]] = {}
        for doc_idx in hit_indices.tolist():
            doc_name = self._doc_names_ordered[doc_idx]
            best = float(doc_max[doc_idx])
            doc_scores[doc_name] = min(1.0, (best - floor) / denom)
            start, end = self._doc_chunk_slices[doc_idx]
            # Pick highest-scoring non-meta body chunk for P2-5 matched-section alignment
            best_c = -1
            best_v = -1.0
            for cidx in range(start, end):
                if not self.chunks[cidx].is_meta:
                    sv = float(raw_sims[cidx])
                    if sv > best_v:
                        best_v = sv
                        best_c = cidx
            if best_c >= 0:
                best_body_chunk[doc_name] = (best_c, best_v)
        t_scan1 = time.perf_counter()
        self.last_dense_timing_ms = {
            "query_encode_ms": (t_enc1 - t_enc0) * 1000.0,
            "matmul_ms": (t_mat1 - t_mat0) * 1000.0,
            "reduce_ms": (t_red1 - t_mat1) * 1000.0,
            "chunk_scan_ms": (t_scan1 - t_red1) * 1000.0,
        }
        return doc_scores, q_vec, best_body_chunk

    def _score_triggers(
        self, query: str
    ) -> tuple[dict[str, float], dict[str, list[str]], dict[str, bool]]:
        query_lower = query.lower()
        doc_hits: dict[str, list[tuple[str, float]]] = defaultdict(list)

        # 1. O(1) lookup for plain alphanumeric/underscore ASCII triggers
        if self._ascii_word_triggers:
            for word in set(_QUERY_ASCII_WORDS_RE.findall(query_lower)):
                entries = self._ascii_word_triggers.get(word)
                if entries:
                    for doc_name, orig_term, spec in entries:
                        doc_hits[doc_name].append((orig_term, spec))

        # 2. Case-insensitive CJK/mixed substring triggers
        for term_low, entries in self._cjk_triggers:
            if term_low in query_lower:
                for doc_name, orig_term, spec in entries:
                    doc_hits[doc_name].append((orig_term, spec))

        # 3. Pre-compiled regex triggers (multi-word or symbol ASCII like "Exec format error", "C++")
        for pat, entries in self._regex_triggers:
            if pat.search(query):
                for doc_name, orig_term, spec in entries:
                    doc_hits[doc_name].append((orig_term, spec))

        scores: dict[str, float] = {}
        matched_map: dict[str, list[str]] = {}
        high_spec_map: dict[str, bool] = {}

        for doc_name, pairs in doc_hits.items():
            # Deduplicate while preserving deterministic order
            seen: set[str] = set()
            hits: list[str] = []
            specs: list[float] = []
            for term, spec in pairs:
                if term not in seen:
                    seen.add(term)
                    hits.append(term)
                    specs.append(spec)
            best_spec = max(specs)
            bonus = min(0.18, 0.09 * (len(hits) - 1))
            scores[doc_name] = min(1.0, best_spec + bonus)
            matched_map[doc_name] = hits
            if self.ablation.disable_trigger_specificity:
                high_spec_map[doc_name] = True
            else:
                high_spec_map[doc_name] = best_spec >= 0.80 or len(hits) >= 2
        return scores, matched_map, high_spec_map

    def _profile_for(self, mode: RetrievalMode) -> ModeProfile:
        return (
            self.config.retrieval.panoramic
            if mode == "panoramic"
            else self.config.retrieval.precise
        )

    def _get_live_seeds(self, session: SessionState) -> list[str]:
        """Return recent active seeds respecting seed_ttl_turns (unless disabled for ablation)."""
        ttl = self.config.retrieval.seed_ttl_turns
        live: list[str] = []
        for entry in session.active_seeds[-4:]:
            if isinstance(entry, tuple):
                doc_name, origin_turn = entry
            else:  # pragma: no cover - backward compat
                doc_name, origin_turn = str(entry), session.turn_index
            if doc_name not in self.primary_docs:
                continue
            if self.ablation.disable_seed_ttl or (session.turn_index - origin_turn) <= ttl:
                if doc_name not in live:
                    live.append(doc_name)
        return live[-2:]

    def recall(
        self,
        user_message: str,
        session: SessionState,
        mode: RetrievalMode | None = None,
    ) -> RecallResult:
        t0 = time.perf_counter()
        active_mode: RetrievalMode = mode or session.mode
        profile = self._profile_for(active_mode)

        raw_msg = user_message.strip()
        msg = _bound_query_text(raw_msg)
        write_reminder = bool(MEMORY_ASK_RE.search(msg)) and not session.rules_read

        if not msg:
            return RecallResult(
                selected=[],
                injected_docs=[],
                injected_chars=0,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                mode=active_mode,
                write_rules_reminder=write_reminder,
                silence_reason="empty_query",
            )

        # 0. Determine live seeds & detect explicit topic switch (P2-4)
        live_seeds = self._get_live_seeds(session)
        prev_seed_set = set(live_seeds)
        prev_seed_neighbors: set[str] = set()
        if not self.ablation.disable_graph:
            for prev_seed in live_seeds:
                prev_seed_neighbors.update(self.corpus.graph_neighbors.get(prev_seed, ()))

        # 1. Primary current-turn signals
        trig_scores, matched_map, high_spec_map = self._score_triggers(msg)
        strong_trig_docs = {d for d, is_strong in high_spec_map.items() if is_strong}
        is_topic_switch = (
            not self.ablation.disable_topic_switch_guard
            and bool(strong_trig_docs)
            and bool(prev_seed_set)
            and strong_trig_docs.isdisjoint(prev_seed_set | prev_seed_neighbors)
        )
        if is_topic_switch:
            live_seeds = []
            prev_seed_neighbors = set()

        bm25_scores, bm25_best_chunks = self._score_lexical_bm25(msg)
        is_short_followup = (
            bool(session.turn_history)
            and len(msg) < 25
            and not is_topic_switch
            and (self.ablation.disable_seed_ttl or bool(live_seeds))
        )
        blend_prev = 0.28 if is_short_followup else 0.0
        dense_scores, q_vec, dense_best_chunks = self._score_dense(
            msg, prev_vec=session.last_query_vec, blend_prev=blend_prev
        )

        # 2. Lexical context assist ONLY on short anaphoric follow-ups (R12)
        if is_short_followup:
            recent_ctx = session.turn_history[-1]
            ctx_bm25, _ = self._score_lexical_bm25(recent_ctx)
            for doc_name, val in ctx_bm25.items():
                if val > 0.25:
                    bm25_scores[doc_name] = max(
                        bm25_scores.get(doc_name, 0.0), 0.35 * val
                    )

        # 3. Absolute bounded RRF bonus (frozen denominator when use_embeddings=True for clean ablation!)
        rrf_k = 15.0
        rrf_scores: dict[str, float] = defaultdict(float)
        for channel_scores, w, min_ch in (
            (trig_scores, 1.2, 0.40),
            (bm25_scores, 1.0, 0.30),
            (dense_scores, 1.1 if self.use_embeddings else 0.0, 0.28),
        ):
            if w <= 0.0 or not channel_scores:
                continue
            ranked = [
                (n, v)
                for n, v in sorted(
                    channel_scores.items(), key=lambda kv: (-kv[1], kv[0])
                )
                if v >= min_ch
            ]
            for rank_idx, (doc_name, _val) in enumerate(ranked[:10], start=1):
                rrf_scores[doc_name] += w / (rrf_k + rank_idx)
        rrf_cap = (1.2 + 1.0 + (1.1 if self.use_embeddings else 0.0)) / (rrf_k + 1.0)
        rrf_norm = {k: min(1.0, v / rrf_cap) for k, v in rrf_scores.items()}

        # 4. Calibrated Asymmetric Gating base fusion with explicit branch attribution (P2-3)
        allow_pure_dense = (
            self.config.retrieval.allow_pure_dense_rescue
            and not self.ablation.disable_pure_dense_rescue
        )
        pure_dense_floor = self.config.retrieval.pure_dense_floor

        base_scores: dict[str, float] = {}
        gate_branches: dict[str, str] = {}
        candidate_names = (
            set(trig_scores) | set(bm25_scores) | set(dense_scores)
        )
        for doc_name in candidate_names:
            doc = self.primary_docs[doc_name]
            s_t = trig_scores.get(doc_name, 0.0)
            s_b = bm25_scores.get(doc_name, 0.0)
            s_d = dense_scores.get(doc_name, 0.0)
            s_r = rrf_norm.get(doc_name, 0.0)
            matched_terms = matched_map.get(doc_name, [])
            has_non_generic = any(
                t.strip() not in self._generic_triggers for t in matched_terms
            )
            is_strong_trigger = high_spec_map.get(doc_name, False) or (
                doc.must and has_non_generic
            )
            if is_strong_trigger:
                high_spec_map[doc_name] = True

            if self.use_embeddings:
                if s_t > 0.0:
                    if is_strong_trigger:
                        score = 0.58 * s_t + 0.16 * s_b + 0.18 * s_d + 0.08 * s_r
                        score = max(score, 0.74)
                        branch = "strong_trigger"
                    else:
                        score = 0.36 * s_t + 0.24 * s_b + 0.30 * s_d + 0.10 * s_r
                        if active_mode == "precise" and s_b < 0.20 and s_d < 0.25:
                            score = min(score, 0.38)
                            branch = "weak_trigger_capped"
                        else:
                            branch = "weak_trigger_verified"
                else:
                    score = 0.36 * s_b + 0.52 * s_d + 0.12 * s_r
                    if active_mode == "precise":
                        if s_b >= 0.14 and s_d >= 0.36:
                            branch = "zero_trig_co_verified"
                        elif allow_pure_dense and s_d >= pure_dense_floor:
                            branch = "zero_trig_pure_dense_rescue"
                        elif doc_name in prev_seed_neighbors and (
                            (s_b >= 0.45 and s_d >= 0.18)
                            or (s_b >= 0.55 and s_d >= 0.04 and len(msg) <= 45)
                        ):
                            branch = "zero_trig_graph_followup"
                            if s_b >= 0.55 and s_d < 0.18:
                                # Strong lexical + 1-hop graph corroboration on short anaphoric follow-ups
                                score = max(score, 0.62 * s_b + 0.26 * s_d + 0.12 * s_r)
                        else:
                            score *= 0.50
                            branch = "zero_trig_penalized"
                    else:
                        branch = "panoramic"
            else:
                if s_t > 0.0:
                    if is_strong_trigger:
                        score = max(0.74, 0.65 * s_t + 0.25 * s_b + 0.10 * s_r)
                        branch = "strong_trigger"
                    else:
                        score = 0.44 * s_t + 0.46 * s_b + 0.10 * s_r
                        if active_mode == "precise" and s_b < 0.32:
                            score = min(score, 0.38)
                            branch = "weak_trigger_capped"
                        else:
                            branch = "weak_trigger_verified"
                else:
                    score = 0.85 * s_b + 0.15 * s_r
                    if active_mode == "precise" and s_b < 0.58:
                        score *= 0.50
                        branch = "zero_trig_penalized"
                    else:
                        branch = "lexical_only"

            if not doc.triggers:
                score *= 0.84

            if doc.activity in ("已完结", "停滞") and s_t == 0.0:
                score *= 0.88

            if doc.must and (s_t > 0.0 or (s_b >= 0.26 and s_d >= 0.38)):
                score = min(1.0, score + 0.05)

            base_scores[doc_name] = score
            gate_branches[doc_name] = branch

        # 5. 1-Hop Wikilink Graph Expansion (R5) with deterministic tie-breaking
        graph_scores: dict[str, float] = defaultdict(float)
        graph_sources: dict[str, list[str]] = defaultdict(list)

        if not self.ablation.disable_graph and not self.ablation.disable_graph_boost_only:
            seeds: list[tuple[str, float]] = [
                (name, sc)
                for name, sc in sorted(
                    base_scores.items(), key=lambda x: (-x[1], x[0])
                )[:4]
                if sc >= profile.seed_threshold
            ]
            for prev_seed in live_seeds:
                if prev_seed in self.primary_docs and not any(n == prev_seed for n, _ in seeds):
                    seeds.append((prev_seed, profile.seed_threshold * 0.75))

            for seed_name, seed_score in seeds:
                for neighbor in sorted(self.corpus.graph_neighbors.get(seed_name, ())):
                    if neighbor == seed_name:
                        continue
                    boost = profile.graph_gamma * seed_score
                    if boost > graph_scores[neighbor]:
                        graph_scores[neighbor] = boost
                    if seed_name not in graph_sources[neighbor]:
                        graph_sources[neighbor].append(seed_name)

        # 6. Combine base + graph scores, attach best chunk metadata & version-aware dedup (R12 + P1-4 + P2-5)
        all_scored: list[ScoredDoc] = []
        deduped_above_min = False
        dropped_candidates: list[dict[str, object]] = []
        direct_above_min: list[tuple[str, float]] = []
        all_names = set(base_scores) | set(graph_scores)
        for doc_name in all_names:
            doc = self.primary_docs[doc_name]
            b_sc = base_scores.get(doc_name, 0.0)
            g_sc = graph_scores.get(doc_name, 0.0)
            if active_mode == "precise" and b_sc < 0.14:
                eff_g = g_sc * 0.45
            else:
                eff_g = g_sc
            total = min(1.0, b_sc + eff_g)

            # Use pure current-turn direct score (b_sc) for seed refresh so old graph neighbors cannot self-renew
            if b_sc >= profile.min_score:
                direct_above_min.append((doc_name, b_sc))

            if session.injected_files.get(doc_name) == doc.sha256:
                if total >= profile.min_score:
                    deduped_above_min = True
                    dropped_candidates.append(
                        {
                            "doc_name": doc_name,
                            "doc_sha256": doc.sha256[:16],
                            "score": round(total, 4),
                            "gate_branch": gate_branches.get(doc_name, "graph_only"),
                            "drop_reason": "all_deduped_same_version",
                        }
                    )
                continue

            # Resolve best matched body chunk (prefer dense winner when strong, else BM25 winner)
            best_cidx: int | None = None
            if doc_name in dense_best_chunks and dense_scores.get(doc_name, 0.0) >= 0.25:
                best_cidx = dense_best_chunks[doc_name][0]
            elif doc_name in bm25_best_chunks:
                best_cidx = bm25_best_chunks[doc_name][0]
            elif doc_name in dense_best_chunks:
                best_cidx = dense_best_chunks[doc_name][0]

            b_cid = ""
            b_head = ""
            b_excerpt = ""
            if best_cidx is not None:
                ch = self.chunks[best_cidx]
                b_cid = ch.chunk_id
                b_head = ch.heading
                b_excerpt = ch.text[:MAX_EXCERPT_CHARS]

            all_scored.append(
                ScoredDoc(
                    doc_name=doc_name,
                    total_score=round(total, 4),
                    trigger_score=round(trig_scores.get(doc_name, 0.0), 4),
                    bm25_score=round(bm25_scores.get(doc_name, 0.0), 4),
                    dense_score=round(dense_scores.get(doc_name, 0.0), 4),
                    graph_score=round(eff_g, 4),
                    matched_triggers=matched_map.get(doc_name, []),
                    high_specificity_trigger=high_spec_map.get(doc_name, False),
                    via_graph_from=graph_sources.get(doc_name, []),
                    gate_branch=gate_branches.get(doc_name, "graph_only"),
                    best_chunk_id=b_cid,
                    best_chunk_heading=b_head,
                    best_chunk_excerpt=b_excerpt,
                )
            )

        all_scored.sort(key=lambda x: (-x.total_score, x.doc_name))

        # 7. Mode-specific drop-off cliff + canonical wire-rendered hard budget enforcement (R11 + R14 + P2-5)
        selected: list[ScoredDoc] = []
        injected_docs: list[MemoryDoc] = []
        rendered_blocks: list[str] = []
        injected_chars = 0
        updated_docs: set[str] = set()
        oversized_doc_names: set[str] = set()
        join_sep_len = 2  # "\n\n" between rendered blocks in server.py

        if all_scored and all_scored[0].total_score >= profile.min_score:
            top_score = all_scored[0].total_score
            for cand in all_scored:
                doc = self.primary_docs[cand.doc_name]
                if len(selected) >= profile.max_files:
                    if cand.total_score >= profile.min_score:
                        dropped_candidates.append(
                            {
                                "doc_name": cand.doc_name,
                                "doc_sha256": doc.sha256[:16],
                                "score": cand.total_score,
                                "gate_branch": cand.gate_branch,
                                "drop_reason": "max_files_reached",
                            }
                        )
                    continue
                if cand.total_score < profile.min_score:
                    if len(dropped_candidates) < 12:
                        dropped_candidates.append(
                            {
                                "doc_name": cand.doc_name,
                                "doc_sha256": doc.sha256[:16],
                                "score": cand.total_score,
                                "gate_branch": cand.gate_branch,
                                "drop_reason": "below_threshold",
                            }
                        )
                    continue
                if (
                    selected
                    and cand.total_score < top_score * profile.dropoff_ratio
                    and not cand.high_specificity_trigger
                ):
                    dropped_candidates.append(
                        {
                            "doc_name": cand.doc_name,
                            "doc_sha256": doc.sha256[:16],
                            "score": cand.total_score,
                            "gate_branch": cand.gate_branch,
                            "drop_reason": "dropoff_cliff",
                        }
                    )
                    continue
                is_updated = cand.doc_name in session.injected_files
                sep_cost = join_sep_len if selected else 0
                rem_budget = profile.char_budget - injected_chars - sep_cost
                if selected and rem_budget < 500:
                    dropped_candidates.append(
                        {
                            "doc_name": cand.doc_name,
                            "doc_sha256": doc.sha256[:16],
                            "score": cand.total_score,
                            "gate_branch": cand.gate_branch,
                            "drop_reason": "budget_exceeded",
                        }
                    )
                    continue

                full_block = render_injected_doc_block(
                    cand, doc, is_updated=is_updated, is_oversized=False
                )
                if len(full_block) <= rem_budget and doc.char_count <= profile.char_budget:
                    block = full_block
                else:
                    if selected and rem_budget < 800:
                        dropped_candidates.append(
                            {
                                "doc_name": cand.doc_name,
                                "doc_sha256": doc.sha256[:16],
                                "score": cand.total_score,
                                "gate_branch": cand.gate_branch,
                                "drop_reason": "budget_exceeded",
                            }
                        )
                        continue
                    cap = max(200, min(rem_budget, profile.char_budget)) if not selected else rem_budget
                    block = render_injected_doc_block(
                        cand,
                        doc,
                        is_updated=is_updated,
                        is_oversized=True,
                        max_chars=cap,
                    )
                    if selected and (injected_chars + sep_cost + len(block) > profile.char_budget):
                        dropped_candidates.append(
                            {
                                "doc_name": cand.doc_name,
                                "doc_sha256": doc.sha256[:16],
                                "score": cand.total_score,
                                "gate_branch": cand.gate_branch,
                                "drop_reason": "budget_exceeded",
                            }
                        )
                        continue
                    oversized_doc_names.add(doc.name)

                if is_updated:
                    updated_docs.add(cand.doc_name)
                selected.append(cand)
                injected_docs.append(doc)
                rendered_blocks.append(block)
                injected_chars += sep_cost + len(block)
        else:
            for cand in all_scored[:5]:
                doc = self.primary_docs[cand.doc_name]
                dropped_candidates.append(
                    {
                        "doc_name": cand.doc_name,
                        "doc_sha256": doc.sha256[:16],
                        "score": cand.total_score,
                        "gate_branch": cand.gate_branch,
                        "drop_reason": "below_threshold",
                    }
                )

        # Update session state with turn-stamped seeds (P2-4)
        cur_turn = session.turn_index
        session.turn_index += 1
        session.turn_history.append(msg[:MAX_HISTORY_ENTRY_CHARS])
        if len(session.turn_history) > 10:
            session.turn_history = session.turn_history[-10:]
        if q_vec is not None:
            session.last_query_vec = q_vec
        for cand, doc in zip(selected, injected_docs):
            session.injected_files[cand.doc_name] = doc.sha256

        direct_above_min.sort(key=lambda x: (-x[1], x[0]))
        session.last_direct_hits = [n for n, _ in direct_above_min[:2]]
        if selected:
            direct_selected = [
                c.doc_name for c in selected if base_scores.get(c.doc_name, 0.0) >= profile.min_score
            ]
            seed_names = direct_selected[:2] if direct_selected else [selected[0].doc_name]
            session.active_seeds = [(n, cur_turn) for n in seed_names]
        elif deduped_above_min and session.last_direct_hits:
            # Refresh TTL only when current turn directly matched an already-injected doc
            session.active_seeds = [(n, cur_turn) for n in session.last_direct_hits[:2]]

        silence_reason = ""
        if not selected:
            if deduped_above_min:
                silence_reason = "all_deduped"
            elif not all_scored:
                silence_reason = "no_candidate"
            else:
                silence_reason = "below_threshold"

        latency_ms = (time.perf_counter() - t0) * 1000.0
        return RecallResult(
            selected=selected,
            injected_docs=injected_docs,
            injected_chars=injected_chars,
            latency_ms=round(latency_ms, 2),
            mode=active_mode,
            write_rules_reminder=write_reminder,
            debug_top_candidates=all_scored[:8],
            silence_reason=silence_reason,
            updated_docs=updated_docs,
            oversized_doc_names=oversized_doc_names,
            rendered_blocks=rendered_blocks,
            dropped_candidates=dropped_candidates[:12],
        )

    def search_stateless(
        self,
        query: str,
        *,
        mode: RetrievalMode = "precise",
    ) -> RecallResult:
        """Run the identical hybrid retrieval pipeline on an ephemeral stateless session (for shared-backend Pull baselines)."""
        ephemeral = SessionState(session_id="_stateless_search", client_id="_search", mode=mode)
        return self.recall(query, ephemeral, mode=mode)
