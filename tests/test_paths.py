"""Filesystem safety, Chinese/space path compatibility, Vault write & bootstrap idempotency tests."""

from __future__ import annotations

import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.config import load_settings  # noqa: E402
from src.paths import (  # noqa: E402
    PathBoundaryError,
    resolve_safe_vault_path,
    safe_write_vault_note,
)


def test_chinese_and_space_paths_compatibility(tmp_path: Path) -> None:
    """4. Verify configuration loading and Vault writing work with Chinese & space paths."""
    proj_dir = tmp_path / "项目 工作区 测试"
    cfg_dir = proj_dir / "config"
    vault_dir = tmp_path / "正式 知识库 Vault"
    cfg_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    cfg_file = cfg_dir / "settings.toml"
    cfg_file.write_text(
        '\n'.join(
            [
                "[paths]",
                'project_root = "."',
                'vault_path = "../正式 知识库 Vault"',
                'inbox_dir = "视频 输入"',
                'workspace_dir = "临时 工作区"',
                'review_dir = "待审 目录"',
                'archive_dir = "归档 目录"',
                'failed_dir = "失败 目录"',
                'data_dir = "数据 目录"',
                'logs_dir = "日志 目录"',
                'model_cache_dir = "数据 目录/模型 缓存"',
                "[general]",
                'default_language = "zh"',
                "[workflow]",
                'review_mode = "auto_audit_gate"',
                "watch_enabled = false",
                'source_video_retention = "keep_original"',
                "[security]",
                "allow_cloud_media_upload = false",
                "allow_browser_cookies = false",
                "allow_overwrite_existing_notes = false",
            ]
        ),
        encoding="utf-8",
    )

    loaded = load_settings(cfg_file)
    assert loaded.vault_path == vault_dir.resolve()
    assert loaded.model_cache_dir == (proj_dir / "数据 目录" / "模型 缓存").resolve()

    note_rel = "01_来源笔记/1688 选品 实操/第 01 节 供应链分析.md"
    expected_text = "# 1688 供应链分析\n\n- 证据状态：`source_supported` `[00:01:25]`\n"
    written_path = safe_write_vault_note(loaded.vault_path, note_rel, expected_text)
    assert written_path.is_file()
    assert written_path.read_text(encoding="utf-8") == expected_text


def test_configured_vault_structure_and_safe_write_cleanup() -> None:
    """7. Verify configured Obsidian Vault exists, is writable, and cleans up test probe cleanly."""
    settings = load_settings()
    vault_root = settings.vault_path
    assert vault_root.is_dir(), f"Configured Vault directory missing: {vault_root}"

    expected_vault_subdirs = [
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
    ]
    for sub in expected_vault_subdirs:
        assert (vault_root / sub).is_dir(), f"Missing Vault subdirectory: {sub}"

    snapshot_before = sorted(p.relative_to(vault_root).as_posix() for p in vault_root.rglob("*"))
    probe_rel = f"07_待验证知识/_s0_pytest_write_probe_{uuid.uuid4().hex}.md"
    probe_content = (
        "---\ntitle: S0 Automated Write Probe\nreview_status: test_only\n---\n"
        "Temporary S0 verification file; automatically deleted on test teardown.\n"
    )
    created_probe: Path | None = None
    try:
        created_probe = safe_write_vault_note(vault_root, probe_rel, probe_content)
        assert created_probe.is_file()
        assert created_probe.read_text(encoding="utf-8") == probe_content
    finally:
        if created_probe is not None and created_probe.exists():
            created_probe.unlink()

    snapshot_after = sorted(p.relative_to(vault_root).as_posix() for p in vault_root.rglob("*"))
    assert snapshot_after == snapshot_before, "Vault file tree changed unexpectedly after test cleanup!"


def test_safe_write_never_overwrites_existing_note(tmp_path: Path) -> None:
    """8. Verify existing handwritten notes are strictly protected from overwrite."""
    vault = tmp_path / "vault"
    vault.mkdir()
    rel_note = "02_原子知识/手写核心笔记.md"
    original_content = "# 用户手写笔记\n严禁自动覆盖本文件内容。\n"

    note_file = safe_write_vault_note(vault, rel_note, original_content)
    mtime_before = note_file.stat().st_mtime_ns

    with pytest.raises(FileExistsError):
        safe_write_vault_note(vault, rel_note, "# 试图覆盖的新内容\n", allow_overwrite=False)

    assert note_file.read_text(encoding="utf-8") == original_content
    assert note_file.stat().st_mtime_ns == mtime_before


def test_out_of_bounds_traversal_and_junction_rejected(tmp_path: Path) -> None:
    """9. Verify parent traversal, rooted/drive paths, ADS, and NTFS junctions outside Vault fail."""
    vault = tmp_path / "safe_vault"
    outside = tmp_path / "outside_secret_dir"
    vault.mkdir()
    outside.mkdir()

    illegal_targets = [
        "",
        ".",
        "..",
        "../outside.md",
        "..\\outside.md",
        "01_来源笔记/../../outside.md",
        "01_来源笔记\\..\\..\\outside.md",
        "/etc/passwd",
        "\\Windows\\System32\\drivers\\etc\\hosts",
        str(outside / "escape.md"),
        "C:relative_drive.md",
        "01_来源笔记/note.md:hidden_ads",
        "01_来源笔记/CON.md",
    ]
    for bad in illegal_targets:
        with pytest.raises(PathBoundaryError):
            resolve_safe_vault_path(vault, bad)
        with pytest.raises(PathBoundaryError):
            safe_write_vault_note(vault, bad, "blocked")

    # Real Windows NTFS directory junction pointing outside Vault (no elevation required)
    junction_dir = vault / "01_来源笔记" / "linked_outside"
    junction_dir.parent.mkdir(parents=True, exist_ok=True)
    mklink = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction_dir), str(outside)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mklink.returncode == 0, f"Failed to create NTFS test junction: {mklink.stderr}"

    with pytest.raises(PathBoundaryError):
        resolve_safe_vault_path(vault, "01_来源笔记/linked_outside/escaped_note.md")
    with pytest.raises(PathBoundaryError):
        safe_write_vault_note(vault, "01_来源笔记/linked_outside/escaped_note.md", "should_not_write")

    assert list(outside.iterdir()) == [], "Out-of-bounds directory must remain completely untouched!"


def test_bootstrap_script_idempotent_preserves_existing_files(tmp_path: Path) -> None:
    """10. Verify bootstrap.ps1 can run repeatedly without clobbering existing project or Vault files."""
    bootstrap_ps1 = REPO_ROOT / "scripts" / "bootstrap.ps1"
    assert bootstrap_ps1.is_file()

    sim_proj = tmp_path / "模拟项目目录"
    sim_vault = tmp_path / "模拟知识库 Vault"
    (sim_proj / "config").mkdir(parents=True)
    (sim_vault / "00_知识导航").mkdir(parents=True)

    readme_sentinel = "# 既有 README 哨兵内容 — 严禁被初始化脚本覆盖\n"
    cfg_sentinel = '[paths]\nproject_root = "."\nvault_path = "../模拟知识库 Vault"\n'
    vault_note_sentinel = "# 用户已有知识导航 — 严禁覆盖\n"

    readme_path = sim_proj / "README.md"
    cfg_path = sim_proj / "config" / "settings.example.toml"
    vault_note_path = sim_vault / "00_知识导航" / "知识导航.md"

    readme_path.write_text(readme_sentinel, encoding="utf-8")
    cfg_path.write_text(cfg_sentinel, encoding="utf-8")
    vault_note_path.write_text(vault_note_sentinel, encoding="utf-8")

    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(bootstrap_ps1),
        "-ProjectRoot",
        str(sim_proj),
        "-VaultPath",
        str(sim_vault),
        "-SkipPipInstall",
    ]
    for run_idx in (1, 2):
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, f"bootstrap.ps1 run #{run_idx} failed: {proc.stderr}\n{proc.stdout}"

    for req_dir in ("inbox", "workspace", "review", "archive", "failed", "data", "tests", "logs", "docs"):
        assert (sim_proj / req_dir).is_dir()
    for req_vdir in ("01_来源笔记", "02_原子知识", "03_实操SOP", "07_待验证知识", "90_模板", "99_附件"):
        assert (sim_vault / req_vdir).is_dir()

    assert readme_path.read_text(encoding="utf-8") == readme_sentinel
    assert cfg_path.read_text(encoding="utf-8") == cfg_sentinel
    assert vault_note_path.read_text(encoding="utf-8") == vault_note_sentinel
