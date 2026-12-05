from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]


class PathsConfig(BaseModel):
    directives_path: Path
    index_path: Path
    memory_dir: Path
    writing_rules_path: Path
    cache_dir: Path
    skills_dir: Path | None = None


class ServerConfig(BaseModel):
    listen_host: str = "127.0.0.1"
    listen_port: int = 8795


class AuthConfig(BaseModel):
    """Optional Bearer token -> trusted client_id mapping for HTTP MCP auth."""

    tokens: dict[str, str] = Field(default_factory=dict)


class EmbeddingConfig(BaseModel):
    model_name: str = "BAAI/bge-small-zh-v1.5"
    query_prefix: str = "为这个句子生成表示以用于检索相关文章："
    cosine_floor: float = 0.58


class ModeProfile(BaseModel):
    max_files: int = 3
    char_budget: int = 14000
    min_score: float = 0.46
    dropoff_ratio: float = 0.66
    graph_gamma: float = 0.16
    seed_threshold: float = 0.58


class RetrievalConfig(BaseModel):
    precise: ModeProfile = Field(default_factory=ModeProfile)
    panoramic: ModeProfile = Field(
        default_factory=lambda: ModeProfile(
            max_files=6,
            char_budget=32000,
            min_score=0.36,
            dropoff_ratio=0.45,
            graph_gamma=0.32,
            seed_threshold=0.48,
        )
    )
    extra_generic_triggers: list[str] = Field(default_factory=list)
    allow_pure_dense_rescue: bool = True
    pure_dense_floor: float = 0.54
    seed_ttl_turns: int = 2


class GovernanceConfig(BaseModel):
    approval_mode: Literal["auto", "local_tk", "remote_daemon", "readonly"] = "auto"
    approval_token: str = ""
    external_link_prefixes: list[str] = Field(default_factory=list)
    bootstrap_note: str = ""
    directives_skip_sections: list[str] = Field(default_factory=list)
    archive_suffixes: list[str] = Field(
        default_factory=lambda: ["归档", "档案", "-archive", "_archive"]
    )
    behavior_section_headings: list[str] = Field(
        default_factory=lambda: [
            "行为约束",
            "Behavioral Constraints",
            "Hard Constraints",
        ]
    )
    strict_startup: bool = False
    allow_unauthenticated_http_write: bool = False
    eval_trace_path: Path | None = None
    session_ttl_sec: int = 7200
    max_sessions: int = 128


class AppConfig(BaseModel):
    paths: PathsConfig
    server: ServerConfig = Field(default_factory=ServerConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    governance: GovernanceConfig = Field(default_factory=GovernanceConfig)
    clients: dict[str, str] = Field(default_factory=lambda: {"default": "readonly"})


def _resolve_path(base_dir: Path, raw: str, *, preserve_leaf: bool = False) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute():
        joined = base_dir / p
        if preserve_leaf:
            # Resolve parent directory canonically while preserving un-resolved leaf symlink for fs_guard
            return joined.parent.resolve() / joined.name
        return joined.resolve()
    if preserve_leaf:
        return Path(os.path.abspath(str(p)))
    return p


def load_config(config_path: str | Path) -> AppConfig:
    cfg_file = Path(config_path).expanduser().resolve()
    base_dir = cfg_file.parent
    with cfg_file.open("rb") as f:
        data: dict[str, Any] = tomllib.load(f)

    paths_raw = data.get("paths", {})
    file_keys = {"directives_path", "index_path", "writing_rules_path"}
    resolved_paths: dict[str, Path | None] = {}
    for k, v in paths_raw.items():
        if v is None or (isinstance(v, str) and not v.strip()):
            resolved_paths[k] = None
        else:
            resolved_paths[k] = _resolve_path(
                base_dir, str(v), preserve_leaf=(k in file_keys)
            )
    data["paths"] = resolved_paths
    gov_raw = data.get("governance")
    if isinstance(gov_raw, dict) and gov_raw.get("eval_trace_path"):
        gov_raw["eval_trace_path"] = _resolve_path(
            base_dir, str(gov_raw["eval_trace_path"]), preserve_leaf=True
        )
    return AppConfig.model_validate(data)
