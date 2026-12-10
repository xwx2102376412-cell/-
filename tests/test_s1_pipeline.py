"""Comprehensive S1 video processing pipeline automated tests (Task J, items 1-17 + real Whisper #18).

Note on Mock vs Real Model Verification (Task J):
- Tests 01..17 use deterministic FFmpeg-synthesized real media files combined with deterministic
  stub ASR runners ONLY where testing pipeline state transitions, error handling, or GPU->CPU
  fallback mechanics (so CI never downloads 500MB model weights).
- ``test_18_real_local_faster_whisper_chinese_asr_integration`` executes REAL ``faster-whisper``
  neural inference (no mocks!) against synthesized Mandarin speech whenever local ``small`` model
  weights are present (mandatory on local workstation; skipped only on stateless GitHub CI runners).
"""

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

from src.cli import main as cli_main  # noqa: E402
from src.config import Settings, load_settings  # noqa: E402
from src.keyframes import (  # noqa: E402
    extract_clip_sampled_frames,
    extract_frames_at_timestamps,
    extract_keyframes,
)
from src.timeline import (  # noqa: E402
    JobRegistry,
    align_timeline,
    process_video_to_evidence_bundle,
    validate_completed_evidence_bundle,
)
from src.transcription import (  # noqa: E402
    TranscriptSegment,
    assess_transcript_quality,
    classify_caption_track,
    dedupe_rolling_segments,
    parse_srt_or_vtt,
)
from src.video_input import (  # noqa: E402
    CorruptedMediaError,
    SecurityPolicyViolationError,
    SourceBlockedError,
    UnauthorizedMediaPathError,
    VideoInputError,
    _classify_ytdlp_failure,
    compute_file_sha256,
    probe_local_video,
    validate_online_url,
)


def _make_isolated_settings(tmp_path: Path) -> Settings:
    proj = tmp_path / "isolated_proj"
    vault = tmp_path / "isolated_vault"
    cfg_dir = proj / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    vault.mkdir(parents=True, exist_ok=True)
    for sub in ("inbox", "workspace", "review", "archive", "failed", "data", "data/models", "logs"):
        (proj / sub).mkdir(parents=True, exist_ok=True)

    cfg_file = cfg_dir / "settings.toml"
    vault_posix = str(vault).replace("\\", "/")
    cfg_file.write_text(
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
                "[workflow]",
                'review_mode = "auto_audit_gate"',
                "watch_enabled = false",
                'source_video_retention = "keep_original"',
                "[security]",
                "allow_cloud_media_upload = false",
                "allow_browser_cookies = false",
                "allow_overwrite_existing_notes = false",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return load_settings(cfg_file)


def _synth_multi_scene_video(
    dest: Path,
    *,
    with_audio: bool = True,
    scene_seconds: float = 1.0,
) -> Path:
    """Synthesize a real 3-scene distinct-color video (red -> navy -> forest) using FFmpeg lavfi."""
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    dest.parent.mkdir(parents=True, exist_ok=True)

    total_dur = scene_seconds * 3
    v_filter = (
        f"color=c=red:s=320x200:d={scene_seconds}:r=10[v0];"
        f"color=c=navy:s=320x200:d={scene_seconds}:r=10[v1];"
        f"testsrc=s=320x200:d={scene_seconds}:r=10[v2];"
        "[v0][v1][v2]concat=n=3:v=1:a=0[vout]"
    )
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y"]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=frequency=440:duration={total_dur}"])

    cmd.extend(["-filter_complex", v_filter, "-map", "[vout]"])
    if with_audio:
        cmd.extend(["-map", "0:a", "-c:a", "aac"])
    else:
        cmd.append("-an")

    v_codec = "libvpx" if dest.suffix.lower() == ".webm" else "libx264"
    a_override = ["-c:a", "libvorbis"] if (with_audio and dest.suffix.lower() == ".webm") else []
    cmd.extend(["-c:v", v_codec, "-pix_fmt", "yuv420p", *a_override, str(dest)])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"FFmpeg video synthesis failed: {proc.stderr}"
    return dest


def _stub_chinese_asr_runner(wav_path, model_name, device, compute_type, cache_dir, lang_hint):
    assert wav_path.is_file() and wav_path.stat().st_size > 1000
    return (
        [
            (0, 1000, "第一部分讲解1688选品核心指标。"),
            (1000, 2000, "第二部分核对后台供应链成本参数。"),
            (2000, 2900, "第三部分整理实操SOP行动清单。"),
        ],
        "zh",
    )


def test_01_video_file_detection_and_metadata_probe(tmp_path: Path) -> None:
    """Task J(1): Probe MP4, MKV, and WebM metadata (SHA-256, duration, resolution, audio)."""
    settings = _make_isolated_settings(tmp_path)
    for ext in (".mp4", ".mkv", ".webm"):
        vid = _synth_multi_scene_video(settings.inbox_dir / f"sample{ext}", scene_seconds=0.8)
        meta = probe_local_video(vid, settings)
        assert meta.extension == ext
        assert len(meta.sha256) == 64
        assert 2.0 <= meta.duration_s <= 3.0
        assert meta.width == 320 and meta.height == 200
        assert meta.has_video is True
        assert meta.has_audio is True


def test_02_chinese_and_space_video_path_pipeline(tmp_path: Path) -> None:
    """Task J(2): Full pipeline compatibility with Chinese characters and spaces in paths."""
    settings = _make_isolated_settings(tmp_path)
    zh_dir = settings.inbox_dir / "中文 课程 目录 2026"
    vid = _synth_multi_scene_video(zh_dir / "第 01 讲 1688 产品内功.mp4", scene_seconds=1.0)

    res = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_stub_chinese_asr_runner,
        enable_ocr=False,
    )
    assert res.status == "completed"
    ok, q = validate_completed_evidence_bundle(res.bundle_dir)
    assert ok and q == "pass"


def test_03_corrupted_and_empty_media_handling(tmp_path: Path) -> None:
    """Task J(3): Reject 0-byte, corrupted random bytes, unsupported extensions, and directories."""
    settings = _make_isolated_settings(tmp_path)

    empty_mp4 = settings.inbox_dir / "empty.mp4"
    empty_mp4.write_bytes(b"")
    with pytest.raises(CorruptedMediaError):
        probe_local_video(empty_mp4, settings)

    corrupt_mp4 = settings.inbox_dir / "corrupt.mp4"
    corrupt_mp4.write_bytes(b"NOT_A_VALID_MP4_CONTAINER_HEADER_1234567890")
    with pytest.raises(CorruptedMediaError):
        process_video_to_evidence_bundle(settings, input_path=corrupt_mp4, asr_runner=_stub_chinese_asr_runner)

    # Verify failed job was recorded as 'failed' and never 'completed'
    reg_data = json.loads((settings.data_dir / "s1_jobs_index.json").read_text(encoding="utf-8"))
    statuses = [j["status"] for j in reg_data["jobs"].values()]
    assert "failed" in statuses and "completed" not in statuses

    with pytest.raises(VideoInputError, match="Directory input is not allowed"):
        probe_local_video(settings.inbox_dir, settings)


def test_04_silent_no_audio_track_video_handling(tmp_path: Path) -> None:
    """Task J(4): Video with no audio stream completes safely with quality_status='fail'."""
    settings = _make_isolated_settings(tmp_path)
    silent_vid = _synth_multi_scene_video(settings.inbox_dir / "silent_screen.mp4", with_audio=False)

    res = process_video_to_evidence_bundle(
        settings,
        input_path=silent_vid,
        asr_runner=_stub_chinese_asr_runner,
        enable_ocr=False,
    )
    assert res.status == "completed"
    assert res.quality_status == "fail"
    assert res.eligible_for_vault is False

    tx = json.loads((res.bundle_dir / "transcript.json").read_text(encoding="utf-8"))
    qr = json.loads((res.bundle_dir / "quality_report.json").read_text(encoding="utf-8"))
    assert tx["transcript_source"] == "no_audio_track"
    assert "no_audio_stream" in tx["quality_reasons"]
    assert qr["eligible_for_vault"] is False
    assert qr["candidate_ready_for_s2_review"] is False


def test_05_existing_subtitle_priority_and_machine_translation_rejection(tmp_path: Path) -> None:
    """Task J(5): Prefer manual sidecar & embedded subtitles over ASR; reject auto-translations."""
    assert classify_caption_track("zh", "zh") == "original"
    assert classify_caption_track("zh-Hans", "zh") == "regional"
    assert classify_caption_track("en-zh", "zh") == "translation"
    assert classify_caption_track("zh-en", "en") == "translation"

    settings = _make_isolated_settings(tmp_path)
    vid = _synth_multi_scene_video(settings.inbox_dir / "sub_prio.mp4", scene_seconds=1.0)

    # Machine-translated sidecar MUST be ignored, while manual .zh.srt MUST win without calling ASR
    (settings.inbox_dir / "sub_prio.en-zh.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nmachine translated bad track\n",
        encoding="utf-8",
    )
    (settings.inbox_dir / "sub_prio.zh.srt").write_text(
        "1\n00:00:00,100 --> 00:00:02,500\n人工校对的原语言高质量中文字幕。\n",
        encoding="utf-8",
    )

    def _asr_must_not_run(*_args):
        raise AssertionError("ASR should not run when valid manual subtitle exists!")

    res_manual = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_asr_must_not_run,
        enable_ocr=False,
    )
    tx_manual = json.loads((res_manual.bundle_dir / "transcript.json").read_text(encoding="utf-8"))
    assert tx_manual["transcript_source"] == "manual_subtitle"
    assert "人工校对" in tx_manual["segments"][0]["text"]

    # Rung 2: Embedded independent SRT stream muxed inside MKV container
    raw_srt = tmp_path / "embed.srt"
    raw_srt.write_text("1\n00:00:00,200 --> 00:00:02,600\n容器内置独立字幕轨道测试成功。\n", encoding="utf-8")
    mkv_with_sub = settings.inbox_dir / "with_embedded_sub.mkv"
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    mux = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            str(vid),
            "-i",
            str(raw_srt),
            "-c",
            "copy",
            "-c:s",
            "srt",
            "-metadata:s:s:0",
            "language=chi",
            str(mkv_with_sub),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert mux.returncode == 0, mux.stderr

    res_emb = process_video_to_evidence_bundle(
        settings,
        input_path=mkv_with_sub,
        asr_runner=_asr_must_not_run,
        enable_ocr=False,
    )
    tx_emb = json.loads((res_emb.bundle_dir / "transcript.json").read_text(encoding="utf-8"))
    assert tx_emb["transcript_source"] == "embedded_subtitle"
    assert "容器内置独立字幕" in tx_emb["segments"][0]["text"]


def test_06_subtitle_timestamp_validation() -> None:
    """Task J(6): Reject negative, inverted (end < start), non-monotonic, and out-of-range timestamps."""
    inverted = [TranscriptSegment(2000, 1000, "倒置时间戳", "zh", "manual_subtitle")]
    st1, r1, _ = assess_transcript_quality(inverted, 10.0, "manual_subtitle")
    assert st1 == "fail" and "end_before_start_timestamp" in r1

    backwards = [
        TranscriptSegment(5000, 6000, "后一段在前", "zh", "manual_subtitle"),
        TranscriptSegment(1000, 2000, "前一段在后", "zh", "manual_subtitle"),
    ]
    st2, r2, _ = assess_transcript_quality(backwards, 10.0, "manual_subtitle")
    assert st2 == "fail" and "non_monotonic_timestamps" in r2

    overflow = [TranscriptSegment(90_000, 95_000, "超出视频总时长", "zh", "manual_subtitle")]
    st3, r3, _ = assess_transcript_quality(overflow, 10.0, "manual_subtitle")
    assert st3 == "fail" and "timestamp_exceeds_media_duration" in r3


def test_07_chinese_space_free_rolling_caption_deduplication() -> None:
    """Task J(7): Deduplicate scrolling space-free Chinese captions without false boundary stripping."""
    rolling_cues = [
        {"start_ms": 0, "end_ms": 1500, "text": "欢迎来到1688产品内功"},
        {"start_ms": 1500, "end_ms": 3000, "text": "1688产品内功实操课程"},
        {"start_ms": 3000, "end_ms": 4500, "text": "1688产品内功实操课程"},
        {"start_ms": 4500, "end_ms": 6000, "text": "实操课程第一讲标题优化"},
    ]
    deduped = dedupe_rolling_segments(rolling_cues)
    reconstructed = "".join(str(s["text"]) for s in deduped)
    assert reconstructed == "欢迎来到1688产品内功实操课程第一讲标题优化"
    assert len(deduped) == 3
    assert deduped[1]["end_ms"] == 4500

    # Normal consecutive sentences sharing a single common Chinese character ('的') MUST NOT lose it
    normal_cues = [
        {"start_ms": 0, "end_ms": 1000, "text": "这是选品的"},
        {"start_ms": 1000, "end_ms": 2000, "text": "的确很重要"},
    ]
    kept_normal = dedupe_rolling_segments(normal_cues)
    assert [s["text"] for s in kept_normal] == ["这是选品的", "的确很重要"]

    vtt_sample = (
        "WEBVTT\n\n"
        "00:00:00.000 --> 00:00:02.000\n今天讲解详情页转化率\n\n"
        "00:00:02.000 --> 00:00:04.000\n详情页转化率的核心指标\n"
    )
    vtt_segs = parse_srt_or_vtt(vtt_sample, deduplicate_rolling=True)
    assert "".join(str(s["text"]) for s in vtt_segs) == "今天讲解详情页转化率的核心指标"


def test_08_empty_and_looping_repetitive_transcript_rejected() -> None:
    """Task J(8): Reject empty transcripts and Whisper silence-hallucination repetition loops."""
    st_empty, r_empty, _ = assess_transcript_quality([], 30.0, "faster_whisper_asr")
    assert st_empty == "fail" and "empty_transcript" in r_empty

    loop_segs = [
        TranscriptSegment(i * 2000, (i + 1) * 2000, "谢谢大家观看本期视频", "zh", "faster_whisper_asr")
        for i in range(10)
    ]
    st_loop, r_loop, _ = assess_transcript_quality(loop_segs, 25.0, "faster_whisper_asr")
    assert st_loop == "fail" and "highly_repetitive" in r_loop


def test_09_real_scene_keyframe_extraction_and_timestamp_capture(tmp_path: Path) -> None:
    """Task J(9): Extract real scene-transition keyframes, exact timestamps, and range clips."""
    settings = _make_isolated_settings(tmp_path)
    vid = _synth_multi_scene_video(settings.inbox_dir / "slides.mp4", scene_seconds=1.2)
    meta = probe_local_video(vid, settings)

    bundle = tmp_path / "kf_bundle"
    kf_res = extract_keyframes(meta, bundle, enable_ocr=True)
    assert len(kf_res.frames) >= 2
    assert kf_res.frames[0].timestamp_ms == 0  # Frame 0 must be preserved
    for f in kf_res.frames:
        img = bundle / f.frame_rel_path
        assert img.is_file() and img.stat().st_size > 200

    manual_shots = extract_frames_at_timestamps(vid, bundle, [500, 1800])
    assert len(manual_shots) == 2
    clip_shots = extract_clip_sampled_frames(vid, bundle, 1000, 2500, fps=1.0)
    assert len(clip_shots) >= 2


def test_10_and_11_timeline_alignment_and_relative_path_safety(tmp_path: Path) -> None:
    """Task J(10, 11): Verify speech-to-keyframe alignment and reject non-bundle-relative frame paths."""
    settings = _make_isolated_settings(tmp_path)
    vid = _synth_multi_scene_video(settings.inbox_dir / "align.mp4", scene_seconds=1.0)
    res = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_stub_chinese_asr_runner,
        enable_ocr=False,
    )
    tl = json.loads((res.bundle_dir / "timeline.json").read_text(encoding="utf-8"))
    assert tl["shot_count"] >= 2
    combined_aligned_speech = " ".join(s["speech"] for s in tl["shots"])
    assert "1688选品" in combined_aligned_speech
    assert "实操SOP" in combined_aligned_speech

    for shot in tl["shots"]:
        fp = shot["frame_path"]
        assert fp.startswith("frames/") and "\\" not in fp and ".." not in fp
        assert "timestamp_ms" in shot and "scene_strategy" in shot and "evidence_status" in shot

    # Unsafe frame_rel_path values must be rejected by align_timeline
    from src.keyframes import ExtractedKeyframe

    for bad_rel in ("../escape.jpg", r"frames\win_backslash.jpg", "C:/abs/frame.jpg", "other/frame.jpg"):
        bad_frame = ExtractedKeyframe(0, 0, bad_rel, 0, "scene", None)
        with pytest.raises(ValueError):
            align_timeline(
                [bad_frame],
                [],
                3.0,
                scene_strategy="scene",
                transcript_quality_status="pass",
                bundle_dir=res.bundle_dir,
            )


def test_12_duplicate_task_dedup_and_failed_partial_recovery(tmp_path: Path) -> None:
    """Task J(12): Reuse completed bundle for identical SHA-256; re-run if prior bundle failed/corrupted."""
    settings = _make_isolated_settings(tmp_path)
    vid = _synth_multi_scene_video(settings.inbox_dir / "dedup.mp4", scene_seconds=1.0)

    calls = {"count": 0}

    def _counting_runner(*args):
        calls["count"] += 1
        return _stub_chinese_asr_runner(*args)

    first = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_counting_runner,
        enable_ocr=False,
    )
    assert first.reused_existing is False
    assert calls["count"] == 1

    second = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_counting_runner,
        enable_ocr=False,
    )
    assert second.reused_existing is True
    assert second.job_id == first.job_id
    assert calls["count"] == 1, "Duplicate submission must reuse completed bundle without re-running ASR!"

    # Corrupt/delete timeline.json to simulate an incomplete/failed intermediate artefact
    (first.bundle_dir / "timeline.json").unlink()
    recovered = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_counting_runner,
        enable_ocr=False,
    )
    assert recovered.reused_existing is False
    assert recovered.job_id != first.job_id
    assert calls["count"] == 2

    # Also verify explicit failed status in JobRegistry is never reused
    reg = JobRegistry(settings.data_dir / "s1_jobs_index.json")
    reg.record_state(recovered.job_id, status="failed", dedup_key=recovered.dedup_key, bundle_dir=recovered.bundle_dir)
    assert reg.find_reusable_completed_job(recovered.dedup_key) is None


def test_13_gpu_failure_automatic_cpu_int8_fallback(tmp_path: Path) -> None:
    """Task J(13): Simulated GPU runtime/OOM failure degrades cleanly to CPU int8 and records reason."""
    settings = _make_isolated_settings(tmp_path)
    vid = _synth_multi_scene_video(settings.inbox_dir / "fallback.mp4", scene_seconds=1.0)

    attempts: list[tuple[str, str]] = []

    def _gpu_fail_then_cpu_ok(wav_p, mdl, device, compute_type, cache_d, lang_h):
        attempts.append((device, compute_type))
        if device == "cuda":
            raise RuntimeError("CUDA error: out of memory on 4096 MiB device")
        return _stub_chinese_asr_runner(wav_p, mdl, device, compute_type, cache_d, lang_h)

    res = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        preferred_device="auto",
        asr_runner=_gpu_fail_then_cpu_ok,
        enable_ocr=False,
    )
    assert res.status == "completed"
    assert attempts == [("cuda", "int8_float16"), ("cpu", "int8")]

    tx = json.loads((res.bundle_dir / "transcript.json").read_text(encoding="utf-8"))
    pr = json.loads((res.bundle_dir / "processing_report.json").read_text(encoding="utf-8"))
    assert tx["fallback_triggered"] is True
    assert tx["device_used"] == "cpu" and tx["compute_type_used"] == "int8"
    assert "out of memory" in tx["fallback_reason"]
    assert pr["fallback_triggered"] is True


def test_14_and_15_authorization_restrictions_and_cookie_ban(tmp_path: Path) -> None:
    """Task J(14, 15): Enforce file/URL authorization, SSRF block, BLOCKED gate status, and cookie ban."""
    settings = _make_isolated_settings(tmp_path)
    outside_vid = _synth_multi_scene_video(tmp_path / "outside_unauth" / "clip.mp4", scene_seconds=0.8)

    # Non-interactive access outside authorized inbox must fail
    with pytest.raises(UnauthorizedMediaPathError):
        probe_local_video(outside_vid, settings, explicit_user_input=False)

    # Vault-internal files cannot be used as video inputs
    fake_vault_vid = settings.vault_path / "inside_vault.mp4"
    fake_vault_vid.write_bytes(b"0000")
    with pytest.raises(UnauthorizedMediaPathError):
        probe_local_video(fake_vault_vid, settings, explicit_user_input=True)

    # URL scheme & SSRF loopback/private IP blocking
    for bad_url in (
        "file:///C:/Windows/win.ini",
        "ftp://example.com/video.mp4",
        "http://localhost:8080/video.mp4",
        "http://127.0.0.1/video.mp4",
        "http://192.168.1.10/private.mp4",
        "http://169.254.169.254/latest/meta-data/",
    ):
        with pytest.raises(UnauthorizedMediaPathError):
            validate_online_url(bad_url)

    # Auth wall & CAPTCHA classification must raise SourceBlockedError (status='blocked', never bypass)
    with pytest.raises(SourceBlockedError) as cap_exc:
        _classify_ytdlp_failure("ERROR: [youtube] Sign in to confirm you're not a bot")
    assert cap_exc.value.reason_code == "captcha_or_bot_check"

    with pytest.raises(SourceBlockedError) as auth_exc:
        _classify_ytdlp_failure("ERROR: Private video. Sign in if you've been granted access")
    assert auth_exc.value.reason_code == "authentication_or_access_restricted"

    # Hard ban on browser cookie reading in both Python API and CLI
    with pytest.raises(SecurityPolicyViolationError):
        validate_online_url("https://example.com/watch?v=1", extra_ytdlp_args=["--cookies-from-browser", "chrome"])

    cli_cookie_exit = cli_main(
        ["process-video", "--url", "https://example.com/v", "--cookies-from-browser", "chrome"]
    )
    assert cli_cookie_exit == 2


def test_16_and_17_original_video_unmodified_and_zero_vault_writes(tmp_path: Path) -> None:
    """Task J(16, 17): Original video bytes/mtime stay identical and Vault remains 100% untouched."""
    settings = _make_isolated_settings(tmp_path)
    (settings.vault_path / "00_知识导航").mkdir(parents=True, exist_ok=True)
    existing_note = settings.vault_path / "00_知识导航" / "知识导航.md"
    existing_note.write_text("# 正式知识库基线\n", encoding="utf-8")

    vault_before = {
        p.relative_to(settings.vault_path).as_posix(): p.read_bytes()
        for p in settings.vault_path.rglob("*")
        if p.is_file()
    }

    vid = _synth_multi_scene_video(settings.inbox_dir / "immutable_source.mp4", scene_seconds=1.0)
    sha_before = compute_file_sha256(vid)
    stat_before = vid.stat()

    res = process_video_to_evidence_bundle(
        settings,
        input_path=vid,
        asr_runner=_stub_chinese_asr_runner,
        enable_ocr=False,
    )
    assert res.eligible_for_vault is False

    stat_after = vid.stat()
    assert compute_file_sha256(vid) == sha_before
    assert stat_after.st_size == stat_before.st_size
    assert stat_after.st_mtime_ns == stat_before.st_mtime_ns

    vault_after = {
        p.relative_to(settings.vault_path).as_posix(): p.read_bytes()
        for p in settings.vault_path.rglob("*")
        if p.is_file()
    }
    assert vault_after == vault_before, "S1 pipeline MUST NOT write or modify any file in Obsidian Vault!"


def test_18_real_local_faster_whisper_chinese_asr_integration(tmp_path: Path) -> None:
    """Task J(18): Real faster-whisper neural inference on Mandarin speech (no mocks!)."""
    real_settings = load_settings()
    local_small_cache = real_settings.model_cache_dir / "models--Systran--faster-whisper-small"
    is_ci = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    if is_ci and not local_small_cache.is_dir():
        pytest.skip(
            "CI runner has no pre-cached Whisper weights; skipping 484MB download per Task J CI policy."
        )

    assert local_small_cache.is_dir(), (
        f"Local workstation must have real faster-whisper 'small' cached at {local_small_cache}"
    )

    iso = _make_isolated_settings(tmp_path)
    # Point isolated settings model_cache_dir to the existing local model cache via config file
    cfg_path = iso.config_file
    # Copy nothing huge; invoke real transcribe via CLI or direct settings with local cache symlink-free?
    # Since model_cache_dir must reside inside project_root, run CLI against real_settings into a temp input
    # and clean up ONLY the test job directory afterward.
    wav_tmp = tmp_path / "real_zh_tts.wav"
    mp4_tmp = tmp_path / "real_zh_input.mp4"
    tts_phrase = "欢迎测试1688产品内功视频处理引擎，系统自动完成中文语音转写与关键帧时间轴对齐。"
    ps_cmd = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$zh = $s.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh*' } | Select-Object -First 1; "
        "if (-not $zh) { exit 2 }; "
        "$s.SelectVoice($zh.VoiceInfo.Name); "
        f"$s.SetOutputToWaveFile('{str(wav_tmp)}'); "
        f"$s.Speak('{tts_phrase}'); "
        "$s.Dispose()"
    )
    tts_res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], capture_output=True, check=False)
    assert tts_res.returncode == 0, "Local Windows Chinese TTS voice required for real ASR integration test"

    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg
    subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=6:size=320x200:rate=5",
            "-i",
            str(wav_tmp),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(mp4_tmp),
        ],
        capture_output=True,
        check=True,
    )

    created_bundle: Path | None = None
    created_job_id: str | None = None
    try:
        # Explicitly verify real CPU INT8 fallback path end-to-end through CLI / pipeline without any mock
        res = process_video_to_evidence_bundle(
            real_settings,
            input_path=mp4_tmp,
            preferred_language="zh",
            model_name="small",
            preferred_device="cpu",
            enable_ocr=False,
            force_reprocess=True,
        )
        created_bundle = res.bundle_dir
        created_job_id = res.job_id
        assert res.status == "completed"
        tx_json = json.loads((res.bundle_dir / "transcript.json").read_text(encoding="utf-8"))
        assert tx_json["transcript_source"] == "faster_whisper_asr"
        assert tx_json["device_used"] == "cpu" and tx_json["compute_type_used"] == "int8"
        full_text = "".join(s["text"] for s in tx_json["segments"])
        assert any(kw in full_text for kw in ("1688", "产品", "视频", "语音", "时间")), (
            f"Unexpected real ASR output: {full_text!r}"
        )
        assert (res.bundle_dir / "transcript.srt").stat().st_size > 20
    finally:
        if created_bundle and created_bundle.exists():
            shutil.rmtree(created_bundle, ignore_errors=True)
        if created_job_id:
            JobRegistry(real_settings.data_dir / "s1_jobs_index.json").remove_record(created_job_id)
