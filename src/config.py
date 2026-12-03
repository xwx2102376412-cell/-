"""Configuration loader for Video-to-Obsidian (S0).

All runtime paths are managed through TOML configuration files without
hardcoding machine-specific user paths in business logic.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Immutable strongly-typed project settings."""

    config_file: Path
    project_root: Path
    vault_path: Path
    inbox_dir: Path
    workspace_dir: Path
    review_dir: Path
    archive_dir: Path
    failed_dir: Path
    data_dir: Path
    logs_dir: Path
    model_cache_dir: Path
    default_language: str
    review_mode: str
    watch_enabled: bool
    source_video_retention: str
    allow_cloud_media_upload: bool
    allow_browser_cookies: bool
    allow_overwrite_existing_notes: bool


def _resolve_against_root(base_root: Path, raw_value: str) -> Path:
    text = str(raw_value).strip()
    if not text:
        raise ValueError("Configured path value cannot be empty.")
    candidate = Path(text)
    if candidate.is_absolute():
        return candidate
    return (base_root / candidate).resolve(strict=False)


def _require_bool(section: dict, key: str, default: bool) -> bool:
    val = section.get(key, default)
    if not isinstance(val, bool):
        raise TypeError(f"Configuration key '{key}' must be a boolean, got {type(val).__name__}.")
    return val


def _require_non_empty_str(section: dict, key: str, default: str | None = None) -> str:
    val = section.get(key, default)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Configuration key '{key}' must be a non-empty string.")
    return val.strip()


def load_settings(
    config_path: Path | str | None = None,
    *,
    project_root_override: Path | str | None = None,
) -> Settings:
    """Load project settings from TOML configuration.

    Resolution priority when ``config_path`` is omitted:
    1. ``<repo_root>/config/settings.toml`` (local machine overrides, gitignored)
    2. ``<repo_root>/config/settings.example.toml`` (committed portable template)
    """
    inferred_repo_root = (
        Path(project_root_override).resolve(strict=False)
        if project_root_override is not None
        else Path(__file__).resolve().parents[1]
    )

    if config_path is not None:
        cfg_file = Path(config_path).resolve(strict=False)
        if not cfg_file.is_file():
            raise FileNotFoundError(f"Configuration file not found: {cfg_file}")
    else:
        local_cfg = inferred_repo_root / "config" / "settings.toml"
        example_cfg = inferred_repo_root / "config" / "settings.example.toml"
        if local_cfg.is_file():
            cfg_file = local_cfg
        elif example_cfg.is_file():
            cfg_file = example_cfg
        else:
            raise FileNotFoundError(
                f"Neither settings.toml nor settings.example.toml found under {inferred_repo_root / 'config'}"
            )

    with cfg_file.open("rb") as fh:
        raw = tomllib.load(fh)

    paths_sec = raw.get("paths")
    if not isinstance(paths_sec, dict):
        raise ValueError("Missing required [paths] table in configuration.")
    general_sec = raw.get("general") or {}
    workflow_sec = raw.get("workflow") or {}
    security_sec = raw.get("security") or {}

    base_anchor = (
        Path(project_root_override).resolve(strict=False)
        if project_root_override is not None
        else cfg_file.parent.parent.resolve(strict=False)
    )

    raw_project_root = _require_non_empty_str(paths_sec, "project_root", ".")
    if project_root_override is not None:
        project_root = Path(project_root_override).resolve(strict=False)
    else:
        project_root = _resolve_against_root(base_anchor, raw_project_root)

    return Settings(
        config_file=cfg_file,
        project_root=project_root,
        vault_path=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "vault_path")),
        inbox_dir=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "inbox_dir", "inbox")),
        workspace_dir=_resolve_against_root(
            project_root, _require_non_empty_str(paths_sec, "workspace_dir", "workspace")
        ),
        review_dir=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "review_dir", "review")),
        archive_dir=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "archive_dir", "archive")),
        failed_dir=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "failed_dir", "failed")),
        data_dir=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "data_dir", "data")),
        logs_dir=_resolve_against_root(project_root, _require_non_empty_str(paths_sec, "logs_dir", "logs")),
        model_cache_dir=_resolve_against_root(
            project_root, _require_non_empty_str(paths_sec, "model_cache_dir", "data/models")
        ),
        default_language=_require_non_empty_str(general_sec, "default_language", "zh"),
        review_mode=_require_non_empty_str(workflow_sec, "review_mode", "auto_audit_gate"),
        watch_enabled=_require_bool(workflow_sec, "watch_enabled", False),
        source_video_retention=_require_non_empty_str(
            workflow_sec, "source_video_retention", "keep_original"
        ),
        allow_cloud_media_upload=_require_bool(security_sec, "allow_cloud_media_upload", False),
        allow_browser_cookies=_require_bool(security_sec, "allow_browser_cookies", False),
        allow_overwrite_existing_notes=_require_bool(
            security_sec, "allow_overwrite_existing_notes", False
        ),
    )
