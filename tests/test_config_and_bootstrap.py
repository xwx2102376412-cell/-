"""Unified TOML configuration validation (P1-02) and reproducible bootstrap (P1-03) tests."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.bootstrap_support import EXPECTED_SEED_REL_PATHS, VAULT_STANDARD_SUBDIRS  # noqa: E402
from src.config import ConfigValidationError, load_settings  # noqa: E402


def _write_toml(path: Path, overrides: dict[str, str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {
        "project_root": '"."',
        "vault_path": '"../Isolated-Test-Vault"',
        "inbox_dir": '"inbox"',
        "workspace_dir": '"workspace"',
        "review_dir": '"review"',
        "archive_dir": '"archive"',
        "failed_dir": '"failed"',
        "data_dir": '"data"',
        "logs_dir": '"logs"',
        "model_cache_dir": '"data/models"',
        "default_language": '"zh"',
        "review_mode": '"auto_audit_gate"',
        "watch_enabled": "false",
        "source_video_retention": '"keep_original"',
        "allow_cloud_media_upload": "false",
        "allow_browser_cookies": "false",
        "allow_overwrite_existing_notes": "false",
    }
    if overrides:
        base.update(overrides)

    toml_text = "\n".join(
        [
            "[paths]",
            f"project_root = {base['project_root']}",
            f"vault_path = {base['vault_path']}",
            f"inbox_dir = {base['inbox_dir']}",
            f"workspace_dir = {base['workspace_dir']}",
            f"review_dir = {base['review_dir']}",
            f"archive_dir = {base['archive_dir']}",
            f"failed_dir = {base['failed_dir']}",
            f"data_dir = {base['data_dir']}",
            f"logs_dir = {base['logs_dir']}",
            f"model_cache_dir = {base['model_cache_dir']}",
            "",
            "[general]",
            f"default_language = {base['default_language']}",
            "",
            "[workflow]",
            f"review_mode = {base['review_mode']}",
            f"watch_enabled = {base['watch_enabled']}",
            f"source_video_retention = {base['source_video_retention']}",
            "",
            "[security]",
            f"allow_cloud_media_upload = {base['allow_cloud_media_upload']}",
            f"allow_browser_cookies = {base['allow_browser_cookies']}",
            f"allow_overwrite_existing_notes = {base['allow_overwrite_existing_notes']}",
        ]
    )
    path.write_text(toml_text + "\n", encoding="utf-8")
    return path


def test_config_rejects_runtime_dir_escaping_project_root(tmp_path: Path) -> None:
    """P1-02(3): Runtime data directories must not escape authorized project_root."""
    proj = tmp_path / "proj"
    outside = tmp_path / "outside_runtime"
    outside.mkdir()

    cfg1 = _write_toml(proj / "config" / "s1.toml", {"workspace_dir": '"../outside_runtime"'})
    with pytest.raises(ConfigValidationError, match="strictly inside project_root"):
        load_settings(cfg1)

    abs_out = str(outside).replace("\\", "/")
    cfg2 = _write_toml(proj / "config" / "s2.toml", {"model_cache_dir": f'"{abs_out}"'})
    with pytest.raises(ConfigValidationError, match="strictly inside project_root"):
        load_settings(cfg2)


def test_config_rejects_vault_or_stage_directory_overlap(tmp_path: Path) -> None:
    """P1-02(4): Forbid overlap between workspace/review/model_cache and Vault or each other."""
    proj = tmp_path / "proj_overlap"

    # Vault inside project_root
    c_in_proj = _write_toml(proj / "config" / "c1.toml", {"vault_path": '"vault_inside_repo"'})
    with pytest.raises(ConfigValidationError, match="overlap"):
        load_settings(c_in_proj)

    # Vault equal to workspace_dir
    c_eq_ws = _write_toml(proj / "config" / "c2.toml", {"vault_path": '"workspace"'})
    with pytest.raises(ConfigValidationError, match="overlap"):
        load_settings(c_eq_ws)

    # Vault containing project_root (parent directory)
    c_parent = _write_toml(proj / "config" / "c3.toml", {"vault_path": '".."'})
    with pytest.raises(ConfigValidationError, match="overlap"):
        load_settings(c_parent)

    # workspace_dir overlapping review_dir
    c_ws_rev = _write_toml(proj / "config" / "c4.toml", {"review_dir": '"workspace/review_sub"'})
    with pytest.raises(ConfigValidationError, match="overlap"):
        load_settings(c_ws_rev)

    # model_cache_dir overlapping workspace_dir
    c_mc_ws = _write_toml(proj / "config" / "c5.toml", {"model_cache_dir": '"workspace/models"'})
    with pytest.raises(ConfigValidationError, match="overlap"):
        load_settings(c_mc_ws)


def test_config_rejects_invalid_enums_and_drive_relative_paths(tmp_path: Path) -> None:
    """P1-02(5,6,7): Validate review_mode, source_video_retention enums, and Windows drive-relative paths."""
    proj = tmp_path / "proj_enums"

    bad_review = _write_toml(proj / "config" / "r1.toml", {"review_mode": '"skip_review"'})
    with pytest.raises(ConfigValidationError, match="review_mode"):
        load_settings(bad_review)

    bad_ret = _write_toml(proj / "config" / "r2.toml", {"source_video_retention": '"delete_immediately"'})
    with pytest.raises(ConfigValidationError, match="source_video_retention"):
        load_settings(bad_ret)

    bad_drive_rel = _write_toml(proj / "config" / "r3.toml", {"vault_path": '"E:DriveRelativeVault"'})
    with pytest.raises(ConfigValidationError, match="drive-relative"):
        load_settings(bad_drive_rel)

    bad_root_rel = _write_toml(proj / "config" / "r4.toml", {"vault_path": '"\\\\RootRelativeWithoutDrive"'})
    with pytest.raises(ConfigValidationError):
        load_settings(bad_root_rel)


def test_config_never_silently_falls_back_on_broken_local_settings(tmp_path: Path) -> None:
    """P1-02(9): Invalid config/settings.toml must raise explicitly and never fall back to example."""
    proj = tmp_path / "proj_nofallback"
    _write_toml(proj / "config" / "settings.example.toml")
    broken_local = proj / "config" / "settings.toml"
    broken_local.write_text('[paths]\nproject_root = "."\nvault_path = "C:bad_rel"\n', encoding="utf-8")

    with pytest.raises(ConfigValidationError):
        load_settings(project_root_override=proj)


def test_python_cli_config_json_matches_dataclass() -> None:
    """P1-02(1): Verify 'python -m src.config --json' outputs canonical settings for PowerShell."""
    venv_py = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    example_cfg = REPO_ROOT / "config" / "settings.example.toml"
    proc = subprocess.run(
        [str(venv_py), "-m", "src.config", "--config", str(example_cfg), "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_data = json.loads(proc.stdout)
    py_settings = load_settings(example_cfg)
    assert cli_data == py_settings.to_json_dict()


def test_fresh_clone_full_bootstrap_and_second_run_idempotency(tmp_path: Path) -> None:
    """P1-03: Simulate a clean git clone + brand-new Vault, verify .venv, pip check, 5 templates & rerun."""
    sim_clone = tmp_path / "全新克隆_Video_to_Obsidian"
    sim_vault = tmp_path / "全新知识库 Obsidian Vault"

    # Copy only tracked bootstrap essentials into simulated fresh clone (no .venv, no runtime dirs)
    shutil.copytree(REPO_ROOT / "src", sim_clone / "src")
    shutil.copytree(REPO_ROOT / "scripts", sim_clone / "scripts")
    shutil.copytree(REPO_ROOT / "config" / "obsidian_seed", sim_clone / "config" / "obsidian_seed")
    (sim_clone / "config").mkdir(exist_ok=True)
    shutil.copy2(REPO_ROOT / "config" / "settings.example.toml", sim_clone / "config" / "settings.example.toml")
    shutil.copy2(REPO_ROOT / "requirements.txt", sim_clone / "requirements.txt")

    bootstrap_script = sim_clone / "scripts" / "bootstrap.ps1"
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(bootstrap_script),
        "-ProjectRoot",
        str(sim_clone),
        "-VaultPath",
        str(sim_vault),
    ]

    # Run 1: full bootstrap from scratch (creates .venv, installs requirements.txt, runs pip check, seeds Vault)
    run1 = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    assert run1.returncode == 0, f"First bootstrap failed:\nSTDOUT:\n{run1.stdout}\nSTDERR:\n{run1.stderr}"

    venv_py = sim_clone / ".venv" / "Scripts" / "python.exe"
    assert venv_py.is_file()
    pip_check = subprocess.run([str(venv_py), "-m", "pip", "check"], capture_output=True, text=True, check=False)
    assert pip_check.returncode == 0, pip_check.stderr

    for sub in VAULT_STANDARD_SUBDIRS:
        assert (sim_vault / sub).is_dir(), f"Missing seeded Vault subdir: {sub}"
    for rel_tpl in EXPECTED_SEED_REL_PATHS:
        tpl_path = sim_vault / rel_tpl
        assert tpl_path.is_file(), f"Missing seeded Vault template: {rel_tpl}"
        assert len(tpl_path.read_text(encoding="utf-8")) > 50

    # Customize one seeded template and add a user note to verify second run NEVER overwrites
    custom_tpl = sim_vault / "00_知识导航" / "知识导航.md"
    custom_tpl_sentinel = "# 用户已个性化修改的知识导航\n严禁在二次初始化时被覆盖。\n"
    custom_tpl.write_text(custom_tpl_sentinel, encoding="utf-8")

    user_note = sim_vault / "01_来源笔记" / "用户手写笔记.md"
    user_note_sentinel = "# 真实手写笔记哨兵\n"
    user_note.write_text(user_note_sentinel, encoding="utf-8")

    # Run 2: idempotent rerun must skip redundant pip install and preserve existing files
    run2 = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert run2.returncode == 0, f"Second bootstrap failed:\nSTDOUT:\n{run2.stdout}\nSTDERR:\n{run2.stderr}"
    assert "already satisfied; skipping pip install" in run2.stdout
    assert custom_tpl.read_text(encoding="utf-8") == custom_tpl_sentinel
    assert user_note.read_text(encoding="utf-8") == user_note_sentinel


def test_bootstrap_fails_when_vault_uncreatable_or_unsafe_junction(tmp_path: Path) -> None:
    """P1-03: Bootstrap must return non-zero when Vault cannot be created or is an unsafe junction."""
    bootstrap_ps1 = REPO_ROOT / "scripts" / "bootstrap.ps1"
    sim_proj = tmp_path / "proj_fail_cases"
    _write_toml(sim_proj / "config" / "settings.example.toml")

    # Case 1: Vault path blocked by an existing regular file (cannot create directory)
    blocking_file = tmp_path / "file_blocking_vault"
    blocking_file.write_text("not a directory", encoding="utf-8")
    uncreatable_vault = blocking_file / "child_vault"

    proc_uncreatable = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(bootstrap_ps1),
            "-ProjectRoot",
            str(sim_proj),
            "-VaultPath",
            str(uncreatable_vault),
            "-SkipVenv",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_uncreatable.returncode != 0, "bootstrap.ps1 must fail when Vault path cannot be created!"

    # Case 2: Vault path is an NTFS directory junction
    outside_real = tmp_path / "outside_real_dir"
    outside_real.mkdir()
    junction_vault = tmp_path / "unsafe_junction_vault"
    mk = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_vault), str(outside_real)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mk.returncode == 0

    proc_junction = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(bootstrap_ps1),
            "-ProjectRoot",
            str(sim_proj),
            "-VaultPath",
            str(junction_vault),
            "-SkipVenv",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc_junction.returncode != 0, "bootstrap.ps1 must fail when Vault path is an NTFS junction!"
    assert list(outside_real.iterdir()) == [], "Unsafe junction target must remain untouched!"
