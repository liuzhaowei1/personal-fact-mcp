from __future__ import annotations

import asyncio
import base64
import contextlib
import difflib
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Literal

import yaml

from fact_mcp.approval import (
    ApprovalBroker,
    ApprovalFn,
    request_windows_approval,
)
from fact_mcp.config import AppConfig
from fact_mcp.fs_guard import (
    PathBoundaryError,
    is_archive_name,
    resolve_contained_path,
)
from fact_mcp.inspector import BACKTICK_INDEX_ROW_RE, TABLE_SEP_RE, normalize_target
from fact_mcp.parser import Corpus, INDEX_ROW_RE, split_frontmatter
from fact_mcp.retriever import SessionState

logger = logging.getLogger(__name__)

YAML_RESERVED_START = tuple("`*&!%@|>-?#,[]{}")
TIME_SENSITIVE_RE = re.compile(
    r"(?:目前|当前|最新|已完成|已部署|已上线|现阶段|最近|版本号|已开源)"
)
SNAPSHOT_LINE_RE = re.compile(r"^>\s*快照\s+\d{4}-\d{2}-\d{2}", re.MULTILINE)
BACKTICK_WIKILINK_RE = re.compile(r"`\[\[([^\[\]\n]+)\]\]`")

MAX_PROPOSAL_BYTES = 262_144  # 256 KiB cap for content/old_text/new_text/diff
MAX_SUMMARY_BYTES = 1024
JOURNAL_SCHEMA_VERSION = 2
_COMMIT_THREAD_LOCK = threading.Lock()


class _NoDuplicateKeysLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate mapping keys."""


def _construct_mapping_no_dup(
    loader: _NoDuplicateKeysLoader, node: yaml.nodes.MappingNode, deep: bool = False
) -> dict[object, object]:
    mapping: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_NoDuplicateKeysLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_no_dup,
)


@dataclass(frozen=True)
class _WriteOp:
    raw_path: Path
    path: Path
    root: Path
    root_kind: Literal["memory_dir", "index_root"]
    rel_path: str
    existed: bool
    baseline_sha256: str | None
    new_text: str
    post_sha256: str
    is_create: bool


def _normalize_lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _normalized_bytes(text: str) -> bytes:
    normalized = _normalize_lf(text)
    if not normalized.endswith("\n"):
        normalized += "\n"
    return normalized.encode("utf-8")


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _safe_file_mode(path: Path) -> int | None:
    if os.name != "posix":
        return None
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def _verify_rules_gate(config: AppConfig, session: SessionState) -> str | None:
    """Verify writing_rules_path exists, is safely contained, and matches session's read hash."""
    if not session.rules_read or not session.rules_read_sha256:
        return (
            "REJECTED [MEMORY_GATE]: 本会话尚未完整读取写作规则文件（`memory-writing-rules`）。"
            "请先调用 `memory_read(session_id=..., target=\"memory-writing-rules\")`（不要传 section 参数），"
            "读完后再重新提交提案。"
        )
    raw_rules = config.paths.writing_rules_path
    rules_root = raw_rules.parent.resolve()
    try:
        resolved_rules = resolve_contained_path(rules_root, raw_rules, allow_missing=False)
    except (PathBoundaryError, FileNotFoundError):
        return (
            "REJECTED [MEMORY_GATE]: 写作规则文件缺失或路径越界，已中止提交。"
            "请先修复写作规则文件并重新完整读取。"
        )
    if not resolved_rules.is_file():
        return "REJECTED [MEMORY_GATE]: 写作规则文件不存在，已中止提交。"
    cur_rules_sha = hashlib.sha256(
        resolved_rules.read_text(encoding="utf-8").encode("utf-8")
    ).hexdigest()
    if session.rules_read_sha256 != cur_rules_sha:
        return (
            "REJECTED [MEMORY_GATE]: 写作规则文件自上次读取后已更新，请重新调用 "
            "`memory_read(session_id=..., target=\"memory-writing-rules\")` 完整读取最新版后再提交。"
        )
    return None


def has_pending_recovery(cache_dir: Path) -> bool:
    """Return True if an unresolved pending_commit.json blocks new writes."""
    return (cache_dir / "pending_commit.json").exists()


def _validate_frontmatter(raw_text: str) -> str | None:
    """Return error message if frontmatter is missing, malformed, has duplicate keys, or invalid types."""
    if not raw_text.startswith("---\n"):
        return "缺少标准 YAML frontmatter（必须以 `---` 开头，含 name / description / type）。"
    end_idx = raw_text.find("\n---\n", 4)
    if end_idx == -1:
        return "YAML frontmatter 缺少闭合的 `---` 行。"
    fm_block = raw_text[4:end_idx]

    for lineno, line in enumerate(fm_block.splitlines(), start=2):
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        if line.startswith(" ") or line.startswith("\t"):
            continue
        key, val = line.split(":", 1)
        val_s = val.strip()
        if not val_s:
            continue
        if val_s[0] in ("'", '"'):
            continue
        if val_s[0] in YAML_RESERVED_START:
            return (
                f"YAML frontmatter 第 {lineno} 行 `{key.strip()}` 的值以保留字符 "
                f"`{val_s[0]}` 开头（会破坏 Obsidian 属性解析）。请移到句中或用双引号包裹。"
            )

    try:
        loaded = yaml.load(fm_block, Loader=_NoDuplicateKeysLoader)
    except yaml.YAMLError as exc:
        return f"YAML frontmatter 解析失败：{exc}"
    if not isinstance(loaded, dict):
        return "YAML frontmatter 必须为键值对映射。"
    name_val = loaded.get("name")
    desc_val = loaded.get("description")
    if not isinstance(name_val, str) or not name_val.strip():
        return "YAML frontmatter 的 `name` 必须为非空字符串。"
    if not isinstance(desc_val, str) or not desc_val.strip():
        return "YAML frontmatter 的 `description` 必须为非空字符串。"
    if "type" in loaded:
        type_val = loaded.get("type")
        if not isinstance(type_val, str) or not type_val.strip():
            return "YAML frontmatter 的 `type` 必须为非空字符串。"
    return None


def _validate_index_table(
    index_text: str,
    memory_dir: Path,
    *,
    creating_target: str | None = None,
) -> str | None:
    """Validate entire INDEX.md 3-column contract, uniqueness, and target existence."""
    seen_names: set[str] = set()
    in_table_body = False
    for lineno, line in enumerate(index_text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped.startswith("|"):
            in_table_body = False
            continue
        if BACKTICK_INDEX_ROW_RE.match(stripped):
            return f"INDEX.md 第 {lineno} 行首列 `[[...]]` 被反引号包裹（下游会静默丢行）。"
        if TABLE_SEP_RE.match(stripped):
            in_table_body = True
            continue
        if not in_table_body:
            # Header line of a Markdown table — still validate if it looks like a data row containing [[...]]
            if "[[" not in stripped:
                continue
        m = INDEX_ROW_RE.match(stripped)
        if not m:
            return (
                f"INDEX.md 第 {lineno} 行不符合三列契约 "
                "`| [⚠️ ][[文件名]] | 主题 | 触发词 |`。"
            )
        row_name = m.group(2).strip()
        if row_name in seen_names:
            return f"INDEX.md 第 {lineno} 行存在重复索引条目：`[[{row_name}]]`。"
        seen_names.add(row_name)
        if creating_target is not None and row_name == creating_target:
            continue
        try:
            target_p = resolve_contained_path(
                memory_dir, memory_dir / f"{row_name}.md", allow_missing=True
            )
            exists = target_p.exists() and target_p.is_file()
        except PathBoundaryError:
            exists = False
        if not exists:
            return f"INDEX.md 第 {lineno} 行指向不存在或越界的文件：`[[{row_name}]]`。"
    return None


def _collect_soft_warnings(
    corpus: Corpus,
    config: AppConfig,
    new_text: str,
    diff_text: str,
    target_name: str,
) -> list[str]:
    warnings: list[str] = []
    added_lines = "\n".join(
        line[1:]
        for line in diff_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    if TIME_SENSITIVE_RE.search(added_lines) and not SNAPSHOT_LINE_RE.search(added_lines):
        warnings.append(
            "新增内容包含时间/状态敏感词（如「目前/当前/已完成/最新」），"
            "但未检测到独立的 `> 快照 YYYY-MM-DD：` 行（写前二问提醒）。"
        )
    is_archive = is_archive_name(target_name, config.governance.archive_suffixes)
    if not is_archive and target_name != "INDEX" and len(new_text) > 8000:
        warnings.append(
            f"目标主文件写入后将达 {len(new_text)} 字符（超过 8,000 字符线），请确认是否需按消费场合拆分。"
        )
    _, body = split_frontmatter(new_text)
    bad_ptrs = [
        m.group(1)
        for m in BACKTICK_WIKILINK_RE.finditer(body)
        if m.group(1) in corpus.docs
    ]
    if bad_ptrs:
        warnings.append(
            f"正文中有指向真实记忆的指针被反引号包裹（OB 点不动）：{', '.join(bad_ptrs[:5])}"
        )
    return warnings


def _prepare_index_update(
    index_text: str, domain: str, index_row: str
) -> tuple[str | None, str | None, str | None]:
    """Return (new_index_text, index_diff, error_msg)."""
    row_s = index_row.strip()
    if not INDEX_ROW_RE.match(row_s):
        return (
            None,
            None,
            "INDEX 行格式违规：必须严格符合三列裸指针 `| [⚠️ ][[文件名]] | 主题 | 触发词 |`（首列禁包反引号）。",
        )
    if not domain.strip():
        return None, None, "提供 `index_row` 时必须同时提供 `index_domain`（如 `个人项目与副业`）。"

    lines = index_text.splitlines()
    header_target = f"## {domain.strip()}"
    domain_idx = -1
    for i, line in enumerate(lines):
        if line.strip() == header_target:
            domain_idx = i
            break
    if domain_idx == -1:
        return None, None, f"未在 INDEX.md 中找到域标题 `{header_target}`。"

    insert_at = domain_idx + 1
    for j in range(domain_idx + 1, len(lines)):
        if lines[j].startswith("## "):
            break
        if lines[j].lstrip().startswith("|"):
            insert_at = j + 1

    new_lines = lines[:insert_at] + [row_s] + lines[insert_at:]
    new_index_text = "\n".join(new_lines) + "\n"
    diff = "".join(
        difflib.unified_diff(
            index_text.splitlines(keepends=True),
            new_index_text.splitlines(keepends=True),
            fromfile="a/INDEX.md",
            tofile="b/INDEX.md",
            n=2,
        )
    )
    return new_index_text, diff, None


@contextlib.contextmanager
def _cross_process_commit_lock(cache_dir: Path) -> Iterator[None]:
    """Acquire intra-process + cross-process exclusive commit lock."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    lock_path = cache_dir / "commit.lock"
    with _COMMIT_THREAD_LOCK:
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


def _stage_exclusive_temp_lf(
    path: Path, text: str, *, mode: int | None = None
) -> Path:
    """Create a unique exclusive temp file next to `path`, write UTF-8 LF, preserve mode, and fsync."""
    data = _normalized_bytes(text)
    target_mode = mode if mode is not None else _safe_file_mode(path)
    open_mode = 0o600 if target_mode is not None else 0o644
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(8):
        tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(6)}")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(tmp_path), flags, open_mode)
        except FileExistsError:
            continue
        try:
            if os.name == "posix" and target_mode is not None:
                os.fchmod(fd, target_mode)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            return tmp_path
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    raise RuntimeError(f"无法为 {path} 创建独占临时文件")


def _replace_file(tmp_path: Path, dst_path: Path, *, exclusive: bool = False) -> None:
    """Atomic single-file replacement hook (uses exclusive hardlink on POSIX for create)."""
    if exclusive:
        if os.name == "posix":
            try:
                os.link(tmp_path, dst_path)
                tmp_path.unlink(missing_ok=True)
                return
            except FileExistsError:
                raise
            except OSError:
                # Fallback on filesystems without hardlink support after re-checking existence
                if dst_path.exists():
                    raise FileExistsError(str(dst_path))
        else:
            if dst_path.exists():
                raise FileExistsError(str(dst_path))
    os.replace(tmp_path, dst_path)


def _write_pending_journal(
    cache_dir: Path,
    proposal_id: str,
    memory_dir: Path,
    index_root: Path,
    entries: list[dict[str, object]],
) -> Path:
    """Persist schema-v2 relative-path + hash-bound rollback record (mode 0o600)."""
    journal_path = cache_dir / "pending_commit.json"
    payload = json.dumps(
        {
            "schema_version": JOURNAL_SCHEMA_VERSION,
            "proposal_id": proposal_id,
            "vault_roots": {
                "memory_dir": str(memory_dir.resolve()),
                "index_root": str(index_root.resolve()),
            },
            "entries": entries,
        },
        ensure_ascii=False,
        indent=2,
    )
    tmp_j = _stage_exclusive_temp_lf(journal_path, payload, mode=0o600)
    os.replace(tmp_j, journal_path)
    return journal_path


def _atomic_write_bytes_with_mode(dst: Path, raw: bytes, mode: int | None) -> None:
    target_mode = mode if mode is not None else _safe_file_mode(dst)
    open_mode = 0o600 if target_mode is not None else 0o644
    tmp_r = dst.with_name(f".{dst.name}.rb.{os.getpid()}.{secrets.token_hex(4)}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(str(tmp_r), flags, open_mode)
    try:
        if os.name == "posix" and target_mode is not None:
            os.fchmod(fd, target_mode)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_r, dst)
    finally:
        tmp_r.unlink(missing_ok=True)


def _restore_from_journal_entries(
    entries: list[dict[str, object]],
    *,
    allowed_roots: dict[str, Path],
    conditional: bool = True,
) -> list[str]:
    """Restore files strictly within `allowed_roots`; returns list of conflict reasons if any."""
    conflicts: list[str] = []
    for entry in reversed(entries):
        root_kind = str(entry.get("root_kind", ""))
        rel_path = str(entry.get("rel_path", ""))
        allowed_root = allowed_roots.get(root_kind)
        if allowed_root is None or not rel_path or Path(rel_path).is_absolute():
            conflicts.append(f"非法日志条目 root_kind={root_kind!r} rel_path={rel_path!r}")
            continue
        try:
            dst = resolve_contained_path(
                allowed_root, allowed_root / rel_path, allow_missing=True
            )
        except PathBoundaryError:
            conflicts.append(f"日志条目路径越界：{rel_path}")
            continue

        existed = bool(entry.get("existed", False))
        pre_b64 = entry.get("pre_b64")
        pre_sha = entry.get("pre_sha256")
        post_sha = entry.get("post_sha256")
        raw_mode = entry.get("pre_mode")
        pre_mode = int(raw_mode) if isinstance(raw_mode, int) else None

        if existed:
            if not isinstance(pre_b64, str) or not isinstance(pre_sha, str) or not isinstance(post_sha, str):
                conflicts.append(f"日志条目缺少前镜像或哈希：{rel_path}")
                continue
            raw = base64.b64decode(pre_b64.encode("ascii"))
            if hashlib.sha256(raw).hexdigest() != pre_sha:
                conflicts.append(f"日志前镜像校验失败：{rel_path}")
                continue
            if conditional:
                if not dst.exists():
                    conflicts.append(f"目标已缺失（疑为人工删除），已保留现场：{rel_path}")
                    continue
                cur_sha = _file_sha256(dst)
                if cur_sha == pre_sha:
                    # Step never swapped; already at pre-image
                    continue
                if cur_sha != post_sha:
                    conflicts.append(
                        f"目标 `{rel_path}` 在崩溃后已被外部修订为第三版本，拒绝覆盖以保护用户改动"
                    )
                    continue
            _atomic_write_bytes_with_mode(dst, raw, pre_mode)
        else:
            if not isinstance(post_sha, str):
                conflicts.append(f"新建日志条目缺少 post_sha256：{rel_path}")
                continue
            if not dst.exists():
                continue
            if conditional:
                cur_sha = _file_sha256(dst)
                if cur_sha != post_sha:
                    conflicts.append(
                        f"新建目标 `{rel_path}` 内容与本次事务产物不符（疑为人工修订），拒绝删除"
                    )
                    continue
            dst.unlink(missing_ok=True)
    return conflicts


def recover_pending_commit(
    cache_dir: Path,
    *,
    memory_dir: Path,
    index_root: Path,
) -> tuple[str, str | None]:
    """Recover and conditionally roll back any interrupted commit.

    Returns `(status, message)` where status is one of:
    - `"none"`: no pending journal
    - `"recovered"`: safely rolled back and journal removed
    - `"recovery_required"`: unsafe/conflicting state; journal preserved & writes paused
    """
    journal_path = cache_dir / "pending_commit.json"
    if not journal_path.exists():
        return "none", None
    with _cross_process_commit_lock(cache_dir):
        if not journal_path.exists():
            return "none", None
        try:
            data = json.loads(journal_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema_version") != JOURNAL_SCHEMA_VERSION:
                msg = (
                    "检测到不兼容或损坏的 pending_commit.json（非 v2 协议），"
                    "已保留现场并暂停写入，请人工核查后处理。"
                )
                logger.error(msg)
                return "recovery_required", msg

            roots = data.get("vault_roots")
            expected_mem = str(memory_dir.resolve())
            expected_idx = str(index_root.resolve())
            if (
                not isinstance(roots, dict)
                or roots.get("memory_dir") != expected_mem
                or roots.get("index_root") != expected_idx
            ):
                msg = (
                    "pending_commit.json 的 vault_roots 与当前配置不匹配，"
                    "拒绝跨库回滚，已保留日志并暂停写入。"
                )
                logger.error(msg)
                return "recovery_required", msg

            pid = str(data.get("proposal_id", "unknown"))
            entries = list(data.get("entries") or [])
            if not entries:
                journal_path.unlink(missing_ok=True)
                return "recovered", f"已清理空 pending_commit.json（proposal_id={pid}）。"

            allowed_roots = {
                "memory_dir": memory_dir.resolve(),
                "index_root": index_root.resolve(),
            }
            conflicts = _restore_from_journal_entries(
                entries, allowed_roots=allowed_roots, conditional=True
            )
            if conflicts:
                msg = (
                    f"启动恢复检测到冲突或人工第三版修订（proposal_id={pid}）："
                    f"{'；'.join(conflicts)}。已保留原文件与 pending_commit.json，后续写入将暂停直至人工处理。"
                )
                logger.error(msg)
                return "recovery_required", msg

            journal_path.unlink(missing_ok=True)
            msg = f"已安全回滚上次异常中断的未完成提交（proposal_id={pid}，共 {len(entries)} 个文件）。"
            logger.warning(msg)
            return "recovered", msg
        except Exception as exc:
            msg = f"启动恢复 pending_commit.json 失败（{exc}），已保留日志并暂停写入。"
            logger.error(msg)
            return "recovery_required", msg


def _commit_write_ops(
    config: AppConfig,
    session: SessionState,
    proposal_id: str,
    ops: list[_WriteOp],
) -> tuple[bool, str]:
    """Verify recovery gate, rules hash, containment & baselines under lock, then atomically commit."""
    cache_dir = config.paths.cache_dir
    memory_dir = config.paths.memory_dir.resolve()
    index_root = config.paths.index_path.parent.resolve()
    allowed_roots = {"memory_dir": memory_dir, "index_root": index_root}

    with _cross_process_commit_lock(cache_dir):
        if has_pending_recovery(cache_dir):
            return (
                False,
                "ERROR [RECOVERY_REQUIRED]: 存在未解决的 `pending_commit.json`（上次提交/恢复异常），"
                "已暂停写入以防覆盖日志或损坏数据；请先人工核对文件并清理日志。",
            )

        # 0. Re-verify writing rules gate right before committing (P1-5)
        rules_err = _verify_rules_gate(config, session)
        if rules_err is not None:
            return False, rules_err

        # 1. Re-verify path containment (from raw un-resolved path) and baselines (TOCTOU guard)
        for op in ops:
            try:
                resolved = resolve_contained_path(op.root, op.raw_path, allow_missing=True)
            except PathBoundaryError:
                return False, f"REJECTED [PATH_TRAVERSAL]: 提交前路径复核越界：{op.rel_path}"

            exists_now = resolved.exists()
            if op.is_create and exists_now:
                return (
                    False,
                    f"REJECTED [CONFLICT]: `{op.rel_path}` 在审批等待期间已被创建，已中止落盘（proposal_id={proposal_id}）。",
                )
            if not op.is_create:
                if exists_now != op.existed:
                    return (
                        False,
                        f"REJECTED [CONFLICT]: `{op.rel_path}` 在审批等待期间存在状态变化，已中止落盘（proposal_id={proposal_id}）。",
                    )
                if exists_now and op.baseline_sha256 is not None:
                    cur_sha = _file_sha256(resolved)
                    if cur_sha != op.baseline_sha256:
                        return (
                            False,
                            f"REJECTED [CONFLICT]: `{op.rel_path}` 在审批等待期间已被外部修改，"
                            f"已中止落盘以防覆盖；请重新读取最新版后再次提交（proposal_id={proposal_id}）。",
                        )

        # 2. Capture ALL pre-images & stage ALL temp files before touching any target
        staged: list[tuple[_WriteOp, Path, dict[str, object]]] = []
        journal_path: Path | None = None
        journal_entries: list[dict[str, object]] = []
        keep_journal = False
        try:
            for op in ops:
                pre_b64: str | None = None
                pre_sha: str | None = None
                pre_mode: int | None = None
                if op.existed and op.path.exists():
                    pre_bytes = op.path.read_bytes()
                    pre_sha = hashlib.sha256(pre_bytes).hexdigest()
                    if op.baseline_sha256 is not None and pre_sha != op.baseline_sha256:
                        return (
                            False,
                            f"REJECTED [CONFLICT]: `{op.rel_path}` 在暂存前发生外部修改，已中止落盘（proposal_id={proposal_id}）。",
                        )
                    pre_b64 = base64.b64encode(pre_bytes).decode("ascii")
                    pre_mode = _safe_file_mode(op.path)
                entry: dict[str, object] = {
                    "root_kind": op.root_kind,
                    "rel_path": op.rel_path,
                    "existed": op.existed,
                    "pre_sha256": pre_sha,
                    "post_sha256": op.post_sha256,
                    "pre_mode": pre_mode,
                    "pre_b64": pre_b64,
                }
                journal_entries.append(entry)
                staged.append(
                    (op, _stage_exclusive_temp_lf(op.path, op.new_text, mode=pre_mode), entry)
                )

            if len(ops) > 1:
                journal_path = _write_pending_journal(
                    cache_dir, proposal_id, memory_dir, index_root, journal_entries
                )
                # Once journal is written, keep it by default unless commit OR rollback cleanly finishes
                keep_journal = True

            # 3. Swap staged files into place under unified exception boundary
            committed_entries: list[dict[str, object]] = []
            for op, tmp_path, entry in staged:
                try:
                    if op.is_create:
                        _replace_file(tmp_path, op.path, exclusive=True)
                    else:
                        _replace_file(tmp_path, op.path)
                    committed_entries.append(entry)
                except FileExistsError:
                    if committed_entries:
                        try:
                            rb_conflicts = _restore_from_journal_entries(
                                committed_entries, allowed_roots=allowed_roots, conditional=True
                            )
                            if rb_conflicts:
                                raise RuntimeError("；".join(rb_conflicts))
                            keep_journal = False
                        except Exception as rb_exc:
                            keep_journal = True
                            logger.error(
                                "Rollback failed after create conflict (preserving pending_commit.json): %s",
                                rb_exc,
                            )
                            return (
                                False,
                                f"ERROR [RECOVERY_REQUIRED]: `{op.rel_path}` 并发创建冲突且自动回滚失败（{rb_exc}），"
                                f"已保留 pending_commit.json 并暂停后续写入（proposal_id={proposal_id}）。",
                            )
                    else:
                        keep_journal = False
                    return (
                        False,
                        f"REJECTED [CONFLICT]: `{op.rel_path}` 在落盘瞬间被外部并发创建，已中止提交（proposal_id={proposal_id}）。",
                    )
                except Exception as exc:
                    logger.error(
                        "Commit failed on %s (proposal_id=%s): %s; rolling back %d files",
                        op.rel_path,
                        proposal_id,
                        exc,
                        len(committed_entries),
                    )
                    if committed_entries:
                        try:
                            rb_conflicts = _restore_from_journal_entries(
                                committed_entries, allowed_roots=allowed_roots, conditional=True
                            )
                            if rb_conflicts:
                                raise RuntimeError("；".join(rb_conflicts))
                            keep_journal = False
                        except Exception as rb_exc:
                            keep_journal = True
                            logger.error(
                                "Rollback failed (preserving pending_commit.json): %s", rb_exc
                            )
                            return (
                                False,
                                f"ERROR [RECOVERY_REQUIRED]: 写入 `{op.rel_path}` 失败（{exc}），且自动回滚失败（{rb_exc}）；"
                                f"已保留 pending_commit.json 并暂停后续写入，请人工核对文件状态（proposal_id={proposal_id}）。",
                            )
                    else:
                        keep_journal = False
                    return (
                        False,
                        f"ERROR [COMMIT_FAILED]: 写入 `{op.rel_path}` 失败（{exc}），已回滚本次提交（proposal_id={proposal_id}）。",
                    )

            keep_journal = False
            if journal_path is not None:
                journal_path.unlink(missing_ok=True)
            return True, ""
        finally:
            for _op, tmp_path, _entry in staged:
                tmp_path.unlink(missing_ok=True)
            if journal_path is not None and not keep_journal and journal_path.exists():
                journal_path.unlink(missing_ok=True)


def _prepare_proposal_sync(
    corpus: Corpus,
    config: AppConfig,
    session: SessionState,
    action: str,
    target: str,
    summary: str,
    content: str,
    old_text: str,
    new_text: str,
    index_domain: str,
    index_row: str,
) -> tuple[str | None, dict[str, object] | None, list[_WriteOp], list[str], str, str]:
    """Run all sync pre-approval checks, diffing, and baseline capture off the event loop."""
    # 0. Recovery circuit-breaker & size limits (P0-4 + P1-10)
    if has_pending_recovery(config.paths.cache_dir):
        return (
            "ERROR [RECOVERY_REQUIRED]: 检测到未解决的 `pending_commit.json`（上次提交或恢复异常），"
            "已暂停写入以防数据损坏；请先人工核对文件并清理日志。",
            None,
            [],
            [],
            "",
            "",
        )
    if len(summary.encode("utf-8")) > MAX_SUMMARY_BYTES:
        return (
            f"REJECTED [PAYLOAD_TOO_LARGE]: `summary` 超过上限（{MAX_SUMMARY_BYTES} 字节）。",
            None,
            [],
            [],
            "",
            "",
        )
    for field_name, val in (
        ("content", content),
        ("old_text", old_text),
        ("new_text", new_text),
    ):
        if len(val.encode("utf-8")) > MAX_PROPOSAL_BYTES:
            return (
                f"REJECTED [PAYLOAD_TOO_LARGE]: `{field_name}` 超过单次写入上限（{MAX_PROPOSAL_BYTES} 字节）。",
                None,
                [],
                [],
                "",
                "",
            )

    # 1. Client permission check
    perm = config.clients.get(
        session.client_id, config.clients.get("default", "readonly")
    )
    if perm != "approvable_write":
        return (
            f"REJECTED [PERMISSION]: 客户端 `{session.client_id}` 当前权限为 `{perm}`（只读消费），"
            "不允许发起记忆写入提案。",
            None,
            [],
            [],
            "",
            "",
        )

    # 2. memory-gate hard refusal (bound to configured writing_rules_path + hash)
    rules_err = _verify_rules_gate(config, session)
    if rules_err is not None:
        return rules_err, None, [], [], "", ""

    # 3. Resolve & contain target path
    clean_target, _ = normalize_target(target)
    if not clean_target:
        return "REJECTED [INVALID_TARGET]: target 不能为空。", None, [], [], "", ""

    memory_dir = config.paths.memory_dir.resolve()
    raw_target_path = memory_dir / f"{clean_target}.md"
    try:
        target_path = resolve_contained_path(
            memory_dir, raw_target_path, allow_missing=True
        )
    except PathBoundaryError:
        return f"REJECTED [PATH_TRAVERSAL]: 目标路径越界：{target}", None, [], [], "", ""

    raw_index_path = config.paths.index_path
    allowed_idx_root = raw_index_path.parent.resolve()
    try:
        resolved_index_path = resolve_contained_path(
            allowed_idx_root, raw_index_path, allow_missing=True
        )
    except PathBoundaryError:
        resolved_index_path = None
    is_editing_index = clean_target == "INDEX" or (
        resolved_index_path is not None and target_path == resolved_index_path
    )
    if is_editing_index and index_row.strip():
        return (
            "REJECTED [INVALID_ACTION]: 直接编辑 `INDEX.md` 时请勿同时提供 `index_row`（避免同路径双写冲突）。",
            None,
            [],
            [],
            "",
            "",
        )

    act = action.strip().lower()
    if act not in ("create", "update", "patch"):
        return (
            f"REJECTED [INVALID_ACTION]: 不支持的 action `{action}`，仅支持 create / update / patch。",
            None,
            [],
            [],
            "",
            "",
        )

    existed = target_path.exists()
    baseline_sha: str | None = _file_sha256(target_path) if existed else None
    old_file_text = ""

    if act == "create":
        if existed:
            return (
                f"REJECTED [EXISTS]: `{clean_target}.md` 已存在，请改用 action=`update` 或 `patch`。",
                None,
                [],
                [],
                "",
                "",
            )
        if not content.strip():
            return "REJECTED [EMPTY]: action=`create` 必须提供 `content`。", None, [], [], "", ""
        proposed_text = _normalize_lf(content)
    elif act == "update":
        if not existed:
            return (
                f"REJECTED [NOT_FOUND]: `{clean_target}.md` 不存在，新建请用 action=`create`。",
                None,
                [],
                [],
                "",
                "",
            )
        if not content.strip():
            return "REJECTED [EMPTY]: action=`update` 必须提供 `content`。", None, [], [], "", ""
        old_file_text = _normalize_lf(target_path.read_text(encoding="utf-8"))
        proposed_text = _normalize_lf(content)
    else:  # patch
        if not existed:
            return f"REJECTED [NOT_FOUND]: `{clean_target}.md` 不存在，无法 patch。", None, [], [], "", ""
        if not old_text:
            return "REJECTED [EMPTY]: action=`patch` 必须提供 `old_text`。", None, [], [], "", ""
        old_file_text = _normalize_lf(target_path.read_text(encoding="utf-8"))
        norm_old = _normalize_lf(old_text)
        norm_new = _normalize_lf(new_text)
        count = old_file_text.count(norm_old)
        if count == 0:
            return (
                f"REJECTED [PATCH_MISS]: 未在 `{clean_target}.md` 中找到精确匹配的 `old_text`。",
                None,
                [],
                [],
                "",
                "",
            )
        if count > 1:
            return (
                f"REJECTED [PATCH_AMBIGUOUS]: `old_text` 在 `{clean_target}.md` 中出现 {count} 次，请提供更多上下文使其唯一。",
                None,
                [],
                [],
                "",
                "",
            )
        proposed_text = old_file_text.replace(norm_old, norm_new, 1)

    if not proposed_text.endswith("\n"):
        proposed_text += "\n"

    # 4. Hard static validation
    if not is_editing_index:
        fm_err = _validate_frontmatter(proposed_text)
        if fm_err:
            return f"REJECTED [STATIC_VALIDATION]: {fm_err}", None, [], [], "", ""
    else:
        idx_tbl_err = _validate_index_table(proposed_text, memory_dir)
        if idx_tbl_err:
            return f"REJECTED [INDEX_CONTRACT]: {idx_tbl_err}", None, [], [], "", ""

    target_rel = target_path.relative_to(memory_dir).as_posix()
    ops: list[_WriteOp] = [
        _WriteOp(
            raw_path=raw_target_path,
            path=target_path,
            root=memory_dir,
            root_kind="memory_dir",
            rel_path=target_rel,
            existed=existed,
            baseline_sha256=baseline_sha,
            new_text=proposed_text,
            post_sha256=hashlib.sha256(_normalized_bytes(proposed_text)).hexdigest(),
            is_create=(act == "create"),
        )
    ]

    index_diff_text = ""
    if index_row.strip():
        try:
            index_path = resolve_contained_path(
                allowed_idx_root, raw_index_path, allow_missing=False
            )
        except (PathBoundaryError, FileNotFoundError):
            return "REJECTED [INDEX_CONTRACT]: INDEX.md 不存在或路径越界。", None, [], [], "", ""
        idx_baseline_sha = _file_sha256(index_path)
        cur_index_text = _normalize_lf(index_path.read_text(encoding="utf-8"))
        new_index_text, idx_diff, idx_err = _prepare_index_update(
            cur_index_text, index_domain, index_row
        )
        if idx_err or new_index_text is None:
            return f"REJECTED [INDEX_CONTRACT]: {idx_err}", None, [], [], "", ""
        full_idx_err = _validate_index_table(
            new_index_text,
            memory_dir,
            creating_target=clean_target if act == "create" else None,
        )
        if full_idx_err:
            return f"REJECTED [INDEX_CONTRACT]: {full_idx_err}", None, [], [], "", ""
        index_diff_text = idx_diff or ""
        idx_rel = index_path.relative_to(allowed_idx_root).as_posix()
        ops.append(
            _WriteOp(
                raw_path=raw_index_path,
                path=index_path,
                root=allowed_idx_root,
                root_kind="index_root",
                rel_path=idx_rel,
                existed=True,
                baseline_sha256=idx_baseline_sha,
                new_text=new_index_text,
                post_sha256=hashlib.sha256(_normalized_bytes(new_index_text)).hexdigest(),
                is_create=False,
            )
        )

    diff_text = "".join(
        difflib.unified_diff(
            old_file_text.splitlines(keepends=True),
            proposed_text.splitlines(keepends=True),
            fromfile=f"a/{clean_target}.md" if old_file_text else "/dev/null",
            tofile=f"b/{clean_target}.md",
            n=3,
        )
    )
    if not diff_text.strip() and not index_diff_text.strip():
        return "REJECTED [NO_CHANGE]: 提案内容与现有文件完全一致，无变更可审批。", None, [], [], "", ""

    if len((diff_text + index_diff_text).encode("utf-8")) > MAX_PROPOSAL_BYTES:
        return (
            f"REJECTED [PAYLOAD_TOO_LARGE]: 生成的 Diff 超过上限（{MAX_PROPOSAL_BYTES} 字节），请拆分修改。",
            None,
            [],
            [],
            "",
            "",
        )

    warnings = _collect_soft_warnings(corpus, config, proposed_text, diff_text, clean_target)
    proposal_id = f"prop_{uuid.uuid4().hex[:10]}"
    diff_sha256 = hashlib.sha256(
        f"{diff_text}\n---\n{index_diff_text}".encode("utf-8")
    ).hexdigest()

    payload: dict[str, object] = {
        "proposal_id": proposal_id,
        "diff_sha256": diff_sha256,
        "client_id": session.client_id,
        "session_id": session.session_id,
        "action": act,
        "target": clean_target,
        "summary": summary.strip() or "(未提供摘要)",
        "diff_text": diff_text,
        "index_diff_text": index_diff_text,
        "warnings": warnings,
    }
    return None, payload, ops, warnings, clean_target, proposal_id


async def propose_and_commit(
    corpus: Corpus,
    config: AppConfig,
    session: SessionState,
    action: str,
    target: str,
    summary: str,
    content: str = "",
    old_text: str = "",
    new_text: str = "",
    index_domain: str = "",
    index_row: str = "",
    on_committed: Callable[[], None] | None = None,
    approval_broker: ApprovalBroker | None = None,
    approval_fn: ApprovalFn | None = None,
) -> str:
    """Enforce R4 write governance + Plan A Desktop Diff Approval + TOCTOU-safe atomic commit."""
    err, payload, ops, warnings, clean_target, proposal_id = await asyncio.to_thread(
        _prepare_proposal_sync,
        corpus,
        config,
        session,
        action,
        target,
        summary,
        content,
        old_text,
        new_text,
        index_domain,
        index_row,
    )
    if err is not None or payload is None:
        return err or "ERROR [INTERNAL]: 提案预处理失败。"

    logger.info(
        "proposal_created proposal_id=%s client=%s action=%s target=%s files=%d",
        proposal_id,
        session.client_id,
        action,
        clean_target,
        len(ops),
    )

    decision = await request_windows_approval(
        cache_dir=config.paths.cache_dir,
        payload=payload,
        broker=approval_broker,
        approval_mode=config.governance.approval_mode,
        approval_fn=approval_fn,
    )

    warn_suffix = (
        f"\n[写前体检提醒（审批窗已展示）] {'；'.join(warnings)}"
        if warnings
        else ""
    )

    if not decision.approved:
        reason_code = decision.reason_code
        logger.info(
            "proposal_denied proposal_id=%s reason_code=%s feedback_len=%d",
            proposal_id,
            reason_code,
            len(decision.feedback or ""),
        )
        if reason_code == "USER_DENIED":
            return (
                f"REJECTED [USER_DENIED] (proposal_id={proposal_id}): {decision.feedback}"
                "\n[governance: 人工驳回，请勿自动重试；请先按反馈修改后再由用户确认]"
                f"{warn_suffix}"
            )
        return (
            f"ERROR [{reason_code}] (proposal_id={proposal_id}): {decision.feedback}"
            "\n[governance: 审批通道不可用或已超时，文件未落盘；请先排除桌面审批环境问题后再试]"
            f"{warn_suffix}"
        )

    ok, commit_err = await asyncio.to_thread(
        _commit_write_ops, config, session, proposal_id, ops
    )
    if not ok:
        logger.warning("proposal_commit_aborted proposal_id=%s err=%s", proposal_id, commit_err)
        return f"{commit_err}{warn_suffix}"

    digests = ",".join(
        f"{op.rel_path}:{(op.baseline_sha256 or 'new')[:8]}->{op.post_sha256[:8]}"
        for op in ops
    )
    logger.info(
        "proposal_committed proposal_id=%s target=%s files=%d digests=%s",
        proposal_id,
        clean_target,
        len(ops),
        digests,
    )

    reload_err: str | None = None
    if on_committed is not None:
        try:
            await asyncio.to_thread(on_committed)
        except Exception as exc:
            reload_err = str(exc)
            logger.error(
                "proposal_committed_but_reload_failed proposal_id=%s err=%s",
                proposal_id,
                exc,
            )

    extra_idx = "（已同步更新 INDEX.md）" if len(ops) > 1 else ""
    target_chars = len(ops[0].new_text)
    if reload_err is not None:
        return (
            f"APPROVED_INDEX_STALE (proposal_id={proposal_id}): 已原子落盘 `{clean_target}.md`"
            f"（{target_chars} 字符，UTF-8 + LF）{extra_idx}，但内存索引热刷新失败（{reload_err}），"
            f"下次检索或重启后将自动同步。用户备注：{decision.feedback}{warn_suffix}"
        )

    logger.info("proposal_committed proposal_id=%s target=%s", proposal_id, clean_target)
    return (
        f"APPROVED (proposal_id={proposal_id}): 已原子落盘 `{clean_target}.md`"
        f"（{target_chars} 字符，UTF-8 + LF）{extra_idx}，"
        f"索引已热刷新。用户备注：{decision.feedback}{warn_suffix}"
    )
