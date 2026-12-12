"""Subtitle extraction, Whisper ASR, CJK rolling deduplication, and quality gate (Tasks C & E).

Portions of the caption-track classification and windowed N-gram repetition heuristic are
adapted from ``Paldom/video-to-skill`` (https://github.com/Paldom/video-to-skill,
Commit ``576f5ea880f965091be26320065dd732ea483e50``, MIT License, Copyright (c) 2026 Paldom),
with Windows UTF-8 hardening, Chinese space-free rolling deduplication, Chinese speech-rate
calibration, serialized single-model locking, and GPU->CPU INT8 automatic fallback.
"""

from __future__ import annotations

import gc
import itertools
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import Settings
from .video_input import MediaMetadata

UPSTREAM_SKILL_REPO = "https://github.com/Paldom/video-to-skill"
UPSTREAM_SKILL_COMMIT = "576f5ea880f965091be26320065dd732ea483e50"
UPSTREAM_SKILL_LICENSE = "MIT"

_ACTIVE_MODEL_LOCK = threading.Lock()
_DLL_DIRS_REGISTERED: list[object] = []
_DLL_INIT_DONE = False

_TS_RE = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{3})")
_TAG_RE = re.compile(r"<[^>]+>")
_REGION_RE = re.compile(r"^[A-Z]{2}$|^[A-Z][a-z]{3}$|^[0-9]{3}$")
_TRANSLATION_RE = re.compile(r"^([a-z]{2,3})-([a-z]{2,3})$")
# Hybrid tokenizer: each CJK Unified Ideograph is an individual token, while ASCII words stay grouped.
_TOKEN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]|[A-Za-z0-9]+(?:'[A-Za-z0-9]+)?")

REP_WINDOW_CHARS = 1000
REP_FAIL_THRESHOLD = 0.92
REP_WARN_THRESHOLD = 0.80


@dataclass(frozen=True)
class TranscriptSegment:
    start_ms: int
    end_ms: int
    text: str
    language: str
    transcript_source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "text": self.text,
            "language": self.language,
            "transcript_source": self.transcript_source,
        }


@dataclass(frozen=True)
class TranscriptionOutcome:
    segments: tuple[TranscriptSegment, ...]
    language: str
    transcript_source: str  # "manual_subtitle" | "embedded_subtitle" | "platform_subtitle" | "faster_whisper_asr" | "no_audio_track"
    quality_status: str  # "pass" | "warning" | "fail"
    quality_reasons: tuple[str, ...]
    quality_metrics: dict[str, object]
    device_used: str
    compute_type_used: str
    model_name: str | None
    fallback_triggered: bool
    fallback_reason: str | None
    elapsed_s: float

    def to_transcript_json(self) -> dict[str, object]:
        return {
            "language": self.language,
            "transcript_source": self.transcript_source,
            "quality_status": self.quality_status,
            "quality_reasons": list(self.quality_reasons),
            "quality_metrics": self.quality_metrics,
            "device_used": self.device_used,
            "compute_type_used": self.compute_type_used,
            "model_name": self.model_name,
            "fallback_triggered": self.fallback_triggered,
            "fallback_reason": self.fallback_reason,
            "elapsed_s": round(self.elapsed_s, 3),
            "segment_count": len(self.segments),
            "segments": [s.to_dict() for s in self.segments],
        }


AsrRunnerFn = Callable[[Path, str, str, str, Path, str | None], tuple[list[tuple[int, int, str]], str]]


def configure_windows_cuda_dll_paths(project_root: Path | None = None) -> list[str]:
    """Register wheel-installed ``nvidia/*/bin`` DLL folders in-process on Windows without global changes."""
    global _DLL_INIT_DONE
    added: list[str] = []
    if os.name != "nt":
        return added

    roots_to_check: list[Path] = []
    if project_root is not None:
        roots_to_check.append(project_root / ".venv" / "Lib" / "site-packages" / "nvidia")
    roots_to_check.append(Path(__file__).resolve().parents[1] / ".venv" / "Lib" / "site-packages" / "nvidia")

    seen_norm: set[str] = set()
    current_path_entries = os.environ.get("PATH", "").split(os.pathsep)
    current_norm = {os.path.normcase(os.path.normpath(p)) for p in current_path_entries if p}

    for nv_root in roots_to_check:
        if not nv_root.is_dir():
            continue
        for sub in sorted(nv_root.iterdir()):
            bin_dir = sub / "bin"
            if not bin_dir.is_dir():
                continue
            norm = os.path.normcase(os.path.normpath(str(bin_dir)))
            if norm in seen_norm:
                continue
            seen_norm.add(norm)
            added.append(str(bin_dir))
            if hasattr(os, "add_dll_directory") and not _DLL_INIT_DONE:
                try:
                    handle = os.add_dll_directory(str(bin_dir))
                    _DLL_DIRS_REGISTERED.append(handle)
                except OSError:
                    pass
            if norm not in current_norm:
                os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
                current_norm.add(norm)

    if added:
        _DLL_INIT_DONE = True
    return added


def classify_caption_track(code: str, base_lang: str) -> str:
    """Classify platform caption code as ``original``, ``regional``, or ``translation``."""
    base = base_lang.split("-")[0].lower()
    clean = code.strip()
    if clean.lower() == base:
        return "original"
    if "-" not in clean:
        return "translation"
    head, _, tail = clean.partition("-")
    if head.lower() != base:
        return "translation"
    if tail.lower() == "orig":
        return "original"
    return "regional" if _REGION_RE.match(tail) else "translation"


def _ts_to_ms(raw_ts: str) -> int:
    m = _TS_RE.search(raw_ts)
    if not m:
        raise ValueError(f"Invalid subtitle timestamp: {raw_ts!r}")
    h, mi, s, ms = m.groups()
    return ((int(h) * 60 + int(mi)) * 60 + int(s)) * 1000 + int(ms)


def format_srt_timestamp(ms: int) -> str:
    safe_ms = max(0, int(ms))
    total_s, milli = divmod(safe_ms, 1000)
    mins, secs = divmod(total_s, 60)
    hrs, mins = divmod(mins, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{milli:03d}"


def render_srt(segments: list[TranscriptSegment] | tuple[TranscriptSegment, ...]) -> str:
    """Render timestamped segments into standard UTF-8 SubRip (.srt) text."""
    blocks: list[str] = []
    for idx, seg in enumerate(segments, start=1):
        start_str = format_srt_timestamp(seg.start_ms)
        end_str = format_srt_timestamp(max(seg.start_ms, seg.end_ms))
        blocks.append(f"{idx}\n{start_str} --> {end_str}\n{seg.text.strip()}\n")
    return "\n".join(blocks)


def _tokenize_with_spans(text: str) -> list[tuple[str, int, int]]:
    """Tokenize CJK characters individually and Latin/digit words as units with string spans."""
    return [(m.group(0).lower(), m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]


def _token_overlap(prev_tokens: list[str], cur_tokens: list[str], *, cur_is_cjk: bool) -> int:
    """Find longest suffix of ``prev_tokens`` matching prefix of ``cur_tokens``.

    For partial overlaps in CJK text, require >= 2 tokens overlap so single common
    Chinese characters (e.g. '的', '了') at sentence boundaries are not falsely trimmed.
    """
    max_k = min(len(prev_tokens), len(cur_tokens))
    for k in range(max_k, 0, -1):
        if prev_tokens[-k:] == cur_tokens[:k]:
            if k < len(cur_tokens) and cur_is_cjk and k < 2:
                return 0
            return k
    return 0


def dedupe_rolling_segments(raw_segments: list[dict[str, object]]) -> list[dict[str, object]]:
    """Collapse rolling / scrolling captions for both space-free Chinese and space-delimited English."""
    out: list[dict[str, object]] = []
    prev_raw_tokens: list[str] = []

    for seg in raw_segments:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        spanned = _tokenize_with_spans(text)
        if not spanned:
            continue

        cur_tokens = [tok for tok, _, _ in spanned]
        has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in text)

        if prev_raw_tokens:
            k = _token_overlap(prev_raw_tokens, cur_tokens, cur_is_cjk=has_cjk)
            if k == len(cur_tokens):
                if out:
                    out[-1]["end_ms"] = max(int(out[-1]["end_ms"]), int(seg["end_ms"]))
                prev_raw_tokens = cur_tokens
                continue
            if k > 0:
                cut_char_index = spanned[k][1]
                trimmed_text = text[cut_char_index:].lstrip(" ，,。、；;：:！!？?-")
            else:
                trimmed_text = text
        else:
            trimmed_text = text

        prev_raw_tokens = cur_tokens
        if trimmed_text:
            out.append(
                {
                    "start_ms": int(seg["start_ms"]),
                    "end_ms": int(seg["end_ms"]),
                    "text": trimmed_text,
                }
            )
    return out


def parse_srt_or_vtt(raw_text: str, *, deduplicate_rolling: bool = True) -> list[dict[str, object]]:
    """Parse UTF-8 SRT or WEBVTT content into ``[{start_ms, end_ms, text}, ...]``."""
    cleaned = raw_text.lstrip("\ufeff").replace("\r\n", "\n")
    segs: list[dict[str, object]] = []

    for block in re.split(r"\n\s*\n", cleaned):
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        if lines[0].upper().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            if "-->" not in lines[0]:
                lines = lines[1:]
        cue_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if cue_idx is None:
            continue
        start_part, _, end_part = lines[cue_idx].partition("-->")
        try:
            start_ms = _ts_to_ms(start_part)
            end_ms = _ts_to_ms(end_part)
        except ValueError:
            continue
        body = " ".join(lines[cue_idx + 1 :])
        body = _TAG_RE.sub("", body).strip()
        body = re.sub(r"\{\\[^}]+\}", "", body).strip()  # Strip ASS override tags
        if not body:
            continue
        segs.append({"start_ms": start_ms, "end_ms": end_ms, "text": body})

    return dedupe_rolling_segments(segs) if deduplicate_rolling else segs


def parse_youtube_json3(raw_text: str) -> list[dict[str, object]]:
    data = json.loads(raw_text)
    segs: list[dict[str, object]] = []
    for ev in data.get("events") or []:
        if "segs" not in ev or ev.get("tStartMs") is None:
            continue
        body = "".join(s.get("utf8", "") for s in ev["segs"]).strip()
        if not body:
            continue
        start = int(ev["tStartMs"])
        dur = int(ev.get("dDurationMs") or 0)
        segs.append({"start_ms": start, "end_ms": start + max(0, dur), "text": " ".join(body.split())})
    return dedupe_rolling_segments(segs)


def compute_repetition_ratio(effective_chars: str) -> float:
    """Windowed 4-gram repetition share (works uniformly for space-free CJK and ASCII)."""
    n = len(effective_chars)
    if n < 40:
        return 0.0
    if n < REP_WINDOW_CHARS:
        grams = [effective_chars[j : j + 4] for j in range(n - 3)]
        return 1.0 - (len(set(grams)) / len(grams)) if grams else 0.0

    worst = 0.0
    step = max(200, REP_WINDOW_CHARS // 2)
    for i in range(0, max(1, n - REP_WINDOW_CHARS + 1), step):
        chunk = effective_chars[i : i + REP_WINDOW_CHARS]
        if len(chunk) < 100:
            continue
        grams = [chunk[j : j + 4] for j in range(len(chunk) - 3)]
        worst = max(worst, 1.0 - (len(set(grams)) / len(grams)))
    return worst


def _max_consecutive_duplicate_run(segments: list[TranscriptSegment]) -> int:
    max_run = 0
    cur_run = 0
    last_norm = ""
    for seg in segments:
        norm = "".join(ch.lower() for ch in seg.text if ch.isalnum())
        if not norm:
            continue
        if norm == last_norm:
            cur_run += 1
        else:
            cur_run = 1
            last_norm = norm
        max_run = max(max_run, cur_run)
    return max_run


def validate_segment_timestamps(
    segments: list[TranscriptSegment],
    duration_s: float | None,
) -> list[str]:
    """Check timestamp sanity: non-negative, end >= start, monotonic ordering, within duration tolerance."""
    problems: list[str] = []
    prev_start = -1
    max_allowed_ms = int((duration_s + 15.0) * 1000) if (duration_s and duration_s > 0) else None

    for idx, seg in enumerate(segments):
        if seg.start_ms < 0 or seg.end_ms < 0:
            problems.append("negative_timestamp")
            break
        if seg.end_ms < seg.start_ms:
            problems.append("end_before_start_timestamp")
            break
        if idx > 0 and seg.start_ms + 2000 < prev_start:
            problems.append("non_monotonic_timestamps")
            break
        if max_allowed_ms is not None and seg.start_ms > max_allowed_ms:
            problems.append("timestamp_exceeds_media_duration")
            break
        prev_start = max(prev_start, seg.start_ms)

    return problems


def assess_transcript_quality(
    segments: list[TranscriptSegment],
    duration_s: float | None,
    transcript_source: str,
) -> tuple[str, tuple[str, ...], dict[str, object]]:
    """Deterministic transcript quality gate supporting Chinese and multilingual speech."""
    fails: list[str] = []
    warns: list[str] = []

    if transcript_source == "no_audio_track":
        fails.append("no_audio_stream")

    ts_issues = validate_segment_timestamps(segments, duration_s)
    fails.extend(ts_issues)

    joined_text = "".join(s.text for s in segments)
    effective = "".join(ch.lower() for ch in joined_text if ch.isalnum())
    cjk_count = sum(1 for ch in effective if "\u4e00" <= ch <= "\u9fff")
    is_cjk_dominant = cjk_count >= max(1, len(effective) // 4)
    n_chars = len(effective)

    minutes = (duration_s / 60.0) if (duration_s and duration_s > 0) else None
    cpm = round(n_chars / minutes, 2) if minutes and minutes > 0 else None

    if n_chars == 0 or len(segments) == 0:
        fails.append("empty_transcript")
    else:
        # Calibrate minimum expected density: Chinese characters carry ~2.5-3x denser meaning per char than Latin letters,
        # while even brief 2-second speech has >= 2 effective characters.
        if duration_s and duration_s >= 20.0:
            min_hard = max(4, round((minutes or 0.33) * (12 if is_cjk_dominant else 25) * 0.25))
            min_warn = max(10, round((minutes or 0.33) * (25 if is_cjk_dominant else 50) * 0.5))
            if n_chars < min_hard:
                fails.append("suspiciously_short")
            elif n_chars < min_warn:
                warns.append("short_for_duration")

        if cpm is not None and minutes and minutes >= 1.0 and "suspiciously_short" not in fails:
            warn_cpm = 20.0 if is_cjk_dominant else 35.0
            if cpm < warn_cpm:
                warns.append("low_characters_per_minute")

    rep_ratio = compute_repetition_ratio(effective)
    dup_run = _max_consecutive_duplicate_run(segments)

    if dup_run >= 6 or (n_chars >= 60 and rep_ratio >= REP_FAIL_THRESHOLD):
        fails.append("highly_repetitive")
    elif dup_run >= 4 or (n_chars >= 80 and rep_ratio >= REP_WARN_THRESHOLD):
        warns.append("repetitive")

    coverage_ratio: float | None = None
    max_gap_ms: int | None = None
    if segments and duration_s and duration_s > 0:
        ordered = sorted(segments, key=lambda s: s.start_ms)
        # Merge overlapping intervals so coverage ratio is accurate
        merged_ms = 0
        cur_s, cur_e = ordered[0].start_ms, ordered[0].end_ms
        for seg in ordered[1:]:
            if seg.start_ms <= cur_e:
                cur_e = max(cur_e, seg.end_ms)
            else:
                merged_ms += max(0, cur_e - cur_s)
                cur_s, cur_e = seg.start_ms, seg.end_ms
        merged_ms += max(0, cur_e - cur_s)
        coverage_ratio = min(1.0, merged_ms / (duration_s * 1000.0))

        gaps = [max(0, b.start_ms - a.end_ms) for a, b in itertools.pairwise(ordered)]
        leading_gap = max(0, ordered[0].start_ms)
        trailing_gap = max(0, int(duration_s * 1000) - ordered[-1].end_ms)
        max_gap_ms = max([leading_gap, trailing_gap, *gaps])

        if duration_s >= 15.0:
            if coverage_ratio < 0.08:
                fails.append("very_low_timed_coverage")
            elif coverage_ratio < 0.25:
                warns.append("low_timed_coverage")
            if max_gap_ms > max(45_000, int(duration_s * 1000 * 0.55)):
                warns.append("large_segment_gap")

    status = "fail" if fails else ("warning" if warns else "pass")
    reasons = tuple(dict.fromkeys([*fails, *warns]))
    metrics: dict[str, object] = {
        "effective_chars": n_chars,
        "cjk_chars": cjk_count,
        "is_cjk_dominant": is_cjk_dominant,
        "segment_count": len(segments),
        "chars_per_minute": cpm,
        "repetition_ratio": round(rep_ratio, 4),
        "max_consecutive_duplicate_segments": dup_run,
        "timed_coverage_ratio": round(coverage_ratio, 4) if coverage_ratio is not None else None,
        "max_segment_gap_ms": max_gap_ms,
    }
    return status, reasons, metrics


def _find_manual_sidecar_subtitle(video_path: Path, preferred_lang: str) -> tuple[Path, str] | None:
    """Look for creator/user manual sidecar .srt/.vtt next to a local video, rejecting auto-translations."""
    parent = video_path.parent
    stem = video_path.stem
    base_lang = preferred_lang.split("-")[0].lower()

    candidates: list[tuple[int, Path, str]] = []
    for ext in (".srt", ".vtt"):
        direct = parent / f"{stem}{ext}"
        if direct.is_file() and direct.stat().st_size > 0:
            candidates.append((0, direct, preferred_lang))

        for hit in sorted(parent.glob(f"{stem}.*{ext}")):
            if not hit.is_file() or hit.stat().st_size <= 0:
                continue
            middle = hit.name[len(stem) + 1 : -len(ext)].strip()
            low_mid = middle.lower()
            if "auto" in low_mid or "translat" in low_mid or "机翻" in low_mid:
                continue
            if _TRANSLATION_RE.match(low_mid):
                t_head, _, t_tail = low_mid.partition("-")
                if t_head != t_tail and t_tail not in ("cn", "tw", "hk", "hans", "hant", "us", "gb"):
                    continue
            lang_guess = middle.split(".")[0] or preferred_lang
            prio = 1 if lang_guess.split("-")[0].lower() == base_lang else 2
            candidates.append((prio, hit, lang_guess))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1], candidates[0][2]


def resolve_external_subtitle_sha256(
    video_path: Path | None,
    preferred_lang: str,
    explicit_subtitle_path: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Return ``(subtitle_path, sha256_hex)`` for an explicit or sidecar manual subtitle if present."""
    import hashlib

    target: Path | None = None
    if explicit_subtitle_path is not None:
        if not explicit_subtitle_path.is_file():
            raise FileNotFoundError(f"Explicit subtitle file not found: {explicit_subtitle_path}")
        target = explicit_subtitle_path
    elif video_path is not None and video_path.is_file():
        hit = _find_manual_sidecar_subtitle(video_path, preferred_lang)
        if hit is not None:
            target = hit[0]

    if target is None:
        return None, None

    h = hashlib.sha256()
    with target.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return target, h.hexdigest()


def resolve_whisper_model_revision(model_name: str, model_cache_dir: Path) -> str:
    """Resolve actual cached HuggingFace snapshot revision SHA for ``faster-whisper-<model_name>``."""
    clean_name = (model_name or "small").strip()
    repo_dir = model_cache_dir / f"models--Systran--faster-whisper-{clean_name}"
    ref_main = repo_dir / "refs" / "main"
    if ref_main.is_file():
        rev = ref_main.read_text(encoding="utf-8", errors="replace").strip()
        if rev:
            return rev
    snaps_dir = repo_dir / "snapshots"
    if snaps_dir.is_dir():
        snaps = sorted(p.name for p in snaps_dir.iterdir() if p.is_dir())
        if snaps:
            return snaps[-1]
    return "uncached_or_custom"


def get_canonical_transcribe_params(preferred_device: str, language: str) -> dict[str, object]:
    """Return canonical ASR decoding parameters used for cache deduplication fingerprinting (A2)."""
    lang_norm = (language or "zh").split("-")[0].lower()
    return {
        "beam_size": 5,
        "vad_filter": True,
        "min_silence_duration_ms": 500,
        "condition_on_previous_text": False,
        "preferred_device": (preferred_device or "auto").strip().lower(),
        "initial_prompt_profile": "zh_simplified_v1" if lang_norm == "zh" else "default_none",
    }


def _extract_embedded_subtitle(
    video_path: Path,
    metadata: MediaMetadata,
    preferred_lang: str,
    work_dir: Path,
) -> tuple[list[dict[str, object]], str] | None:
    """Extract independent text subtitle stream from video container if present and non-machine-translated."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None

    base_lang = preferred_lang.split("-")[0].lower()
    usable_streams = [s for s in metadata.subtitle_streams if s.is_text_based and not s.is_auto_translated]
    if not usable_streams:
        return None

    def _stream_rank(s) -> int:
        lang = (s.language or "").split("-")[0].lower()
        if lang in (base_lang, "chi", "zho", "zh") and base_lang in ("zh", "chi", "zho"):
            return 0
        if lang == base_lang:
            return 0
        if not lang or lang == "und":
            return 1
        return 2

    usable_streams.sort(key=_stream_rank)
    chosen = usable_streams[0]
    tmp_srt = work_dir / f"_embedded_sub_{chosen.index}.srt"
    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-nostdin",
                "-y",
                "-i",
                str(video_path),
                "-map",
                f"0:{chosen.index}",
                "-c:s",
                "srt",
                str(tmp_srt),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
        if proc.returncode != 0 or not tmp_srt.is_file() or tmp_srt.stat().st_size == 0:
            return None
        raw_sub = tmp_srt.read_text(encoding="utf-8", errors="replace")
        parsed = parse_srt_or_vtt(raw_sub, deduplicate_rolling=True)
        if not parsed:
            return None
        lang_code = chosen.language or preferred_lang
        if lang_code in ("chi", "zho"):
            lang_code = "zh"
        return parsed, lang_code
    finally:
        tmp_srt.unlink(missing_ok=True)


def extract_wav_16k_mono(video_path: Path, out_wav: Path) -> Path:
    """Extract 16 kHz mono 16-bit PCM WAV audio for Whisper ASR."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("ffmpeg executable not found on PATH.")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    if proc.returncode != 0 or not out_wav.is_file() or out_wav.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg audio extraction failed: {proc.stderr.strip()[-300:]}")
    return out_wav


def _default_faster_whisper_runner(
    wav_path: Path,
    model_name: str,
    device: str,
    compute_type: str,
    model_cache_dir: Path,
    language_hint: str | None,
) -> tuple[list[tuple[int, int, str]], str]:
    """Run ``faster_whisper.WhisperModel`` and release model & VRAM/RAM immediately in ``finally``."""
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    if device == "cuda":
        configure_windows_cuda_dll_paths()

    from faster_whisper import WhisperModel

    model_cache_dir.mkdir(parents=True, exist_ok=True)
    cpu_threads = min(8, max(2, (os.cpu_count() or 4) // 2))

    model = None
    try:
        model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            cpu_threads=cpu_threads if device == "cpu" else 0,
            download_root=str(model_cache_dir),
        )
        lang_arg = None if (not language_hint or language_hint == "auto") else language_hint.split("-")[0].lower()
        init_prompt = (
            "以下是简体中文普通话课程字幕，请使用规范简体字与常见专业术语（如1688、产品内功、详情页、转化率、供应链、SOP、SKU、ROI、Python、AI、关键帧、时间戳）。"
            if lang_arg == "zh"
            else None
        )

        seg_iter, info = model.transcribe(
            str(wav_path),
            language=lang_arg,
            beam_size=5,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            condition_on_previous_text=False,
            initial_prompt=init_prompt,
        )
        detected_lang = getattr(info, "language", None) or lang_arg or "unknown"
        collected: list[tuple[int, int, str]] = []
        for seg in seg_iter:
            txt = (seg.text or "").strip()
            if txt:
                collected.append((int(round(seg.start * 1000)), int(round(seg.end * 1000)), txt))
        return collected, detected_lang
    finally:
        if model is not None:
            del model
        gc.collect()


def transcribe_video(
    metadata: MediaMetadata,
    settings: Settings,
    work_dir: Path,
    *,
    explicit_subtitle_path: Path | None = None,
    preferred_language: str | None = None,
    model_name: str = "small",
    preferred_device: str = "auto",  # "auto" | "cuda" | "cpu"
    asr_runner: AsrRunnerFn | None = None,
) -> TranscriptionOutcome:
    """Execute the 3-rung subtitle & ASR ladder with serialized single-model locking and CPU INT8 fallback."""
    t0 = time.perf_counter()
    work_dir.mkdir(parents=True, exist_ok=True)
    want_lang = (preferred_language or settings.default_language or "zh").strip()
    runner = asr_runner or _default_faster_whisper_runner

    # Rung 1: Explicit or sidecar manual subtitle
    manual_hit: tuple[Path, str] | None = None
    if explicit_subtitle_path is not None:
        if not explicit_subtitle_path.is_file():
            raise FileNotFoundError(f"Explicit subtitle file not found: {explicit_subtitle_path}")
        manual_hit = (explicit_subtitle_path, want_lang)
    else:
        manual_hit = _find_manual_sidecar_subtitle(metadata.local_path, want_lang)

    if manual_hit is not None:
        sub_path, sub_lang = manual_hit
        raw_sub = sub_path.read_text(encoding="utf-8", errors="replace")
        parsed = (
            parse_youtube_json3(raw_sub)
            if raw_sub.lstrip().startswith("{")
            else parse_srt_or_vtt(raw_sub, deduplicate_rolling=False)
        )
        if parsed:
            segs = [
                TranscriptSegment(
                    start_ms=int(p["start_ms"]),
                    end_ms=int(p["end_ms"]),
                    text=str(p["text"]),
                    language=sub_lang,
                    transcript_source="manual_subtitle",
                )
                for p in parsed
            ]
            q_status, q_reasons, q_metrics = assess_transcript_quality(
                segs, metadata.duration_s, "manual_subtitle"
            )
            if q_status != "fail":
                return TranscriptionOutcome(
                    segments=tuple(segs),
                    language=sub_lang,
                    transcript_source="manual_subtitle",
                    quality_status=q_status,
                    quality_reasons=q_reasons,
                    quality_metrics=q_metrics,
                    device_used="none",
                    compute_type_used="subtitle_track",
                    model_name=None,
                    fallback_triggered=False,
                    fallback_reason=None,
                    elapsed_s=time.perf_counter() - t0,
                )

    # Rung 2: Independent embedded text subtitle track inside video container
    embedded_hit = _extract_embedded_subtitle(metadata.local_path, metadata, want_lang, work_dir)
    if embedded_hit is not None:
        parsed_emb, emb_lang = embedded_hit
        segs_emb = [
            TranscriptSegment(
                start_ms=int(p["start_ms"]),
                end_ms=int(p["end_ms"]),
                text=str(p["text"]),
                language=emb_lang,
                transcript_source="embedded_subtitle",
            )
            for p in parsed_emb
        ]
        q_status, q_reasons, q_metrics = assess_transcript_quality(
            segs_emb, metadata.duration_s, "embedded_subtitle"
        )
        if q_status != "fail":
            return TranscriptionOutcome(
                segments=tuple(segs_emb),
                language=emb_lang,
                transcript_source="embedded_subtitle",
                quality_status=q_status,
                quality_reasons=q_reasons,
                quality_metrics=q_metrics,
                device_used="none",
                compute_type_used="subtitle_track",
                model_name=None,
                fallback_triggered=False,
                fallback_reason=None,
                elapsed_s=time.perf_counter() - t0,
            )

    # Rung 3: Local faster-whisper ASR (single-model lock + GPU -> CPU INT8 fallback)
    if not metadata.has_audio:
        q_status, q_reasons, q_metrics = assess_transcript_quality(
            [], metadata.duration_s, "no_audio_track"
        )
        return TranscriptionOutcome(
            segments=(),
            language=want_lang,
            transcript_source="no_audio_track",
            quality_status=q_status,
            quality_reasons=q_reasons,
            quality_metrics=q_metrics,
            device_used="none",
            compute_type_used="none",
            model_name=None,
            fallback_triggered=False,
            fallback_reason="Video container has no audio stream and no usable subtitle track.",
            elapsed_s=time.perf_counter() - t0,
        )

    temp_wav = work_dir / "_asr_input_16k.wav"
    with _ACTIVE_MODEL_LOCK:
        try:
            extract_wav_16k_mono(metadata.local_path, temp_wav)

            fallback_triggered = False
            fallback_reason: str | None = None
            raw_tuples: list[tuple[int, int, str]] = []
            detected_lang = want_lang
            device_used = "cpu"
            compute_used = "int8"

            req_dev = preferred_device.strip().lower()
            if req_dev in ("auto", "cuda"):
                try:
                    raw_tuples, detected_lang = runner(
                        temp_wav,
                        model_name,
                        "cuda",
                        "int8_float16",
                        settings.model_cache_dir,
                        want_lang,
                    )
                    device_used = "cuda"
                    compute_used = "int8_float16"
                except Exception as gpu_exc:  # noqa: BLE001 - intentional hardware/driver fallback boundary
                    gc.collect()
                    fallback_triggered = True
                    fallback_reason = f"CUDA inference failed ({type(gpu_exc).__name__}: {gpu_exc}); degraded to CPU int8."
                    raw_tuples, detected_lang = runner(
                        temp_wav,
                        model_name,
                        "cpu",
                        "int8",
                        settings.model_cache_dir,
                        want_lang,
                    )
                    device_used = "cpu"
                    compute_used = "int8"
            elif req_dev == "cpu":
                raw_tuples, detected_lang = runner(
                    temp_wav,
                    model_name,
                    "cpu",
                    "int8",
                    settings.model_cache_dir,
                    want_lang,
                )
                device_used = "cpu"
                compute_used = "int8"
            else:
                raise ValueError(f"Unsupported preferred_device: {preferred_device!r}")

        finally:
            temp_wav.unlink(missing_ok=True)
            gc.collect()

    asr_segments = [
        TranscriptSegment(
            start_ms=max(0, int(st_ms)),
            end_ms=max(int(st_ms), int(en_ms)),
            text=txt,
            language=detected_lang,
            transcript_source="faster_whisper_asr",
        )
        for st_ms, en_ms, txt in raw_tuples
        if txt.strip()
    ]
    q_status, q_reasons, q_metrics = assess_transcript_quality(
        asr_segments, metadata.duration_s, "faster_whisper_asr"
    )
    return TranscriptionOutcome(
        segments=tuple(asr_segments),
        language=detected_lang,
        transcript_source="faster_whisper_asr",
        quality_status=q_status,
        quality_reasons=q_reasons,
        quality_metrics=q_metrics,
        device_used=device_used,
        compute_type_used=compute_used,
        model_name=model_name,
        fallback_triggered=fallback_triggered,
        fallback_reason=fallback_reason,
        elapsed_s=time.perf_counter() - t0,
    )
