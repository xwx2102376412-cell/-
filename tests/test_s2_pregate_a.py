"""S2 Pre-Gate A (A1, A2, A3, A4) mandatory regression tests (Section 3 A5 + Task P items 1-7).

Includes REAL OS multiprocessing spawn concurrency tests for ``WhisperProcessLock`` and
``SqliteJobRegistry`` (never substituting thread tests for multiprocessing verification).
"""

from __future__ import annotations

import json
import multiprocessing as mp
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.config import Settings, load_settings  # noqa: E402
from src.evidence_integrity import (  # noqa: E402
    migrate_legacy_s1_evidence_bundle,
    verify_evidence_bundle_integrity,
)
from src.process_lock import (  # noqa: E402
    SqliteJobRegistry,
    TaskLockTimeoutError,
    WhisperProcessLock,
)
from src.timeline import (  # noqa: E402
    compute_dedup_key,
    process_video_to_evidence_bundle,
)
from src.video_input import (  # noqa: E402
    SecurityPolicyViolationError,
    SourceBlockedError,
    UnauthorizedMediaPathError,
    VideoInputError,
    _validate_extracted_remote_targets,
    acquire_online_video,
    validate_online_url,
    validate_ytdlp_extra_args,
)


def _make_settings(tmp_path: Path, *, online_policy: str = "disabled") -> Settings:
    proj = tmp_path / "proj"
    vault = tmp_path / "vault"
    (proj / "config").mkdir(parents=True, exist_ok=True)
    vault.mkdir(parents=True, exist_ok=True)
    for sub in ("inbox", "workspace", "review", "archive", "failed", "data", "data/models", "logs"):
        (proj / sub).mkdir(parents=True, exist_ok=True)

    cfg_path = proj / "config" / "settings.toml"
    vault_posix = str(vault).replace("\\", "/")
    cfg_path.write_text(
        "\n".join(
            [
                "[paths]",
                'project_root = "."',
                f'vault_path = "{vault_posix}"',
                'inbox_dir = "inbox"',
                'workspace_dir = "workspace"',
                'review_dir = "review"',
                'archive_dir = "archive"',
                'failed_dir = "failed"',
                'data_dir = "data"',
                'logs_dir = "logs"',
                'model_cache_dir = "data/models"',
                "[general]",
                'default_language = "zh"',
                'default_domain = "general"',
                "[workflow]",
                'review_mode = "auto_audit_gate"',
                "watch_enabled = false",
                'source_video_retention = "keep_original"',
                "[security]",
                "allow_cloud_media_upload = false",
                "allow_browser_cookies = false",
                "allow_overwrite_existing_notes = false",
                f'online_video_policy = "{online_policy}"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return load_settings(cfg_path)


def _synth_video(dest: Path, *, duration_s: float = 2.4) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    dest.parent.mkdir(parents=True, exist_ok=True)
    half = duration_s / 2.0
    v_filter = (
        f"color=c=darkred:s=320x200:d={half}:r=10[v0];"
        f"testsrc=s=320x200:d={half}:r=10[v1];"
        "[v0][v1]concat=n=2:v=1:a=0[vout]"
    )
    proc = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_s}",
            "-filter_complex",
            v_filter,
            "-map",
            "[vout]",
            "-map",
            "0:a",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(dest),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return dest


def _stub_asr(wav_p, mdl, dev, ctype, cache_d, lang_h):
    return (
        [
            (0, 1100, "第一节讲解产品内功基础定义。"),
            (1100, 2200, "第二节核对店铺主图与详情页指标。"),
        ],
        "zh",
    )


def _mp_lock_worker(
    cfg_file_str: str,
    video_path_str: str,
    sleep_s: float,
    events_dir_str: str,
    worker_tag: str,
) -> None:
    """Top-level multiprocessing child function (picklable under Windows 'spawn')."""
    settings = load_settings(cfg_file_str)
    events_dir = Path(events_dir_str)

    def _slow_asr(wav_p, mdl, dev, ctype, cache_d, lang_h):
        enter_ns = time.monotonic_ns()
        time.sleep(sleep_s)
        exit_ns = time.monotonic_ns()
        (events_dir / f"{worker_tag}.json").write_text(
            json.dumps(
                {
                    "worker": worker_tag,
                    "pid": mp.current_process().pid,
                    "enter_ns": enter_ns,
                    "exit_ns": exit_ns,
                }
            ),
            encoding="utf-8",
        )
        return ([(0, 1000, f"子进程任务 {worker_tag} 语音输出。"), (1000, 2100, "时间轴第二段。")], "zh")

    res = process_video_to_evidence_bundle(
        settings,
        input_path=Path(video_path_str),
        asr_runner=_slow_asr,
        enable_ocr=False,
        force_reprocess=True,
        lock_timeout_s=60.0,
    )
    assert res.status == "completed"


def _mp_hold_lock_child(lock_file_str: str, ready_file_str: str, hold_s: float) -> None:
    with WhisperProcessLock(Path(lock_file_str), timeout_s=5.0):
        Path(ready_file_str).write_text("LOCKED", encoding="utf-8")
        time.sleep(hold_s)


def test_a1_online_video_default_disabled_allowlist_and_limits(tmp_path: Path) -> None:
    """A1: Default disabled online policy, strict flag allowlist, verified host gate & resource limits."""
    settings_disabled = _make_settings(tmp_path / "d1", online_policy="disabled")

    # 1. Default policy disables online downloading cleanly with SourceBlockedError
    with pytest.raises(SourceBlockedError) as exc_info:
        acquire_online_video("https://www.youtube.com/watch?v=dQw4w9WgXcQ", tmp_path / "dl", settings_disabled)
    assert exc_info.value.reason_code == "online_video_disabled_by_policy"

    # 2. Strict yt-dlp parameter allowlist blocks arbitrary/exec/proxy/config/cookie flags
    assert validate_ytdlp_extra_args(["--socket-timeout", "15", "--retries", "2"]) == [
        "--socket-timeout",
        "15",
        "--retries",
        "2",
    ]
    for forbidden_args in (
        ["--cookies", "cookies.txt"],
        ["--cookies-from-browser", "edge"],
        ["--proxy", "http://127.0.0.1:7890"],
        ["--exec", "calc.exe"],
        ["--config-locations", "C:/evil.conf"],
        ["--plugin-dirs", "C:/plugins"],
        ["--external-downloader", "aria2c"],
        ["--postprocessor-args", "ffmpeg:-v quiet"],
        ["--arbitrary-unlisted-flag", "1"],
    ):
        with pytest.raises(SecurityPolicyViolationError):
            validate_ytdlp_extra_args(forbidden_args)

    # 3. Verified-platform host restriction & redirect target validation
    with pytest.raises(UnauthorizedMediaPathError):
        validate_online_url("https://unverified-random-host.example/video.mp4", require_verified_platform=True)
    assert (
        validate_online_url("https://www.bilibili.com/video/BV1xx411c7mD", require_verified_platform=True)
        == "https://www.bilibili.com/video/BV1xx411c7mD"
    )
    with pytest.raises(UnauthorizedMediaPathError):
        _validate_extracted_remote_targets({"webpage_url": "http://127.0.0.1:9000/internal"})
    with pytest.raises(UnauthorizedMediaPathError):
        _validate_extracted_remote_targets({"webpage_url": "https://evil-redirect.example.org/watch"})

    # 4. Free disk space pre-check before launching yt-dlp when verified_platforms_only is enabled
    settings_verified = _make_settings(tmp_path / "d2", online_policy="verified_platforms_only")
    with pytest.raises(VideoInputError, match="Insufficient free disk space"):
        acquire_online_video(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            tmp_path / "dl2",
            settings_verified,
            min_free_disk_bytes=10**18,  # 1 EB impossible threshold
        )


def test_a2_ten_factor_cache_fingerprint_and_sidecar_subtitle_update(tmp_path: Path) -> None:
    """A2 + Task P(5,6): All 10 config factors change dedup key; updating external subtitle creates new bundle without deleting old."""
    base_sha = "a" * 64
    base_key = compute_dedup_key(
        base_sha,
        language="zh",
        model_name="small",
        max_frames=20,
        external_subtitle_sha256="1" * 64,
        model_revision="rev_v1",
        transcribe_params={"beam_size": 5},
        ocr_enabled=False,
        tesseract_available=False,
        keyframe_config={"min_scene_gap_s": 2.0},
        engine_version="s2.1.0",
        bundle_schema_version=2,
    )

    mutations = [
        compute_dedup_key("b" * 64, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="2" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="en", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="medium", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v2", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 3}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=True, tesseract_available=True, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=10, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}, engine_version="s2.2.0"),
        compute_dedup_key(base_sha, language="zh", model_name="small", max_frames=20, external_subtitle_sha256="1" * 64, model_revision="rev_v1", transcribe_params={"beam_size": 5}, ocr_enabled=False, tesseract_available=False, keyframe_config={"min_scene_gap_s": 2.0}, bundle_schema_version=3),
    ]
    for mutated_key in mutations:
        assert mutated_key != base_key

    # End-to-end verification: sidecar .srt modification invalidates cache & preserves old bundle
    settings = _make_settings(tmp_path / "e2e")
    vid = _synth_video(settings.inbox_dir / "lesson.mp4")
    sidecar = settings.inbox_dir / "lesson.srt"
    sidecar.write_text("1\n00:00:00,100 --> 00:00:02,000\n第一版人工外挂字幕内容。\n", encoding="utf-8")

    run1 = process_video_to_evidence_bundle(settings, input_path=vid, enable_ocr=False)
    run2 = process_video_to_evidence_bundle(settings, input_path=vid, enable_ocr=False)
    assert run2.reused_existing is True and run2.job_id == run1.job_id

    # Update external sidecar subtitle content
    sidecar.write_text("1\n00:00:00,100 --> 00:00:02,000\n第二版更新后的人工外挂字幕内容。\n", encoding="utf-8")
    run3 = process_video_to_evidence_bundle(settings, input_path=vid, enable_ocr=False)
    assert run3.reused_existing is False
    assert run3.job_id != run1.job_id
    assert run3.dedup_key != run1.dedup_key
    # Historical bundle MUST still exist untouched!
    assert (run1.bundle_dir / "manifest.json").is_file()
    tx3 = json.loads((run3.bundle_dir / "transcript.json").read_text(encoding="utf-8"))
    assert "第二版更新后" in tx3["segments"][0]["text"]


def test_a3_manifest_integrity_tampering_bounds_and_honest_s1_migration(tmp_path: Path) -> None:
    """A3 + Task P(1,2,3,4): Detect corruption, transcript tampering, timestamp/path violations, and honest S1 migration."""
    settings = _make_settings(tmp_path)
    vid = _synth_video(settings.inbox_dir / "integrity.mp4")
    res = process_video_to_evidence_bundle(settings, input_path=vid, asr_runner=_stub_asr, enable_ocr=False)

    rep_ok = verify_evidence_bundle_integrity(res.bundle_dir)
    assert rep_ok.valid is True
    assert rep_ok.manifest_origin == "generated_at_capture"

    # 1. Tamper with transcript.json (Task P.2) -> SHA-256 mismatch caught even if structural JSON stays valid
    b_tamper = tmp_path / "copy_tamper"
    shutil.copytree(res.bundle_dir, b_tamper)
    tx_file = b_tamper / "transcript.json"
    tx_data = json.loads(tx_file.read_text(encoding="utf-8"))
    tx_data["segments"][0]["text"] = "被恶意篡改的原始字幕内容"
    tx_file.write_text(json.dumps(tx_data, ensure_ascii=False), encoding="utf-8")
    rep_tamper = verify_evidence_bundle_integrity(b_tamper)
    assert rep_tamper.valid is False
    assert any("tampered" in e for e in rep_tamper.errors)

    # 2. Out-of-range subtitle timestamp exceeding video duration (Task P.3)
    b_ts = tmp_path / "copy_ts"
    shutil.copytree(res.bundle_dir, b_ts)
    tx_bad = json.loads((b_ts / "transcript.json").read_text(encoding="utf-8"))
    tx_bad["segments"][-1]["end_ms"] = 999_999_000
    (b_ts / "transcript.json").write_text(json.dumps(tx_bad, ensure_ascii=False), encoding="utf-8")
    rep_ts = verify_evidence_bundle_integrity(b_ts)
    assert rep_ts.valid is False
    assert any("timestamp_exceeds_duration" in e for e in rep_ts.errors)

    # 3. Frame path traversal out of bundle (Task P.4)
    b_path = tmp_path / "copy_path"
    shutil.copytree(res.bundle_dir, b_path)
    tl_bad = json.loads((b_path / "timeline.json").read_text(encoding="utf-8"))
    tl_bad["shots"][0]["frame_path"] = "frames/../../outside.jpg"
    (b_path / "timeline.json").write_text(json.dumps(tl_bad, ensure_ascii=False), encoding="utf-8")
    rep_path = verify_evidence_bundle_integrity(b_path)
    assert rep_path.valid is False
    assert any("path_traversal_detected" in e for e in rep_path.errors)

    # 4. Corrupted JSON / missing file detection (Task P.1)
    b_corrupt = tmp_path / "copy_corrupt"
    shutil.copytree(res.bundle_dir, b_corrupt)
    (b_corrupt / "quality_report.json").write_text("{corrupt_json", encoding="utf-8")
    rep_corrupt = verify_evidence_bundle_integrity(b_corrupt)
    assert rep_corrupt.valid is False
    assert any("corrupt_json" in e for e in rep_corrupt.errors)

    # 5. Legacy S1 bundle migration: preserves all original files & stamps honest migration metadata
    b_legacy = tmp_path / "s1_legacy_bundle"
    shutil.copytree(res.bundle_dir, b_legacy)
    (b_legacy / "manifest.json").unlink()
    assert verify_evidence_bundle_integrity(b_legacy, require_manifest=True).valid is False

    before_tx_bytes = (b_legacy / "transcript.json").read_bytes()
    migrated_manifest = migrate_legacy_s1_evidence_bundle(b_legacy)
    assert (b_legacy / "transcript.json").read_bytes() == before_tx_bytes
    assert migrated_manifest["manifest_origin"] == "migrated_from_s1_legacy"
    assert migrated_manifest["historical_original_digests_available"] is False
    assert all(f["digest_origin"] == "computed_at_s2_migration" for f in migrated_manifest["files"])

    rep_migrated = verify_evidence_bundle_integrity(b_legacy, require_manifest=True)
    assert rep_migrated.valid is True
    assert rep_migrated.manifest_origin == "migrated_from_s1_legacy"


def test_a4_real_multiprocess_mutex_and_sqlite_crash_recovery(tmp_path: Path) -> None:
    """A4 + Task P(7): Real OS 'spawn' multiprocessing exclusion, lock timeout, and dead-PID crash recovery."""
    settings = _make_settings(tmp_path)
    vid1 = _synth_video(settings.inbox_dir / "mp_v1.mp4", duration_s=2.0)
    vid2 = _synth_video(settings.inbox_dir / "mp_v2.mp4", duration_s=2.0)
    events_dir = tmp_path / "mp_events"
    events_dir.mkdir(parents=True, exist_ok=True)

    ctx = mp.get_context("spawn")

    # 1. Verify cross-process lock timeout when another OS child process holds whisper_task.lock
    lock_file = settings.data_dir / "whisper_task.lock"
    ready_flag = tmp_path / "lock_ready.flag"
    holder = ctx.Process(target=_mp_hold_lock_child, args=(str(lock_file), str(ready_flag), 1.8))
    holder.start()
    try:
        deadline = time.monotonic() + 10.0
        while not ready_flag.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert ready_flag.exists(), "Child process failed to acquire lock in time"

        with pytest.raises(TaskLockTimeoutError):
            with WhisperProcessLock(lock_file, timeout_s=0.25):
                pass
    finally:
        holder.join(timeout=10.0)
        assert holder.exitcode == 0

    # 2. Simulate an abnormal crashed 'processing' job from a non-existent dead PID in SQLite
    reg = SqliteJobRegistry(settings.data_dir / "jobs_state.sqlite3")
    reg.record_state(
        "job_crashed_ghost",
        status="processing",
        dedup_key="ghost_key",
        bundle_dir=settings.workspace_dir / "jobs" / "job_crashed_ghost",
        owner_pid=999_999_991,  # non-existent PID
    )

    # 3. Launch 2 real independent OS processes concurrently executing the pipeline
    p1 = ctx.Process(
        target=_mp_lock_worker,
        args=(str(settings.config_file), str(vid1), 0.65, str(events_dir), "worker_A"),
    )
    p2 = ctx.Process(
        target=_mp_lock_worker,
        args=(str(settings.config_file), str(vid2), 0.65, str(events_dir), "worker_B"),
    )
    p1.start()
    p2.start()
    p1.join(timeout=60.0)
    p2.join(timeout=60.0)
    assert p1.exitcode == 0, f"Worker A failed with exit code {p1.exitcode}"
    assert p2.exitcode == 0, f"Worker B failed with exit code {p2.exitcode}"

    ev_a = json.loads((events_dir / "worker_A.json").read_text(encoding="utf-8"))
    ev_b = json.loads((events_dir / "worker_B.json").read_text(encoding="utf-8"))
    assert ev_a["pid"] != ev_b["pid"]
    # Strictly zero overlap between ASR execution windows across separate OS processes!
    first, second = sorted([ev_a, ev_b], key=lambda item: item["enter_ns"])
    assert first["exit_ns"] <= second["enter_ns"], (
        f"Concurrent Whisper execution detected across processes! {first} overlapped {second}"
    )

    # 4. Verify crashed ghost job was automatically recovered to 'failed' & both source videos untouched
    ghost_after = reg.get_job("job_crashed_ghost")
    assert ghost_after is not None
    assert ghost_after["status"] == "failed"
    assert ghost_after["error_code"] == "InterruptedProcessRecovery"
    assert vid1.is_file() and vid2.is_file()
