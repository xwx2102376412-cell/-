"""Pydantic v2 data models for Video-to-Obsidian Stage S2 knowledge entities (Tasks B & E).

Defines the 10 mandatory knowledge entities with stable IDs and strict provenance invariants,
plus the orthogonal 2-dimensional evidence classification:
1. ``ContentType``: ``instructor_opinion``, ``platform_rule``, ``practical_method``,
   ``case_observation``, ``model_analysis``, ``action_recommendation``.
2. ``EvidenceStatus``: ``source_supported``, ``model_inferred``, ``unverified``,
   ``externally_verified``.

Key invariants enforced at validation time:
- ``externally_verified`` is REJECTED unless ``external_verification`` supplies a non-empty
  ``source_url``, ``verified_date`` (YYYY-MM-DD), and ``applicability_conditions``.
- ``platform_rule`` items that are not ``externally_verified`` MUST carry an explicit
  ``verification_caveat`` stating that instructor-stated platform rules have not been
  verified as current official platform policy.
- ``model_analysis`` cannot claim ``source_supported`` (must be ``model_inferred``,
  ``unverified``, or ``externally_verified``).
- All S2 drafts enforce ``review_status == "pending"`` (never ``approved`` or ``published``).
"""

from __future__ import annotations

import hashlib
import re
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_HMS_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_STABLE_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{3,63}$")


def make_stable_id(prefix: str, seed_text: str) -> str:
    """Create a deterministic, human-prefixable stable ID (e.g. ``atm_a1b2c3d4e5``)."""
    clean_prefix = re.sub(r"[^a-z0-9]", "", prefix.lower()) or "item"
    digest = hashlib.sha256(seed_text.encode("utf-8")).hexdigest()[:10]
    return f"{clean_prefix}_{digest}"


def format_ms_to_hms(timestamp_ms: int) -> str:
    total_s = max(0, int(timestamp_ms)) // 1000
    hrs, rem = divmod(total_s, 3600)
    mins, secs = divmod(rem, 60)
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


class ContentType(str, Enum):
    """Dimension 1 (Task E): Epistemic content category."""

    INSTRUCTOR_OPINION = "instructor_opinion"
    PLATFORM_RULE = "platform_rule"
    PRACTICAL_METHOD = "practical_method"
    CASE_OBSERVATION = "case_observation"
    MODEL_ANALYSIS = "model_analysis"
    ACTION_RECOMMENDATION = "action_recommendation"


class EvidenceStatus(str, Enum):
    """Dimension 2 (Task E): Evidence verification level."""

    SOURCE_SUPPORTED = "source_supported"
    MODEL_INFERRED = "model_inferred"
    UNVERIFIED = "unverified"
    EXTERNALLY_VERIFIED = "externally_verified"


class ExternalVerificationRecord(BaseModel):
    """Mandatory provenance record whenever ``evidence_status == 'externally_verified'``."""

    model_config = ConfigDict(extra="forbid")

    source_url: str = Field(min_length=8)
    source_name: str = Field(min_length=2)
    verified_date: str = Field(description="Verification date in YYYY-MM-DD format.")
    applicability_conditions: str = Field(min_length=4)

    @field_validator("source_url")
    @classmethod
    def _check_url(cls, val: str) -> str:
        clean = val.strip()
        if not (clean.startswith("https://") or clean.startswith("http://")):
            raise ValueError(f"External verification source_url must be http(s): {val!r}")
        return clean

    @field_validator("verified_date")
    @classmethod
    def _check_date(cls, val: str) -> str:
        clean = val.strip()
        if not _ISO_DATE_RE.match(clean):
            raise ValueError(f"verified_date must match YYYY-MM-DD, got {val!r}")
        return clean


class SourceRecord(BaseModel):
    """Entity 1: Provenance of the analyzed source video & S1/S2 evidence bundle."""

    model_config = ConfigDict(extra="forbid")

    source_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    job_id: str = Field(min_length=4)
    file_name: str = Field(min_length=1)
    source_type: Literal["local_file", "online_url"]
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    duration_s: float = Field(gt=0)
    duration_ms: int = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    language: str = Field(min_length=2)
    domain_id: str = Field(min_length=2)
    transcript_source: str = Field(min_length=2)
    manifest_origin: str = Field(min_length=2)
    processing_mode: Literal[
        "antigravity_cloud_multimodal_authorized",
        "local_deterministic_extractive",
    ]


class EvidenceRef(BaseModel):
    """Entity 2: Fine-grained pointer to normalized transcript segments and/or keyframe assets."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    source_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    timestamp_hms: str = Field(pattern=_HMS_RE.pattern)
    segment_ids: list[int] = Field(default_factory=list)
    shot_index: int | None = Field(default=None, ge=0)
    bundle_frame_path: str | None = None
    asset_rel_path: str | None = None
    speech_excerpt: str = ""
    visual_observation: str = ""
    visual_speech_conflict: str | None = None

    @model_validator(mode="after")
    def _validate_bounds_and_paths(self) -> EvidenceRef:
        if self.end_ms < self.start_ms:
            raise ValueError(f"EvidenceRef {self.evidence_id}: end_ms ({self.end_ms}) < start_ms ({self.start_ms}).")
        if not self.segment_ids and not self.asset_rel_path and not self.bundle_frame_path:
            raise ValueError(
                f"EvidenceRef {self.evidence_id} must reference at least one transcript segment or keyframe."
            )
        for p_label, p_val in (("bundle_frame_path", self.bundle_frame_path), ("asset_rel_path", self.asset_rel_path)):
            if p_val is not None:
                if "\\" in p_val or p_val.startswith("/") or ":" in p_val or ".." in p_val.split("/"):
                    raise ValueError(f"Unsafe non-portable path in {p_label}: {p_val!r}")
        return self


def _enforce_epistemic_rules(
    *,
    entity_label: str,
    content_type: ContentType,
    evidence_status: EvidenceStatus,
    external_verification: ExternalVerificationRecord | None,
    verification_caveat: str | None,
) -> None:
    if evidence_status == EvidenceStatus.EXTERNALLY_VERIFIED and external_verification is None:
        raise ValueError(
            f"{entity_label}: evidence_status='externally_verified' requires a populated ExternalVerificationRecord."
        )
    if evidence_status != EvidenceStatus.EXTERNALLY_VERIFIED and external_verification is not None:
        raise ValueError(
            f"{entity_label}: external_verification was supplied while evidence_status={evidence_status.value!r}."
        )
    if content_type == ContentType.MODEL_ANALYSIS and evidence_status == EvidenceStatus.SOURCE_SUPPORTED:
        raise ValueError(
            f"{entity_label}: model_analysis must not be disguised as source_supported (use model_inferred)."
        )
    if content_type == ContentType.PLATFORM_RULE and evidence_status != EvidenceStatus.EXTERNALLY_VERIFIED:
        if not verification_caveat or len(verification_caveat.strip()) < 6:
            raise ValueError(
                f"{entity_label}: unverified platform_rule must include an explicit verification_caveat "
                "reminding readers it has not been verified against current official platform documentation."
            )


class KnowledgeClaim(BaseModel):
    """Entity 4: Single traceable statement classified across ContentType x EvidenceStatus."""

    model_config = ConfigDict(extra="forbid")

    claim_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    chapter_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    statement: str = Field(min_length=4)
    content_type: ContentType
    evidence_status: EvidenceStatus
    evidence_ref_ids: list[str] = Field(min_length=1)
    external_verification: ExternalVerificationRecord | None = None
    verification_caveat: str | None = None
    visual_conflict_note: str | None = None
    security_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_rules(self) -> KnowledgeClaim:
        _enforce_epistemic_rules(
            entity_label=f"KnowledgeClaim({self.claim_id})",
            content_type=self.content_type,
            evidence_status=self.evidence_status,
            external_verification=self.external_verification,
            verification_caveat=self.verification_caveat,
        )
        return self


class Chapter(BaseModel):
    """Entity 3: Timestamp-anchored course chapter (never invented boundaries)."""

    model_config = ConfigDict(extra="forbid")

    chapter_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    index: int = Field(ge=1)
    title: str = Field(min_length=2)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    start_hms: str = Field(pattern=_HMS_RE.pattern)
    end_hms: str = Field(pattern=_HMS_RE.pattern)
    summary: str = Field(min_length=6)
    core_points: list[str] = Field(min_length=1)
    claim_ids: list[str] = Field(min_length=1)
    evidence_ref_ids: list[str] = Field(min_length=1)
    limitations: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_chapter_bounds(self) -> Chapter:
        if self.end_ms < self.start_ms:
            raise ValueError(f"Chapter {self.chapter_id}: end_ms ({self.end_ms}) < start_ms ({self.start_ms}).")
        return self


class AtomicNote(BaseModel):
    """Entity 5: Single-concept, reusable atomic knowledge note."""

    model_config = ConfigDict(extra="forbid")

    knowledge_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    title: str = Field(min_length=2, max_length=64)
    definition: str = Field(min_length=6)
    core_principle: str = Field(min_length=6)
    applicable_conditions: list[str] = Field(min_length=1)
    operation_methods: list[str] = Field(min_length=1)
    limitations_and_risks: list[str] = Field(min_length=1)
    content_type: ContentType
    evidence_status: EvidenceStatus
    external_verification: ExternalVerificationRecord | None = None
    verification_caveat: str | None = None
    evidence_ref_ids: list[str] = Field(min_length=1)
    source_claim_ids: list[str] = Field(min_length=1)
    domain: str = Field(min_length=2)
    tags: list[str] = Field(min_length=1)
    related_note_titles: list[str] = Field(default_factory=list)
    review_status: Literal["pending"] = "pending"

    @model_validator(mode="after")
    def _check_atomic_rules(self) -> AtomicNote:
        if self.evidence_status == EvidenceStatus.UNVERIFIED and self.content_type not in (
            ContentType.INSTRUCTOR_OPINION,
            ContentType.PLATFORM_RULE,
            ContentType.MODEL_ANALYSIS,
        ):
            raise ValueError(
                f"AtomicNote({self.knowledge_id}): unverified concepts must not be asserted as factual practical methods."
            )
        _enforce_epistemic_rules(
            entity_label=f"AtomicNote({self.knowledge_id})",
            content_type=self.content_type,
            evidence_status=self.evidence_status,
            external_verification=self.external_verification,
            verification_caveat=self.verification_caveat,
        )
        return self


class SOPStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_number: int = Field(ge=1)
    title: str = Field(min_length=2)
    action_detail: str = Field(min_length=4)
    timestamp_hms: str = Field(pattern=_HMS_RE.pattern)
    evidence_ref_ids: list[str] = Field(min_length=1)
    ui_path_verified_on_screen: bool = False


class SOP(BaseModel):
    """Entity 6: Standard Operating Procedure grounded in actual course steps (zero fabricated UI paths)."""

    model_config = ConfigDict(extra="forbid")

    sop_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    title: str = Field(min_length=2, max_length=64)
    usage_scenario: str = Field(min_length=6)
    prerequisites: list[str] = Field(min_length=1)
    steps: list[SOPStep] = Field(min_length=1)
    inputs: list[str] = Field(min_length=1)
    outputs: list[str] = Field(min_length=1)
    precautions: list[str] = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    content_type: ContentType = ContentType.PRACTICAL_METHOD
    evidence_status: EvidenceStatus
    external_verification: ExternalVerificationRecord | None = None
    verification_caveat: str | None = None
    evidence_ref_ids: list[str] = Field(min_length=1)
    domain: str = Field(min_length=2)
    tags: list[str] = Field(min_length=1)
    review_status: Literal["pending"] = "pending"

    @model_validator(mode="after")
    def _check_sop_rules(self) -> SOP:
        _enforce_epistemic_rules(
            entity_label=f"SOP({self.sop_id})",
            content_type=self.content_type,
            evidence_status=self.evidence_status,
            external_verification=self.external_verification,
            verification_caveat=self.verification_caveat,
        )
        return self


class CaseStudy(BaseModel):
    """Entity 7: Case observation / real example analyzed in the course."""

    model_config = ConfigDict(extra="forbid")

    case_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    title: str = Field(min_length=2, max_length=64)
    scenario_background: str = Field(min_length=6)
    observed_facts: list[str] = Field(min_length=1)
    key_lessons: list[str] = Field(min_length=1)
    applicability_and_limits: list[str] = Field(min_length=1)
    content_type: ContentType = ContentType.CASE_OBSERVATION
    evidence_status: EvidenceStatus
    external_verification: ExternalVerificationRecord | None = None
    verification_caveat: str | None = None
    evidence_ref_ids: list[str] = Field(min_length=1)
    domain: str = Field(min_length=2)
    tags: list[str] = Field(min_length=1)
    review_status: Literal["pending"] = "pending"

    @model_validator(mode="after")
    def _check_case_rules(self) -> CaseStudy:
        _enforce_epistemic_rules(
            entity_label=f"CaseStudy({self.case_id})",
            content_type=self.content_type,
            evidence_status=self.evidence_status,
            external_verification=self.external_verification,
            verification_caveat=self.verification_caveat,
        )
        return self


class ActionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    action: str = Field(min_length=4)
    rationale: str = Field(min_length=4)
    content_type: ContentType
    evidence_status: EvidenceStatus
    evidence_ref_ids: list[str] = Field(min_length=1)
    caveat: str | None = None


class ActionPlan(BaseModel):
    """Entity 8: Action plan strictly separating video-direct, evidence-derived, and user-scenario items."""

    model_config = ConfigDict(extra="forbid")

    plan_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    title: str = Field(min_length=2)
    user_business_context: str = Field(min_length=4)
    no_fabricated_metrics_disclaimer: str = Field(min_length=10)
    direct_from_video: list[ActionItem] = Field(min_length=1)
    derived_from_evidence: list[ActionItem] = Field(min_length=1)
    user_scenario_recommendations: list[ActionItem] = Field(min_length=1)
    review_status: Literal["pending"] = "pending"

    @model_validator(mode="after")
    def _check_action_categories(self) -> ActionPlan:
        for item in self.direct_from_video:
            if item.evidence_status != EvidenceStatus.SOURCE_SUPPORTED:
                raise ValueError(
                    f"ActionPlan direct_from_video item {item.item_id} must be source_supported."
                )
        for item in self.derived_from_evidence:
            if item.evidence_status not in (EvidenceStatus.MODEL_INFERRED, EvidenceStatus.SOURCE_SUPPORTED):
                raise ValueError(
                    f"ActionPlan derived_from_evidence item {item.item_id} must be model_inferred or source_supported."
                )
        for item in self.user_scenario_recommendations:
            if item.content_type != ContentType.ACTION_RECOMMENDATION or item.evidence_status != EvidenceStatus.MODEL_INFERRED:
                raise ValueError(
                    f"ActionPlan user_scenario_recommendations item {item.item_id} must be typed "
                    "action_recommendation + model_inferred (never disguised as video fact)."
                )
        return self


class QuizItem(BaseModel):
    """Entity 9: Single-choice assessment item (<=2 core topics, <=3 questions per bundle)."""

    model_config = ConfigDict(extra="forbid")

    quiz_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    core_topic_tag: str = Field(min_length=2)
    question: str = Field(min_length=6)
    options: dict[Literal["A", "B", "C", "D"], str]
    correct_option: Literal["A", "B", "C", "D"]
    answer_rationale: str = Field(min_length=6)
    source_timestamp_hms: str = Field(pattern=_HMS_RE.pattern)
    source_claim_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    evidence_ref_ids: list[str] = Field(min_length=1)
    wrong_option_explanations: dict[str, str]
    reinforcement_advice: str = Field(min_length=6)

    @model_validator(mode="after")
    def _check_options(self) -> QuizItem:
        expected_keys = {"A", "B", "C", "D"}
        if set(self.options.keys()) != expected_keys:
            raise ValueError(f"QuizItem {self.quiz_id} must provide exact options A, B, C, D.")
        wrong_keys = expected_keys - {self.correct_option}
        if set(self.wrong_option_explanations.keys()) != wrong_keys:
            raise ValueError(
                f"QuizItem {self.quiz_id} wrong_option_explanations must cover {sorted(wrong_keys)}."
            )
        return self


class IndependentJudgmentItem(BaseModel):
    """Critical independent analysis separating instructor rhetoric from verifiable scope."""

    model_config = ConfigDict(extra="forbid")

    judgment_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    topic: str = Field(min_length=2)
    instructor_position: str = Field(min_length=4)
    independent_assessment: str = Field(min_length=6)
    blind_spots_or_risks: list[str] = Field(min_length=1)
    content_type: Literal[ContentType.MODEL_ANALYSIS] = ContentType.MODEL_ANALYSIS
    evidence_status: Literal[EvidenceStatus.MODEL_INFERRED] = EvidenceStatus.MODEL_INFERRED
    evidence_ref_ids: list[str] = Field(min_length=1)


class UnverifiedItem(BaseModel):
    """Explicit record for unverified platform rules, retained uncertain homophones, or visual conflicts."""

    model_config = ConfigDict(extra="forbid")

    item_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    category: Literal["unverified_platform_rule", "uncertain_terminology", "visual_speech_conflict", "missing_context"]
    summary: str = Field(min_length=4)
    timestamp_hms: str = Field(pattern=_HMS_RE.pattern)
    evidence_ref_ids: list[str] = Field(min_length=1)
    verification_suggestion: str = Field(min_length=4)


class ReviewCheckRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_name: str
    passed: bool
    details: str


class ReviewResult(BaseModel):
    """Entity 10: Deterministic S2 quality audit outcome (Task B.10 & Task M)."""

    model_config = ConfigDict(extra="forbid")

    review_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    job_id: str = Field(min_length=4)
    stage: Literal["S2"] = "S2"
    review_status: Literal["pending"] = "pending"
    quality_gate_status: Literal["pass", "fail"]
    ready_for_s3_migration: bool
    vault_write_performed: Literal[False] = False
    checks: list[ReviewCheckRecord] = Field(min_length=1)
    violations: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    entity_counts: dict[str, int] = Field(default_factory=dict)
    evidence_coverage_ratio: float = Field(ge=0.0, le=1.0)
    unverified_items_count: int = Field(ge=0)

    @model_validator(mode="after")
    def _check_gate_consistency(self) -> ReviewResult:
        if self.quality_gate_status == "fail" and self.ready_for_s3_migration:
            raise ValueError("Failed quality gate MUST set ready_for_s3_migration=False.")
        if self.violations and self.quality_gate_status == "pass":
            raise ValueError("Non-empty violations MUST set quality_gate_status='fail'.")
        return self


class KnowledgeBundle(BaseModel):
    """Complete, validated S2 structured knowledge package persisted to ``knowledge_bundle.json``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    bundle_id: str = Field(pattern=_STABLE_ID_RE.pattern)
    review_status: Literal["pending"] = "pending"
    course_title: str = Field(min_length=2)
    one_sentence_takeaway: str = Field(min_length=6)
    target_audience: list[str] = Field(min_length=1)
    course_architecture_summary: str = Field(min_length=10)
    source: SourceRecord
    evidence_refs: list[EvidenceRef] = Field(min_length=1)
    chapters: list[Chapter] = Field(min_length=1)
    claims: list[KnowledgeClaim] = Field(min_length=1)
    atomic_notes: list[AtomicNote] = Field(min_length=1)
    sops: list[SOP] = Field(default_factory=list)
    case_studies: list[CaseStudy] = Field(default_factory=list)
    independent_judgments: list[IndependentJudgmentItem] = Field(min_length=1)
    action_plan: ActionPlan
    quiz_items: list[QuizItem] = Field(min_length=1, max_length=3)
    unverified_items: list[UnverifiedItem] = Field(default_factory=list)
    security_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_cross_entity_integrity(self) -> KnowledgeBundle:
        # 1. Global ID uniqueness across all knowledge entities
        all_ids: list[str] = [
            self.bundle_id,
            self.source.source_id,
            *(e.evidence_id for e in self.evidence_refs),
            *(c.chapter_id for c in self.chapters),
            *(cl.claim_id for cl in self.claims),
            *(a.knowledge_id for a in self.atomic_notes),
            *(s.sop_id for s in self.sops),
            *(cs.case_id for cs in self.case_studies),
            *(j.judgment_id for j in self.independent_judgments),
            self.action_plan.plan_id,
            *(i.item_id for i in self.action_plan.direct_from_video),
            *(i.item_id for i in self.action_plan.derived_from_evidence),
            *(i.item_id for i in self.action_plan.user_scenario_recommendations),
            *(q.quiz_id for q in self.quiz_items),
            *(u.item_id for u in self.unverified_items),
        ]
        seen: set[str] = set()
        dups: set[str] = set()
        for ident in all_ids:
            if ident in seen:
                dups.add(ident)
            seen.add(ident)
        if dups:
            raise ValueError(f"Duplicate knowledge IDs detected in KnowledgeBundle: {sorted(dups)}")

        ev_map = {e.evidence_id: e for e in self.evidence_refs}
        claim_map = {c.claim_id: c for c in self.claims}
        chapter_ids = {ch.chapter_id for ch in self.chapters}

        def _require_ev(owner: str, ref_ids: list[str]) -> None:
            for rid in ref_ids:
                if rid not in ev_map:
                    raise ValueError(f"{owner} references non-existent EvidenceRef ID: {rid!r}")

        for cl in self.claims:
            if cl.chapter_id not in chapter_ids:
                raise ValueError(f"Claim {cl.claim_id} references unknown chapter_id {cl.chapter_id!r}")
            _require_ev(f"Claim({cl.claim_id})", cl.evidence_ref_ids)

        for ch in self.chapters:
            _require_ev(f"Chapter({ch.chapter_id})", ch.evidence_ref_ids)
            for cid in ch.claim_ids:
                if cid not in claim_map:
                    raise ValueError(f"Chapter({ch.chapter_id}) references unknown claim_id {cid!r}")

        for atm in self.atomic_notes:
            _require_ev(f"AtomicNote({atm.knowledge_id})", atm.evidence_ref_ids)
            for cid in atm.source_claim_ids:
                if cid not in claim_map:
                    raise ValueError(f"AtomicNote({atm.knowledge_id}) references unknown claim_id {cid!r}")

        for sop in self.sops:
            _require_ev(f"SOP({sop.sop_id})", sop.evidence_ref_ids)
            for st in sop.steps:
                _require_ev(f"SOPStep({sop.sop_id}#{st.step_number})", st.evidence_ref_ids)

        for cs in self.case_studies:
            _require_ev(f"CaseStudy({cs.case_id})", cs.evidence_ref_ids)

        for jd in self.independent_judgments:
            _require_ev(f"IndependentJudgment({jd.judgment_id})", jd.evidence_ref_ids)

        for act_list in (
            self.action_plan.direct_from_video,
            self.action_plan.derived_from_evidence,
            self.action_plan.user_scenario_recommendations,
        ):
            for ai in act_list:
                _require_ev(f"ActionItem({ai.item_id})", ai.evidence_ref_ids)

        for uv in self.unverified_items:
            _require_ev(f"UnverifiedItem({uv.item_id})", uv.evidence_ref_ids)

        # 2. Task J quiz constraints: <= 3 items, <= 2 distinct core topics, no unverified platform_rule as absolute truth
        if len(self.quiz_items) > 3:
            raise ValueError(f"Quiz exceeds maximum 3 items per round: {len(self.quiz_items)}")
        distinct_topics = {q.core_topic_tag.strip() for q in self.quiz_items}
        if len(distinct_topics) > 2:
            raise ValueError(
                f"Quiz exceeds maximum 2 core knowledge topics per round ({len(distinct_topics)}): {sorted(distinct_topics)}"
            )
        for q in self.quiz_items:
            _require_ev(f"QuizItem({q.quiz_id})", q.evidence_ref_ids)
            if q.source_claim_id not in claim_map:
                raise ValueError(f"QuizItem({q.quiz_id}) references unknown source_claim_id {q.source_claim_id!r}")
            backing_claim = claim_map[q.source_claim_id]
            if (
                backing_claim.content_type == ContentType.PLATFORM_RULE
                and backing_claim.evidence_status != EvidenceStatus.EXTERNALLY_VERIFIED
            ):
                # Task J: "未经验证的平台规则不得被直接设置为绝对正确答案"
                correct_text = q.options[q.correct_option]
                qualifiers = ("讲师", "课程中", "待验证", "未核实", "需以官方", "视频所述")
                if not any(kw in correct_text or kw in q.question for kw in qualifiers):
                    raise ValueError(
                        f"QuizItem({q.quiz_id}) uses an unverified platform_rule ({backing_claim.claim_id}) "
                        "as an unqualified absolute factual answer."
                    )

        return self
