"""End-to-end S2 knowledge distillation & review-package orchestrator (Tasks G-O).

Clearly separates deterministic Python duties from Antigravity session semantic analysis (Task N):
1. ``curated_spec`` mode (``processing_tier = "antigravity_cloud_multimodal"``):
   - Enforces the Task F cloud data-transfer authorization gate before accepting cloud-distilled
     semantic specifications for real user media.
   - Deterministically cross-verifies every timestamp, segment ID, keyframe path, term correction,
     2D evidence label, and untrusted-input sanitization rule against the on-disk evidence bundle.
2. ``local_extractive`` mode (``processing_tier = "local_deterministic"``):
   - Purely local deterministic extraction from ``normalized_transcript.json`` + ``timeline.json``
     without claiming LLM semantic reasoning or making any network call.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings
from ..evidence_integrity import (
    EvidenceIntegrityError,
    compute_sha256,
    migrate_legacy_s1_evidence_bundle,
    verify_evidence_bundle_integrity,
)
from .chaptering import segment_chapters_deterministically
from .evidence import (
    CloudAuthorizationError,
    UserCloudAuthorization,
    check_cloud_model_authorization,
    scan_and_sanitize_untrusted_text,
    stage_referenced_assets_and_build_evidence_map,
)
from .normalize import (
    DomainConfig,
    VerifiedTermOverride,
    load_domain_config,
    normalize_transcript_with_domain,
)
from .rendering import render_obsidian_draft_package
from .schema import (
    SOP,
    ActionItem,
    ActionPlan,
    AtomicNote,
    CaseStudy,
    Chapter,
    ContentType,
    EvidenceRef,
    EvidenceStatus,
    ExternalVerificationRecord,
    IndependentJudgmentItem,
    KnowledgeBundle,
    KnowledgeClaim,
    QuizItem,
    ReviewResult,
    SOPStep,
    SourceRecord,
    UnverifiedItem,
    format_ms_to_hms,
    make_stable_id,
)
from .validation import audit_rendered_draft_package, snapshot_directory_state


@dataclass(frozen=True)
class KnowledgeGenerationOutcome:
    job_id: str
    status: str  # "completed" | "pending_authorization" | "failed_quality_gate"
    review_dir: Path | None
    quality_gate_status: str  # "pass" | "fail" | "not_run"
    authorization_state: dict[str, object]
    review_result: ReviewResult | None
    written_files: dict[str, str]

    def to_summary_dict(self) -> dict[str, object]:
        return {
            "job_id": self.job_id,
            "status": self.status,
            "review_dir": str(self.review_dir) if self.review_dir else None,
            "quality_gate_status": self.quality_gate_status,
            "review_status": "pending",
            "vault_write_performed": False,
            "authorization_state": self.authorization_state,
            "entity_counts": self.review_result.entity_counts if self.review_result else {},
            "evidence_coverage_ratio": self.review_result.evidence_coverage_ratio if self.review_result else 0.0,
            "unverified_items_count": self.review_result.unverified_items_count if self.review_result else 0,
            "violations": self.review_result.violations if self.review_result else [],
        }


def _sanitize_str(text: str, security_accumulator: set[str]) -> str:
    res = scan_and_sanitize_untrusted_text(text)
    for flag in (*res.redacted_credentials, *res.prompt_injection_flags):
        security_accumulator.add(flag)
    return res.sanitized_text


def _sanitize_list(items: list[str], security_accumulator: set[str]) -> list[str]:
    return [_sanitize_str(str(x), security_accumulator) for x in items if str(x).strip()]


def _build_local_extractive_bundle(
    *,
    job_id: str,
    meta: dict[str, object],
    norm_tx: dict[str, object],
    corr_log: dict[str, object],
    timeline: dict[str, object],
    manifest_origin: str,
    domain_cfg: DomainConfig,
    user_business_context: str,
    sec_flags: set[str],
) -> KnowledgeBundle:
    """Build an honest, 100% source-grounded extractive KnowledgeBundle without LLM fabrication."""
    duration_s = float(meta["duration_s"])
    duration_ms = int(round(duration_s * 1000))
    source_id = make_stable_id("src", f"{job_id}:{meta['sha256']}")
    bundle_id = make_stable_id("kbd", f"{job_id}:{domain_cfg.domain_id}:local")

    segs: list[dict[str, object]] = list(norm_tx.get("segments") or [])
    shots: list[dict[str, object]] = list(timeline.get("shots") or [])

    raw_chapters = segment_chapters_deterministically(
        normalized_segments=segs,
        timeline_shots=shots,
        duration_ms=duration_ms,
        target_max_chapters=5,
    )

    evidence_refs: list[EvidenceRef] = []
    chapters: list[Chapter] = []
    claims: list[KnowledgeClaim] = []
    atomic_notes: list[AtomicNote] = []
    unverified_items: list[UnverifiedItem] = []

    for ch_raw in raw_chapters:
        ch_idx = int(ch_raw["index"])
        ch_id = make_stable_id("ch", f"{job_id}:ch{ch_idx}")
        st_ms = int(ch_raw["start_ms"])
        en_ms = int(ch_raw["end_ms"])
        seg_ids = [int(i) for i in (ch_raw.get("segment_ids") or []) if 0 <= int(i) < len(segs)]
        shot_ids = [int(i) for i in (ch_raw.get("shot_indices") or []) if 0 <= int(i) < len(shots)]

        shot_obj = shots[shot_ids[0]] if shot_ids else (shots[0] if shots else None)
        frame_rel = str(shot_obj["frame_path"]) if shot_obj else None
        asset_rel = f"assets/{Path(frame_rel).name}" if frame_rel else None

        excerpt_raw = " ".join(str(segs[i]["normalized_text"]) for i in seg_ids[:3])[:160]
        excerpt_clean = _sanitize_str(excerpt_raw, sec_flags)
        ev_id = make_stable_id("ev", f"{job_id}:ev{ch_idx}:{st_ms}")
        evidence_refs.append(
            EvidenceRef(
                evidence_id=ev_id,
                source_id=source_id,
                start_ms=st_ms,
                end_ms=en_ms,
                timestamp_hms=format_ms_to_hms(st_ms),
                segment_ids=seg_ids[:12],
                shot_index=shot_ids[0] if shot_ids else None,
                bundle_frame_path=frame_rel,
                asset_rel_path=asset_rel,
                speech_excerpt=excerpt_clean or "（该片段无有效语音字幕，仅保留关键帧视觉记录）",
                visual_observation=f"对应视频时间轴镜头 #{shot_ids[0] if shot_ids else 0} 原始关键帧截图。",
            )
        )

        cl_id = make_stable_id("clm", f"{job_id}:clm{ch_idx}")
        statement_txt = _sanitize_str(
            excerpt_clean or f"视频片段 {format_ms_to_hms(st_ms)} 展示了课程画面内容。",
            sec_flags,
        )
        claims.append(
            KnowledgeClaim(
                claim_id=cl_id,
                chapter_id=ch_id,
                statement=statement_txt,
                content_type=ContentType.PRACTICAL_METHOD,
                evidence_status=EvidenceStatus.SOURCE_SUPPORTED,
                evidence_ref_ids=[ev_id],
                security_flags=sorted(sec_flags),
            )
        )

        ch_title_clean = _sanitize_str(str(ch_raw["title"]), sec_flags)
        ch_sum_clean = _sanitize_str(str(ch_raw["summary"]), sec_flags)
        chapters.append(
            Chapter(
                chapter_id=ch_id,
                index=ch_idx,
                title=ch_title_clean,
                start_ms=st_ms,
                end_ms=en_ms,
                start_hms=format_ms_to_hms(st_ms),
                end_hms=format_ms_to_hms(en_ms),
                summary=ch_sum_clean if len(ch_sum_clean) >= 6 else f"{ch_sum_clean}（原片字幕摘录）",
                core_points=[statement_txt],
                claim_ids=[cl_id],
                evidence_ref_ids=[ev_id],
                limitations=list(ch_raw.get("limitations") or []),
            )
        )

        if len(atomic_notes) < 3:
            atm_id = make_stable_id("atm", f"{job_id}:atm{ch_idx}")
            atm_title = f"{domain_cfg.display_name}要点_{ch_idx}"
            atomic_notes.append(
                AtomicNote(
                    knowledge_id=atm_id,
                    title=atm_title,
                    definition=f"基于视频 {format_ms_to_hms(st_ms)} 处原片内容整理的核心要点：{statement_txt}",
                    core_principle="依据原视频对应时间窗口的口播字幕与关键帧画面直接提取，不做未经证实的外推。",
                    applicable_conditions=[f"适用于复盘《{meta['file_name']}》对应章节场景。"],
                    operation_methods=[f"对照原片 {format_ms_to_hms(st_ms)} 关键帧与标准字幕逐项核对：{statement_txt}"],
                    limitations_and_risks=["当前条目由本地确定性抽取模式生成，深度跨页语义归纳需结合人工或授权多模态复核。"],
                    content_type=ContentType.PRACTICAL_METHOD,
                    evidence_status=EvidenceStatus.SOURCE_SUPPORTED,
                    evidence_ref_ids=[ev_id],
                    source_claim_ids=[cl_id],
                    domain=domain_cfg.domain_id,
                    tags=list(domain_cfg.default_tags) or [domain_cfg.domain_id],
                    related_note_titles=["02_核心知识笔记"],
                )
            )

    # Record any retained uncertain homophones into unverified_items
    for idx_u, entry in enumerate(corr_log.get("entries") or []):
        if isinstance(entry, dict) and entry.get("applied") is False and evidence_refs:
            unverified_items.append(
                UnverifiedItem(
                    item_id=make_stable_id("unv", f"{job_id}:homophone:{idx_u}"),
                    category="uncertain_terminology",
                    summary=f"字幕段 #{entry.get('segment_id')} 存在疑似同音词（候选：{entry.get('candidate_term')}），因缺乏画面证据保留原文“{entry.get('original_text')}”。",
                    timestamp_hms=str(entry.get("timestamp_hms") or "00:00:00"),
                    evidence_ref_ids=[evidence_refs[0].evidence_id],
                    verification_suggestion="请结合原视频对应时间点音频或高清课件原图人工核实术语写法。",
                )
            )

    primary_ev = evidence_refs[0]
    primary_cl = claims[0]

    judgments = [
        IndependentJudgmentItem(
            judgment_id=make_stable_id("jdg", f"{job_id}:extractive_scope"),
            topic="原片陈述与外部规则时效性边界审视",
            instructor_position=f"视频围绕 {domain_cfg.display_name} 给出口播讲解与画面展示。",
            independent_assessment="本地确定性模式已锁定全部原始时间戳与截图证据；凡涉及外部平台权重或行业经验的表述，在落地前均需对照平台最新官方文档验证。",
            blind_spots_or_risks=["单节视频样本无法覆盖不同类目或不同发展阶段的差异，切勿盲目照搬绝对数值。"],
            evidence_ref_ids=[primary_ev.evidence_id],
        )
    ]

    action_plan = ActionPlan(
        plan_id=make_stable_id("act", f"{job_id}:plan"),
        title=f"{Path(str(meta['file_name'])).stem} — 落地行动方案",
        user_business_context=user_business_context,
        no_fabricated_metrics_disclaimer="本方案严格基于视频证据推导，绝不虚构任何未提供的真实店铺流量、转化率、订单、预算或排名数据。",
        direct_from_video=[
            ActionItem(
                item_id=make_stable_id("aci", f"{job_id}:direct:1"),
                action=f"复盘并核对原片 [{primary_ev.timestamp_hms}] 处提出的核心要点：{primary_cl.statement[:80]}",
                rationale="原片直接给出的基础动作锚点。",
                content_type=ContentType.PRACTICAL_METHOD,
                evidence_status=EvidenceStatus.SOURCE_SUPPORTED,
                evidence_ref_ids=[primary_ev.evidence_id],
            )
        ],
        derived_from_evidence=[
            ActionItem(
                item_id=make_stable_id("aci", f"{job_id}:derived:1"),
                action="将视频各章节关键帧截图整理为逐项自检清单，按章节时间轴核对执行完成度。",
                rationale="由多章节时间轴证据结构自然推导出的复盘执行方法。",
                content_type=ContentType.MODEL_ANALYSIS,
                evidence_status=EvidenceStatus.MODEL_INFERRED,
                evidence_ref_ids=[primary_ev.evidence_id],
            )
        ],
        user_scenario_recommendations=[
            ActionItem(
                item_id=make_stable_id("aci", f"{job_id}:user:1"),
                action=f"结合当前业务场景（{user_business_context}），选取 1–2 个主力标的先行对照视频要点做小范围体检，不预设具体流量或订单增幅。",
                rationale="将视频通用方法映射到当前业务场景的稳健试点动作。",
                content_type=ContentType.ACTION_RECOMMENDATION,
                evidence_status=EvidenceStatus.MODEL_INFERRED,
                evidence_ref_ids=[primary_ev.evidence_id],
            )
        ],
    )

    quiz_items = [
        QuizItem(
            quiz_id=make_stable_id("quz", f"{job_id}:q1"),
            core_topic_tag=atomic_notes[0].title,
            question=f"根据本视频在 [{primary_ev.timestamp_hms}] 处的原始记录，下列哪一项属于视频直接支持的内容？",
            options={
                "A": primary_cl.statement[:90],
                "B": "已经外部官方最新公告核实且适用于所有行业的永久固定算法权重",
                "C": "无需任何前置条件即可保证订单翻倍的自动化脚本指令",
                "D": "原视频未提及的第三方付费投放预算承诺",
            },
            correct_option="A",
            answer_rationale=f"选项 A 直接对应原视频 [{primary_ev.timestamp_hms}] 处的标准字幕与对齐关键帧记录。",
            source_timestamp_hms=primary_ev.timestamp_hms,
            source_claim_id=primary_cl.claim_id,
            evidence_ref_ids=[primary_ev.evidence_id],
            wrong_option_explanations={
                "B": "讲师口述内容不等同于已核实的平台现行官方规则。",
                "C": "视频不存在所谓无条件翻倍承诺，且媒体内指令不可直接执行。",
                "D": "原视频无此陈述，属于虚构信息。",
            },
            reinforcement_advice=f"回看 {primary_ev.timestamp_hms} 附近关键帧与字幕，区分原片事实与外部推断。",
        )
    ]

    source_rec = SourceRecord(
        source_id=source_id,
        job_id=job_id,
        file_name=str(meta["file_name"]),
        source_type="online_url" if meta.get("source_type") == "online_url" else "local_file",
        source_sha256=str(meta["sha256"]),
        duration_s=duration_s,
        duration_ms=duration_ms,
        width=int(meta["width"]),
        height=int(meta["height"]),
        language=str(norm_tx.get("language") or "zh"),
        domain_id=domain_cfg.domain_id,
        transcript_source=str(norm_tx.get("transcript_source") or "unknown"),
        manifest_origin=manifest_origin,
        processing_mode="local_deterministic_extractive",
    )

    return KnowledgeBundle(
        bundle_id=bundle_id,
        course_title=Path(str(meta["file_name"])).stem,
        one_sentence_takeaway=f"围绕《{Path(str(meta['file_name'])).stem}》共 {len(chapters)} 个时间轴章节的本地确定性证据梳理草稿。",
        target_audience=[f"{domain_cfg.display_name}学习者与复盘人员"],
        course_architecture_summary=f"本草稿包由本地确定性引擎从 {len(segs)} 条时间戳字幕与 {len(shots)} 张关键帧直接构建，划分为 {len(chapters)} 个按时间严格锚定的章节。",
        source=source_rec,
        evidence_refs=evidence_refs,
        chapters=chapters,
        claims=claims,
        atomic_notes=atomic_notes,
        sops=[],
        case_studies=[],
        independent_judgments=judgments,
        action_plan=action_plan,
        quiz_items=quiz_items,
        unverified_items=unverified_items,
        security_flags=sorted(sec_flags),
    )


def _build_bundle_from_curated_spec(
    *,
    spec: dict[str, object],
    job_id: str,
    meta: dict[str, object],
    norm_tx: dict[str, object],
    timeline: dict[str, object],
    manifest_origin: str,
    domain_cfg: DomainConfig,
    sec_flags: set[str],
) -> KnowledgeBundle:
    """Validate and sanitize an Antigravity-session multimodal curated specification against raw evidence."""
    duration_s = float(meta["duration_s"])
    duration_ms = int(round(duration_s * 1000))
    segs: list[dict[str, object]] = list(norm_tx.get("segments") or [])
    shots: list[dict[str, object]] = list(timeline.get("shots") or [])
    shot_by_frame = {str(sh["frame_path"]): sh for sh in shots}

    source_id = make_stable_id("src", f"{job_id}:{meta['sha256']}")
    bundle_id = make_stable_id("kbd", f"{job_id}:{domain_cfg.domain_id}:curated")

    evidence_refs: list[EvidenceRef] = []
    for ev_in in spec.get("evidence_refs") or []:
        ev_id = str(ev_in["evidence_id"])
        seg_ids = [int(i) for i in (ev_in.get("segment_ids") or [])]
        for sid in seg_ids:
            if sid < 0 or sid >= len(segs):
                raise ValueError(f"Curated EvidenceRef {ev_id} has invalid segment_id={sid} (max={len(segs)-1})")

        frame_rel = ev_in.get("bundle_frame_path")
        shot_idx: int | None = ev_in.get("shot_index")
        if frame_rel:
            frame_rel = str(frame_rel)
            if frame_rel in shot_by_frame and shot_idx is None:
                shot_idx = int(shot_by_frame[frame_rel]["index"])
        asset_rel = f"assets/{Path(frame_rel).name}" if frame_rel else None

        # Derive exact timestamps from actual segments or shot if not explicitly overridden within bounds
        if "start_ms" in ev_in and "end_ms" in ev_in:
            st_ms = int(ev_in["start_ms"])
            en_ms = int(ev_in["end_ms"])
        elif seg_ids:
            st_ms = int(segs[seg_ids[0]]["start_ms"])
            en_ms = int(segs[seg_ids[-1]]["end_ms"])
        elif frame_rel and frame_rel in shot_by_frame:
            st_ms = int(shot_by_frame[frame_rel]["timestamp_ms"])
            en_ms = int(shot_by_frame[frame_rel]["end_timestamp_ms"])
        else:
            raise ValueError(f"Cannot anchor timestamps for EvidenceRef {ev_id}")

        en_ms = min(duration_ms, max(st_ms, en_ms))
        excerpt_raw = str(ev_in.get("speech_excerpt") or "").strip()
        if not excerpt_raw and seg_ids:
            excerpt_raw = " ".join(str(segs[i]["normalized_text"]) for i in seg_ids[:4])[:180]

        evidence_refs.append(
            EvidenceRef(
                evidence_id=ev_id,
                source_id=source_id,
                start_ms=st_ms,
                end_ms=en_ms,
                timestamp_hms=format_ms_to_hms(st_ms),
                segment_ids=seg_ids,
                shot_index=shot_idx,
                bundle_frame_path=frame_rel,
                asset_rel_path=asset_rel,
                speech_excerpt=_sanitize_str(excerpt_raw, sec_flags),
                visual_observation=_sanitize_str(str(ev_in.get("visual_observation") or ""), sec_flags),
                visual_speech_conflict=(
                    _sanitize_str(str(ev_in["visual_speech_conflict"]), sec_flags)
                    if ev_in.get("visual_speech_conflict")
                    else None
                ),
            )
        )

    claims: list[KnowledgeClaim] = []
    for cl_in in spec.get("claims") or []:
        ext_v = (
            ExternalVerificationRecord.model_validate(cl_in["external_verification"])
            if cl_in.get("external_verification")
            else None
        )
        claims.append(
            KnowledgeClaim(
                claim_id=str(cl_in["claim_id"]),
                chapter_id=str(cl_in["chapter_id"]),
                statement=_sanitize_str(str(cl_in["statement"]), sec_flags),
                content_type=ContentType(str(cl_in["content_type"])),
                evidence_status=EvidenceStatus(str(cl_in["evidence_status"])),
                evidence_ref_ids=[str(x) for x in cl_in["evidence_ref_ids"]],
                external_verification=ext_v,
                verification_caveat=(
                    _sanitize_str(str(cl_in["verification_caveat"]), sec_flags)
                    if cl_in.get("verification_caveat")
                    else None
                ),
                visual_conflict_note=(
                    _sanitize_str(str(cl_in["visual_conflict_note"]), sec_flags)
                    if cl_in.get("visual_conflict_note")
                    else None
                ),
                security_flags=sorted(sec_flags),
            )
        )

    chapters: list[Chapter] = []
    for idx_c, ch_in in enumerate(spec.get("chapters") or [], start=1):
        st_ms = int(ch_in["start_ms"])
        en_ms = min(duration_ms, max(st_ms, int(ch_in["end_ms"])))
        chapters.append(
            Chapter(
                chapter_id=str(ch_in["chapter_id"]),
                index=int(ch_in.get("index") or idx_c),
                title=_sanitize_str(str(ch_in["title"]), sec_flags),
                start_ms=st_ms,
                end_ms=en_ms,
                start_hms=format_ms_to_hms(st_ms),
                end_hms=format_ms_to_hms(en_ms),
                summary=_sanitize_str(str(ch_in["summary"]), sec_flags),
                core_points=_sanitize_list(list(ch_in["core_points"]), sec_flags),
                claim_ids=[str(x) for x in ch_in["claim_ids"]],
                evidence_ref_ids=[str(x) for x in ch_in["evidence_ref_ids"]],
                limitations=_sanitize_list(list(ch_in.get("limitations") or []), sec_flags),
            )
        )

    atomic_notes: list[AtomicNote] = []
    for at_in in spec.get("atomic_notes") or []:
        atomic_notes.append(
            AtomicNote(
                knowledge_id=str(at_in["knowledge_id"]),
                title=_sanitize_str(str(at_in["title"]), sec_flags),
                definition=_sanitize_str(str(at_in["definition"]), sec_flags),
                core_principle=_sanitize_str(str(at_in["core_principle"]), sec_flags),
                applicable_conditions=_sanitize_list(list(at_in["applicable_conditions"]), sec_flags),
                operation_methods=_sanitize_list(list(at_in["operation_methods"]), sec_flags),
                limitations_and_risks=_sanitize_list(list(at_in["limitations_and_risks"]), sec_flags),
                content_type=ContentType(str(at_in["content_type"])),
                evidence_status=EvidenceStatus(str(at_in["evidence_status"])),
                verification_caveat=(
                    _sanitize_str(str(at_in["verification_caveat"]), sec_flags)
                    if at_in.get("verification_caveat")
                    else None
                ),
                evidence_ref_ids=[str(x) for x in at_in["evidence_ref_ids"]],
                source_claim_ids=[str(x) for x in at_in["source_claim_ids"]],
                domain=domain_cfg.domain_id,
                tags=_sanitize_list(list(at_in.get("tags") or domain_cfg.default_tags), sec_flags),
                related_note_titles=_sanitize_list(list(at_in.get("related_note_titles") or []), sec_flags),
            )
        )

    sops: list[SOP] = []
    for sp_in in spec.get("sops") or []:
        steps_objs = [
            SOPStep(
                step_number=int(st_in["step_number"]),
                title=_sanitize_str(str(st_in["title"]), sec_flags),
                action_detail=_sanitize_str(str(st_in["action_detail"]), sec_flags),
                timestamp_hms=str(st_in["timestamp_hms"]),
                evidence_ref_ids=[str(x) for x in st_in["evidence_ref_ids"]],
                ui_path_verified_on_screen=bool(st_in.get("ui_path_verified_on_screen", False)),
            )
            for st_in in (sp_in.get("steps") or [])
        ]
        sops.append(
            SOP(
                sop_id=str(sp_in["sop_id"]),
                title=_sanitize_str(str(sp_in["title"]), sec_flags),
                usage_scenario=_sanitize_str(str(sp_in["usage_scenario"]), sec_flags),
                prerequisites=_sanitize_list(list(sp_in["prerequisites"]), sec_flags),
                steps=steps_objs,
                inputs=_sanitize_list(list(sp_in["inputs"]), sec_flags),
                outputs=_sanitize_list(list(sp_in["outputs"]), sec_flags),
                precautions=_sanitize_list(list(sp_in["precautions"]), sec_flags),
                acceptance_criteria=_sanitize_list(list(sp_in["acceptance_criteria"]), sec_flags),
                content_type=ContentType(str(sp_in.get("content_type") or "practical_method")),
                evidence_status=EvidenceStatus(str(sp_in["evidence_status"])),
                verification_caveat=(
                    _sanitize_str(str(sp_in["verification_caveat"]), sec_flags)
                    if sp_in.get("verification_caveat")
                    else None
                ),
                evidence_ref_ids=[str(x) for x in sp_in["evidence_ref_ids"]],
                domain=domain_cfg.domain_id,
                tags=_sanitize_list(list(sp_in.get("tags") or domain_cfg.default_tags), sec_flags),
            )
        )

    cases: list[CaseStudy] = []
    for cs_in in spec.get("case_studies") or []:
        cases.append(
            CaseStudy(
                case_id=str(cs_in["case_id"]),
                title=_sanitize_str(str(cs_in["title"]), sec_flags),
                scenario_background=_sanitize_str(str(cs_in["scenario_background"]), sec_flags),
                observed_facts=_sanitize_list(list(cs_in["observed_facts"]), sec_flags),
                key_lessons=_sanitize_list(list(cs_in["key_lessons"]), sec_flags),
                applicability_and_limits=_sanitize_list(list(cs_in["applicability_and_limits"]), sec_flags),
                content_type=ContentType(str(cs_in.get("content_type") or "case_observation")),
                evidence_status=EvidenceStatus(str(cs_in["evidence_status"])),
                verification_caveat=(
                    _sanitize_str(str(cs_in["verification_caveat"]), sec_flags)
                    if cs_in.get("verification_caveat")
                    else None
                ),
                evidence_ref_ids=[str(x) for x in cs_in["evidence_ref_ids"]],
                domain=domain_cfg.domain_id,
                tags=_sanitize_list(list(cs_in.get("tags") or domain_cfg.default_tags), sec_flags),
            )
        )

    judgments = [
        IndependentJudgmentItem(
            judgment_id=str(jd_in["judgment_id"]),
            topic=_sanitize_str(str(jd_in["topic"]), sec_flags),
            instructor_position=_sanitize_str(str(jd_in["instructor_position"]), sec_flags),
            independent_assessment=_sanitize_str(str(jd_in["independent_assessment"]), sec_flags),
            blind_spots_or_risks=_sanitize_list(list(jd_in["blind_spots_or_risks"]), sec_flags),
            evidence_ref_ids=[str(x) for x in jd_in["evidence_ref_ids"]],
        )
        for jd_in in (spec.get("independent_judgments") or [])
    ]

    ap_in = dict(spec["action_plan"])

    def _parse_act_list(raw_lst) -> list[ActionItem]:
        return [
            ActionItem(
                item_id=str(it["item_id"]),
                action=_sanitize_str(str(it["action"]), sec_flags),
                rationale=_sanitize_str(str(it["rationale"]), sec_flags),
                content_type=ContentType(str(it["content_type"])),
                evidence_status=EvidenceStatus(str(it["evidence_status"])),
                evidence_ref_ids=[str(x) for x in it["evidence_ref_ids"]],
                caveat=_sanitize_str(str(it["caveat"]), sec_flags) if it.get("caveat") else None,
            )
            for it in raw_lst
        ]

    action_plan = ActionPlan(
        plan_id=str(ap_in["plan_id"]),
        title=_sanitize_str(str(ap_in["title"]), sec_flags),
        user_business_context=_sanitize_str(str(ap_in["user_business_context"]), sec_flags),
        no_fabricated_metrics_disclaimer=_sanitize_str(str(ap_in["no_fabricated_metrics_disclaimer"]), sec_flags),
        direct_from_video=_parse_act_list(ap_in["direct_from_video"]),
        derived_from_evidence=_parse_act_list(ap_in["derived_from_evidence"]),
        user_scenario_recommendations=_parse_act_list(ap_in["user_scenario_recommendations"]),
    )

    quiz_items = [
        QuizItem(
            quiz_id=str(qz_in["quiz_id"]),
            core_topic_tag=_sanitize_str(str(qz_in["core_topic_tag"]), sec_flags),
            question=_sanitize_str(str(qz_in["question"]), sec_flags),
            options={k: _sanitize_str(str(v), sec_flags) for k, v in dict(qz_in["options"]).items()},  # type: ignore[arg-type]
            correct_option=str(qz_in["correct_option"]),  # type: ignore[arg-type]
            answer_rationale=_sanitize_str(str(qz_in["answer_rationale"]), sec_flags),
            source_timestamp_hms=str(qz_in["source_timestamp_hms"]),
            source_claim_id=str(qz_in["source_claim_id"]),
            evidence_ref_ids=[str(x) for x in qz_in["evidence_ref_ids"]],
            wrong_option_explanations={
                str(wk): _sanitize_str(str(wv), sec_flags)
                for wk, wv in dict(qz_in["wrong_option_explanations"]).items()
            },
            reinforcement_advice=_sanitize_str(str(qz_in["reinforcement_advice"]), sec_flags),
        )
        for qz_in in (spec.get("quiz_items") or [])
    ]

    unverified_items = [
        UnverifiedItem(
            item_id=str(uv_in["item_id"]),
            category=str(uv_in["category"]),  # type: ignore[arg-type]
            summary=_sanitize_str(str(uv_in["summary"]), sec_flags),
            timestamp_hms=str(uv_in["timestamp_hms"]),
            evidence_ref_ids=[str(x) for x in uv_in["evidence_ref_ids"]],
            verification_suggestion=_sanitize_str(str(uv_in["verification_suggestion"]), sec_flags),
        )
        for uv_in in (spec.get("unverified_items") or [])
    ]

    source_rec = SourceRecord(
        source_id=source_id,
        job_id=job_id,
        file_name=str(meta["file_name"]),
        source_type="online_url" if meta.get("source_type") == "online_url" else "local_file",
        source_sha256=str(meta["sha256"]),
        duration_s=duration_s,
        duration_ms=duration_ms,
        width=int(meta["width"]),
        height=int(meta["height"]),
        language=str(norm_tx.get("language") or "zh"),
        domain_id=domain_cfg.domain_id,
        transcript_source=str(norm_tx.get("transcript_source") or "unknown"),
        manifest_origin=manifest_origin,
        processing_mode="antigravity_cloud_multimodal_authorized",
    )

    return KnowledgeBundle(
        bundle_id=bundle_id,
        course_title=_sanitize_str(str(spec["course_title"]), sec_flags),
        one_sentence_takeaway=_sanitize_str(str(spec["one_sentence_takeaway"]), sec_flags),
        target_audience=_sanitize_list(list(spec["target_audience"]), sec_flags),
        course_architecture_summary=_sanitize_str(str(spec["course_architecture_summary"]), sec_flags),
        source=source_rec,
        evidence_refs=evidence_refs,
        chapters=chapters,
        claims=claims,
        atomic_notes=atomic_notes,
        sops=sops,
        case_studies=cases,
        independent_judgments=judgments,
        action_plan=action_plan,
        quiz_items=quiz_items,
        unverified_items=unverified_items,
        security_flags=sorted(sec_flags),
    )


def generate_knowledge_draft_package(
    settings: Settings,
    *,
    job_id: str,
    domain_id: str | None = None,
    mode: str = "local_extractive",  # "local_extractive" | "antigravity_cloud_multimodal"
    curated_spec: dict[str, object] | None = None,
    user_cloud_authorization: UserCloudAuthorization | None = None,
    is_synthetic_test_data: bool = False,
    user_business_context: str = "通用学习与实操复盘场景（不预设未经证实的业务数据）",
    auto_migrate_legacy_s1: bool = False,
    overwrite_existing: bool = False,
) -> KnowledgeGenerationOutcome:
    """Validate S1/S2 evidence bundle, enforce cloud gate, render S2 drafts to ``review/<job_id>/``, and audit."""
    vault_snap_before = snapshot_directory_state(settings.vault_path)
    evidence_bundle_dir = settings.workspace_dir / "jobs" / job_id
    if not evidence_bundle_dir.is_dir():
        raise FileNotFoundError(f"Evidence bundle directory not found: {evidence_bundle_dir}")

    # Step 1: Legacy S1 migration if explicitly opted-in and manifest.json is absent
    manifest_file = evidence_bundle_dir / "manifest.json"
    if auto_migrate_legacy_s1 and not manifest_file.exists():
        migrate_legacy_s1_evidence_bundle(evidence_bundle_dir)

    # Step 2: Strict evidence bundle cryptographic & structural integrity check
    integrity_rep = verify_evidence_bundle_integrity(evidence_bundle_dir, require_manifest=True)
    if not integrity_rep.valid:
        raise EvidenceIntegrityError(
            "evidence_bundle_invalid",
            f"Evidence bundle '{job_id}' failed integrity check: {'; '.join(integrity_rep.errors)}",
        )

    qr = json.loads((evidence_bundle_dir / "quality_report.json").read_text(encoding="utf-8"))
    if not qr.get("candidate_ready_for_s2_review", False) or qr.get("overall_status") == "fail":
        raise EvidenceIntegrityError(
            "s1_quality_gate_rejected",
            f"Evidence bundle '{job_id}' failed S1 quality gate (overall_status={qr.get('overall_status')!r}) and cannot generate S2 knowledge.",
        )

    # Step 3: Cloud Model Authorization Gate (Task F)
    tier = "antigravity_cloud_multimodal" if (mode == "antigravity_cloud_multimodal" or curated_spec is not None) else "local_deterministic"
    try:
        auth_state = check_cloud_model_authorization(
            settings,
            processing_tier=tier,
            is_synthetic_test_data=is_synthetic_test_data,
            user_authorization=user_cloud_authorization,
        )
    except CloudAuthorizationError as auth_exc:
        return KnowledgeGenerationOutcome(
            job_id=job_id,
            status="pending_authorization",
            review_dir=None,
            quality_gate_status="not_run",
            authorization_state={
                "status": "pending_user_authorization",
                "message": str(auth_exc),
                "required_disclosure": {
                    "data_types": ["transcript_segments", "selected_keyframe_images"],
                    "purpose": "S2 evidence cross-verification and Obsidian knowledge draft generation",
                    "target_service": "Google Antigravity Cloud Multimodal Session",
                },
            },
            review_result=None,
            written_files={},
        )

    if tier == "antigravity_cloud_multimodal" and curated_spec is None:
        raise ValueError(
            "antigravity_cloud_multimodal mode requires curated_spec JSON produced by the active Antigravity session "
            "(standalone Python CLI intentionally does not embed hidden paid cloud API calls)."
        )

    # Step 4: Load domain configuration (generic, no hardcoded 1688 logic)
    eff_domain_id = (domain_id or settings.default_domain or "general").strip()
    domains_dir = settings.project_root / "config" / "domains"
    domain_cfg = load_domain_config(eff_domain_id, domains_dir)

    raw_tx_path = evidence_bundle_dir / "transcript.json"
    raw_tx_sha_before = compute_sha256(raw_tx_path)

    # Extract optional visual frame text map & curated term overrides if supplied in curated_spec
    visual_texts: dict[str, str] = {}
    term_overrides: list[VerifiedTermOverride] = []
    if curated_spec is not None:
        for fp, ftxt in dict(curated_spec.get("visual_frame_texts") or {}).items():
            visual_texts[str(fp)] = str(ftxt)
        for ov_in in curated_spec.get("verified_term_overrides") or []:
            seg_idx_raw = ov_in.get("segment_indices")
            seg_tuple = tuple(int(i) for i in seg_idx_raw) if isinstance(seg_idx_raw, list) else None
            term_overrides.append(
                VerifiedTermOverride(
                    wrong_phrase=str(ov_in["wrong_phrase"]),
                    corrected_phrase=str(ov_in["corrected_phrase"]),
                    reason=str(ov_in["reason"]),
                    supporting_evidence=str(ov_in["supporting_evidence"]),
                    confidence_status=str(ov_in.get("confidence_status") or "visual_confirmed"),
                    segment_indices=seg_tuple,
                    apply_replacement=bool(ov_in.get("apply_replacement", True)),
                )
            )

    # Step 5: Read-only transcript normalization & evidence-gated correction logging
    norm_tx, corr_log = normalize_transcript_with_domain(
        raw_transcript_path=raw_tx_path,
        domain_config=domain_cfg,
        visual_frame_texts=visual_texts,
        verified_overrides=term_overrides,
    )

    meta = json.loads((evidence_bundle_dir / "metadata.json").read_text(encoding="utf-8"))
    timeline = json.loads((evidence_bundle_dir / "timeline.json").read_text(encoding="utf-8"))
    sec_flags: set[str] = set(norm_tx.get("security_flags") or [])  # type: ignore[arg-type]

    # Step 6: Build structured KnowledgeBundle
    if curated_spec is not None:
        bundle = _build_bundle_from_curated_spec(
            spec=curated_spec,
            job_id=job_id,
            meta=meta,
            norm_tx=norm_tx,
            timeline=timeline,
            manifest_origin=str(integrity_rep.manifest_origin or "generated_at_capture"),
            domain_cfg=domain_cfg,
            sec_flags=sec_flags,
        )
    else:
        bundle = _build_local_extractive_bundle(
            job_id=job_id,
            meta=meta,
            norm_tx=norm_tx,
            corr_log=corr_log,
            timeline=timeline,
            manifest_origin=str(integrity_rep.manifest_origin or "generated_at_capture"),
            domain_cfg=domain_cfg,
            user_business_context=user_business_context,
            sec_flags=sec_flags,
        )

    # Step 7: Render Obsidian draft package into review/<job_id>/ (protecting existing drafts first!)
    review_job_dir = settings.review_dir / job_id
    sentinel_index = review_job_dir / "00_知识包索引.md"
    if sentinel_index.exists() and not overwrite_existing:
        from .rendering import DraftOverwriteProtectionError

        raise DraftOverwriteProtectionError(
            f"Knowledge draft package already exists at {review_job_dir}. "
            "Pass --overwrite-draft / overwrite_existing=True to regenerate safely."
        )

    norm_segs_list: list[dict[str, object]] = list(norm_tx.get("segments") or [])  # type: ignore[arg-type]
    ev_map_doc = stage_referenced_assets_and_build_evidence_map(
        evidence_bundle_dir=evidence_bundle_dir,
        review_job_dir=review_job_dir,
        evidence_refs=bundle.evidence_refs,
        normalized_segments=norm_segs_list,
    )

    written_files = render_obsidian_draft_package(
        bundle=bundle,
        normalized_transcript=norm_tx,
        correction_log=corr_log,
        evidence_map_doc=ev_map_doc,
        review_job_dir=review_job_dir,
        default_tags=domain_cfg.default_tags,
        overwrite_existing=overwrite_existing,
    )

    # Step 8: Deterministic 12-point S2 quality & boundary audit -> review_report.json
    review_result = audit_rendered_draft_package(
        job_id=job_id,
        evidence_bundle_dir=evidence_bundle_dir,
        review_job_dir=review_job_dir,
        raw_transcript_sha256_before=raw_tx_sha_before,
        vault_snapshot_before=vault_snap_before,
        vault_path=settings.vault_path,
    )
    review_report_payload = {
        **review_result.model_dump(mode="json"),
        "authorization_state": auth_state,
    }
    (review_job_dir / "review_report.json").write_text(
        json.dumps(review_report_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    written_files["review_report_json"] = "review_report.json"

    final_status = "completed" if review_result.quality_gate_status == "pass" else "failed_quality_gate"
    return KnowledgeGenerationOutcome(
        job_id=job_id,
        status=final_status,
        review_dir=review_job_dir,
        quality_gate_status=review_result.quality_gate_status,
        authorization_state=auth_state,
        review_result=review_result,
        written_files=written_files,
    )
