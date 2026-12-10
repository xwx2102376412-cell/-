"""Timeline alignment, evidence bundle assembly, task deduplication & recovery (Tasks G & I).

Standard evidence bundle layout under ``workspace/jobs/<job_id>/``:
- ``metadata.json``
- ``transcript.json``
- ``transcript.srt``
- ``timeline.json``
- ``quality_report.json``
- ``processing_report.json``
- ``frames/*.jpg``

S1 stage rule: NEVER writes to the formal Obsidian Vault. Any failed quality check
explicitly marks ``eligible_for_vault = false``.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .keyframes import ExtractedKeyframe, KeyframeExtractionResult, extract_keyframes
from .paths import is_reparse_point
from .transcription import (
    AsrRunnerFn,
    TranscriptSegment,
    TranscriptionOutcome,
    render_srt,
    transcribe_video,
)
from .video_input import (
    MediaMetadata,
    SourceBlockedError,
    acquire_online_video,
    probe_local_video,
)

VALID_JOB_STATES: frozenset[str] = frozenset(
    {"pending", "processing", "completed", "failed", "blocked"}
)

REQUIRED_BUNDLE_FILES: tuple[str, ...] = (
    "metadata.json",
    "transcript.json",
    "transcript.srt",
    "timeline.json",
    "quality_report.json",
    "processing_report.json",
)


@dataclass(frozen=True)
class JobRunResult:
    job_id: str
    status: str  # "completed" | "failed" | "blocked"
    reused_existing: bool
    dedup_key: str
    bundle_dir: Path
    quality_status: str
    eligible_for_vault: bool
    error_code: str | None
    error_message: str | None

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "reused_existing": self.reused_existing,
            "dedup_key": self.dedup_key,
            "bundle_dir": str(self.bundle_dir),
            "quality_status": self.quality_status,
            "eligible_for_vault": self.eligible_for_vault,
            "vault_write_performed": False,
            "error_code": self.error_code,
            "error_message": self.error_message,
        }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _format_hms(timestamp_ms: int) -> str:
    total_s = max(0, int(timestamp_ms)) // 1000
    hrs, rem = divmod(total_s, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def _validate_safe_relative_frame_path(rel_path: str, bundle_dir: Path) -> str:
    if not rel_path or "\\" in rel_path or rel_path.startswith("/") or ":" in rel_path:
        raise ValueError(f"Frame path must be a relative POSIX path inside bundle: {rel_path!r}")
    parts = rel_path.split("/")
    if parts[0] != "frames" or any(p in ("", ".", "..") for p in parts):
        raise ValueError(f"Frame path escapes bundle frames/ directory: {rel_path!r}")
    full = bundle_dir / Path(*parts)
    if is_reparse_point(full):
        raise ValueError(f"Frame file cannot be a symlink or reparse point: {full}")
    if not full.resolve().is_relative_to(bundle_dir.resolve()):
        raise ValueError(f"Frame path escapes evidence bundle directory: {rel_path!r}")
    return rel_path


def align_timeline(
    frames: tuple[ExtractedKeyframe, ...] | list[ExtractedKeyframe],
    segments: tuple[TranscriptSegment, ...] | list[TranscriptSegment],
    duration_s: float,
    *,
    scene_strategy: str,
    transcript_quality_status: str,
    bundle_dir: Path,
) -> dict[str, object]:
    """Align transcript segments with keyframe shots without inventing missing timestamps."""
    duration_ms = max(0, int(round(duration_s * 1000)))
    ordered_frames = sorted(frames, key=lambda f: f.timestamp_ms)
    ordered_segs = sorted(segments, key=lambda s: s.start_ms)

    evidence_status = (
        "source_supported" if transcript_quality_status in ("pass", "warning") else "unverified"
    )

    shots: list[dict[str, object]] = []
    for idx, frame in enumerate(ordered_frames):
        safe_rel = _validate_safe_relative_frame_path(frame.frame_rel_path, bundle_dir)
        shot_start_ms = frame.timestamp_ms
        if idx + 1 < len(ordered_frames):
            shot_end_ms = max(shot_start_ms, ordered_frames[idx + 1].timestamp_ms)
        else:
            shot_end_ms = max(shot_start_ms, duration_ms)

        # Include segment if its midpoint falls within [shot_start_ms, shot_end_ms) or overlaps when window is 0ms
        matched_texts: list[str] = []
        matched_indices: list[int] = []
        for s_idx, seg in enumerate(ordered_segs):
            mid_ms = (seg.start_ms + seg.end_ms) // 2
            is_last_shot = idx == len(ordered_frames) - 1
            in_window = (
                (shot_start_ms <= mid_ms <= shot_end_ms)
                if is_last_shot
                else (shot_start_ms <= mid_ms < shot_end_ms)
            )
            if in_window or (shot_start_ms == shot_end_ms and seg.start_ms <= shot_start_ms <= seg.end_ms):
                matched_texts.append(seg.text.strip())
                matched_indices.append(s_idx)

        shots.append(
            {
                "index": idx,
                "timestamp_ms": shot_start_ms,
                "end_timestamp_ms": shot_end_ms,
                "timestamp_hms": _format_hms(shot_start_ms),
                "frame_path": safe_rel,
                "speech": " ".join(t for t in matched_texts if t),
                "speech_segment_indices": matched_indices,
                "ocr_text": frame.ocr_text,
                "ocr_is_auxiliary_index_only": True,
                "scene_strategy": frame.strategy_tag or scene_strategy,
                "evidence_status": evidence_status,
            }
        )

    return {
        "duration_ms": duration_ms,
        "scene_strategy": scene_strategy,
        "shot_count": len(shots),
        "transcript_segment_count": len(ordered_segs),
        "shots": shots,
    }


def compute_dedup_key(
    media_sha256: str,
    *,
    language: str,
    model_name: str,
    max_frames: int | None,
) -> str:
    cfg_sig = f"v1|sha256={media_sha256}|lang={language}|model={model_name}|max_frames={max_frames}"
    return hashlib.sha256(cfg_sig.encode("utf-8")).hexdigest()[:32]


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"._tmp_{path.name}_{uuid.uuid4().hex}.json"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class JobRegistry:
    """Minimal JSON-backed job state & deduplication store under ``data/s1_jobs_index.json``."""

    def __init__(self, index_file: Path) -> None:
        self.index_file = index_file

    def _load(self) -> dict[str, dict[str, object]]:
        if not self.index_file.is_file():
            return {}
        try:
            data = json.loads(self.index_file.read_text(encoding="utf-8"))
            jobs = data.get("jobs")
            return jobs if isinstance(jobs, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self, jobs: dict[str, dict[str, object]]) -> None:
        _write_json_atomic(self.index_file, {"schema_version": 1, "updated_at": _utc_now_iso(), "jobs": jobs})

    def record_state(
        self,
        job_id: str,
        *,
        status: str,
        dedup_key: str | None,
        bundle_dir: Path,
        media_sha256: str | None = None,
        quality_status: str | None = None,
        error_code: str | None = None,
    ) -> None:
        if status not in VALID_JOB_STATES:
            raise ValueError(f"Invalid job status: {status!r}")
        jobs = self._load()
        existing = jobs.get(job_id) or {}
        jobs[job_id] = {
            "job_id": job_id,
            "status": status,
            "dedup_key": dedup_key,
            "media_sha256": media_sha256,
            "bundle_dir": str(bundle_dir),
            "quality_status": quality_status,
            "error_code": error_code,
            "created_at": existing.get("created_at") or _utc_now_iso(),
            "updated_at": _utc_now_iso(),
        }
        self._save(jobs)

    def remove_record(self, job_id: str) -> None:
        """Delete a transient/unused job record (e.g. when a deduplicated prior job is reused)."""
        jobs = self._load()
        if job_id in jobs:
            del jobs[job_id]
            self._save(jobs)

    def find_reusable_completed_job(self, dedup_key: str) -> tuple[str, Path, str] | None:
        """Return ``(job_id, bundle_dir, quality_status)`` ONLY if a prior completed bundle is intact."""
        jobs = self._load()
        for job_id, rec in jobs.items():
            if rec.get("dedup_key") != dedup_key:
                continue
            if rec.get("status") != "completed":
                # Failed, blocked, pending, or interrupted processing jobs MUST NEVER be reused!
                continue
            bdir = Path(str(rec.get("bundle_dir") or ""))
            ok, q_status = validate_completed_evidence_bundle(bdir)
            if ok:
                return job_id, bdir, q_status
        return None


def validate_completed_evidence_bundle(bundle_dir: Path) -> tuple[bool, str]:
    """Verify all 6 mandatory files & referenced keyframe JPEGs exist and are valid."""
    if not bundle_dir.is_dir() or is_reparse_point(bundle_dir):
        return False, "missing"
    for fname in REQUIRED_BUNDLE_FILES:
        fpath = bundle_dir / fname
        if not fpath.is_file() or is_reparse_point(fpath):
            return False, "incomplete"

    try:
        tl = json.loads((bundle_dir / "timeline.json").read_text(encoding="utf-8"))
        qr = json.loads((bundle_dir / "quality_report.json").read_text(encoding="utf-8"))
        pr = json.loads((bundle_dir / "processing_report.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "corrupt_json"

    if pr.get("status") != "completed":
        return False, "not_completed"

    for shot in tl.get("shots") or []:
        rel_fp = str(shot.get("frame_path") or "")
        try:
            _validate_safe_relative_frame_path(rel_fp, bundle_dir)
        except ValueError:
            return False, "unsafe_frame_path"
        if not (bundle_dir / rel_fp).is_file():
            return False, "missing_frame_file"

    return True, str(qr.get("overall_status") or "unknown")


def _append_sanitized_audit_log(logs_dir: Path, event: dict[str, object]) -> None:
    """Append structured operational metric entry without logging raw subtitle text or secrets."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_file = logs_dir / "s1_pipeline.jsonl"
    line = json.dumps({"ts": _utc_now_iso(), **event}, ensure_ascii=False) + "\n"
    with log_file.open("a", encoding="utf-8") as fh:
        fh.write(line)


def process_video_to_evidence_bundle(
    settings: Settings,
    *,
    input_path: Path | str | None = None,
    online_url: str | None = None,
    explicit_subtitle_path: Path | None = None,
    preferred_language: str | None = None,
    model_name: str = "small",
    preferred_device: str = "auto",
    max_frames: int | None = None,
    enable_ocr: bool = True,
    force_reprocess: bool = False,
    explicit_user_input: bool = True,
    asr_runner: AsrRunnerFn | None = None,
) -> JobRunResult:
    """End-to-end S1 video processing pipeline producing a self-contained evidence bundle."""
    if bool(input_path) == bool(online_url):
        raise ValueError("Provide exactly one of input_path or online_url.")

    t_job_start = time.perf_counter()
    want_lang = (preferred_language or settings.default_language or "zh").strip()
    jobs_root = settings.workspace_dir / "jobs"
    jobs_root.mkdir(parents=True, exist_ok=True)
    registry = JobRegistry(settings.data_dir / "s1_jobs_index.json")

    job_id = datetime.now(timezone.utc).strftime("job_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
    bundle_dir = jobs_root / job_id
    step_logs: list[dict[str, object]] = []

    registry.record_state(job_id, status="pending", dedup_key=None, bundle_dir=bundle_dir)

    orig_local_file: Path | None = None
    orig_size_before: int | None = None
    orig_mtime_before: int | None = None
    dedup_key = ""
    metadata: MediaMetadata | None = None

    try:
        registry.record_state(job_id, status="processing", dedup_key=None, bundle_dir=bundle_dir)

        # Step 1: Input validation & metadata probe
        t_step = time.perf_counter()
        if input_path is not None:
            metadata = probe_local_video(
                input_path,
                settings,
                explicit_user_input=explicit_user_input,
            )
            orig_local_file = metadata.local_path
            orig_size_before = metadata.size_bytes
            orig_mtime_before = metadata.mtime_ns
        else:
            assert online_url is not None
            dl_dir = bundle_dir / "_downloaded_source"
            metadata, _ = acquire_online_video(online_url, dl_dir, settings)

        step_logs.append(
            {
                "step": "probe_metadata",
                "status": "ok",
                "elapsed_ms": round((time.perf_counter() - t_step) * 1000, 1),
                "duration_s": round(metadata.duration_s, 3),
                "has_audio": metadata.has_audio,
            }
        )

        # Step 2: SHA-256 + configuration deduplication check
        dedup_key = compute_dedup_key(
            metadata.sha256,
            language=want_lang,
            model_name=model_name,
            max_frames=max_frames,
        )
        if not force_reprocess and explicit_subtitle_path is None:
            reused = registry.find_reusable_completed_job(dedup_key)
            if reused is not None:
                prev_job_id, prev_bundle_dir, prev_q = reused
                qr_prev = json.loads((prev_bundle_dir / "quality_report.json").read_text(encoding="utf-8"))
                # Clean up unused pending/processing record for current job_id
                registry.remove_record(job_id)
                _append_sanitized_audit_log(
                    settings.logs_dir,
                    {
                        "event": "job_reused_dedup",
                        "reused_job_id": prev_job_id,
                        "dedup_key": dedup_key,
                        "media_sha256": metadata.sha256,
                    },
                )
                return JobRunResult(
                    job_id=prev_job_id,
                    status="completed",
                    reused_existing=True,
                    dedup_key=dedup_key,
                    bundle_dir=prev_bundle_dir,
                    quality_status=prev_q,
                    eligible_for_vault=bool(qr_prev.get("eligible_for_vault", False)),
                    error_code=None,
                    error_message=None,
                )

        bundle_dir.mkdir(parents=True, exist_ok=True)
        registry.record_state(
            job_id,
            status="processing",
            dedup_key=dedup_key,
            bundle_dir=bundle_dir,
            media_sha256=metadata.sha256,
        )

        # Step 3: Subtitle & ASR ladder
        t_step = time.perf_counter()
        tx_outcome: TranscriptionOutcome = transcribe_video(
            metadata,
            settings,
            bundle_dir,
            explicit_subtitle_path=explicit_subtitle_path,
            preferred_language=want_lang,
            model_name=model_name,
            preferred_device=preferred_device,
            asr_runner=asr_runner,
        )
        step_logs.append(
            {
                "step": "transcription",
                "status": "ok",
                "elapsed_ms": round((time.perf_counter() - t_step) * 1000, 1),
                "transcript_source": tx_outcome.transcript_source,
                "device_used": tx_outcome.device_used,
                "compute_type_used": tx_outcome.compute_type_used,
                "fallback_triggered": tx_outcome.fallback_triggered,
                "fallback_reason": tx_outcome.fallback_reason,
                "segment_count": len(tx_outcome.segments),
                "quality_status": tx_outcome.quality_status,
            }
        )

        # Step 4: Scene keyframe extraction & optional OCR
        t_step = time.perf_counter()
        kf_outcome: KeyframeExtractionResult = extract_keyframes(
            metadata,
            bundle_dir,
            segments=tx_outcome.segments,
            max_frames=max_frames,
            enable_ocr=enable_ocr,
        )
        step_logs.append(
            {
                "step": "keyframes",
                "status": "ok",
                "elapsed_ms": round((time.perf_counter() - t_step) * 1000, 1),
                "video_genre": kf_outcome.video_genre,
                "scene_strategy": kf_outcome.scene_strategy,
                "calibrated_threshold": kf_outcome.calibrated_threshold,
                "frames_kept": len(kf_outcome.frames),
                "ocr_available": kf_outcome.ocr_available,
                "ocr_degraded_reason": kf_outcome.ocr_degraded_reason,
            }
        )

        # Step 5: Timeline alignment & standard evidence bundle output
        t_step = time.perf_counter()
        timeline_dict = align_timeline(
            kf_outcome.frames,
            tx_outcome.segments,
            metadata.duration_s,
            scene_strategy=kf_outcome.scene_strategy,
            transcript_quality_status=tx_outcome.quality_status,
            bundle_dir=bundle_dir,
        )

        overall_quality = tx_outcome.quality_status
        if len(kf_outcome.frames) == 0:
            overall_quality = "fail"

        # Quality failure MUST block downstream Vault eligibility; S1 also never writes to Vault.
        candidate_ready_for_s2 = overall_quality in ("pass", "warning")
        quality_failures = list(tx_outcome.quality_reasons)
        if len(kf_outcome.frames) == 0:
            quality_failures.append("zero_keyframes_extracted")

        quality_report = {
            "job_id": job_id,
            "generated_at": _utc_now_iso(),
            "overall_status": overall_quality,
            "transcript_quality_status": tx_outcome.quality_status,
            "transcript_quality_reasons": list(tx_outcome.quality_reasons),
            "transcript_metrics": tx_outcome.quality_metrics,
            "keyframes_extracted": len(kf_outcome.frames),
            "video_genre": kf_outcome.video_genre,
            "scene_strategy": kf_outcome.scene_strategy,
            "ocr_available": kf_outcome.ocr_available,
            "ocr_degraded_reason": kf_outcome.ocr_degraded_reason,
            "failures_and_warnings": quality_failures,
            "candidate_ready_for_s2_review": candidate_ready_for_s2,
            "eligible_for_vault": False,
            "vault_eligibility_reason": (
                "Rejected by quality gate: transcript or keyframe quality failed."
                if not candidate_ready_for_s2
                else "Unreviewed S1 raw media evidence: requires S2/S3 knowledge review gate before Vault entry."
            ),
            "vault_write_performed": False,
        }

        step_logs.append(
            {
                "step": "timeline_and_bundle",
                "status": "ok",
                "elapsed_ms": round((time.perf_counter() - t_step) * 1000, 1),
                "shots_aligned": timeline_dict["shot_count"],
            }
        )

        # Verify original local video zero-modification invariant BEFORE marking completed!
        if orig_local_file is not None:
            after_stat = orig_local_file.stat()
            if after_stat.st_size != orig_size_before or after_stat.st_mtime_ns != orig_mtime_before:
                raise RuntimeError(
                    f"CRITICAL INVARIANT VIOLATION: original video metadata changed during processing: {orig_local_file}"
                )

        total_elapsed_s = round(time.perf_counter() - t_job_start, 3)
        processing_report = {
            "job_id": job_id,
            "status": "completed",
            "stage": "S1",
            "dedup_key": dedup_key,
            "started_at": _utc_now_iso(),
            "total_elapsed_s": total_elapsed_s,
            "fallback_triggered": tx_outcome.fallback_triggered,
            "fallback_reason": tx_outcome.fallback_reason,
            "steps": step_logs,
            "original_video_unmodified": True,
            "vault_write_performed": False,
        }

        _write_json_atomic(bundle_dir / "metadata.json", metadata.to_public_dict(redact_local_path=True))
        _write_json_atomic(bundle_dir / "transcript.json", tx_outcome.to_transcript_json())
        (bundle_dir / "transcript.srt").write_text(
            render_srt(tx_outcome.segments),
            encoding="utf-8",
            newline="\n",
        )
        _write_json_atomic(bundle_dir / "timeline.json", timeline_dict)
        _write_json_atomic(bundle_dir / "quality_report.json", quality_report)
        _write_json_atomic(bundle_dir / "processing_report.json", processing_report)

        registry.record_state(
            job_id,
            status="completed",
            dedup_key=dedup_key,
            bundle_dir=bundle_dir,
            media_sha256=metadata.sha256,
            quality_status=overall_quality,
        )
        _append_sanitized_audit_log(
            settings.logs_dir,
            {
                "event": "job_completed",
                "job_id": job_id,
                "dedup_key": dedup_key,
                "quality_status": overall_quality,
                "total_elapsed_s": total_elapsed_s,
                "fallback_triggered": tx_outcome.fallback_triggered,
            },
        )
        return JobRunResult(
            job_id=job_id,
            status="completed",
            reused_existing=False,
            dedup_key=dedup_key,
            bundle_dir=bundle_dir,
            quality_status=overall_quality,
            eligible_for_vault=False,
            error_code=None,
            error_message=None,
        )

    except SourceBlockedError as blocked_exc:
        bundle_dir.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(
            bundle_dir / "processing_report.json",
            {
                "job_id": job_id,
                "status": "blocked",
                "stage": "S1",
                "error_code": blocked_exc.reason_code,
                "error_message": str(blocked_exc),
                "steps": step_logs,
                "vault_write_performed": False,
            },
        )
        registry.record_state(
            job_id,
            status="blocked",
            dedup_key=dedup_key or None,
            bundle_dir=bundle_dir,
            media_sha256=metadata.sha256 if metadata else None,
            error_code=blocked_exc.reason_code,
        )
        _append_sanitized_audit_log(
            settings.logs_dir,
            {
                "event": "job_blocked",
                "job_id": job_id,
                "reason_code": blocked_exc.reason_code,
            },
        )
        return JobRunResult(
            job_id=job_id,
            status="blocked",
            reused_existing=False,
            dedup_key=dedup_key,
            bundle_dir=bundle_dir,
            quality_status="fail",
            eligible_for_vault=False,
            error_code=blocked_exc.reason_code,
            error_message=str(blocked_exc),
        )

    except Exception as exc:  # noqa: BLE001 - record structured failed state before returning/raising
        err_code = type(exc).__name__
        if bundle_dir.exists():
            _write_json_atomic(
                bundle_dir / "processing_report.json",
                {
                    "job_id": job_id,
                    "status": "failed",
                    "stage": "S1",
                    "error_code": err_code,
                    "error_message": str(exc),
                    "steps": step_logs,
                    "vault_write_performed": False,
                },
            )
        registry.record_state(
            job_id,
            status="failed",
            dedup_key=dedup_key or None,
            bundle_dir=bundle_dir,
            media_sha256=metadata.sha256 if metadata else None,
            error_code=err_code,
        )
        _append_sanitized_audit_log(
            settings.logs_dir,
            {
                "event": "job_failed",
                "job_id": job_id,
                "error_code": err_code,
            },
        )
        raise
