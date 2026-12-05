from __future__ import annotations

import logging
import os
import stat
from pathlib import Path
from typing import Sequence

logger = logging.getLogger(__name__)

DEFAULT_ARCHIVE_SUFFIXES: tuple[str, ...] = ("归档", "档案", "-archive", "_archive")


class PathBoundaryError(PermissionError):
    """Raised when a path escapes the allowed root or traverses a symlink/reparse point."""


def is_symlink_or_reparse(path: Path) -> bool:
    """Detect POSIX symlinks and Windows symlinks/junctions/reparse points."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag and (file_attrs & reparse_flag):
        return True
    return False


def resolve_contained_path(
    root: Path,
    candidate: Path,
    *,
    allow_missing: bool = False,
) -> Path:
    """Resolve `candidate` and enforce that it stays strictly inside `root` without symlink escape."""
    root_res = root.resolve(strict=True)

    # First verify every existing intermediate component inside root is not a symlink/reparse point
    raw_abs = candidate if candidate.is_absolute() else (root_res / candidate)
    try:
        rel_parts = raw_abs.relative_to(root_res).parts
    except ValueError:
        # Might contain `..` or non-resolved root prefix; check after resolve below
        rel_parts = ()

    cur = root_res
    for part in rel_parts:
        cur = cur / part
        if is_symlink_or_reparse(cur):
            raise PathBoundaryError(f"符号链接或重解析点被拒绝：{candidate}")

    if is_symlink_or_reparse(raw_abs):
        raise PathBoundaryError(f"符号链接或重解析点被拒绝：{candidate}")

    try:
        cand_res = raw_abs.resolve(strict=not allow_missing)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise PathBoundaryError(f"无法解析目标路径：{candidate} ({exc})") from exc

    try:
        cand_res.relative_to(root_res)
    except ValueError as exc:
        raise PathBoundaryError(f"目标路径越界：{candidate}") from exc

    # Re-check resolved parent chain inside root (catches `..` bouncing through a symlink)
    rel_resolved = cand_res.relative_to(root_res).parts
    cur = root_res
    for part in rel_resolved:
        cur = cur / part
        if is_symlink_or_reparse(cur):
            raise PathBoundaryError(f"解析路径包含符号链接被拒绝：{candidate}")

    return cand_res


def safe_iter_markdown(root: Path, *, recursive: bool = False) -> list[Path]:
    """Enumerate `.md` files strictly contained under `root`, skipping external symlinks."""
    if not root.exists():
        return []
    root_res = root.resolve(strict=True)
    iterator = root_res.rglob("*.md") if recursive else root_res.glob("*.md")
    safe_files: list[Path] = []
    for p in sorted(iterator):
        try:
            resolved = resolve_contained_path(root_res, p, allow_missing=False)
            if resolved.is_file():
                safe_files.append(resolved)
        except (PathBoundaryError, OSError) as exc:
            logger.warning("Skipping out-of-boundary markdown entry %s: %s", p, exc)
    return safe_files


def safe_read_text(root: Path, path: Path) -> str:
    """Verify containment under `root` and read UTF-8 text."""
    resolved = resolve_contained_path(root, path, allow_missing=False)
    return resolved.read_text(encoding="utf-8")


def is_archive_name(
    name: str, suffixes: Sequence[str] = DEFAULT_ARCHIVE_SUFFIXES
) -> bool:
    """Unified archive filename suffix detection for both Chinese and English vaults."""
    low = name.lower()
    return any(low.endswith(s.lower()) for s in suffixes if s)
