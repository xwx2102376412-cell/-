"""Real execution environment, dynamic report, FFmpeg, and repo security tests (S0 + S1)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.check_repo_security import (  # noqa: E402
    audit_git_repository,
    scan_relative_path,
    scan_text_content,
)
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
    """Verify project .venv Python (>= 3.11), pip, and pip check execute properly."""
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

    pip_check = _run_checked([str(venv_python), "-m", "pip", "check"])
    assert pip_check.returncode == 0, pip_check.stderr


def test_settings_example_and_local_load() -> None:
    """Verify TOML configuration loads accurately with safe S0/S1 defaults."""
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
    """Verify all required S0 & S1 project directories, modules, skill, seed templates, and CI workflow exist."""
    expected_dirs = [
        ".agents/skills",
        ".agents/skills/video-to-obsidian",
        "src",
        "src/knowledge",
        "scripts",
        "config",
        "config/domains",
        "config/obsidian_seed/00_知识导航",
        "config/obsidian_seed/90_模板",
        "inbox",
        "workspace",
        "review",
        "archive",
        "failed",
        "data",
        "tests",
        "logs",
        "docs",
        ".github/workflows",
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
        "scripts/check_repo_security.py",
        ".github/workflows/s0-ci.yml",
        ".agents/skills/video-to-obsidian/SKILL.md",
        "src/video_input.py",
        "src/transcription.py",
        "src/keyframes.py",
        "src/timeline.py",
        "src/cli.py",
        "src/evidence_integrity.py",
        "src/process_lock.py",
        "src/knowledge/schema.py",
        "src/knowledge/evidence.py",
        "src/knowledge/normalize.py",
        "src/knowledge/chaptering.py",
        "src/knowledge/distill.py",
        "src/knowledge/rendering.py",
        "src/knowledge/validation.py",
        "config/domains/general.toml",
        "config/domains/1688.toml",
        "config/domains/ai.toml",
        "config/domains/programming.toml",
        "config/domains/foreign_trade.toml",
        "config/obsidian_seed/00_知识导航/知识库使用说明.md",
        "config/obsidian_seed/00_知识导航/知识导航.md",
        "config/obsidian_seed/90_模板/基础课程笔记模板.md",
        "config/obsidian_seed/90_模板/基础原子知识模板.md",
        "config/obsidian_seed/90_模板/基础SOP模板.md",
    ]
    for rel_file in expected_files:
        target_file = REPO_ROOT / rel_file
        assert target_file.is_file(), f"Missing required project file: {rel_file}"


def test_ffmpeg_and_ffprobe_executable() -> None:
    """Verify ffmpeg and ffprobe are installed on PATH and return exit code 0."""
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
    """Verify FFmpeg synthesizes, probes, extracts 16kHz mono WAV and a JPEG keyframe."""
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


def test_dynamic_environment_report_no_hardcoding_and_decoupled_cuda(tmp_path: Path) -> None:
    """P1-01: Verify check_environment.ps1 has zero hardcoded machine strings and decouples CUDA checks."""
    ps_script = REPO_ROOT / "scripts" / "check_environment.ps1"
    script_source = ps_script.read_text(encoding="utf-8-sig")

    forbidden_hardcoded_literals = [
        "RTX 3050",
        "Ryzen 7",
        "53.91",
        "401.81",
        "561.09",
        "16 GB physical RAM",
        "E:/Video-to-Obsidian/data/models",
    ]
    for lit in forbidden_hardcoded_literals:
        assert lit not in script_source, f"Hardcoded machine literal found in check_environment.ps1: {lit!r}"

    # Execute check_environment.ps1 dynamically into tmp_path (-SkipNetwork for fast isolated verification)
    tmp_json = tmp_path / "live_env.json"
    tmp_md = tmp_path / "live_env.md"
    proc = _run_checked(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps_script),
            "-JsonOut",
            str(tmp_json),
            "-MarkdownOut",
            str(tmp_md),
            "-SkipNetwork",
        ],
        timeout=60,
    )
    assert proc.returncode == 0, f"check_environment.ps1 failed: {proc.stderr}\n{proc.stdout}"

    payload = json.loads(tmp_json.read_text(encoding="utf-8"))
    assert payload["stage"] == "S0"
    cuda_state = payload["hardware"]["cuda_state"]
    assert "toolkit_nvcc_status" in cuda_state
    assert "cublas_runtime_dll" in cuda_state
    assert "cudnn_runtime_dll" in cuda_state
    assert isinstance(cuda_state["cublas_runtime_dll"], dict)
    assert isinstance(cuda_state["cudnn_runtime_dll"], dict)
    assert "physical_installed_gb" in payload["hardware"]["memory"]

    # Also verify the committed repository report exists and has zero local username leaks
    repo_json = (REPO_ROOT / "docs" / "S0_ENVIRONMENT_REPORT.json").read_text(encoding="utf-8")
    repo_md = (REPO_ROOT / "docs" / "S0_ENVIRONMENT_REPORT.md").read_text(encoding="utf-8")
    json.loads(repo_json)
    is_ci = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    username = os.environ.get("USERNAME", "").strip()
    if (not is_ci) and username and len(username) >= 3:
        assert username.lower() not in repo_json.lower()
        assert username.lower() not in repo_md.lower()


def test_gitignore_and_precommit_security_scanner() -> None:
    """Section 8: Verify both .gitignore and scripts/check_repo_security.py enforce upload rules."""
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

    # Verify active pre-commit scanner catches forbidden paths & secrets independently of .gitignore
    for sample in forbidden_samples:
        assert scan_relative_path(sample), f"Scanner failed to flag forbidden path: {sample}"

    fake_key = "sk-" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1"
    assert scan_text_content("docs/sample.md", f"token={fake_key}")
    assert scan_text_content("docs/sample.md", "path=C:\\Users\\AlicePrivate\\file", local_username="AlicePrivate")

    # Live audit on current repository must pass with zero violations
    live_violations = audit_git_repository(REPO_ROOT)
    assert live_violations == [], f"Repository security audit failed: {live_violations}"
