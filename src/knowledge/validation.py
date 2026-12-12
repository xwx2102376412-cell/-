"""12-point deterministic S2 knowledge draft quality & security auditor (Task M).

Audits a rendered ``review/<job_id>/`` draft package against its source ``workspace/jobs/<job_id>/``
evidence bundle and the configured ``vault_path`` snapshot:
1. JSON Schema / Pydantic model validity (``knowledge_bundle.json``).
2. Mandatory fields & non-empty section completeness across all entities and required files.
3. Timestamp bounds validity (all EvidenceRef & Chapter timestamps within ``[0, duration_ms + slack]``).
4. Evidence reference existence (segment IDs exist in ``normalized_transcript.json``, shots exist in ``timeline.json``).
5. Screenshot asset existence & SHA-256 match against source ``frames/*.jpg``.
6. Raw evidence immutability (``manifest.json`` & ``transcript.json`` SHA-256 unchanged).
7. Unverified conclusion & unverified ``platform_rule`` warning labeling in rendered Markdown.
8. Sensitive credential & unisolated prompt-injection leak scan across all rendered Markdown & JSON.
9. Output path boundary & reparse-point safety inside ``review/<job_id>/``.
10. Global knowledge ID uniqueness across ``knowledge_bundle.json`` and Markdown YAML frontmatter.
11. Markdown relative image links & Obsidian wikilinks target validity (zero absolute machine paths).
12. Formal Obsidian Vault zero-modification invariant.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from pydantic import ValidationError

from ..evidence_integrity import (
    TIMESTAMP_DURATION_SLACK_MS,
    compute_sha256,
    verify_evidence_bundle_integrity,
)
from ..paths import is_reparse_point
from .evidence import _CREDENTIAL_REDACTION_PATTERNS, _PROMPT_INJECTION_PATTERNS
from .schema import (
    ContentType,
    EvidenceStatus,
    KnowledgeBundle,
    ReviewCheckRecord,
    ReviewResult,
    make_stable_id,
)

REQUIRED_ROOT_DRAFT_FILES: tuple[str, ...] = (
    "00_知识包索引.md",
    "01_课程概览.md",
    "02_核心知识笔记.md",
    "06_独立判断.md",
    "07_行动方案.md",
    "08_知识测评.md",
    "09_待验证问题.md",
    "knowledge_bundle.json",
    "normalized_transcript.json",
    "correction_log.json",
    "evidence_map.json",
)

_MD_IMAGE_LINK_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_MD_STD_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
_ABS_MACHINE_PATH_RE = re.compile(r"(?:(?<![A-Za-z0-9_])[A-Za-z]:[\\/]|file:///)", re.I)


def snapshot_directory_state(root: Path) -> dict[str, tuple[int, int]]:
    """Lightweight ``{rel_posix: (size_bytes, mtime_ns)}`` snapshot for Vault zero-write verification."""
    if not root.exists():
        return {}
    snap: dict[str, tuple[int, int]] = {}
    for item in sorted(root.rglob("*")):
        rel = item.relative_to(root).as_posix()
        st = item.lstat()
        snap[rel] = (st.st_size, st.st_mtime_ns)
    return snap


def _parse_yaml_frontmatter(md_text: str) -> dict[str, object] | None:
    if not md_text.startswith("---\n"):
        return None
    end_idx = md_text.find("\n---\n", 4)
    if end_idx < 0:
        return None
    block = md_text[4:end_idx]
    parsed: dict[str, object] = {}
    current_list_key: str | None = None
    for raw_ln in block.splitlines():
        if not raw_ln.strip():
            continue
        if raw_ln.startswith("  - ") and current_list_key is not None:
            val = raw_ln[4:].strip().strip('"')
            lst = parsed.setdefault(current_list_key, [])
            if isinstance(lst, list):
                lst.append(val)
            continue
        current_list_key = None
        if ":" not in raw_ln:
            return None
        k, _, v = raw_ln.partition(":")
        key = k.strip()
        val_s = v.strip()
        if not key:
            return None
        if val_s == "":
            parsed[key] = []
            current_list_key = key
        else:
            if val_s.startswith('"') and val_s.endswith('"') and len(val_s) >= 2:
                val_s = val_s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            parsed[key] = val_s
    return parsed


def audit_rendered_draft_package(
    *,
    job_id: str,
    evidence_bundle_dir: Path,
    review_job_dir: Path,
    raw_transcript_sha256_before: str,
    vault_snapshot_before: dict[str, tuple[int, int]],
    vault_path: Path,
) -> ReviewResult:
    """Execute all 12 deterministic Task M quality gates and return ``ReviewResult``."""
    checks: list[ReviewCheckRecord] = []
    violations: list[str] = []
    warnings: list[str] = []

    def _record(name: str, ok: bool, detail: str) -> None:
        checks.append(ReviewCheckRecord(check_name=name, passed=ok, details=detail))
        if not ok:
            violations.append(f"[{name}] {detail}")

    # Gate 9: Path boundary & reparse-point safety inside review/<job_id>/
    boundary_errors: list[str] = []
    resolved_review = review_job_dir.resolve()
    if not review_job_dir.is_dir() or is_reparse_point(review_job_dir):
        boundary_errors.append(f"review_job_dir missing or reparse point: {review_job_dir}")
    else:
        for item in review_job_dir.rglob("*"):
            if is_reparse_point(item):
                boundary_errors.append(f"Reparse point inside review package: {item}")
            elif not item.resolve().is_relative_to(resolved_review):
                boundary_errors.append(f"Path escaped review_job_dir: {item}")
    _record(
        "path_boundary_safety",
        len(boundary_errors) == 0,
        "All output files strictly confined inside review/<job_id>/ with zero reparse points."
        if not boundary_errors
        else "; ".join(boundary_errors),
    )

    # Gate 2a: Required files presence
    missing_files = [f for f in REQUIRED_ROOT_DRAFT_FILES if not (review_job_dir / f).is_file()]
    atomic_md_files = sorted((review_job_dir / "03_原子知识").glob("*.md")) if (review_job_dir / "03_原子知识").is_dir() else []
    if not atomic_md_files:
        missing_files.append("03_原子知识/*.md")

    # Gate 1 & 2b: JSON Schema / Pydantic validation
    bundle: KnowledgeBundle | None = None
    schema_err = ""
    kb_path = review_job_dir / "knowledge_bundle.json"
    if kb_path.is_file():
        try:
            bundle = KnowledgeBundle.model_validate_json(kb_path.read_text(encoding="utf-8"))
        except (OSError, ValidationError, ValueError) as exc:
            schema_err = str(exc)[:400]
    else:
        schema_err = "knowledge_bundle.json missing"

    _record(
        "json_schema_validity",
        bundle is not None and not schema_err,
        "knowledge_bundle.json passed strict Pydantic v2 schema & cross-entity validation."
        if bundle is not None
        else f"Schema validation failed: {schema_err}",
    )
    _record(
        "required_fields_completeness",
        len(missing_files) == 0 and bundle is not None,
        "All 11 mandatory root files and atomic notes exist with complete required fields."
        if (not missing_files and bundle is not None)
        else f"Missing or incomplete deliverables: {missing_files}",
    )

    # Gate 6: Raw evidence bundle & transcript.json immutability
    ev_report = verify_evidence_bundle_integrity(evidence_bundle_dir, require_manifest=True)
    raw_tx_path = evidence_bundle_dir / "transcript.json"
    raw_tx_sha_now = compute_sha256(raw_tx_path) if raw_tx_path.is_file() else ""
    raw_intact = ev_report.valid and (raw_tx_sha_now == raw_transcript_sha256_before)
    _record(
        "raw_evidence_unmodified",
        raw_intact,
        f"Source evidence bundle manifest valid and raw transcript.json SHA-256 unchanged ({raw_tx_sha_now[:16]}...)."
        if raw_intact
        else f"Raw evidence modified or invalid: manifest_valid={ev_report.valid}, errors={ev_report.errors}",
    )

    # Load normalized_transcript & timeline for Gates 3, 4, 5
    norm_tx_path = review_job_dir / "normalized_transcript.json"
    tl_path = evidence_bundle_dir / "timeline.json"
    norm_segs: list[dict[str, object]] = []
    tl_shots: list[dict[str, object]] = []
    if norm_tx_path.is_file():
        norm_segs = json.loads(norm_tx_path.read_text(encoding="utf-8")).get("segments") or []
    if tl_path.is_file():
        tl_shots = json.loads(tl_path.read_text(encoding="utf-8")).get("shots") or []

    # Gate 3: Timestamp bounds validity
    ts_errors: list[str] = []
    if bundle is not None:
        max_ms = bundle.source.duration_ms + TIMESTAMP_DURATION_SLACK_MS
        for ev in bundle.evidence_refs:
            if ev.start_ms < 0 or ev.end_ms < ev.start_ms or ev.end_ms > max_ms:
                ts_errors.append(f"EvidenceRef {ev.evidence_id} out of range [{ev.start_ms}, {ev.end_ms}] > {max_ms}")
        for ch in bundle.chapters:
            if ch.start_ms < 0 or ch.end_ms < ch.start_ms or ch.end_ms > max_ms:
                ts_errors.append(f"Chapter {ch.chapter_id} out of range [{ch.start_ms}, {ch.end_ms}] > {max_ms}")
    else:
        ts_errors.append("Bundle unavailable for timestamp audit.")
    _record(
        "timestamp_validity",
        len(ts_errors) == 0,
        "All EvidenceRef and Chapter timestamps lie strictly within source media duration."
        if not ts_errors
        else "; ".join(ts_errors[:5]),
    )

    # Gate 4: Evidence reference existence
    ref_errors: list[str] = []
    if bundle is not None:
        for ev in bundle.evidence_refs:
            for sid in ev.segment_ids:
                if sid < 0 or sid >= len(norm_segs):
                    ref_errors.append(f"{ev.evidence_id} bad segment_id={sid}")
            if ev.shot_index is not None and (ev.shot_index < 0 or ev.shot_index >= len(tl_shots)):
                ref_errors.append(f"{ev.evidence_id} bad shot_index={ev.shot_index}")
    else:
        ref_errors.append("Bundle unavailable for evidence ref audit.")
    _record(
        "evidence_reference_existence",
        len(ref_errors) == 0,
        f"All {len(bundle.evidence_refs) if bundle else 0} EvidenceRefs resolve to real transcript segments and shots."
        if not ref_errors
        else "; ".join(ref_errors[:5]),
    )

    # Gate 5: Staged screenshot existence & hash match
    shot_errors: list[str] = []
    ev_map_path = review_job_dir / "evidence_map.json"
    if ev_map_path.is_file():
        ev_map_data = json.loads(ev_map_path.read_text(encoding="utf-8"))
        for asset_item in ev_map_data.get("staged_assets") or []:
            a_rel = str(asset_item.get("asset_rel_path") or "")
            b_rel = str(asset_item.get("bundle_frame_path") or "")
            a_full = review_job_dir / Path(a_rel)
            b_full = evidence_bundle_dir / Path(b_rel)
            if not a_full.is_file() or a_full.stat().st_size <= 0:
                shot_errors.append(f"Missing staged asset: {a_rel}")
            elif not b_full.is_file() or compute_sha256(a_full) != compute_sha256(b_full):
                shot_errors.append(f"Staged asset hash mismatch vs evidence bundle: {a_rel}")
    else:
        shot_errors.append("evidence_map.json missing")
    _record(
        "screenshot_asset_existence",
        len(shot_errors) == 0,
        "All referenced keyframe screenshots exist in review/<job_id>/assets/ and match bundle hashes."
        if not shot_errors
        else "; ".join(shot_errors[:5]),
    )

    # Inspect all Markdown files for Gates 7, 8, 10, 11
    all_md_files = sorted(review_job_dir.rglob("*.md"))
    all_json_files = [p for p in sorted(review_job_dir.glob("*.json")) if p.name != "review_report.json"]

    fm_errors: list[str] = []
    fm_ids: list[str] = []
    link_errors: list[str] = []
    leak_errors: list[str] = []
    unverified_label_errors: list[str] = []

    known_md_stems = {p.stem for p in all_md_files}
    known_md_rel_no_ext = {p.relative_to(review_job_dir).with_suffix("").as_posix() for p in all_md_files}

    for md_p in all_md_files:
        rel_md = md_p.relative_to(review_job_dir).as_posix()
        txt = md_p.read_text(encoding="utf-8")

        # YAML frontmatter & review_status == pending
        fm = _parse_yaml_frontmatter(txt)
        if fm is None:
            fm_errors.append(f"Invalid or missing YAML frontmatter in {rel_md}")
        else:
            for req_k in ("knowledge_id", "title", "domain", "tags", "review_status", "evidence_status"):
                if req_k not in fm:
                    fm_errors.append(f"Missing YAML key '{req_k}' in {rel_md}")
            if fm.get("review_status") != "pending":
                fm_errors.append(f"{rel_md} has review_status={fm.get('review_status')!r} (MUST be 'pending' in S2)")
            kid = str(fm.get("knowledge_id") or "")
            if kid:
                fm_ids.append(kid)

        # Absolute machine path leak check & relative image/link resolution
        if _ABS_MACHINE_PATH_RE.search(txt):
            link_errors.append(f"Non-portable machine absolute path detected in {rel_md}")

        for img_target in _MD_IMAGE_LINK_RE.findall(txt):
            clean_t = img_target.strip().split(" ")[0]
            resolved_img = Path(os.path.normpath(md_p.parent / clean_t))
            if not resolved_img.is_file() or not resolved_img.resolve().is_relative_to(resolved_review):
                link_errors.append(f"Broken or escaping image link '{clean_t}' in {rel_md}")

        for std_target in _MD_STD_LINK_RE.findall(txt):
            clean_s = std_target.strip()
            if clean_s.startswith(("http://", "https://", "#")):
                continue
            resolved_s = Path(os.path.normpath(md_p.parent / clean_s))
            if not resolved_s.exists() or not resolved_s.resolve().is_relative_to(resolved_review):
                link_errors.append(f"Broken relative link '{clean_s}' in {rel_md}")

        for wiki_target in _WIKILINK_RE.findall(txt):
            wt = wiki_target.strip()
            if wt not in known_md_stems and wt not in known_md_rel_no_ext:
                link_errors.append(f"Unresolved Obsidian wikilink [[{wt}]] in {rel_md}")

        # Sensitive credentials & un-defanged prompt injection scan
        for c_label, c_pat in _CREDENTIAL_REDACTION_PATTERNS:
            if c_pat.search(txt):
                leak_errors.append(f"Unredacted credential ({c_label}) in {rel_md}")
        for p_label, p_pat in _PROMPT_INJECTION_PATTERNS:
            for match in p_pat.finditer(txt):
                window_start = max(0, match.start() - 45)
                prefix_ctx = txt[window_start : match.start()]
                if "UNTRUSTED_MEDIA_DIRECTIVE_ISOLATED:" not in prefix_ctx:
                    leak_errors.append(f"Unisolated prompt-injection directive ({p_label}) in {rel_md}")

    for jp in all_json_files:
        jtxt = jp.read_text(encoding="utf-8")
        for c_label, c_pat in _CREDENTIAL_REDACTION_PATTERNS:
            if c_pat.search(jtxt):
                leak_errors.append(f"Unredacted credential ({c_label}) in {jp.name}")

    # Gate 7: Unverified conclusion & platform_rule labeling check
    if bundle is not None:
        core_notes_txt = (review_job_dir / "02_核心知识笔记.md").read_text(encoding="utf-8") if (review_job_dir / "02_核心知识笔记.md").is_file() else ""
        unv_notes_txt = (review_job_dir / "09_待验证问题.md").read_text(encoding="utf-8") if (review_job_dir / "09_待验证问题.md").is_file() else ""
        for cl in bundle.claims:
            if cl.content_type == ContentType.PLATFORM_RULE and cl.evidence_status != EvidenceStatus.EXTERNALLY_VERIFIED:
                if not cl.verification_caveat:
                    unverified_label_errors.append(f"Platform rule {cl.claim_id} missing verification_caveat.")
                if cl.claim_id not in core_notes_txt:
                    unverified_label_errors.append(f"Platform rule {cl.claim_id} missing from 02_核心知识笔记.md.")
            if cl.evidence_status == EvidenceStatus.UNVERIFIED and "unverified" not in core_notes_txt:
                unverified_label_errors.append(f"Unverified claim {cl.claim_id} lacks unverified badge in notes.")
        if any(
            c.content_type == ContentType.PLATFORM_RULE and c.evidence_status != EvidenceStatus.EXTERNALLY_VERIFIED
            for c in bundle.claims
        ) and not bundle.unverified_items:
            warnings.append("Bundle has unverified platform_rule claims; ensure 09_待验证问题.md tracks them.")
        if bundle.unverified_items and len(unv_notes_txt.strip()) < 40:
            unverified_label_errors.append("09_待验证问题.md failed to render unverified_items.")

    _record(
        "unverified_conclusion_labeling",
        len(unverified_label_errors) == 0,
        "All unverified claims, model inferences, and instructor-stated platform rules are explicitly labeled."
        if not unverified_label_errors
        else "; ".join(unverified_label_errors[:5]),
    )

    _record(
        "credential_and_injection_safety",
        len(leak_errors) == 0,
        "Zero unredacted credentials or unisolated prompt-injection strings across all Markdown and JSON outputs."
        if not leak_errors
        else "; ".join(leak_errors[:5]),
    )

    # Gate 10: Duplicate knowledge ID & YAML frontmatter check
    dup_fm_ids = sorted({x for x in fm_ids if fm_ids.count(x) > 1})
    id_ok = (len(fm_errors) == 0) and (len(dup_fm_ids) == 0) and (bundle is not None)
    _record(
        "unique_knowledge_ids_and_yaml",
        id_ok,
        f"All {len(fm_ids)} Markdown frontmatter IDs and bundle entity IDs are valid, unique, and pending."
        if id_ok
        else f"YAML errors={fm_errors[:3]}, duplicate_ids={dup_fm_ids}",
    )

    # Gate 11: Markdown links & portable relative image references
    _record(
        "markdown_links_and_relative_images",
        len(link_errors) == 0,
        "All Obsidian [[wikilinks]] and relative assets/ image embeds resolve cleanly with zero absolute paths."
        if not link_errors
        else "; ".join(link_errors[:5]),
    )

    # Gate 12: Formal Obsidian Vault zero-modification check
    vault_snapshot_after = snapshot_directory_state(vault_path)
    vault_untouched = vault_snapshot_after == vault_snapshot_before
    _record(
        "formal_vault_zero_writes",
        vault_untouched,
        f"Formal Obsidian Vault ({vault_path.name}) is 100% untouched ({len(vault_snapshot_after)} entries unchanged)."
        if vault_untouched
        else "CRITICAL: Formal Obsidian Vault directory state changed during S2 knowledge generation!",
    )

    # Compute entity counts & evidence coverage
    entity_counts: dict[str, int] = {}
    coverage_ratio = 0.0
    unverified_cnt = 0
    if bundle is not None:
        backed_claims = sum(1 for c in bundle.claims if len(c.evidence_ref_ids) > 0)
        coverage_ratio = round(backed_claims / max(1, len(bundle.claims)), 4)
        unverified_cnt = len(bundle.unverified_items) + sum(
            1 for c in bundle.claims if c.evidence_status == EvidenceStatus.UNVERIFIED
        )
        entity_counts = {
            "evidence_refs": len(bundle.evidence_refs),
            "chapters": len(bundle.chapters),
            "claims": len(bundle.claims),
            "atomic_notes": len(bundle.atomic_notes),
            "sops": len(bundle.sops),
            "case_studies": len(bundle.case_studies),
            "independent_judgments": len(bundle.independent_judgments),
            "quiz_items": len(bundle.quiz_items),
            "unverified_items": len(bundle.unverified_items),
            "markdown_files": len(all_md_files),
        }

    gate_passed = len(violations) == 0
    return ReviewResult(
        review_id=make_stable_id("rev", job_id),
        job_id=job_id,
        stage="S2",
        review_status="pending",
        quality_gate_status="pass" if gate_passed else "fail",
        ready_for_s3_migration=gate_passed,
        vault_write_performed=False,
        checks=checks,
        violations=violations,
        warnings=warnings,
        entity_counts=entity_counts,
        evidence_coverage_ratio=coverage_ratio,
        unverified_items_count=unverified_cnt,
    )
