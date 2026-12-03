"""Vault boundary, reparse-point, hard-link, and Windows illegal path regression tests (P0-01)."""

from __future__ import annotations

import os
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
    validate_vault_root,
)


def _create_ntfs_junction(link_path: Path, target_dir: Path) -> None:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"mklink /J failed: {proc.stderr}\n{proc.stdout}"


def test_chinese_and_space_paths_compatibility(tmp_path: Path) -> None:
    """Verify configuration loading and Vault writing work with Chinese & space paths."""
    proj_dir = tmp_path / "项目 工作区 测试"
    cfg_dir = proj_dir / "config"
    vault_dir = tmp_path / "正式 知识库 Vault"
    cfg_dir.mkdir(parents=True)
    vault_dir.mkdir(parents=True)

    cfg_file = cfg_dir / "settings.toml"
    cfg_file.write_text(
        "\n".join(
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
    """Verify configured Obsidian Vault exists, is safe, writable, and cleans up probe file."""
    settings = load_settings()
    vault_root = validate_vault_root(settings.vault_path)
    assert vault_root.is_dir()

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


def test_vault_root_junction_rejected(tmp_path: Path) -> None:
    """P0-01(1): Reject when Vault root itself is an NTFS directory junction."""
    outside_target = tmp_path / "real_outside_dir"
    outside_target.mkdir()
    vault_junction = tmp_path / "vault_is_junction"
    _create_ntfs_junction(vault_junction, outside_target)

    with pytest.raises(PathBoundaryError):
        validate_vault_root(vault_junction)
    with pytest.raises(PathBoundaryError):
        resolve_safe_vault_path(vault_junction, "01_来源笔记/note.md")
    with pytest.raises(PathBoundaryError):
        safe_write_vault_note(vault_junction, "01_来源笔记/note.md", "blocked")

    assert list(outside_target.iterdir()) == []


def test_vault_ancestor_junction_rejected(tmp_path: Path) -> None:
    """P0-01(2): Reject when an ancestor directory above Vault root is an NTFS junction."""
    real_parent = tmp_path / "real_parent_container"
    real_vault = real_parent / "inner_vault"
    real_vault.mkdir(parents=True)

    junction_parent = tmp_path / "redirected_parent_junction"
    _create_ntfs_junction(junction_parent, real_parent)

    vault_via_redirected_ancestor = junction_parent / "inner_vault"

    with pytest.raises(PathBoundaryError):
        validate_vault_root(vault_via_redirected_ancestor)
    with pytest.raises(PathBoundaryError):
        resolve_safe_vault_path(vault_via_redirected_ancestor, "01_来源笔记/note.md")
    with pytest.raises(PathBoundaryError):
        safe_write_vault_note(vault_via_redirected_ancestor, "01_来源笔记/note.md", "blocked")

    assert list(real_vault.iterdir()) == []


def test_vault_subdir_junction_rejected_both_external_and_internal(tmp_path: Path) -> None:
    """P0-01(3): Reject NTFS junctions inside Vault subdirectories regardless of target."""
    vault = tmp_path / "clean_vault"
    outside = tmp_path / "outside_target"
    inside_other = vault / "02_原子知识"
    inside_other.mkdir(parents=True)
    outside.mkdir()

    ext_junction = vault / "01_来源笔记" / "ext_junc"
    int_junction = vault / "01_来源笔记" / "int_junc"
    _create_ntfs_junction(ext_junction, outside)
    _create_ntfs_junction(int_junction, inside_other)

    for rel in ("01_来源笔记/ext_junc/escape.md", "01_来源笔记/int_junc/reparse_shift.md"):
        with pytest.raises(PathBoundaryError):
            resolve_safe_vault_path(vault, rel)
        with pytest.raises(PathBoundaryError):
            safe_write_vault_note(vault, rel, "blocked")

    assert list(outside.iterdir()) == []
    assert list(inside_other.iterdir()) == []


def test_windows_illegal_paths_and_names_rejected(tmp_path: Path) -> None:
    """P0-01(4): Reject reserved names, trailing space/dot, illegal chars, ADS, and traversals."""
    vault = tmp_path / "strict_vault"
    outside = tmp_path / "outside_dir"
    vault.mkdir()
    outside.mkdir()

    illegal_targets = [
        "",
        "   ",
        ".",
        "..",
        "../outside.md",
        "..\\outside.md",
        "01_来源笔记/../../outside.md",
        "01_来源笔记\\..\\..\\outside.md",
        "/etc/passwd",
        "\\Windows\\System32\\drivers\\etc\\hosts",
        "\\\\server\\share\\note.md",
        str(outside / "escape.md"),
        "C:relative_drive.md",
        "01_来源笔记//double_slash.md",
        "01_来源笔记/trailing_slash/",
        # Trailing space & trailing period on file or directory segments
        "01_来源笔记/note.md ",
        "01_来源笔记 /note.md",
        "01_来源笔记/note.md.",
        "01_来源笔记./note.md",
        # Alternate Data Streams & illegal characters & control characters
        "01_来源笔记/note.md:hidden_ads",
        "01_来源笔记/note.md:$DATA",
        "01_来源笔记/bad<char.md",
        "01_来源笔记/bad>char.md",
        '01_来源笔记/bad"char.md',
        "01_来源笔记/bad|char.md",
        "01_来源笔记/bad?char.md",
        "01_来源笔记/bad*char.md",
        "01_来源笔记/ctrl\x07bell.md",
        "01_来源笔记/nul\x00byte.md",
        # Windows reserved device names (bare & with extensions)
        "CON",
        "01_来源笔记/CON.md",
        "01_来源笔记/prn.txt.md",
        "01_来源笔记/AUX.md",
        "01_来源笔记/NUL",
        "01_来源笔记/COM1.md",
        "01_来源笔记/LPT9.md",
        "01_来源笔记/CONIN$.md",
    ]
    for bad in illegal_targets:
        with pytest.raises(PathBoundaryError, match=".*"):
            resolve_safe_vault_path(vault, bad)
        with pytest.raises(PathBoundaryError, match=".*"):
            safe_write_vault_note(vault, bad, "blocked")


def test_existing_file_protection_and_unapproved_overwrite_blocked(tmp_path: Path) -> None:
    """P0-01(5,7): Exclusive creation protects notes; overwrite without authorization fails."""
    vault = tmp_path / "vault"
    vault.mkdir()
    rel_note = "02_原子知识/手写核心笔记.md"
    original_content = "# 用户手写笔记\n严禁自动覆盖本文件内容。\n"

    note_file = safe_write_vault_note(vault, rel_note, original_content)
    mtime_before = note_file.stat().st_mtime_ns

    # Default mode must raise FileExistsError
    with pytest.raises(FileExistsError):
        safe_write_vault_note(vault, rel_note, "# 试图覆盖\n", allow_overwrite=False)

    # allow_overwrite=True without explicit overwrite_authorized=True must raise PermissionError
    with pytest.raises(PermissionError):
        safe_write_vault_note(vault, rel_note, "# 未授权覆盖\n", allow_overwrite=True)

    assert note_file.read_text(encoding="utf-8") == original_content
    assert note_file.stat().st_mtime_ns == mtime_before


def test_existing_hardlink_protection(tmp_path: Path) -> None:
    """P0-01(6): Refuse to clobber hard-linked files even when overwrite is explicitly authorized."""
    vault = tmp_path / "vault_hl"
    outside = tmp_path / "outside_hl"
    (vault / "02_原子知识").mkdir(parents=True)
    outside.mkdir()

    external_secret = outside / "external_sensitive.md"
    original_secret_text = "EXTERNAL_SENSITIVE_DATA_DO_NOT_MODIFY\n"
    external_secret.write_text(original_secret_text, encoding="utf-8")

    hardlinked_in_vault = vault / "02_原子知识" / "linked_note.md"
    os.link(external_secret, hardlinked_in_vault)
    assert os.stat(hardlinked_in_vault).st_nlink == 2

    # Default exclusive mode blocks it
    with pytest.raises(FileExistsError):
        safe_write_vault_note(vault, "02_原子知识/linked_note.md", "new_text", allow_overwrite=False)

    # Even explicitly authorized overwrite mode MUST reject st_nlink > 1
    with pytest.raises(PathBoundaryError, match="hard-linked"):
        safe_write_vault_note(
            vault,
            "02_原子知识/linked_note.md",
            "new_text",
            allow_overwrite=True,
            overwrite_authorized=True,
        )

    assert external_secret.read_text(encoding="utf-8") == original_secret_text
    assert hardlinked_in_vault.read_text(encoding="utf-8") == original_secret_text


def test_directory_redirection_and_target_is_directory_blocked(tmp_path: Path) -> None:
    """P0-01(7): Reject writing over an existing directory or when an ancestor redirects outside."""
    vault = tmp_path / "vault_dir_check"
    outside = tmp_path / "outside_sink"
    (vault / "03_实操SOP" / "existing_folder").mkdir(parents=True)
    outside.mkdir()

    with pytest.raises(IsADirectoryError):
        safe_write_vault_note(vault, "03_实操SOP/existing_folder", "cannot overwrite folder")

    # Simulate directory redirection: replace a normal empty subdir with a junction to outside
    redirect_subdir = vault / "04_案例研究"
    _create_ntfs_junction(redirect_subdir, outside)

    with pytest.raises(PathBoundaryError):
        safe_write_vault_note(vault, "04_案例研究/case01/note.md", "blocked")

    assert list(outside.iterdir()) == []
