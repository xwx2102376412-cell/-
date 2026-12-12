"""Timeline alignment, manifest-sealed evidence bundle assembly, 10-factor deduplication & cross-process lock (S1 + S2 A2/A3/A4).

Standard evidence bundle layout under ``workspace/jobs/<job_id>/``:
- ``manifest.json``          (S2 A3 cryptographic & schema v2 manifest)
- ``metadata.json``
- ``transcript.json``
- ``transcript.srt``
- ``timeline.json``
- ``quality_report.json``
- ``processing_report.json``
- ``frames/*.jpg``

Stage rule: NEVER writes to the formal Obsidian Vault. Any failed quality check
explicitly marks ``eligible_for_vault = false``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .evidence_integrity import (
    CORE_EVIDENCE_FILES,
    EVIDENCE_BUNDLE_SCHEMA_VERSION,
    PIPELINE_ENGINE_VERSION,
    verify_evidence_bundle_integrity,
    write_bundle_manifest,
)
from .keyframes import (
    DEDUP_HAMMING_THRESHOLD,
    DEFAULT_FRAME_CAP,
    MAX_UNOBSERVED_GAP_S,
    MIN_SCENE_THRESHOLD,
    TALKING_HEAD_FRAME_CAP,
    ExtractedKeyframe,
    KeyframeExtractionResult,
    extract_keyframes,
)
from .paths import is_reparse_point
from .process_lock import (
    VALID_JOB_STATES,
    SqliteJobRegistry,
    TaskLockTimeoutError,
    WhisperProcessLock,
)
from .transcription import (
    AsrRunnerFn,
    TranscriptSegment,
    TranscriptionOutcome,
    get_canonical_transcribe_params,
    render_srt,
    resolve_external_subtitle_sha256,
    resolve_whisper_model_revision,
    transcribe_video,
)
from .video_input import (
    MediaMetadata,
    SourceBlockedError,
    acquire_online_video,
    probe_local_video,
)

REQUIRED_BUNDLE_FILES: tuple[str, ...] = (*CORE_EVIDENCE_FILES, "manifest.json")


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


def build_dedup_signature_payload(
    media_sha256: str,
    *,
    external_subtitle_sha256: str | None = None,
    language: str = "zh",
    model_name: str = "small",
    model_revision: str = "uncached_or_custom",
    transcribe_params: dict[str, object] | None = None,
    ocr_enabled: bool = True,
    tesseract_available: bool | None = None,
    keyframe_config: dict[str, object] | None = None,
    engine_version: str = PIPELINE_ENGINE_VERSION,
    bundle_schema_version: int = EVIDENCE_BUNDLE_SCHEMA_VERSION,
) -> dict[str, object]:
    """Assemble all 10 mandatory S2 A2 cache-fingerprint dimensions into a canonical dict."""
    eff_tesseract = bool(shutil.which("tesseract")) if tesseract_available is None else bool(tesseract_available)
    eff_tx_params = transcribe_params or get_canonical_transcribe_params("auto", language)
    eff_kf_cfg = keyframe_config or {
        "max_frames": None,
        "default_frame_cap": DEFAULT_FRAME_CAP,
        "talking_head_frame_cap": TALKING_HEAD_FRAME_CAP,
        "min_scene_threshold": MIN_SCENE_THRESHOLD,
        "max_unobserved_gap_s": MAX_UNOBSERVED_GAP_S,
        "dedup_hamming_threshold": DEDUP_HAMMING_THRESHOLD,
    }
    return {
        "video_sha256": media_sha256,
        "external_subtitle_sha256": external_subtitle_sha256,
        "language": language,
        "model_name": model_name,
        "model_revision": model_revision,
        "transcribe_params": eff_tx_params,
        "ocr_state": {
            "enabled": bool(ocr_enabled),
            "tesseract_available": eff_tesseract if ocr_enabled else False,
        },
        "keyframe_config": eff_kf_cfg,
        "engine_version": engine_version,
        "bundle_schema_version": int(bundle_schema_version),
    }


def compute_dedup_key(
    media_sha256: str,
    *,
    language: str,
    model_name: str,
    max_frames: int | None,
    external_subtitle_sha256: str | None = None,
    model_revision: str = "uncached_or_custom",
    transcribe_params: dict[str, object] | None = None,
    ocr_enabled: bool = True,
    tesseract_available: bool | None = None,
    keyframe_config: dict[str, object] | None = None,
    engine_version: str = PIPELINE_ENGINE_VERSION,
    bundle_schema_version: int = EVIDENCE_BUNDLE_SCHEMA_VERSION,
) -> str:
    """Compute 32-hex SHA-256 deduplication fingerprint over all 10 mandatory A2 inputs."""
    kf_cfg = dict(
        keyframe_config
        or {
            "default_frame_cap": DEFAULT_FRAME_CAP,
            "talking_head_frame_cap": TALKING_HEAD_FRAME_CAP,
            "min_scene_threshold": MIN_SCENE_THRESHOLD,
            "max_unobserved_gap_s": MAX_UNOBSERVED_GAP_S,
            "dedup_hamming_threshold": DEDUP_HAMMING_THRESHOLD,
        }
    )
    kf_cfg["max_frames"] = max_frames
    payload = build_dedup_signature_payload(
        media_sha256,
        external_subtitle_sha256=external_subtitle_sha256,
        language=language,
        model_name=model_name,
        model_revision=model_revision,
        transcribe_params=transcribe_params,
        ocr_enabled=ocr_enabled,
        tesseract_available=tesseract_available,
        keyframe_config=kf_cfg,
        engine_version=engine_version,
        bundle_schema_version=bundle_schema_version,
    )
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    import os

    tmp = path.parent / f"._tmp_{path.name}_{uuid.uuid4().hex}.json"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def validate_completed_evidence_bundle(bundle_dir: Path) -> tuple[bool, str]:
    """Verify full structural, timestamp, reference, path, and manifest SHA-256 integrity."""
    report = verify_evidence_bundle_integrity(bundle_dir, require_manifest=True)
    if not report.valid:
        reason = report.errors[0] if report.errors else "integrity_check_failed"
        return False, reason
    return True, report.quality_status


class JobRegistry(SqliteJobRegistry):
    """SQLite-backed concurrency-safe job registry (backward-compatible with S1 JobRegistry API)."""

    def find_reusable_completed_job(  # type: ignore[override]
        self,
        dedup_key: str,
    ) -> tuple[str, Path, str] | None:
        return super().find_reusable_completed_job(
            dedup_key,
            validator_fn=validate_completed_evidence_bundle,
        )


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
    lock_timeout_s: float = 300.0,
) -> JobRunResult:
    """End-to-end video processing pipeline with cross-process lock, SQLite state, and manifest v2."""
    if bool(input_path) == bool(online_url):
        raise ValueError("Provide exactly one of input_path or online_url.")

    lock_path = settings.data_dir / "whisper_task.lock"
    with WhisperProcessLock(lock_path, timeout_s=lock_timeout_s):
        t_job_start = time.perf_counter()
        want_lang = (preferred_language or settings.default_language or "zh").strip()
        jobs_root = settings.workspace_dir / "jobs"
        jobs_root.mkdir(parents=True, exist_ok=True)

        registry = JobRegistry(
            settings.data_dir / "jobs_state.sqlite3",
            legacy_json_path=settings.data_dir / "s1_jobs_index.json",
        )
        recovered_ids = registry.recover_interrupted_jobs()
        if recovered_ids:
            _append_sanitized_audit_log(
                settings.logs_dir,
                {"event": "recovered_interrupted_jobs", "recovered_job_ids": recovered_ids},
            )

        job_id = datetime.now(timezone.utc).strftime("job_%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:8]
        bundle_dir = jobs_root / job_id
        step_logs: list[dict[str, object]] = []

        registry.record_state(job_id, status="pending", dedup_key=None, bundle_dir=bundle_dir)

        orig_local_file: Path | None = None
        orig_size_before: int | None = None
        orig_mtime_before: int | None = None
        dedup_key = ""
        ext_sub_sha: str | None = None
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

            # Step 2: Full 10-factor S2 A2 deduplication fingerprint check
            _, ext_sub_sha = resolve_external_subtitle_sha256(
                metadata.local_path,
                want_lang,
                explicit_subtitle_path=explicit_subtitle_path,
            )
            model_rev = (
                "custom_asr_runner"
                if asr_runner is not None
                else resolve_whisper_model_revision(model_name, settings.model_cache_dir)
            )
            tx_params = get_canonical_transcribe_params(preferred_device, want_lang)
            kf_cfg = {
                "max_frames": max_frames,
                "default_frame_cap": DEFAULT_FRAME_CAP,
                "talking_head_frame_cap": TALKING_HEAD_FRAME_CAP,
                "min_scene_threshold": MIN_SCENE_THRESHOLD,
                "max_unobserved_gap_s": MAX_UNOBSERVED_GAP_S,
                "dedup_hamming_threshold": DEDUP_HAMMING_THRESHOLD,
            }
            dedup_key = compute_dedup_key(
                metadata.sha256,
                language=want_lang,
                model_name=model_name,
                max_frames=max_frames,
                external_subtitle_sha256=ext_sub_sha,
                model_revision=model_rev,
                transcribe_params=tx_params,
                ocr_enabled=enable_ocr,
                keyframe_config=kf_cfg,
            )

            if not force_reprocess:
                reused = registry.find_reusable_completed_job(dedup_key)
                if reused is not None:
                    prev_job_id, prev_bundle_dir, prev_q = reused
                    qr_prev = json.loads((prev_bundle_dir / "quality_report.json").read_text(encoding="utf-8"))
                    registry.remove_record(job_id)
                    _append_sanitized_audit_log(
                        settings.logs_dir,
                        {
                            "event": "job_reused_dedup",
                            "reused_job_id": prev_job_id,
                            "dedup_key": dedup_key,
                            "media_sha256": metadata.sha256,
                            "external_subtitle_sha256": ext_sub_sha,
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
                external_subtitle_sha256=ext_sub_sha,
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

            # Step 5: Timeline alignment & manifest-sealed standard evidence bundle output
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
                    else "Unreviewed raw media evidence: requires S2/S3 knowledge review gate before Vault entry."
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
                "engine_version": PIPELINE_ENGINE_VERSION,
                "schema_version": EVIDENCE_BUNDLE_SCHEMA_VERSION,
                "dedup_key": dedup_key,
                "external_subtitle_sha256": ext_sub_sha,
                "model_revision": model_rev,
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

            write_bundle_manifest(
                bundle_dir,
                job_id=job_id,
                source_sha256=metadata.sha256,
                processing_config_hash=dedup_key,
                external_subtitle_sha256=ext_sub_sha,
                manifest_origin="generated_at_capture",
                digest_origin="original_capture",
            )

            registry.record_state(
                job_id,
                status="completed",
                dedup_key=dedup_key,
                bundle_dir=bundle_dir,
                media_sha256=metadata.sha256,
                external_subtitle_sha256=ext_sub_sha,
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

        except Exception as exc:  # noqa: BLE001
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
                    "error_message": str(exc)[:240],
                },
            )
            raise


__all__ = [
    "JobRegistry",
    "JobRunResult",
    "REQUIRED_BUNDLE_FILES",
    "TaskLockTimeoutError",
    "VALID_JOB_STATES",
    "align_timeline",
    "build_dedup_signature_payload",
    "compute_dedup_key",
    "process_video_to_evidence_bundle",
    "validate_completed_evidence_bundle",
]
