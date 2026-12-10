"""Regression tests for S0 residual security pre-gates S0-R01 and S0-R02 (Section 3)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.check_repo_security import inspect_git_repository  # noqa: E402
from scripts.check_repo_security import main as security_cli_main  # noqa: E402


def _init_temp_git_repo(repo_dir: Path) -> str:
    git_bin = shutil.which("git")
    assert git_bin is not None
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run([git_bin, "-C", str(repo_dir), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run([git_bin, "-C", str(repo_dir), "config", "user.name", "TestBot"], check=True, capture_output=True)
    subprocess.run(
        [git_bin, "-C", str(repo_dir), "config", "user.email", "test@localhost"],
        check=True,
        capture_output=True,
    )
    return git_bin


def test_s0_r01_staged_secret_blocked_even_after_working_tree_cleaned(tmp_path: Path) -> None:
    """S0-R01(1): Staged index contains simulated secret while working tree is scrubbed -> MUST block."""
    repo = tmp_path / "repo_staged_secret"
    git_bin = _init_temp_git_repo(repo)

    doc_file = repo / "docs" / "note.md"
    doc_file.parent.mkdir(parents=True)
    simulated_secret = "sk-" + "SimulatedTestOnlyKey1234567890ABCD"
    doc_file.write_text(f"token = {simulated_secret}\n", encoding="utf-8")

    subprocess.run([git_bin, "-C", str(repo), "add", "docs/note.md"], check=True, capture_output=True)

    # Scrub the working tree file AFTER staging — old worktree-only scanners would miss this!
    doc_file.write_text("token = <REDACTED>\n", encoding="utf-8")

    result = inspect_git_repository(repo)
    assert not result.index_clean, "Scanner failed to catch secret remaining in staged Git index blob!"
    assert any("[INDEX]" in v and "OpenAI API Key" in v for v in result.index_violations)
    assert security_cli_main(["--repo-root", str(repo)]) == 1


def test_s0_r01_clean_index_vs_dirty_unstaged_worktree_distinguished(tmp_path: Path, capsys) -> None:
    """S0-R01(2): Clean staged index + unstaged simulated secret in worktree -> clearly distinguished."""
    repo = tmp_path / "repo_unstaged_only"
    git_bin = _init_temp_git_repo(repo)

    readme = repo / "README.md"
    readme.write_text("# Clean Staged Content\n", encoding="utf-8")
    subprocess.run([git_bin, "-C", str(repo), "add", "README.md"], check=True, capture_output=True)
    subprocess.run([git_bin, "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    # Modify tracked file WITHOUT staging, and add an untracked sensitive file WITHOUT staging
    simulated_pat = "ghp_" + "SimulatedUnstagedToken1234567890ABCDEF"
    readme.write_text(f"# Dirty Unstaged\n{simulated_pat}\n", encoding="utf-8")
    untracked_mp4 = repo / "draft_video.mp4"
    untracked_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")

    result = inspect_git_repository(repo)
    assert result.index_clean is True
    assert result.worktree_clean is False
    assert result.status == "pass_with_worktree_warnings"
    assert result.index_violations == ()
    assert any("[WORKTREE_UNSTAGED]" in w and "GitHub Token" in w for w in result.worktree_warnings)
    assert any("[WORKTREE_UNSTAGED]" in w and ".mp4" in w for w in result.worktree_warnings)

    exit_default = security_cli_main(["--repo-root", str(repo), "--json"])
    out_json = json.loads(capsys.readouterr().out)
    assert exit_default == 0
    assert out_json["index_clean"] is True
    assert out_json["worktree_clean"] is False

    exit_strict = security_cli_main(["--repo-root", str(repo), "--fail-on-worktree"])
    capsys.readouterr()
    assert exit_strict == 2


def test_s0_r01_staged_forbidden_file_type_blocked_even_if_deleted_in_worktree(tmp_path: Path) -> None:
    """S0-R01(3): Forbidden media/model/subtitle file staged in index MUST be blocked."""
    repo = tmp_path / "repo_staged_forbidden_type"
    git_bin = _init_temp_git_repo(repo)

    bad_media = repo / "sample_audio.wav"
    bad_media.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt ")
    subprocess.run([git_bin, "-C", str(repo), "add", "-f", "sample_audio.wav"], check=True, capture_output=True)

    # Delete working copy while keeping it staged in index
    bad_media.unlink()

    result = inspect_git_repository(repo)
    assert not result.index_clean
    assert any(".wav" in v and "[INDEX]" in v for v in result.index_violations)
    assert security_cli_main(["--repo-root", str(repo)]) == 1


def test_s0_r01_nul_delimited_unusual_filenames_parsed_without_bypass(tmp_path: Path) -> None:
    """S0-R01(4): Unusual filenames with spaces, quotes, brackets & UTF-8 Chinese parsed via -z."""
    repo = tmp_path / "repo_unusual_names"
    git_bin = _init_temp_git_repo(repo)

    tricky_dir = repo / "目录 含空格 '单引号' & [括号]"
    tricky_dir.mkdir(parents=True)
    tricky_sub = tricky_dir / "课程 '特殊' 字幕 #1.srt"
    tricky_sub.write_text("1\n00:00:00,000 --> 00:00:01,000\n测试\n", encoding="utf-8")

    tricky_note = tricky_dir / "笔记 '特殊' 文档.md"
    fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
    tricky_note.write_text(f"key={fake_aws}\n", encoding="utf-8")

    subprocess.run([git_bin, "-C", str(repo), "add", "-f", "."], check=True, capture_output=True)
    # Remove from disk to prove -z index + cat-file blob path works end-to-end
    tricky_sub.unlink()
    tricky_note.unlink()

    result = inspect_git_repository(repo)
    assert not result.index_clean
    assert any(".srt" in v and "课程 '特殊' 字幕 #1.srt" in v for v in result.index_violations)
    assert any("AWS Access Key ID" in v and "笔记 '特殊' 文档.md" in v for v in result.index_violations)


def _create_junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    mk = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mk.returncode == 0, f"mklink /J failed: {mk.stderr}"


def test_s0_r02_bootstrap_blocks_project_root_junction_before_creating_any_files(tmp_path: Path) -> None:
    """S0-R02(1): If ProjectRoot itself is an NTFS junction, bootstrap aborts BEFORE writing anything."""
    real_sink = tmp_path / "real_project_sink"
    real_sink.mkdir()
    proj_junction = tmp_path / "project_root_is_junction"
    _create_junction(proj_junction, real_sink)
    safe_vault = tmp_path / "safe_vault"

    bootstrap_ps1 = REPO_ROOT / "scripts" / "bootstrap.ps1"
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(bootstrap_ps1),
            "-ProjectRoot",
            str(proj_junction),
            "-VaultPath",
            str(safe_vault),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode != 0, "bootstrap.ps1 must reject ProjectRoot NTFS junction!"
    # CRITICAL S0-R02 assertion: ZERO directories (.venv, inbox, config, etc.) created inside sink!
    assert list(real_sink.iterdir()) == [], f"Files leaked through ProjectRoot junction: {list(real_sink.iterdir())}"
    assert not safe_vault.exists()


def test_s0_r02_bootstrap_blocks_project_ancestor_junction_before_creating_any_files(tmp_path: Path) -> None:
    """S0-R02(2): If an ancestor directory above ProjectRoot is an NTFS junction, bootstrap aborts cleanly."""
    real_parent = tmp_path / "real_parent_sink"
    real_parent.mkdir()
    ancestor_junction = tmp_path / "ancestor_is_junction"
    _create_junction(ancestor_junction, real_parent)

    nested_project = ancestor_junction / "subdir" / "Video-to-Obsidian"
    safe_vault = tmp_path / "safe_vault_2"

    bootstrap_ps1 = REPO_ROOT / "scripts" / "bootstrap.ps1"
    proc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(bootstrap_ps1),
            "-ProjectRoot",
            str(nested_project),
            "-VaultPath",
            str(safe_vault),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode != 0, "bootstrap.ps1 must reject ancestor NTFS junction above ProjectRoot!"
    assert list(real_parent.iterdir()) == [], (
        f"Directories/files leaked through ancestor junction: {list(real_parent.iterdir())}"
    )
    assert not safe_vault.exists()
