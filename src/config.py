"""Unified TOML configuration loader and validator for Video-to-Obsidian (S0-S2).

Provides a single canonical configuration parser for both Python modules and
PowerShell scripts (via ``python -m src.config --json``), eliminating regex
parsing drift and enforcing strict directory boundary rules.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from .paths import (
    PathBoundaryError,
    is_reparse_point,
    validate_no_reparse_in_ancestors,
    validate_single_segment_name,
)

ALLOWED_REVIEW_MODES: frozenset[str] = frozenset({"auto_audit_gate", "manual_confirm"})
ALLOWED_RETENTION_MODES: frozenset[str] = frozenset({"keep_original", "move_to_archive_keep_file"})
ALLOWED_ONLINE_VIDEO_POLICIES: frozenset[str] = frozenset({"disabled", "verified_platforms_only"})


class ConfigValidationError(ValueError):
    """Raised when configuration file syntax, types, enums, or path boundaries are invalid."""


@dataclass(frozen=True)
class Settings:
    """Immutable strongly-typed and boundary-verified project settings."""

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
    online_video_policy: str = "disabled"
    default_domain: str = "general"

    def to_json_dict(self) -> dict[str, object]:
        return {
            "config_file": str(self.config_file),
            "project_root": str(self.project_root),
            "vault_path": str(self.vault_path),
            "inbox_dir": str(self.inbox_dir),
            "workspace_dir": str(self.workspace_dir),
            "review_dir": str(self.review_dir),
            "archive_dir": str(self.archive_dir),
            "failed_dir": str(self.failed_dir),
            "data_dir": str(self.data_dir),
            "logs_dir": str(self.logs_dir),
            "model_cache_dir": str(self.model_cache_dir),
            "default_language": self.default_language,
            "default_domain": self.default_domain,
            "review_mode": self.review_mode,
            "watch_enabled": self.watch_enabled,
            "source_video_retention": self.source_video_retention,
            "allow_cloud_media_upload": self.allow_cloud_media_upload,
            "allow_browser_cookies": self.allow_browser_cookies,
            "allow_overwrite_existing_notes": self.allow_overwrite_existing_notes,
            "online_video_policy": self.online_video_policy,
        }


def _require_table(root: dict[str, object], section_name: str) -> dict[str, object]:
    sec = root.get(section_name)
    if not isinstance(sec, dict):
        raise ConfigValidationError(f"Missing or invalid required [{section_name}] table in configuration.")
    return sec


def _require_bool(section: dict[str, object], key: str) -> bool:
    if key not in section:
        raise ConfigValidationError(f"Missing required boolean configuration key: '{key}'.")
    val = section[key]
    if not isinstance(val, bool):
        raise ConfigValidationError(
            f"Configuration key '{key}' must be a boolean, got {type(val).__name__}."
        )
    return val


def _require_str(section: dict[str, object], key: str) -> str:
    if key not in section:
        raise ConfigValidationError(f"Missing required string configuration key: '{key}'.")
    val = section[key]
    if not isinstance(val, str):
        raise ConfigValidationError(
            f"Configuration key '{key}' must be a string, got {type(val).__name__}."
        )
    if not val or val != val.strip() or "\x00" in val:
        raise ConfigValidationError(
            f"Configuration key '{key}' cannot be empty, contain NUL bytes, or have leading/trailing whitespace."
        )
    return val


def _optional_str(section: dict[str, object], key: str, default: str) -> str:
    if key not in section:
        return default
    return _require_str(section, key)


def _parse_and_normalize_path(base_root: Path, key: str, raw_value: str) -> Path:
    """Validate Windows/POSIX path syntax and resolve lexically against ``base_root``."""
    if raw_value.startswith("\\\\"):
        raise ConfigValidationError(f"UNC network path is not allowed for '{key}': {raw_value!r}")

    win_p = PureWindowsPath(raw_value)
    if win_p.drive and not win_p.root:
        raise ConfigValidationError(
            f"Windows drive-relative path is forbidden for '{key}': {raw_value!r}"
        )
    if not win_p.drive and raw_value.startswith(("/", "\\")) and os.name == "nt":
        raise ConfigValidationError(
            f"Drive-less rooted path is forbidden on Windows for '{key}': {raw_value!r}"
        )

    raw_body = raw_value[len(win_p.anchor) :] if win_p.anchor else raw_value
    if raw_body and raw_body not in (".", ".."):
        for part in raw_body.replace("\\", "/").split("/"):
            if part in ("", ".", ".."):
                if part == "":
                    raise ConfigValidationError(f"Empty path segment ('//') in '{key}': {raw_value!r}")
                continue
            try:
                validate_single_segment_name(part)
            except PathBoundaryError as exc:
                raise ConfigValidationError(f"Invalid path segment in '{key}' ({raw_value!r}): {exc}") from exc

    candidate = Path(raw_value)
    combined = candidate if candidate.is_absolute() else (base_root / candidate)
    lexical = Path(os.path.abspath(combined))

    try:
        validate_no_reparse_in_ancestors(lexical, require_exists=False)
    except PathBoundaryError as exc:
        raise ConfigValidationError(f"Unsafe path configured for '{key}' ({raw_value!r}): {exc}") from exc

    return lexical


def _paths_overlap(path_a: Path, path_b: Path) -> bool:
    """Return True if ``path_a`` and ``path_b`` are equal or one is inside the other."""
    na = Path(os.path.normcase(os.path.normpath(str(path_a))))
    nb = Path(os.path.normcase(os.path.normpath(str(path_b))))
    return na == nb or na.is_relative_to(nb) or nb.is_relative_to(na)


def _is_strictly_inside(child: Path, parent: Path) -> bool:
    nc = Path(os.path.normcase(os.path.normpath(str(child))))
    np = Path(os.path.normcase(os.path.normpath(str(parent))))
    return nc != np and nc.is_relative_to(np)


def load_settings(
    config_path: Path | str | None = None,
    *,
    project_root_override: Path | str | None = None,
) -> Settings:
    """Load and strictly validate project settings from TOML configuration."""
    inferred_repo_root = (
        Path(os.path.abspath(project_root_override))
        if project_root_override is not None
        else Path(os.path.abspath(Path(__file__).resolve().parents[1]))
    )

    if config_path is not None:
        raw_cfg = str(config_path)
        if not raw_cfg or raw_cfg != raw_cfg.strip():
            raise ConfigValidationError(f"Invalid config_path argument: {config_path!r}")
        cfg_file = Path(os.path.abspath(config_path))
        if not cfg_file.is_file():
            raise FileNotFoundError(f"Configuration file not found: {cfg_file}")
    else:
        local_cfg = inferred_repo_root / "config" / "settings.toml"
        example_cfg = inferred_repo_root / "config" / "settings.example.toml"
        if local_cfg.exists():
            if not local_cfg.is_file() or is_reparse_point(local_cfg):
                raise ConfigValidationError(f"Invalid local configuration file: {local_cfg}")
            cfg_file = local_cfg
        elif example_cfg.exists():
            if not example_cfg.is_file() or is_reparse_point(example_cfg):
                raise ConfigValidationError(f"Invalid example configuration file: {example_cfg}")
            cfg_file = example_cfg
        else:
            raise FileNotFoundError(
                f"Neither settings.toml nor settings.example.toml found under {inferred_repo_root / 'config'}"
            )

    if is_reparse_point(cfg_file):
        raise ConfigValidationError(f"Configuration file cannot be a symlink or reparse point: {cfg_file}")

    try:
        with cfg_file.open("rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigValidationError(f"Malformed TOML in {cfg_file}: {exc}") from exc

    paths_sec = _require_table(raw, "paths")
    general_sec = _require_table(raw, "general")
    workflow_sec = _require_table(raw, "workflow")
    security_sec = _require_table(raw, "security")

    base_anchor = (
        Path(os.path.abspath(project_root_override))
        if project_root_override is not None
        else Path(os.path.abspath(cfg_file.parent.parent))
    )

    raw_project_root = _require_str(paths_sec, "project_root")
    if project_root_override is not None:
        _parse_and_normalize_path(base_anchor, "project_root", raw_project_root)
        project_root = _parse_and_normalize_path(base_anchor, "project_root_override", str(project_root_override))
    else:
        project_root = _parse_and_normalize_path(base_anchor, "project_root", raw_project_root)

    vault_path = _parse_and_normalize_path(project_root, "vault_path", _require_str(paths_sec, "vault_path"))
    inbox_dir = _parse_and_normalize_path(project_root, "inbox_dir", _require_str(paths_sec, "inbox_dir"))
    workspace_dir = _parse_and_normalize_path(
        project_root, "workspace_dir", _require_str(paths_sec, "workspace_dir")
    )
    review_dir = _parse_and_normalize_path(project_root, "review_dir", _require_str(paths_sec, "review_dir"))
    archive_dir = _parse_and_normalize_path(
        project_root, "archive_dir", _require_str(paths_sec, "archive_dir")
    )
    failed_dir = _parse_and_normalize_path(project_root, "failed_dir", _require_str(paths_sec, "failed_dir"))
    data_dir = _parse_and_normalize_path(project_root, "data_dir", _require_str(paths_sec, "data_dir"))
    logs_dir = _parse_and_normalize_path(project_root, "logs_dir", _require_str(paths_sec, "logs_dir"))
    model_cache_dir = _parse_and_normalize_path(
        project_root, "model_cache_dir", _require_str(paths_sec, "model_cache_dir")
    )

    runtime_dirs: dict[str, Path] = {
        "inbox_dir": inbox_dir,
        "workspace_dir": workspace_dir,
        "review_dir": review_dir,
        "archive_dir": archive_dir,
        "failed_dir": failed_dir,
        "data_dir": data_dir,
        "logs_dir": logs_dir,
        "model_cache_dir": model_cache_dir,
    }
    for name, rdir in runtime_dirs.items():
        if not _is_strictly_inside(rdir, project_root):
            raise ConfigValidationError(
                f"Runtime directory '{name}' ({rdir}) must stay strictly inside project_root ({project_root})."
            )

    if _paths_overlap(vault_path, project_root):
        raise ConfigValidationError(
            f"vault_path ({vault_path}) must not overlap with project_root ({project_root}) or runtime directories."
        )
    for name, rdir in runtime_dirs.items():
        if _paths_overlap(vault_path, rdir):
            raise ConfigValidationError(
                f"vault_path ({vault_path}) must not overlap with runtime directory '{name}' ({rdir})."
            )

    top_stage_dirs = [
        ("inbox_dir", inbox_dir),
        ("workspace_dir", workspace_dir),
        ("review_dir", review_dir),
        ("archive_dir", archive_dir),
        ("failed_dir", failed_dir),
        ("data_dir", data_dir),
        ("logs_dir", logs_dir),
    ]
    for idx, (name_a, dir_a) in enumerate(top_stage_dirs):
        for name_b, dir_b in top_stage_dirs[idx + 1 :]:
            if _paths_overlap(dir_a, dir_b):
                raise ConfigValidationError(
                    f"Runtime directories '{name_a}' ({dir_a}) and '{name_b}' ({dir_b}) must not overlap."
                )

    for stage_name, stage_dir in top_stage_dirs:
        if stage_name == "data_dir":
            if Path(os.path.normcase(str(model_cache_dir))) == Path(os.path.normcase(str(data_dir))):
                raise ConfigValidationError(
                    "model_cache_dir must be a dedicated subdirectory (e.g. 'data/models'), not equal to data_dir."
                )
        elif _paths_overlap(model_cache_dir, stage_dir):
            raise ConfigValidationError(
                f"model_cache_dir ({model_cache_dir}) must not overlap with '{stage_name}' ({stage_dir})."
            )

    default_language = _require_str(general_sec, "default_language")
    default_domain = _optional_str(general_sec, "default_domain", "general")
    validate_single_segment_name(default_domain)

    review_mode = _require_str(workflow_sec, "review_mode")
    if review_mode not in ALLOWED_REVIEW_MODES:
        raise ConfigValidationError(
            f"Invalid review_mode {review_mode!r}; allowed values: {sorted(ALLOWED_REVIEW_MODES)}."
        )

    watch_enabled = _require_bool(workflow_sec, "watch_enabled")
    source_video_retention = _require_str(workflow_sec, "source_video_retention")
    if source_video_retention not in ALLOWED_RETENTION_MODES:
        raise ConfigValidationError(
            f"Invalid source_video_retention {source_video_retention!r}; "
            f"allowed values: {sorted(ALLOWED_RETENTION_MODES)}."
        )

    allow_cloud_media_upload = _require_bool(security_sec, "allow_cloud_media_upload")
    allow_browser_cookies = _require_bool(security_sec, "allow_browser_cookies")
    allow_overwrite_existing_notes = _require_bool(security_sec, "allow_overwrite_existing_notes")
    online_video_policy = _optional_str(security_sec, "online_video_policy", "disabled")
    if online_video_policy not in ALLOWED_ONLINE_VIDEO_POLICIES:
        raise ConfigValidationError(
            f"Invalid online_video_policy {online_video_policy!r}; "
            f"allowed values: {sorted(ALLOWED_ONLINE_VIDEO_POLICIES)}."
        )

    return Settings(
        config_file=cfg_file,
        project_root=project_root,
        vault_path=vault_path,
        inbox_dir=inbox_dir,
        workspace_dir=workspace_dir,
        review_dir=review_dir,
        archive_dir=archive_dir,
        failed_dir=failed_dir,
        data_dir=data_dir,
        logs_dir=logs_dir,
        model_cache_dir=model_cache_dir,
        default_language=default_language,
        review_mode=review_mode,
        watch_enabled=watch_enabled,
        source_video_retention=source_video_retention,
        allow_cloud_media_upload=allow_cloud_media_upload,
        allow_browser_cookies=allow_browser_cookies,
        allow_overwrite_existing_notes=allow_overwrite_existing_notes,
        online_video_policy=online_video_policy,
        default_domain=default_domain,
    )


def _cli_main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Validate and print Video-to-Obsidian TOML configuration.")
    parser.add_argument("--config", default=None, help="Optional explicit TOML configuration file path.")
    parser.add_argument("--project-root", default=None, help="Optional project root override.")
    parser.add_argument("--json", action="store_true", help="Emit resolved configuration as UTF-8 JSON.")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(
            args.config,
            project_root_override=args.project_root,
        )
    except (ConfigValidationError, FileNotFoundError, OSError) as exc:
        sys.stderr.write(f"[config-error] {type(exc).__name__}: {exc}\n")
        return 1

    if args.json:
        sys.stdout.write(json.dumps(settings.to_json_dict(), ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(f"Configuration valid: {settings.config_file}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
