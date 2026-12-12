"""Cryptographic manifest generation, deep structural validation, and legacy S1 migration (S2 Pre-Gate A3).

Enforces strict integrity over Video-to-Obsidian evidence bundles (``workspace/jobs/<job_id>/``):
1. ``manifest.json`` records ``schema_version``, ``job_id``, ``source_sha256``,
   ``external_subtitle_sha256``, ``processing_config_hash``, ``created_at``, and per-file
   ``rel_path``, ``size_bytes``, ``sha256``, and ``digest_origin``.
2. ``verify_evidence_bundle_integrity`` deeply validates:
   - ``metadata.json``, ``transcript.json``, ``timeline.json``, ``quality_report.json``,
     and ``processing_report.json`` schemas and cross-file consistency;
   - subtitle timestamp bounds and monotonicity;
   - ``timeline.json`` shot bounds and ``speech_segment_indices`` referential integrity;
   - safe bundle-relative ``frames/*.jpg`` paths (rejecting traversal, symlinks, NTFS junctions);
   - exact file sizes and SHA-256 digests against ``manifest.json``.
3. ``migrate_legacy_s1_evidence_bundle`` safely upgrades pre-manifest S1 bundles WITHOUT
   modifying any original S1 file and explicitly stamps ``manifest_origin = "migrated_from_s1_legacy"``
   and ``digest_origin = "computed_at_s2_migration"`` so migration-time digests are NEVER
   disguised as historical capture-time digests.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .paths import is_reparse_point

EVIDENCE_BUNDLE_SCHEMA_VERSION: int = 2
PIPELINE_ENGINE_VERSION: str = "s2.1.0"

CORE_EVIDENCE_FILES: tuple[str, ...] = (
    "metadata.json",
    "transcript.json",
    "transcript.srt",
    "timeline.json",
    "quality_report.json",
    "processing_report.json",
)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
# Allow small muxing container duration rounding slack (e.g. AAC audio packet trailing video by <=2s)
TIMESTAMP_DURATION_SLACK_MS: int = 2500


class EvidenceIntegrityError(ValueError):
    """Raised when an evidence bundle is missing, corrupted, tampered with, or out-of-bounds."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.detail = message


@dataclass(frozen=True)
class BundleValidationReport:
    valid: bool
    bundle_dir: Path
    job_id: str | None
    schema_version: int | None
    manifest_origin: str | None
    quality_status: str
    errors: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "valid": self.valid,
            "bundle_dir": str(self.bundle_dir),
            "job_id": self.job_id,
            "schema_version": self.schema_version,
            "manifest_origin": self.manifest_origin,
            "quality_status": self.quality_status,
            "errors": list(self.errors),
        }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"._tmp_{path.name}_{uuid.uuid4().hex}.json"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def validate_safe_bundle_relative_path(
    rel_path: str,
    bundle_dir: Path,
    *,
    required_prefix: str | None = None,
) -> Path:
    """Ensure ``rel_path`` is a clean POSIX relative path inside ``bundle_dir`` with no reparse points."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise EvidenceIntegrityError("invalid_relative_path", f"Empty relative path: {rel_path!r}")
    if "\\" in rel_path or rel_path.startswith("/") or ":" in rel_path or "\x00" in rel_path:
        raise EvidenceIntegrityError(
            "unsafe_relative_path",
            f"Path must be a clean relative POSIX path inside evidence bundle: {rel_path!r}",
        )
    parts = rel_path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise EvidenceIntegrityError(
            "path_traversal_detected",
            f"Traversal or empty segment forbidden in evidence bundle path: {rel_path!r}",
        )
    if required_prefix is not None and parts[0] != required_prefix:
        raise EvidenceIntegrityError(
            "unexpected_path_prefix",
            f"Expected path under '{required_prefix}/', got {rel_path!r}",
        )

    cur = bundle_dir
    for seg in parts:
        cur = cur / seg
        if cur.exists() and is_reparse_point(cur):
            raise EvidenceIntegrityError(
                "reparse_point_detected",
                f"Symlink / NTFS junction detected inside evidence bundle: {cur}",
            )

    resolved_bundle = bundle_dir.resolve()
    resolved_target = Path(os.path.abspath(cur)).resolve()
    if not resolved_target.is_relative_to(resolved_bundle):
        raise EvidenceIntegrityError(
            "path_escapes_bundle",
            f"Resolved path escapes evidence bundle root: {rel_path!r}",
        )
    return cur


def _load_json_checked(path: Path, label: str) -> dict[str, object]:
    if not path.is_file() or is_reparse_point(path):
        raise EvidenceIntegrityError("missing_evidence_file", f"Missing or unsafe {label}: {path.name}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceIntegrityError("corrupt_json", f"Failed to parse {label} ({path.name}): {exc}") from exc
    if not isinstance(data, dict):
        raise EvidenceIntegrityError("invalid_json_root", f"{label} root must be a JSON object.")
    return data


def _validate_core_structures_and_references(
    bundle_dir: Path,
) -> tuple[dict[str, dict[str, object]], list[str]]:
    """Validate structure, timestamps, cross-references, and frame files of core bundle files.

    Returns ``(loaded_jsons, referenced_frame_rel_paths)`` or raises ``EvidenceIntegrityError``.
    """
    if not bundle_dir.is_dir() or is_reparse_point(bundle_dir):
        raise EvidenceIntegrityError("invalid_bundle_dir", f"Bundle directory missing or unsafe: {bundle_dir}")

    for fname in CORE_EVIDENCE_FILES:
        fpath = validate_safe_bundle_relative_path(fname, bundle_dir)
        if not fpath.is_file():
            raise EvidenceIntegrityError("missing_evidence_file", f"Required evidence file missing: {fname}")

    meta = _load_json_checked(bundle_dir / "metadata.json", "metadata.json")
    tr = _load_json_checked(bundle_dir / "transcript.json", "transcript.json")
    tl = _load_json_checked(bundle_dir / "timeline.json", "timeline.json")
    qr = _load_json_checked(bundle_dir / "quality_report.json", "quality_report.json")
    pr = _load_json_checked(bundle_dir / "processing_report.json", "processing_report.json")

    # 1. metadata.json structure
    src_sha = meta.get("sha256")
    if not isinstance(src_sha, str) or not _HEX64_RE.match(src_sha):
        raise EvidenceIntegrityError("invalid_metadata", "metadata.json missing valid 64-hex sha256.")
    dur_s = meta.get("duration_s")
    if not isinstance(dur_s, (int, float)) or float(dur_s) <= 0:
        raise EvidenceIntegrityError("invalid_metadata", f"metadata.json invalid duration_s: {dur_s!r}")
    width, height = meta.get("width"), meta.get("height")
    if not isinstance(width, int) or not isinstance(height, int) or width <= 0 or height <= 0:
        raise EvidenceIntegrityError("invalid_metadata", f"metadata.json invalid dimensions: {width}x{height}")
    if not isinstance(meta.get("has_video"), bool) or not isinstance(meta.get("has_audio"), bool):
        raise EvidenceIntegrityError("invalid_metadata", "metadata.json missing boolean has_video/has_audio.")

    duration_ms_ceiling = int(round(float(dur_s) * 1000)) + TIMESTAMP_DURATION_SLACK_MS

    # 2. processing_report.json & quality_report.json consistency
    pr_job_id = pr.get("job_id")
    qr_job_id = qr.get("job_id")
    if not isinstance(pr_job_id, str) or not pr_job_id.strip():
        raise EvidenceIntegrityError("invalid_processing_report", "processing_report.json missing job_id.")
    if pr.get("status") != "completed":
        raise EvidenceIntegrityError(
            "bundle_not_completed",
            f"processing_report.json status is {pr.get('status')!r}, expected 'completed'.",
        )
    if qr_job_id != pr_job_id:
        raise EvidenceIntegrityError(
            "job_id_mismatch",
            f"quality_report.job_id ({qr_job_id!r}) != processing_report.job_id ({pr_job_id!r}).",
        )
    if qr.get("overall_status") not in ("pass", "warning", "fail"):
        raise EvidenceIntegrityError(
            "invalid_quality_report",
            f"Invalid quality_report.overall_status: {qr.get('overall_status')!r}",
        )
    if qr.get("eligible_for_vault") is not False or qr.get("vault_write_performed") is not False:
        raise EvidenceIntegrityError(
            "unsafe_vault_flags",
            "Raw evidence bundle cannot assert eligible_for_vault=true or vault_write_performed=true.",
        )

    # 3. transcript.json structure & subtitle timestamp bounds
    segments = tr.get("segments")
    if not isinstance(segments, list):
        raise EvidenceIntegrityError("invalid_transcript", "transcript.json 'segments' must be a list.")
    if tr.get("segment_count") != len(segments):
        raise EvidenceIntegrityError(
            "transcript_count_mismatch",
            f"transcript.segment_count ({tr.get('segment_count')}) != len(segments) ({len(segments)}).",
        )
    if tr.get("quality_status") not in ("pass", "warning", "fail"):
        raise EvidenceIntegrityError("invalid_transcript", "transcript.json invalid quality_status.")
    if not isinstance(tr.get("language"), str) or not isinstance(tr.get("transcript_source"), str):
        raise EvidenceIntegrityError("invalid_transcript", "transcript.json missing language or transcript_source.")

    prev_start_ms = -1
    for idx, seg in enumerate(segments):
        if not isinstance(seg, dict):
            raise EvidenceIntegrityError("invalid_transcript_segment", f"Segment #{idx} is not an object.")
        st = seg.get("start_ms")
        en = seg.get("end_ms")
        txt = seg.get("text")
        if not isinstance(st, int) or not isinstance(en, int) or isinstance(st, bool) or isinstance(en, bool):
            raise EvidenceIntegrityError("invalid_timestamp_type", f"Segment #{idx} timestamps must be integers.")
        if st < 0 or en < st:
            raise EvidenceIntegrityError(
                "timestamp_out_of_range",
                f"Segment #{idx} has negative or inverted timestamps ({st}..{en} ms).",
            )
        if en > duration_ms_ceiling:
            raise EvidenceIntegrityError(
                "timestamp_exceeds_duration",
                f"Segment #{idx} end_ms ({en}) exceeds media duration ceiling ({duration_ms_ceiling} ms).",
            )
        # Only enforce monotonic start_ms when transcript quality was not already flagged 'fail' for ordering
        if tr.get("quality_status") != "fail" and st < prev_start_ms:
            raise EvidenceIntegrityError(
                "non_monotonic_timestamps",
                f"Segment #{idx} start_ms ({st}) regresses before previous segment ({prev_start_ms}).",
            )
        prev_start_ms = st
        if not isinstance(txt, str) or not txt.strip():
            raise EvidenceIntegrityError("empty_segment_text", f"Segment #{idx} has empty text.")

    # 4. timeline.json structure, frame paths & transcript segment index references
    tl_dur_ms = tl.get("duration_ms")
    shots = tl.get("shots")
    if not isinstance(tl_dur_ms, int) or tl_dur_ms < 0:
        raise EvidenceIntegrityError("invalid_timeline", "timeline.json missing valid integer duration_ms.")
    if abs(tl_dur_ms - int(round(float(dur_s) * 1000))) > 1000:
        raise EvidenceIntegrityError(
            "duration_mismatch",
            f"timeline.duration_ms ({tl_dur_ms}) disagrees with metadata.duration_s ({dur_s}).",
        )
    if not isinstance(shots, list) or tl.get("shot_count") != len(shots):
        raise EvidenceIntegrityError("invalid_timeline", "timeline.json shot_count != len(shots).")
    if tl.get("transcript_segment_count") != len(segments):
        raise EvidenceIntegrityError(
            "timeline_transcript_mismatch",
            f"timeline.transcript_segment_count ({tl.get('transcript_segment_count')}) != {len(segments)}.",
        )
    if qr.get("keyframes_extracted") != len(shots):
        raise EvidenceIntegrityError(
            "keyframe_count_mismatch",
            f"quality_report.keyframes_extracted ({qr.get('keyframes_extracted')}) != len(shots) ({len(shots)}).",
        )

    referenced_frames: list[str] = []
    seen_frame_set: set[str] = set()
    prev_shot_ts = -1
    for s_idx, shot in enumerate(shots):
        if not isinstance(shot, dict):
            raise EvidenceIntegrityError("invalid_shot", f"Timeline shot #{s_idx} is not an object.")
        ts_ms = shot.get("timestamp_ms")
        end_ts_ms = shot.get("end_timestamp_ms")
        if not isinstance(ts_ms, int) or not isinstance(end_ts_ms, int):
            raise EvidenceIntegrityError("invalid_shot_timestamp", f"Shot #{s_idx} timestamps must be integers.")
        if ts_ms < 0 or end_ts_ms < ts_ms or ts_ms > duration_ms_ceiling or end_ts_ms > duration_ms_ceiling:
            raise EvidenceIntegrityError(
                "shot_timestamp_out_of_range",
                f"Shot #{s_idx} window [{ts_ms}, {end_ts_ms}] out of valid duration ceiling {duration_ms_ceiling}.",
            )
        if ts_ms < prev_shot_ts:
            raise EvidenceIntegrityError("non_monotonic_shots", f"Shot #{s_idx} timestamp regresses.")
        prev_shot_ts = ts_ms

        rel_fp = shot.get("frame_path")
        if not isinstance(rel_fp, str):
            raise EvidenceIntegrityError("invalid_frame_path", f"Shot #{s_idx} missing string frame_path.")
        frame_full = validate_safe_bundle_relative_path(rel_fp, bundle_dir, required_prefix="frames")
        if not frame_full.is_file() or frame_full.stat().st_size <= 0:
            raise EvidenceIntegrityError("missing_frame_file", f"Keyframe file missing or empty: {rel_fp}")
        if rel_fp not in seen_frame_set:
            seen_frame_set.add(rel_fp)
            referenced_frames.append(rel_fp)

        seg_refs = shot.get("speech_segment_indices")
        if not isinstance(seg_refs, list):
            raise EvidenceIntegrityError("invalid_segment_refs", f"Shot #{s_idx} missing speech_segment_indices list.")
        last_ref = -1
        for ref_i in seg_refs:
            if not isinstance(ref_i, int) or isinstance(ref_i, bool) or ref_i < 0 or ref_i >= len(segments):
                raise EvidenceIntegrityError(
                    "dangling_segment_reference",
                    f"Shot #{s_idx} references out-of-bounds transcript segment index {ref_i!r} (count={len(segments)}).",
                )
            if ref_i <= last_ref:
                raise EvidenceIntegrityError(
                    "unordered_segment_reference",
                    f"Shot #{s_idx} has duplicate or unordered segment reference {ref_i}.",
                )
            last_ref = ref_i

    return (
        {
            "metadata": meta,
            "transcript": tr,
            "timeline": tl,
            "quality_report": qr,
            "processing_report": pr,
        },
        referenced_frames,
    )


def write_bundle_manifest(
    bundle_dir: Path,
    *,
    job_id: str,
    source_sha256: str,
    processing_config_hash: str,
    external_subtitle_sha256: str | None = None,
    manifest_origin: str = "generated_at_capture",
    digest_origin: str = "original_capture",
    original_created_at: str | None = None,
    migrated_at: str | None = None,
    migration_note: str | None = None,
) -> dict[str, object]:
    """Build and atomically write ``manifest.json`` after verifying core bundle structure."""
    loaded, referenced_frames = _validate_core_structures_and_references(bundle_dir)
    meta_sha = str(loaded["metadata"]["sha256"])
    if meta_sha != source_sha256:
        raise EvidenceIntegrityError(
            "source_sha_mismatch",
            f"Manifest source_sha256 ({source_sha256}) != metadata.sha256 ({meta_sha}).",
        )
    if str(loaded["processing_report"]["job_id"]) != job_id:
        raise EvidenceIntegrityError(
            "job_id_mismatch",
            f"Manifest job_id ({job_id}) != processing_report.job_id.",
        )

    # Also include any additional JPEGs in frames/ in deterministic order
    frames_dir = bundle_dir / "frames"
    all_frame_rels = sorted(
        {
            *referenced_frames,
            *(
                f"frames/{p.name}"
                for p in (frames_dir.iterdir() if frames_dir.is_dir() else ())
                if p.is_file() and not p.name.startswith(".")
            ),
        }
    )

    ordered_rels = [*CORE_EVIDENCE_FILES, *all_frame_rels]
    file_entries: list[dict[str, object]] = []
    for rel in ordered_rels:
        full_p = validate_safe_bundle_relative_path(rel, bundle_dir)
        st = full_p.stat()
        file_entries.append(
            {
                "rel_path": rel,
                "size_bytes": st.st_size,
                "sha256": compute_sha256(full_p),
                "digest_origin": digest_origin,
            }
        )

    now_iso = _utc_now_iso()
    is_migrated = manifest_origin == "migrated_from_s1_legacy"
    manifest: dict[str, object] = {
        "schema_version": EVIDENCE_BUNDLE_SCHEMA_VERSION,
        "engine_version": PIPELINE_ENGINE_VERSION,
        "manifest_origin": manifest_origin,
        "historical_original_digests_available": not is_migrated,
        "job_id": job_id,
        "source_sha256": source_sha256,
        "external_subtitle_sha256": external_subtitle_sha256,
        "processing_config_hash": processing_config_hash,
        "created_at": original_created_at or now_iso,
        "migrated_at": migrated_at if is_migrated else None,
        "migration_note": migration_note,
        "file_count": len(file_entries),
        "files": file_entries,
    }
    _write_json_atomic(bundle_dir / "manifest.json", manifest)
    return manifest


def migrate_legacy_s1_evidence_bundle(bundle_dir: Path) -> dict[str, object]:
    """Safely migrate a legacy S1 evidence bundle (without ``manifest.json``) to S2 schema v2.

    Guarantees:
    - Does NOT alter ``metadata.json``, ``transcript.json``, ``transcript.srt``, ``timeline.json``,
      ``quality_report.json``, ``processing_report.json``, or ``frames/*.jpg``.
    - Refuses to overwrite an existing ``manifest.json``.
    - Explicitly marks ``manifest_origin = "migrated_from_s1_legacy"``,
      ``historical_original_digests_available = false``, and ``digest_origin = "computed_at_s2_migration"``
      so migration-time hashes are NEVER misrepresented as original capture-time fingerprints.
    """
    manifest_path = bundle_dir / "manifest.json"
    if manifest_path.exists():
        raise FileExistsError(f"manifest.json already exists at {manifest_path}; migration refused.")

    loaded, _ = _validate_core_structures_and_references(bundle_dir)
    job_id = str(loaded["processing_report"]["job_id"])
    source_sha = str(loaded["metadata"]["sha256"])
    legacy_dedup = str(loaded["processing_report"].get("dedup_key") or "s1_legacy_unknown")
    orig_ts = str(
        loaded["quality_report"].get("generated_at")
        or loaded["processing_report"].get("started_at")
        or "unknown"
    )
    migrated_ts = _utc_now_iso()

    return write_bundle_manifest(
        bundle_dir,
        job_id=job_id,
        source_sha256=source_sha,
        processing_config_hash=f"s1_legacy:{legacy_dedup}",
        external_subtitle_sha256=None,
        manifest_origin="migrated_from_s1_legacy",
        digest_origin="computed_at_s2_migration",
        original_created_at=orig_ts,
        migrated_at=migrated_ts,
        migration_note=(
            "Migrated from legacy S1 evidence bundle lacking capture-time manifest.json. "
            "File SHA-256 digests were computed during S2 migration from existing on-disk files "
            "and must NOT be treated as original S1 generation-time cryptographic proofs."
        ),
    )


def verify_evidence_bundle_integrity(
    bundle_dir: Path,
    *,
    require_manifest: bool = True,
    expected_source_sha256: str | None = None,
) -> BundleValidationReport:
    """Strictly verify all structural, timestamp, path-boundary, and cryptographic manifest invariants."""
    try:
        loaded, referenced_frames = _validate_core_structures_and_references(bundle_dir)
        job_id = str(loaded["processing_report"]["job_id"])
        meta_sha = str(loaded["metadata"]["sha256"])
        q_status = str(loaded["quality_report"]["overall_status"])

        if expected_source_sha256 is not None and meta_sha != expected_source_sha256:
            raise EvidenceIntegrityError(
                "source_mismatch",
                f"Bundle metadata.sha256 ({meta_sha}) != expected source SHA-256 ({expected_source_sha256}).",
            )

        manifest_path = bundle_dir / "manifest.json"
        if not manifest_path.exists():
            if require_manifest:
                raise EvidenceIntegrityError(
                    "missing_manifest",
                    f"manifest.json is missing in {bundle_dir} (run legacy S1 migration explicitly if applicable).",
                )
            return BundleValidationReport(
                valid=True,
                bundle_dir=bundle_dir,
                job_id=job_id,
                schema_version=1,
                manifest_origin="legacy_s1_unmigrated",
                quality_status=q_status,
                errors=(),
            )

        manifest = _load_json_checked(manifest_path, "manifest.json")
        schema_ver = manifest.get("schema_version")
        if schema_ver != EVIDENCE_BUNDLE_SCHEMA_VERSION:
            raise EvidenceIntegrityError(
                "unsupported_manifest_schema",
                f"Unsupported manifest schema_version: {schema_ver!r}",
            )
        m_origin = manifest.get("manifest_origin")
        if m_origin not in ("generated_at_capture", "migrated_from_s1_legacy"):
            raise EvidenceIntegrityError("invalid_manifest_origin", f"Invalid manifest_origin: {m_origin!r}")
        if m_origin == "migrated_from_s1_legacy" and manifest.get("historical_original_digests_available") is not False:
            raise EvidenceIntegrityError(
                "dishonest_migration_metadata",
                "Migrated S1 manifest must set historical_original_digests_available=false.",
            )

        if manifest.get("job_id") != job_id:
            raise EvidenceIntegrityError(
                "manifest_job_id_mismatch",
                f"manifest.job_id ({manifest.get('job_id')!r}) != bundle job_id ({job_id!r}).",
            )
        if manifest.get("source_sha256") != meta_sha:
            raise EvidenceIntegrityError(
                "manifest_source_sha_mismatch",
                f"manifest.source_sha256 ({manifest.get('source_sha256')!r}) != metadata.sha256 ({meta_sha!r}).",
            )
        cfg_hash = manifest.get("processing_config_hash")
        if not isinstance(cfg_hash, str) or not cfg_hash.strip():
            raise EvidenceIntegrityError("invalid_manifest", "manifest.json missing processing_config_hash.")

        files_list = manifest.get("files")
        if not isinstance(files_list, list) or not files_list:
            raise EvidenceIntegrityError("invalid_manifest_files", "manifest.json 'files' must be a non-empty list.")

        manifest_map: dict[str, dict[str, object]] = {}
        for entry in files_list:
            if not isinstance(entry, dict):
                raise EvidenceIntegrityError("invalid_manifest_entry", "Manifest file entry is not an object.")
            rel = entry.get("rel_path")
            sz = entry.get("size_bytes")
            dig = entry.get("sha256")
            d_orig = entry.get("digest_origin")
            if not isinstance(rel, str) or rel in manifest_map:
                raise EvidenceIntegrityError("duplicate_or_bad_manifest_path", f"Invalid/duplicate rel_path: {rel!r}")
            if not isinstance(sz, int) or sz < 0:
                raise EvidenceIntegrityError("invalid_manifest_size", f"Invalid size_bytes for {rel}")
            if not isinstance(dig, str) or not _HEX64_RE.match(dig):
                raise EvidenceIntegrityError("invalid_manifest_sha256", f"Invalid sha256 for {rel}")
            if m_origin == "migrated_from_s1_legacy" and d_orig != "computed_at_s2_migration":
                raise EvidenceIntegrityError(
                    "dishonest_digest_origin",
                    f"Migrated manifest entry {rel} must declare digest_origin='computed_at_s2_migration'.",
                )
            full_f = validate_safe_bundle_relative_path(rel, bundle_dir)
            if not full_f.is_file():
                raise EvidenceIntegrityError("missing_manifested_file", f"Manifested file missing on disk: {rel}")
            actual_sz = full_f.stat().st_size
            if actual_sz != sz:
                raise EvidenceIntegrityError(
                    "file_size_tampered",
                    f"File size mismatch for {rel}: disk={actual_sz}, manifest={sz}.",
                )
            actual_sha = compute_sha256(full_f)
            if actual_sha != dig:
                raise EvidenceIntegrityError(
                    "file_hash_tampered",
                    f"SHA-256 mismatch (tampering/corruption detected) for {rel}: disk={actual_sha}, manifest={dig}.",
                )
            manifest_map[rel] = entry

        # Verify every core file and every timeline-referenced keyframe is covered by manifest.json
        for req_rel in (*CORE_EVIDENCE_FILES, *referenced_frames):
            if req_rel not in manifest_map:
                raise EvidenceIntegrityError(
                    "untracked_required_evidence",
                    f"Required evidence file '{req_rel}' is missing from manifest.json.",
                )

        # Also detect unmanifested extra files dropped into frames/
        frames_dir = bundle_dir / "frames"
        if frames_dir.is_dir():
            for extra_f in frames_dir.iterdir():
                if extra_f.name.startswith("."):
                    continue
                rel_extra = f"frames/{extra_f.name}"
                if rel_extra not in manifest_map:
                    raise EvidenceIntegrityError(
                        "unmanifested_frame_injected",
                        f"Unmanifested file found inside frames/: {rel_extra}",
                    )

        return BundleValidationReport(
            valid=True,
            bundle_dir=bundle_dir,
            job_id=job_id,
            schema_version=int(schema_ver),
            manifest_origin=str(m_origin),
            quality_status=q_status,
            errors=(),
        )
    except EvidenceIntegrityError as exc:
        return BundleValidationReport(
            valid=False,
            bundle_dir=bundle_dir,
            job_id=None,
            schema_version=None,
            manifest_origin=None,
            quality_status="fail",
            errors=(f"[{exc.code}] {exc.detail}",),
        )
