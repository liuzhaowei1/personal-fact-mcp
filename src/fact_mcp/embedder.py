from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Iterator, Literal

import numpy as np
from fastembed import TextEmbedding

from fact_mcp.config import EmbeddingConfig
from fact_mcp.models import DocChunk, MemoryDoc

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = 2
_CACHE_PUBLISH_THREAD_LOCK = threading.Lock()
_CACHE_KEEP_RECENT_GENS = 2
_CACHE_GC_GRACE_SEC = 30.0


@contextlib.contextmanager
def _cache_publish_lock(cache_dir: Path, prefix: str) -> Iterator[None]:
    """Serialize vector cache publishing + GC across threads and processes for the same prefix."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir / f"{prefix}.publish.lock"
    with _CACHE_PUBLISH_THREAD_LOCK:
        with lock_path.open("a+b") as lock_f:
            if os.name == "posix":
                import fcntl

                fcntl.flock(lock_f.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_f.fileno(), fcntl.LOCK_UN)
            else:  # pragma: no cover - Windows native path
                import msvcrt

                lock_f.seek(0)
                if lock_path.stat().st_size == 0:
                    lock_f.write(b"0")
                    lock_f.flush()
                lock_f.seek(0)
                msvcrt.locking(lock_f.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock_f.seek(0)
                    msvcrt.locking(lock_f.fileno(), msvcrt.LK_UNLCK, 1)


def _doc_chunks_digest(chunks: tuple[DocChunk, ...]) -> str:
    """Hash the exact ordered chunk texts encoded by the embedding model (includes INDEX meta)."""
    payload = json.dumps([ch.text for ch in chunks], ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class ChunkEmbedder:
    """Local CPU ONNX embedder with atomic, chunk-content-keyed disk cache."""

    def __init__(
        self,
        config: EmbeddingConfig,
        cache_dir: Path,
        *,
        vault_key: str = "default",
        strict_offline: bool = False,
    ) -> None:
        self.config = config
        self.cache_dir = cache_dir
        self.vault_key = vault_key
        self.strict_offline = strict_offline
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._model: TextEmbedding | None = None
        self.model_source: Literal["unloaded", "local_cache", "remote_or_default"] = "unloaded"
        self._cached_model_rev: str | None = None

    def model_revision(self) -> str:
        """Best-effort local weight revision fingerprint (bound into v2 cache manifest)."""
        if self._cached_model_rev is not None:
            return self._cached_model_rev
        rev = "unloaded"
        if self._model is not None:
            inner = getattr(self._model, "model", None)
            model_dir = getattr(inner, "model_dir", None) or getattr(self._model, "_model_dir", None)
            if model_dir:
                p = Path(str(model_dir))
                if p.exists():
                    parts: list[str] = [p.name]
                    for onnx_f in sorted(p.rglob("*.onnx")):
                        try:
                            st = onnx_f.stat()
                            parts.append(f"{onnx_f.name}:{st.st_size}")
                        except OSError:
                            pass
                    rev = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]
            if rev == "unloaded":
                rev = f"loaded:{self.config.model_name}"
        self._cached_model_rev = rev
        return rev

    @property
    def model(self) -> TextEmbedding:
        if self._model is None:
            try:
                self._model = TextEmbedding(
                    model_name=self.config.model_name,
                    threads=4,
                    local_files_only=True,
                )
                self.model_source = "local_cache"
            except Exception as local_exc:
                if self.strict_offline:
                    raise RuntimeError(
                        f"strict_startup: 无法从本地缓存加载模型 `{self.config.model_name}`: {local_exc}"
                    ) from local_exc
                logger.info(
                    "Local ONNX cache miss for %s (%s); loading via default fastembed resolver...",
                    self.config.model_name,
                    local_exc,
                )
                self._model = TextEmbedding(
                    model_name=self.config.model_name,
                    threads=4,
                )
                self.model_source = "remote_or_default"
            self._cached_model_rev = None
        return self._model

    def _cache_prefix(self) -> str:
        safe_name = self.config.model_name.replace("/", "__")
        return f"{safe_name}.{self.vault_key}"

    def _manifest_path(self) -> Path:
        return self.cache_dir / f"{self._cache_prefix()}.manifest.json"

    def embed_texts(self, texts: list[str], batch_size: int = 64) -> np.ndarray:
        if not texts:
            return np.zeros((0, 512), dtype=np.float32)
        batches: list[np.ndarray] = []
        step = max(1, int(batch_size))
        for start in range(0, len(texts), step):
            chunk = texts[start : start + step]
            vecs = list(self.model.embed(chunk))
            arr = np.asarray(vecs, dtype=np.float32)
            norms = np.linalg.norm(arr, axis=1, keepdims=True)
            norms = np.where(norms == 0, 1.0, norms)
            batches.append((arr / norms).astype(np.float32, copy=False))
        return np.vstack(batches) if len(batches) > 1 else batches[0]

    def embed_query(self, query: str) -> np.ndarray:
        trimmed = query.strip()
        if len(trimmed) > 256:
            # Head + tail quota (144 + 1 + 111 = 256) preserves opening intent AND trailing stacktrace/error
            trimmed = trimmed[:144] + "\n" + trimmed[-111:]
        prefixed = f"{self.config.query_prefix}{trimmed}"
        arr = self.embed_texts([prefixed])
        return arr[0]

    def _atomic_publish_cache(
        self,
        new_docs_manifest: dict[str, dict[str, object]],
        per_doc_vectors: dict[str, np.ndarray],
        dim: int,
    ) -> None:
        prefix = self._cache_prefix()
        manifest_path = self._manifest_path()
        with _cache_publish_lock(self.cache_dir, prefix):
            prev_vec_name: str | None = None
            if manifest_path.exists():
                try:
                    prev_m = json.loads(manifest_path.read_text(encoding="utf-8"))
                    if isinstance(prev_m, dict) and isinstance(prev_m.get("vectors_file"), str):
                        prev_vec_name = prev_m["vectors_file"]
                except Exception:
                    prev_vec_name = None

            gen_tag = secrets.token_hex(6)
            vec_filename = f"{prefix}.vectors.{gen_tag}.npz"
            vec_final = self.cache_dir / vec_filename
            vec_tmp = self.cache_dir / f".{vec_filename}.tmp.{os.getpid()}.{secrets.token_hex(4)}"

            # 1. Atomically publish vectors generation file via open fd + fsync
            fd = os.open(str(vec_tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                with os.fdopen(fd, "wb") as f:
                    np.savez(f, **per_doc_vectors)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(vec_tmp, vec_final)
            except Exception:
                vec_tmp.unlink(missing_ok=True)
                raise

            # 2. Atomically publish manifest pointing to the new vectors generation
            manifest_obj = {
                "schema_version": CACHE_SCHEMA_VERSION,
                "model_name": self.config.model_name,
                "model_revision": self.model_revision(),
                "vault_key": self.vault_key,
                "dim": dim,
                "vectors_file": vec_filename,
                "docs": new_docs_manifest,
            }
            man_tmp = self.cache_dir / f".{manifest_path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}"
            fd_m = os.open(str(man_tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                with os.fdopen(fd_m, "w", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(manifest_obj, ensure_ascii=False, indent=2) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(man_tmp, manifest_path)
            except Exception:
                man_tmp.unlink(missing_ok=True)
                vec_final.unlink(missing_ok=True)
                raise

            # 3. Delayed GC: preserve current, immediate previous, newest N generations, and within grace window
            now = time.time()
            keep_names = {vec_filename}
            if prev_vec_name:
                keep_names.add(prev_vec_name)
            candidates: list[tuple[float, Path]] = []
            for p in self.cache_dir.glob(f"{prefix}.vectors.*.npz"):
                try:
                    candidates.append((p.stat().st_mtime, p))
                except OSError:
                    continue
            candidates.sort(key=lambda item: item[0], reverse=True)
            for idx, (mtime, old_vec) in enumerate(candidates):
                if old_vec.name in keep_names or idx < _CACHE_KEEP_RECENT_GENS:
                    continue
                if (now - mtime) < _CACHE_GC_GRACE_SEC:
                    continue
                old_vec.unlink(missing_ok=True)

    def build_or_load_chunk_index(
        self, primary_docs: dict[str, MemoryDoc]
    ) -> tuple[list[DocChunk], np.ndarray]:
        """Load cached per-doc chunk vectors; re-embed when chunk text, INDEX meta, or model changes."""
        manifest_path = self._manifest_path()
        cached_docs: dict[str, dict[str, object]] = {}
        cached_npz: dict[str, np.ndarray] = {}
        cached_dim: int | None = None

        if manifest_path.exists():
            try:
                raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if (
                    isinstance(raw_manifest, dict)
                    and raw_manifest.get("schema_version") == CACHE_SCHEMA_VERSION
                    and raw_manifest.get("model_name") == self.config.model_name
                    and raw_manifest.get("vault_key") == self.vault_key
                ):
                    vec_name = str(raw_manifest.get("vectors_file", ""))
                    vec_path = self.cache_dir / vec_name if vec_name else None
                    if vec_path is not None and vec_path.exists():
                        docs_obj = raw_manifest.get("docs")
                        if isinstance(docs_obj, dict):
                            cached_docs = docs_obj
                        raw_dim = raw_manifest.get("dim")
                        cached_dim = int(raw_dim) if isinstance(raw_dim, int) and raw_dim > 0 else None
                        with np.load(vec_path) as data:
                            cached_npz = {k: np.asarray(data[k], dtype=np.float32) for k in data.files}
            except Exception as exc:
                logger.warning("Failed to load embedding cache, rebuilding: %s", exc)
                cached_docs = {}
                cached_npz = {}
                cached_dim = None

        all_chunks: list[DocChunk] = []
        per_doc_vectors: dict[str, np.ndarray] = {}
        new_docs_manifest: dict[str, dict[str, object]] = {}
        dirty_docs: list[tuple[MemoryDoc, str]] = []
        detected_dim: int | None = cached_dim

        for doc_name in sorted(primary_docs):
            doc = primary_docs[doc_name]
            all_chunks.extend(doc.chunks)
            chunks_sha = _doc_chunks_digest(doc.chunks)
            entry = cached_docs.get(doc_name)
            arr = cached_npz.get(doc_name)

            valid_cached = (
                isinstance(entry, dict)
                and entry.get("chunks_sha256") == chunks_sha
                and entry.get("chunk_count") == len(doc.chunks)
                and arr is not None
                and arr.ndim == 2
                and arr.shape[0] == len(doc.chunks)
                and arr.shape[1] > 0
                and bool(np.isfinite(arr).all())
                and (detected_dim is None or arr.shape[1] == detected_dim)
            )
            if valid_cached and arr is not None:
                if detected_dim is None:
                    detected_dim = int(arr.shape[1])
                per_doc_vectors[doc_name] = arr
                new_docs_manifest[doc_name] = entry  # type: ignore[assignment]
            else:
                dirty_docs.append((doc, chunks_sha))

        deleted_docs_present = set(cached_docs.keys()) - set(primary_docs.keys())

        if dirty_docs:
            texts_to_embed: list[str] = []
            spans: list[tuple[str, str, int, int]] = []
            for doc, chunks_sha in dirty_docs:
                start = len(texts_to_embed)
                for ch in doc.chunks:
                    texts_to_embed.append(ch.text)
                spans.append((doc.name, chunks_sha, start, len(texts_to_embed)))

            encoded = self.embed_texts(texts_to_embed)
            if encoded.ndim == 2 and encoded.shape[1] > 0:
                detected_dim = int(encoded.shape[1])

            for name, chunks_sha, start, end in spans:
                per_doc_vectors[name] = encoded[start:end]
                new_docs_manifest[name] = {
                    "chunks_sha256": chunks_sha,
                    "chunk_count": end - start,
                }

        dim = detected_dim or 512
        if dirty_docs or deleted_docs_present or not manifest_path.exists():
            self._atomic_publish_cache(new_docs_manifest, per_doc_vectors, dim)

        ordered_matrices = [
            per_doc_vectors[name]
            for name in sorted(primary_docs)
            if len(primary_docs[name].chunks) > 0
        ]
        if not ordered_matrices:
            return all_chunks, np.zeros((0, dim), dtype=np.float32)
        matrix = np.vstack(ordered_matrices).astype(np.float32, copy=False)
        if matrix.shape[0] != len(all_chunks):
            raise RuntimeError(
                f"Embedding matrix row count mismatch: {matrix.shape[0]} != {len(all_chunks)}"
            )
        return all_chunks, matrix
