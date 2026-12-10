"""Scene-change keyframe extraction, perceptual deduplication, and optional OCR (Tasks C & F).

Adapted from ``Paldom/video-to-skill`` (https://github.com/Paldom/video-to-skill,
Commit ``576f5ea880f965091be26320065dd732ea483e50``, MIT License, Copyright (c) 2026 Paldom),
hardened for Windows UTF-8 subprocess I/O, POSIX bundle-relative paths, video visual-genre
classification (PPT/screencast vs talking-head budget reduction), and optional ``chi_sim+eng``
Tesseract OCR with graceful degradation.
"""

from __future__ import annotations

import itertools
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .transcription import TranscriptSegment
from .video_input import MediaMetadata

HASH_W, HASH_H = 9, 8  # 9x8 grayscale -> 64-bit horizontal difference hash (dHash)
DEDUP_HAMMING_THRESHOLD = 6
DEFAULT_FRAME_CAP = 80
TALKING_HEAD_FRAME_CAP = 20
MAX_SAMPLE_FPS = 2.0
MIN_SCENE_THRESHOLD = 0.004
MAX_SCENE_THRESHOLD = 1.0
DEFAULT_SCENE_THRESHOLD = 0.05
MAX_UNOBSERVED_GAP_S = 120.0
PIN_ANCHOR_COUNT = 8

_PTS_RE = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")
_SCORE_RE = re.compile(r"lavfi\.scene_score=([0-9.eE+-]+)")
_VISUAL_SPEECH_CUES = (
    "屏幕",
    "界面",
    "后台",
    "点击",
    "按钮",
    "表格",
    "参数",
    "图表",
    "代码",
    "设置",
    "页面",
    "截图",
    "大家看",
    "你看这里",
    "ppt",
    "slide",
    "screen",
    "click",
    "dashboard",
)


@dataclass(frozen=True)
class ExtractedKeyframe:
    index: int
    timestamp_ms: int
    frame_rel_path: str  # Strictly bundle-relative POSIX path, e.g. "frames/frame_0000.jpg"
    motion_hamming: int
    strategy_tag: str  # "scene" | "interval" | "gap_fill" | "manual_timestamp" | "clip_sample"
    ocr_text: str | None


@dataclass(frozen=True)
class KeyframeExtractionResult:
    video_genre: str  # "slide_or_tutorial" | "talking_head_or_low_visual"
    scene_strategy: str  # "scene" | "interval" | "reduced_talking_head"
    calibrated_threshold: float
    calibration_confidence: float
    frame_budget: int
    candidates_decoded: int
    frames: tuple[ExtractedKeyframe, ...]
    ocr_available: bool
    ocr_languages_used: str | None
    ocr_degraded_reason: str | None
    elapsed_s: float


def _require_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg executable is required but not found on PATH.")
    return exe


def probe_ffmpeg_vfr_flag(ffmpeg_bin: str) -> list[str]:
    """FFmpeg 8/9 removed ``-vsync`` in favor of ``-fps_mode``; probe dynamically."""
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-nostdin", "-h", "long"],
        capture_output=True,
        timeout=20,
        check=False,
    )
    help_text = proc.stdout.decode("utf-8", errors="replace")
    return ["-fps_mode", "vfr"] if "-fps_mode" in help_text else ["-vsync", "vfr"]


def compute_dhash_64(raw_gray_bytes: bytes) -> int:
    """Compute 64-bit dHash from 72 bytes (9x8 grayscale image)."""
    if len(raw_gray_bytes) < HASH_W * HASH_H:
        return 0
    bits = 0
    for row in range(HASH_H):
        base = row * HASH_W
        for col in range(HASH_W - 1):
            bits = (bits << 1) | (1 if raw_gray_bytes[base + col] < raw_gray_bytes[base + col + 1] else 0)
    return bits


def hamming_distance(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _hash_single_frame(ffmpeg_bin: str, image_path: Path) -> int:
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-i",
            str(image_path),
            "-vf",
            f"scale={HASH_W}:{HASH_H},format=gray",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )
    return compute_dhash_64(proc.stdout)


def compute_frame_budget(duration_s: float, *, video_genre: str, max_frames_override: int | None = None) -> int:
    if max_frames_override is not None and max_frames_override > 0:
        return max(1, min(200, max_frames_override))
    if duration_s <= 0:
        return 1

    cap = TALKING_HEAD_FRAME_CAP if video_genre == "talking_head_or_low_visual" else DEFAULT_FRAME_CAP
    if duration_s <= 30:
        target = min(cap, max(4, round(duration_s * 0.6)))
    elif duration_s <= 120:
        target = min(cap, 24)
    elif duration_s <= 600:
        target = min(cap, 50)
    else:
        target = cap

    if video_genre == "talking_head_or_low_visual":
        target = max(2, min(cap, round(target * 0.35)))

    fps_ceiling = max(1, round(MAX_SAMPLE_FPS * duration_s))
    return max(1, min(target, fps_ceiling, cap))


def collect_downscaled_scene_scores(ffmpeg_bin: str, video_path: Path) -> list[float]:
    """Run a fast 160px downscaled pass to observe actual FFmpeg scene-score distribution."""
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(video_path),
            "-vf",
            "scale=160:-2,select='gt(scene,0)',metadata=print",
            "-an",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        timeout=300,
        check=False,
    )
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    return [float(m) for m in _SCORE_RE.findall(stderr_text)]


def classify_video_visual_type(
    scene_scores: list[float],
    duration_s: float,
    segments: tuple[TranscriptSegment, ...] | list[TranscriptSegment],
) -> str:
    """Classify video as ``slide_or_tutorial`` vs ``talking_head_or_low_visual``."""
    joined_speech = " ".join(s.text.lower() for s in segments)
    has_visual_speech_cues = any(cue in joined_speech for cue in _VISUAL_SPEECH_CUES)
    if has_visual_speech_cues:
        return "slide_or_tutorial"

    if not scene_scores or duration_s < 10.0:
        return "slide_or_tutorial"

    # Slide decks & GUI tutorials exhibit distinct spikes (>0.015) separated by near-zero static stretches (<0.001)
    static_ratio = sum(1 for sc in scene_scores if sc < 0.002) / len(scene_scores)
    spike_count = sum(1 for sc in scene_scores if sc >= 0.018)
    if static_ratio >= 0.55 and spike_count >= 1:
        return "slide_or_tutorial"

    # Talking-head videos typically have continuous micro-motion (0.002-0.012) with very few sharp spikes
    if spike_count == 0 and duration_s >= 20.0:
        return "talking_head_or_low_visual"
    return "slide_or_tutorial"


def calibrate_scene_threshold(scores: list[float], target_budget: int) -> tuple[float, float]:
    """Derive scene-change threshold from observed score distribution."""
    if len(scores) < 2:
        return DEFAULT_SCENE_THRESHOLD, 0.0
    desc = sorted(scores, reverse=True)
    idx = min(len(desc) - 1, max(0, target_budget - 1))
    candidate = desc[idx] * 0.9
    median = desc[len(desc) // 2]
    confidence = min(1.0, desc[0] / (median * 10.0)) if median > 0 else 1.0
    clamped = round(max(MIN_SCENE_THRESHOLD, min(MAX_SCENE_THRESHOLD, candidate)), 5)
    return clamped, round(confidence, 3)


def _decode_scene_candidates(
    ffmpeg_bin: str,
    video_path: Path,
    raw_dir: Path,
    threshold: float,
) -> list[tuple[float, Path]]:
    """Extract frame 0 plus all frames exceeding ``threshold`` in one decode pass."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    vfr_flags = probe_ffmpeg_vfr_flag(ffmpeg_bin)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(video_path),
            "-vf",
            f"select='eq(n\\,0)+gt(scene\\,{threshold})',showinfo",
            *vfr_flags,
            "-q:v",
            "3",
            str(raw_dir / "cand_%04d.jpg"),
        ],
        capture_output=True,
        timeout=300,
        check=False,
    )
    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    times = [float(m) for m in _PTS_RE.findall(stderr_text)]
    files = sorted(raw_dir.glob("cand_*.jpg"))
    if not files:
        return []
    if len(times) < len(files):
        # Pad frame 0 timestamp if showinfo output differed
        times = [0.0] * (len(files) - len(times)) + times
    return [(max(0.0, t), f) for t, f in zip(times, files, strict=False)]


def _extract_single_timestamp_jpg(
    ffmpeg_bin: str,
    video_path: Path,
    timestamp_s: float,
    dest_jpg: Path,
) -> bool:
    dest_jpg.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, timestamp_s):.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "3",
            "-y",
            str(dest_jpg),
        ],
        capture_output=True,
        timeout=30,
        check=False,
    )
    return proc.returncode == 0 and dest_jpg.is_file() and dest_jpg.stat().st_size > 0


def _interval_fallback_candidates(
    ffmpeg_bin: str,
    video_path: Path,
    raw_dir: Path,
    duration_s: float,
    budget: int,
) -> list[tuple[float, Path]]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    count = max(1, budget)
    step = max(duration_s / count, 1.0 / MAX_SAMPLE_FPS)
    results: list[tuple[float, Path]] = []
    t = 0.0
    idx = 0
    while t < duration_s and idx < count:
        dst = raw_dir / f"iv_{idx:04d}.jpg"
        if _extract_single_timestamp_jpg(ffmpeg_bin, video_path, t, dst):
            results.append((t, dst))
        t += step
        idx += 1
    if not results:
        dst0 = raw_dir / "iv_0000.jpg"
        if _extract_single_timestamp_jpg(ffmpeg_bin, video_path, 0.0, dst0):
            results.append((0.0, dst0))
    return results


def _has_unobserved_blind_spot(candidates: list[tuple[float, Path]], duration_s: float) -> bool:
    if not candidates:
        return True
    if duration_s > 3.0 and len(candidates) < 2:
        return True
    marks = [0.0, *(t for t, _ in candidates), duration_s]
    return max((b - a for a, b in itertools.pairwise(marks)), default=0.0) > MAX_UNOBSERVED_GAP_S


def probe_tesseract_ocr() -> tuple[str | None, str | None, str | None]:
    """Probe optional Tesseract OCR availability and installed Chinese/English packs."""
    tess_bin = shutil.which("tesseract")
    if not tess_bin:
        return None, None, "tesseract_not_installed"
    proc = subprocess.run(
        [tess_bin, "--list-langs"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return None, None, f"tesseract_list_langs_failed_exit_{proc.returncode}"

    langs = {
        ln.strip()
        for ln in proc.stdout.splitlines()
        if ln.strip() and not ln.lower().startswith("list of available")
    }
    if "chi_sim" in langs and "eng" in langs:
        return tess_bin, "chi_sim+eng", None
    if "chi_sim" in langs:
        return tess_bin, "chi_sim", "tesseract_missing_eng_pack"
    if "eng" in langs:
        return tess_bin, "eng", "tesseract_missing_chi_sim_pack"
    return None, None, "tesseract_no_usable_language_pack"


def _run_optional_ocr(tess_bin: str | None, lang_spec: str | None, image_path: Path) -> str | None:
    if not tess_bin or not lang_spec:
        return None
    try:
        proc = subprocess.run(
            [tess_bin, str(image_path), "stdout", "-l", lang_spec, "--psm", "6"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=25,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    cleaned = " ".join(proc.stdout.split())
    return cleaned if cleaned else None


def _normalize_bundle_rel_path(bundle_dir: Path, frame_file: Path) -> str:
    rel = frame_file.resolve().relative_to(bundle_dir.resolve()).as_posix()
    if rel.startswith("/") or ".." in rel.split("/") or ":" in rel:
        raise ValueError(f"Unsafe relative frame path generated: {rel!r}")
    return rel


def extract_keyframes(
    metadata: MediaMetadata,
    bundle_dir: Path,
    *,
    segments: tuple[TranscriptSegment, ...] = (),
    max_frames: int | None = None,
    enable_ocr: bool = True,
) -> KeyframeExtractionResult:
    """Extract deduplicated scene keyframes into ``<bundle_dir>/frames/``."""
    t0 = time.perf_counter()
    ffmpeg_bin = _require_ffmpeg()
    frames_dir = bundle_dir / "frames"
    raw_staging = bundle_dir / "_raw_frames_tmp"
    frames_dir.mkdir(parents=True, exist_ok=True)
    if raw_staging.exists():
        shutil.rmtree(raw_staging, ignore_errors=True)
    raw_staging.mkdir(parents=True, exist_ok=True)

    try:
        scores = collect_downscaled_scene_scores(ffmpeg_bin, metadata.local_path)
        genre = classify_video_visual_type(scores, metadata.duration_s, segments)
        budget = compute_frame_budget(
            metadata.duration_s,
            video_genre=genre,
            max_frames_override=max_frames,
        )
        threshold, confidence = calibrate_scene_threshold(scores, budget)

        cands = _decode_scene_candidates(ffmpeg_bin, metadata.local_path, raw_staging, threshold)
        total_decoded = len(cands)
        strategy = "reduced_talking_head" if genre == "talking_head_or_low_visual" else "scene"

        if _has_unobserved_blind_spot(cands, metadata.duration_s):
            for _, old_f in cands:
                old_f.unlink(missing_ok=True)
            cands = _interval_fallback_candidates(
                ffmpeg_bin,
                metadata.local_path,
                raw_staging,
                metadata.duration_s,
                budget,
            )
            total_decoded = max(total_decoded, len(cands))
            strategy = "interval"

        # Perceptual dHash deduplication with evenly spaced pinned anchors
        pinned: set[int] = {0}
        if len(cands) > 2:
            stride = max(1, len(cands) // PIN_ANCHOR_COUNT)
            pinned.update(range(0, len(cands), stride))

        kept_entries: list[tuple[float, Path, int, str]] = []
        kept_hashes: list[int] = []
        for idx, (ts_s, fpath) in enumerate(cands):
            h = _hash_single_frame(ffmpeg_bin, fpath)
            if (
                idx in pinned
                or not kept_hashes
                or all(hamming_distance(h, prev_h) > DEDUP_HAMMING_THRESHOLD for prev_h in kept_hashes)
            ):
                motion = min((hamming_distance(h, prev_h) for prev_h in kept_hashes), default=64)
                kept_entries.append((ts_s, fpath, motion, strategy))
                kept_hashes.append(h)

        if len(kept_entries) > budget:
            stride_f = len(kept_entries) / budget
            kept_entries = [
                kept_entries[min(len(kept_entries) - 1, round(i * stride_f))]
                for i in range(budget)
            ]

        # Fill long unobserved blind spots (> 120s) opened by deduplication
        room = max(0, budget - len(kept_entries))
        if kept_entries and room > 0:
            kept_entries.sort(key=lambda item: item[0])
            marks = [0.0, *(item[0] for item in kept_entries), metadata.duration_s]
            gap_targets: list[float] = []
            for a, b in itertools.pairwise(marks):
                span = b - a
                if span > MAX_UNOBSERVED_GAP_S:
                    n_fill = int(span // MAX_UNOBSERVED_GAP_S)
                    step_s = span / (n_fill + 1)
                    gap_targets.extend(a + step_s * (k + 1) for k in range(n_fill))
            for g_idx, g_ts in enumerate(gap_targets[:room]):
                gap_file = raw_staging / f"gap_{g_idx:04d}.jpg"
                if _extract_single_timestamp_jpg(ffmpeg_bin, metadata.local_path, g_ts, gap_file):
                    kept_entries.append((g_ts, gap_file, -1, "gap_fill"))
            kept_entries.sort(key=lambda item: item[0])

        if enable_ocr:
            tess_bin, tess_langs, ocr_degraded = probe_tesseract_ocr()
        else:
            tess_bin, tess_langs, ocr_degraded = None, None, "ocr_disabled_by_caller"

        final_frames: list[ExtractedKeyframe] = []
        for out_idx, (ts_s, staging_jpg, motion, tag) in enumerate(kept_entries):
            ts_ms = max(0, int(round(ts_s * 1000)))
            final_name = f"frame_{out_idx:04d}_{ts_ms:09d}ms.jpg"
            final_path = frames_dir / final_name
            shutil.copy2(staging_jpg, final_path)
            rel_posix = _normalize_bundle_rel_path(bundle_dir, final_path)
            ocr_txt = _run_optional_ocr(tess_bin, tess_langs, final_path)
            final_frames.append(
                ExtractedKeyframe(
                    index=out_idx,
                    timestamp_ms=ts_ms,
                    frame_rel_path=rel_posix,
                    motion_hamming=motion,
                    strategy_tag=tag,
                    ocr_text=ocr_txt,
                )
            )
    finally:
        shutil.rmtree(raw_staging, ignore_errors=True)

    return KeyframeExtractionResult(
        video_genre=genre,
        scene_strategy=strategy,
        calibrated_threshold=threshold,
        calibration_confidence=confidence,
        frame_budget=budget,
        candidates_decoded=total_decoded,
        frames=tuple(final_frames),
        ocr_available=(tess_bin is not None),
        ocr_languages_used=tess_langs,
        ocr_degraded_reason=ocr_degraded,
        elapsed_s=time.perf_counter() - t0,
    )


def extract_frames_at_timestamps(
    video_path: Path,
    bundle_dir: Path,
    timestamps_ms: list[int],
) -> list[ExtractedKeyframe]:
    """Capture exact frames at caller-specified millisecond timestamps (Task F)."""
    ffmpeg_bin = _require_ffmpeg()
    frames_dir = bundle_dir / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)

    out: list[ExtractedKeyframe] = []
    for idx, ts_ms in enumerate(timestamps_ms):
        safe_ms = max(0, int(ts_ms))
        dst = frames_dir / f"at_{safe_ms:09d}ms.jpg"
        if _extract_single_timestamp_jpg(ffmpeg_bin, video_path, safe_ms / 1000.0, dst):
            out.append(
                ExtractedKeyframe(
                    index=idx,
                    timestamp_ms=safe_ms,
                    frame_rel_path=_normalize_bundle_rel_path(bundle_dir, dst),
                    motion_hamming=-1,
                    strategy_tag="manual_timestamp",
                    ocr_text=None,
                )
            )
    return out


def extract_clip_sampled_frames(
    video_path: Path,
    bundle_dir: Path,
    start_ms: int,
    end_ms: int,
    *,
    fps: float = 1.0,
) -> list[ExtractedKeyframe]:
    """Sample frames across a specific time range ``[start_ms, end_ms]`` (Task F)."""
    if end_ms <= start_ms or fps <= 0:
        raise ValueError("end_ms must be greater than start_ms and fps must be positive.")
    step_ms = max(250, int(round(1000.0 / min(fps, MAX_SAMPLE_FPS))))
    timestamps = list(range(max(0, start_ms), end_ms + 1, step_ms))
    captured = extract_frames_at_timestamps(video_path, bundle_dir, timestamps)
    return [
        ExtractedKeyframe(
            index=f.index,
            timestamp_ms=f.timestamp_ms,
            frame_rel_path=f.frame_rel_path,
            motion_hamming=f.motion_hamming,
            strategy_tag="clip_sample",
            ocr_text=f.ocr_text,
        )
        for f in captured
    ]
