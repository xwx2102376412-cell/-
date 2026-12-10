"""Helper CLI for reproducible S0/S1 project & Obsidian Vault bootstrap (P1-03).

Invoked by ``scripts/bootstrap.ps1`` to ensure:
1. Configuration is parsed and validated by the single canonical Python loader (``src.config``).
2. ``requirements.txt`` satisfaction in ``.venv`` is verified without redundant re-installs.
3. Vault path creation failures or unsafe reparse points / NTFS junctions abort immediately
   with a non-zero exit code.
4. Generic Obsidian base templates from ``config/obsidian_seed/`` are seeded into new Vaults
   using ``safe_write_vault_note(..., allow_overwrite=False)``, never overwriting existing notes.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import re
import sys
from pathlib import Path

from .config import ConfigValidationError, _paths_overlap, load_settings
from .paths import (
    PathBoundaryError,
    is_reparse_point,
    resolve_safe_vault_path,
    safe_write_vault_note,
    validate_no_reparse_in_ancestors,
    validate_vault_root,
)

VAULT_STANDARD_SUBDIRS: tuple[str, ...] = (
    "00_知识导航",
    "01_来源笔记",
    "02_原子知识",
    "03_实操SOP",
    "04_案例研究",
    "05_学习测评",
    "06_行动方案",
    "07_待验证知识",
    "90_模板",
    "99_附件",
)

EXPECTED_SEED_REL_PATHS: tuple[str, ...] = (
    "00_知识导航/知识库使用说明.md",
    "00_知识导航/知识导航.md",
    "90_模板/基础课程笔记模板.md",
    "90_模板/基础原子知识模板.md",
    "90_模板/基础SOP模板.md",
)

_REQ_LINE_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*(==|>=)\s*([^\s;#]+)")


def _normalize_pep440_version(ver: str) -> str:
    """Normalize leading zeros in numeric version segments per PEP 440 (stdlib-only).

    Example: ``2026.12.06`` -> ``2026.12.6`` (matching PyPI / pip normalized ``yt-dlp`` metadata).
    """
    parts = [p.strip() for p in ver.strip().split(".")]
    norm_parts = [str(int(p)) if p.isdigit() else p.lower() for p in parts]
    # Trim trailing '.0' segments only when comparing pure release numbers? Keep segment count
    # canonical for integer components (PEP 440 strips leading zeros per segment: 06 -> 6).
    return ".".join(norm_parts)


def check_requirements_satisfied(requirements_file: Path) -> tuple[bool, list[str]]:
    """Verify whether all pinned/minimum packages in ``requirements.txt`` are installed."""
    if not requirements_file.is_file():
        return False, [f"Missing requirements file: {requirements_file}"]

    missing_or_mismatched: list[str] = []
    for raw_line in requirements_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _REQ_LINE_RE.match(line)
        if not match:
            missing_or_mismatched.append(f"Unparsed requirement specifier: {line}")
            continue
        pkg_name, op, req_ver = match.groups()
        try:
            installed_ver = importlib.metadata.version(pkg_name)
        except importlib.metadata.PackageNotFoundError:
            missing_or_mismatched.append(f"{pkg_name} not installed (required {op}{req_ver})")
            continue

        norm_installed = _normalize_pep440_version(installed_ver)
        norm_required = _normalize_pep440_version(req_ver)

        if op == "==" and norm_installed != norm_required:
            missing_or_mismatched.append(
                f"{pkg_name} version mismatch: installed {installed_ver}, required =={req_ver}"
            )
        elif op == ">=":
            inst_tuple = tuple(int(x) if x.isdigit() else 0 for x in norm_installed.split("."))
            req_tuple = tuple(int(x) if x.isdigit() else 0 for x in norm_required.split("."))
            if inst_tuple < req_tuple:
                missing_or_mismatched.append(
                    f"{pkg_name} version too old: installed {installed_ver}, required >={req_ver}"
                )

    return len(missing_or_mismatched) == 0, missing_or_mismatched


def initialize_vault_and_templates(
    *,
    project_root: Path,
    seed_dir: Path,
    config_path: Path | None = None,
    vault_path_override: str | None = None,
) -> dict[str, object]:
    """Validate config, verify/create Vault safely, and non-destructively seed 5 base templates."""
    validate_no_reparse_in_ancestors(project_root, require_exists=True)

    settings = load_settings(config_path, project_root_override=project_root)

    if vault_path_override is not None and vault_path_override.strip():
        target_vault = validate_no_reparse_in_ancestors(vault_path_override, require_exists=False)
        if _paths_overlap(target_vault, settings.project_root):
            raise ConfigValidationError(
                f"Override VaultPath ({target_vault}) must not overlap project_root ({settings.project_root})."
            )
    else:
        target_vault = settings.vault_path

    # Pre-check existing ancestors for reparse points BEFORE mkdir.
    validate_no_reparse_in_ancestors(target_vault, require_exists=False)

    # Ensure drive root exists on Windows; fail explicitly if uncreatable.
    drive_anchor = Path(target_vault.anchor) if target_vault.anchor else None
    if drive_anchor is not None and not drive_anchor.exists():
        raise OSError(f"Target Vault drive or root anchor does not exist: {drive_anchor}")

    if target_vault.exists() and not target_vault.is_dir():
        raise PathBoundaryError(f"Target Vault path exists but is not a directory: {target_vault}")

    # Create missing ancestor directories step-by-step while rejecting reparse points.
    parts = target_vault.parts
    cur = Path(parts[0])
    for seg in parts[1:]:
        cur = cur / seg
        if is_reparse_point(cur):
            raise PathBoundaryError(f"Unsafe reparse point in Vault path: {cur}")
        if cur.exists():
            if not cur.is_dir():
                raise PathBoundaryError(f"Non-directory encountered along Vault path: {cur}")
        else:
            cur.mkdir(exist_ok=False)

    verified_vault = validate_vault_root(target_vault)

    created_dirs: list[str] = []
    for sub in VAULT_STANDARD_SUBDIRS:
        sub_path = verified_vault / sub
        if is_reparse_point(sub_path):
            raise PathBoundaryError(f"Vault subdirectory is a reparse point / junction: {sub_path}")
        if sub_path.exists():
            if not sub_path.is_dir():
                raise PathBoundaryError(f"Vault subdirectory path occupied by a file: {sub_path}")
        else:
            sub_path.mkdir(exist_ok=False)
            created_dirs.append(sub)

    if not seed_dir.is_dir():
        raise FileNotFoundError(f"Obsidian seed template directory not found: {seed_dir}")

    seeded_files: list[str] = []
    preserved_files: list[str] = []

    for rel_template in EXPECTED_SEED_REL_PATHS:
        src_seed = seed_dir / rel_template
        if not src_seed.is_file() or is_reparse_point(src_seed):
            raise FileNotFoundError(f"Missing or unsafe seed template file: {src_seed}")

        # Always run boundary & reparse check on target path even if it already exists.
        dest_path = resolve_safe_vault_path(verified_vault, rel_template)
        if dest_path.exists():
            if dest_path.is_dir():
                raise IsADirectoryError(f"Expected file in Vault but found directory: {dest_path}")
            preserved_files.append(rel_template)
            continue

        content = src_seed.read_text(encoding="utf-8")
        safe_write_vault_note(verified_vault, rel_template, content, allow_overwrite=False)
        seeded_files.append(rel_template)

    return {
        "project_root": str(settings.project_root),
        "vault_path": str(verified_vault),
        "created_subdirs": created_dirs,
        "seeded_files": seeded_files,
        "preserved_existing_files": preserved_files,
    }


def _main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    ap = argparse.ArgumentParser(description="S0/S1 reproducible bootstrap helper.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    req_p = sub.add_parser("check-reqs", help="Verify requirements.txt packages in active interpreter.")
    req_p.add_argument("--requirements", required=True, type=Path)

    init_p = sub.add_parser("init-vault", help="Validate config and safely initialize Vault + seed templates.")
    init_p.add_argument("--project-root", required=True, type=Path)
    init_p.add_argument("--seed-dir", required=True, type=Path)
    init_p.add_argument("--config", default=None)
    init_p.add_argument("--vault-path", default=None)

    args = ap.parse_args(argv)

    if args.cmd == "check-reqs":
        ok, problems = check_requirements_satisfied(args.requirements)
        if ok:
            sys.stdout.write("REQUIREMENTS_OK\n")
            return 0
        for item in problems:
            sys.stdout.write(f"[requirements-mismatch] {item}\n")
        return 2

    if args.cmd == "init-vault":
        try:
            cfg_arg = Path(args.config) if args.config else None
            summary = initialize_vault_and_templates(
                project_root=Path(os.path.abspath(args.project_root)),
                seed_dir=Path(os.path.abspath(args.seed_dir)),
                config_path=cfg_arg,
                vault_path_override=args.vault_path,
            )
        except (ConfigValidationError, PathBoundaryError, FileNotFoundError, IsADirectoryError, OSError) as exc:
            sys.stderr.write(f"[bootstrap-error] {type(exc).__name__}: {exc}\n")
            return 1

        sys.stdout.write(json.dumps(summary, ensure_ascii=False) + "\n")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(_main())
