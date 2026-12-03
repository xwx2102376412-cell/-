"""Real execution environment and FFmpeg media verification tests (S0 Task I)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.config import load_settings  # noqa: E402


def _run_checked(cmd: list[str], *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def test_venv_python_and_pip_executable() -> None:
    """1. Verify project .venv Python (>= 3.11) and pip execute properly."""
    venv_python = REPO_ROOT / ".venv" / "Scripts" / "python.exe"
    assert venv_python.is_file(), f"Missing .venv Python interpreter: {venv_python}"

    py_proc = _run_checked(
        [
            str(venv_python),
            "-c",
            "import sys, json; print(json.dumps({'ver': list(sys.version_info[:3]), 'prefix': sys.prefix}))",
        ]
    )
    assert py_proc.returncode == 0, py_proc.stderr
    info = json.loads(py_proc.stdout.strip())
    assert tuple(info["ver"]) >= (3, 11, 0), f"Expected Python >= 3.11, got {info['ver']}"
    assert Path(info["prefix"]).resolve() == (REPO_ROOT / ".venv").resolve()

    pip_proc = _run_checked([str(venv_python), "-m", "pip", "--version"])
    assert pip_proc.returncode == 0, pip_proc.stderr
    assert "pip " in pip_proc.stdout.lower()


def test_settings_example_and_local_load() -> None:
    """2. Verify TOML configuration loads accurately with safe S0 defaults."""
    example_cfg = REPO_ROOT / "config" / "settings.example.toml"
    assert example_cfg.is_file()

    example_settings = load_settings(example_cfg)
    assert example_settings.project_root == REPO_ROOT.resolve()
    assert example_settings.default_language == "zh"
    assert example_settings.watch_enabled is False
    assert example_settings.allow_cloud_media_upload is False
    assert example_settings.allow_browser_cookies is False
    assert example_settings.allow_overwrite_existing_notes is False
    assert example_settings.source_video_retention == "keep_original"

    active_settings = load_settings()
    assert active_settings.watch_enabled is False
    assert active_settings.allow_cloud_media_upload is False


def test_project_directory_structure_complete() -> None:
    """3. Verify all required S0 project directories and core files exist."""
    expected_dirs = [
        ".agents/skills",
        "src",
        "scripts",
        "config",
        "inbox",
        "workspace",
        "review",
        "archive",
        "failed",
        "data",
        "tests",
        "logs",
        "docs",
    ]
    for rel in expected_dirs:
        target = REPO_ROOT / rel
        assert target.is_dir(), f"Missing required project directory: {rel}"

    expected_files = [
        "AGENTS.md",
        "README.md",
        "HANDOVER.md",
        "requirements.txt",
        ".gitignore",
        "config/settings.example.toml",
        "scripts/check_environment.ps1",
        "scripts/bootstrap.ps1",
    ]
    for rel_file in expected_files:
        target_file = REPO_ROOT / rel_file
        assert target_file.is_file(), f"Missing required project file: {rel_file}"


def test_ffmpeg_and_ffprobe_executable() -> None:
    """5. Verify ffmpeg and ffprobe are installed on PATH and return exit code 0."""
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    assert ffmpeg_bin is not None, "ffmpeg not found on PATH"
    assert ffprobe_bin is not None, "ffprobe not found on PATH"

    ff_res = _run_checked([ffmpeg_bin, "-version"])
    fp_res = _run_checked([ffprobe_bin, "-version"])
    assert ff_res.returncode == 0, ff_res.stderr
    assert fp_res.returncode == 0, fp_res.stderr
    assert "ffmpeg version" in ff_res.stdout.lower()
    assert "ffprobe version" in fp_res.stdout.lower()


def test_ffmpeg_short_audio_and_video_processing(tmp_path: Path) -> None:
    """6. Verify FFmpeg synthesizes, probes, extracts 16kHz mono WAV and a JPEG keyframe."""
    ffmpeg_bin = shutil.which("ffmpeg")
    ffprobe_bin = shutil.which("ffprobe")
    assert ffmpeg_bin and ffprobe_bin

    media_dir = tmp_path / "媒体 测试 样本"
    media_dir.mkdir(parents=True, exist_ok=True)
    sample_mp4 = media_dir / "short_test_视频.mp4"
    extracted_wav = media_dir / "audio_16k.wav"
    extracted_jpg = media_dir / "frame_01.jpg"

    synth_proc = _run_checked(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=1.2:size=160x120:rate=5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(sample_mp4),
        ]
    )
    assert synth_proc.returncode == 0, f"FFmpeg synthesis failed: {synth_proc.stderr}"
    assert sample_mp4.is_file() and sample_mp4.stat().st_size > 512

    probe_proc = _run_checked(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type",
            "-of",
            "json",
            str(sample_mp4),
        ]
    )
    assert probe_proc.returncode == 0, probe_proc.stderr
    probe_data = json.loads(probe_proc.stdout)
    codec_types = {s.get("codec_type") for s in probe_data.get("streams", [])}
    assert {"video", "audio"}.issubset(codec_types)
    duration = float(probe_data["format"]["duration"])
    assert 0.8 <= duration <= 2.0

    wav_proc = _run_checked(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            str(sample_mp4),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(extracted_wav),
        ]
    )
    assert wav_proc.returncode == 0, wav_proc.stderr
    assert extracted_wav.is_file() and extracted_wav.stat().st_size > 16000

    jpg_proc = _run_checked(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-ss",
            "0.2",
            "-i",
            str(sample_mp4),
            "-frames:v",
            "1",
            str(extracted_jpg),
        ]
    )
    assert jpg_proc.returncode == 0, jpg_proc.stderr
    assert extracted_jpg.is_file() and extracted_jpg.stat().st_size > 200


def test_environment_report_json_valid_and_desensitized() -> None:
    """Verify S0_ENVIRONMENT_REPORT.json exists, has required schema, and desensitizes identity."""
    report_json = REPO_ROOT / "docs" / "S0_ENVIRONMENT_REPORT.json"
    report_md = REPO_ROOT / "docs" / "S0_ENVIRONMENT_REPORT.md"
    assert report_json.is_file(), "Missing docs/S0_ENVIRONMENT_REPORT.json (run check_environment.ps1)"
    assert report_md.is_file(), "Missing docs/S0_ENVIRONMENT_REPORT.md"

    raw_json_text = report_json.read_text(encoding="utf-8")
    raw_md_text = report_md.read_text(encoding="utf-8")
    payload = json.loads(raw_json_text)

    required_keys = {
        "generated_at",
        "stage",
        "os",
        "hardware",
        "tools",
        "obsidian",
        "workspace",
        "network",
        "issues",
        "recommendations",
    }
    assert required_keys.issubset(payload.keys())
    assert payload["stage"] == "S0"

    username = os.environ.get("USERNAME", "").strip()
    if username and len(username) >= 3:
        assert username.lower() not in raw_json_text.lower(), "Raw OS username leaked in JSON report"
        assert username.lower() not in raw_md_text.lower(), "Raw OS username leaked in Markdown report"


def test_gitignore_and_permanent_github_policy() -> None:
    """Verify AGENTS.md records the permanent GitHub policy and .gitignore blocks all 11 forbidden categories."""
    agents_md = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert "https://github.com/xwx2102376412-cell/-.git" in agents_md
    assert "feat(s0): initialize project and environment" in agents_md

    git_bin = shutil.which("git")
    assert git_bin is not None
    forbidden_samples = [
        ".venv/pyvenv.cfg",
        "config/settings.toml",
        ".env",
        "api_secret_key.txt",
        "inbox/lesson01.mp4",
        "audio_raw.wav",
        "course_subtitles.srt",
        "video_transcript.json",
        "frames/scene_0001.jpg",
        "private_screen.png",
        "Obsidian-Knowledge-Vault/01_来源笔记/note.md",
        "data/models/ggml-medium.bin",
        "whisper_weights.safetensors",
        "runtime.sqlite3",
        "logs/run.log",
        "workspace/chunk.tmp",
    ]
    proc = subprocess.run(
        [
            git_bin,
            "-c",
            "core.quotepath=false",
            "-C",
            str(REPO_ROOT),
            "check-ignore",
            "--no-index",
            *forbidden_samples,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    ignored = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    missing = set(forbidden_samples) - ignored
    assert not missing, f"Forbidden paths NOT ignored by .gitignore: {sorted(missing)}"

