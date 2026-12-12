"""Obsidian-compatible UTF-8 Markdown draft renderer targeting ``review/<job_id>/`` (Tasks K & L).

Invariants:
- All outputs are confined strictly inside ``settings.review_dir / job_id``.
- **ZERO** writes or modifications are ever performed against ``settings.vault_path``.
- Every Markdown note carries UTF-8 YAML Frontmatter with ``review_status: pending`` (never
  marked as formally approved/ingested into Vault).
- Atomic notes, SOPs, and Case Studies use human-readable Chinese titles as filenames, keeping
  stable machine IDs inside YAML Frontmatter.
- All keyframe embeds use portable relative paths (``assets/<frame>.jpg`` from root notes and
  ``../assets/<frame>.jpg`` from subdirectory notes)—zero absolute machine paths.
- Refuses to overwrite an existing ``review/<job_id>/`` draft directory unless
  ``overwrite_existing=True`` is explicitly passed (Task P.18 duplicate-generation protection).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path

from ..paths import PathBoundaryError, is_reparse_point, validate_single_segment_name
from .schema import (
    SOP,
    AtomicNote,
    CaseStudy,
    ContentType,
    EvidenceRef,
    EvidenceStatus,
    KnowledgeBundle,
    KnowledgeClaim,
)

_ILLEGAL_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

CONTENT_TYPE_ZH: dict[ContentType, str] = {
    ContentType.INSTRUCTOR_OPINION: "讲师观点 (instructor_opinion)",
    ContentType.PLATFORM_RULE: "视频所述平台规则 (platform_rule)",
    ContentType.PRACTICAL_METHOD: "实操方法 (practical_method)",
    ContentType.CASE_OBSERVATION: "案例观察 (case_observation)",
    ContentType.MODEL_ANALYSIS: "模型独立分析 (model_analysis)",
    ContentType.ACTION_RECOMMENDATION: "执行建议 (action_recommendation)",
}

EVIDENCE_STATUS_ZH: dict[EvidenceStatus, str] = {
    EvidenceStatus.SOURCE_SUPPORTED: "原始资料支持 (source_supported)",
    EvidenceStatus.MODEL_INFERRED: "模型合理推断 (model_inferred)",
    EvidenceStatus.UNVERIFIED: "待验证 / 尚无充分证据 (unverified)",
    EvidenceStatus.EXTERNALLY_VERIFIED: "外部可信来源已核验 (externally_verified)",
}


class DraftOverwriteProtectionError(FileExistsError):
    """Raised when ``review/<job_id>/`` already contains draft notes and overwrite is not authorized."""


def sanitize_human_chinese_filename(title: str, *, used_names: set[str]) -> str:
    """Convert a human-readable Chinese title into a safe Windows single-segment filename stem."""
    cleaned = _ILLEGAL_FILENAME_CHARS_RE.sub(" ", title).strip().rstrip(". ")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        cleaned = "未命名知识条目"
    if len(cleaned) > 48:
        cleaned = cleaned[:48].rstrip(". ")

    candidate = cleaned
    suffix_idx = 2
    while candidate.lower() in used_names:
        candidate = f"{cleaned}_{suffix_idx}"
        suffix_idx += 1

    validate_single_segment_name(f"{candidate}.md")
    used_names.add(candidate.lower())
    return candidate


def _yaml_quote(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def _render_frontmatter(
    *,
    knowledge_id: str,
    title: str,
    note_type: str,
    domain: str,
    tags: list[str],
    source_job_id: str,
    source_file: str,
    source_timestamp: str,
    evidence_status: str,
    content_type: str | None = None,
) -> str:
    clean_tags = [t.strip() for t in tags if t.strip()] or [domain]
    lines = [
        "---",
        f"knowledge_id: {_yaml_quote(knowledge_id)}",
        f"title: {_yaml_quote(title)}",
        f"note_type: {_yaml_quote(note_type)}",
        f"domain: {_yaml_quote(domain)}",
        "tags:",
        *(f"  - {_yaml_quote(t)}" for t in clean_tags),
        f"source_job_id: {_yaml_quote(source_job_id)}",
        f"source_video: {_yaml_quote(source_file)}",
        f"source_timestamp: {_yaml_quote(source_timestamp)}",
        f"evidence_status: {_yaml_quote(evidence_status)}",
    ]
    if content_type:
        lines.append(f"content_type: {_yaml_quote(content_type)}")
    lines.extend(
        [
            'review_status: "pending"',
            'stage: "S2_review_draft"',
            "---",
            "",
        ]
    )
    return "\n".join(lines)


def _format_evidence_citations(
    ref_ids: list[str],
    ev_map: dict[str, EvidenceRef],
    *,
    from_subdir: bool = False,
    embed_first_image: bool = False,
) -> str:
    lines: list[str] = []
    embedded_img = False
    img_prefix = "../" if from_subdir else ""

    for rid in ref_ids:
        ev = ev_map.get(rid)
        if ev is None:
            continue
        seg_desc = f"字幕段 #{','.join(str(i) for i in ev.segment_ids)}" if ev.segment_ids else "纯画面证据"
        asset_part = ""
        if ev.asset_rel_path:
            rel_link = f"{img_prefix}{ev.asset_rel_path}"
            asset_part = f" | 关键帧：[截图 {ev.timestamp_hms}]({rel_link})"
        excerpt = f" — “{ev.speech_excerpt}”" if ev.speech_excerpt else ""
        vis = f"（画面要点：{ev.visual_observation}）" if ev.visual_observation else ""
        lines.append(f"- `[{ev.timestamp_hms}]` (`{ev.evidence_id}`, {seg_desc}{asset_part}){excerpt}{vis}")
        if ev.visual_speech_conflict:
            lines.append(f"  - ⚠️ **口述与画面差异记录**：{ev.visual_speech_conflict}")

        if embed_first_image and not embedded_img and ev.asset_rel_path:
            rel_img = f"{img_prefix}{ev.asset_rel_path}"
            lines.append(f"\n![关键帧证据 {ev.timestamp_hms}]({rel_img})\n")
            embedded_img = True

    return "\n".join(lines) if lines else "- （无关联证据项）"


def _write_utf8_atomic(path: Path, content: str) -> None:
    if path.exists() and is_reparse_point(path):
        raise PathBoundaryError(f"Refusing to write through symlink/reparse point: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"._tmp_{uuid.uuid4().hex}.tmp"
    try:
        tmp.write_text(content, encoding="utf-8", newline="\n")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def render_obsidian_draft_package(
    *,
    bundle: KnowledgeBundle,
    normalized_transcript: dict[str, object],
    correction_log: dict[str, object],
    evidence_map_doc: dict[str, object],
    review_job_dir: Path,
    default_tags: tuple[str, ...] = (),
    overwrite_existing: bool = False,
) -> dict[str, str]:
    """Render all S2 Markdown drafts & JSON files into ``review/<job_id>/``.

    Returns a mapping ``{logical_key: relative_posix_path}`` of written files.
    """
    if review_job_dir.exists() and is_reparse_point(review_job_dir):
        raise PathBoundaryError(f"Review output directory is an unsafe reparse point: {review_job_dir}")

    sentinel_index = review_job_dir / "00_知识包索引.md"
    if sentinel_index.exists() and not overwrite_existing:
        raise DraftOverwriteProtectionError(
            f"Knowledge draft package already exists at {review_job_dir}. "
            "Pass --overwrite-draft / overwrite_existing=True to regenerate safely."
        )

    for sub in ("03_原子知识", "04_实操SOP", "05_案例分析", "assets"):
        sub_p = review_job_dir / sub
        sub_p.mkdir(parents=True, exist_ok=True)
        if is_reparse_point(sub_p):
            raise PathBoundaryError(f"Review subdirectory is an unsafe reparse point: {sub_p}")

    # Sync asset_rel_path onto EvidenceRef map from evidence_map_doc
    staged_lookup = {
        str(item["evidence_id"]): item.get("asset_rel_path")
        for item in (evidence_map_doc.get("evidence_refs") or [])
        if isinstance(item, dict)
    }
    ev_by_id: dict[str, EvidenceRef] = {}
    for ev in bundle.evidence_refs:
        upd_asset = staged_lookup.get(ev.evidence_id) or ev.asset_rel_path
        ev_by_id[ev.evidence_id] = ev.model_copy(update={"asset_rel_path": upd_asset})

    claim_by_id: dict[str, KnowledgeClaim] = {c.claim_id: c for c in bundle.claims}
    base_tags = list(dict.fromkeys([bundle.source.domain_id, *default_tags]))

    # Pre-allocate human-readable Chinese stems for Atomic Notes, SOPs, and Case Studies
    used_atomic_stems: set[str] = set()
    atomic_stem_map: dict[str, str] = {}
    title_to_stem_lookup: dict[str, str] = {}
    for atm in bundle.atomic_notes:
        stem = sanitize_human_chinese_filename(atm.title, used_names=used_atomic_stems)
        atomic_stem_map[atm.knowledge_id] = stem
        title_to_stem_lookup[atm.title] = stem

    used_sop_stems: set[str] = set()
    sop_stem_map: dict[str, str] = {
        s.sop_id: sanitize_human_chinese_filename(s.title, used_names=used_sop_stems) for s in bundle.sops
    }

    used_case_stems: set[str] = set()
    case_stem_map: dict[str, str] = {
        c.case_id: sanitize_human_chinese_filename(c.title, used_names=used_case_stems) for c in bundle.case_studies
    }

    written_files: dict[str, str] = {}

    # 1. Render 03_原子知识/*.md
    for atm in bundle.atomic_notes:
        stem = atomic_stem_map[atm.knowledge_id]
        first_ev = ev_by_id[atm.evidence_ref_ids[0]]
        fm = _render_frontmatter(
            knowledge_id=atm.knowledge_id,
            title=atm.title,
            note_type="atomic_note",
            domain=atm.domain,
            tags=list(dict.fromkeys([*base_tags, *atm.tags])),
            source_job_id=bundle.source.job_id,
            source_file=bundle.source.file_name,
            source_timestamp=first_ev.timestamp_hms,
            evidence_status=atm.evidence_status.value,
            content_type=atm.content_type.value,
        )
        rel_links = [
            f"- [[{title_to_stem_lookup.get(rt, rt)}]]"
            for rt in atm.related_note_titles
            if rt.strip()
        ] or ["- [[02_核心知识笔记]]"]

        caveat_block = (
            f"\n> [!WARNING] 待核实规则/边界提示\n> {atm.verification_caveat}\n"
            if atm.verification_caveat
            else ""
        )
        body = "\n".join(
            [
                fm.rstrip(),
                f"# {atm.title}",
                "",
                f"- **内容类型**：{CONTENT_TYPE_ZH[atm.content_type]}",
                f"- **证据状态**：{EVIDENCE_STATUS_ZH[atm.evidence_status]}",
                "- **当前审核状态**：`pending`（S2 待审核草稿，未入正式库）",
                caveat_block.rstrip() if caveat_block else "",
                "## 1. 核心定义",
                atm.definition,
                "",
                "## 2. 核心原理与底层逻辑",
                atm.core_principle,
                "",
                "## 3. 适用条件",
                *(f"- {c}" for c in atm.applicable_conditions),
                "",
                "## 4. 实操与落地方法",
                *(f"- {m}" for m in atm.operation_methods),
                "",
                "## 5. 局限性与风险提示",
                *(f"- {r}" for r in atm.limitations_and_risks),
                "",
                "## 6. 原始证据回溯",
                _format_evidence_citations(atm.evidence_ref_ids, ev_by_id, from_subdir=True, embed_first_image=True),
                "",
                "## 7. 关联知识链接建议",
                *rel_links,
                "",
            ]
        )
        rel_p = f"03_原子知识/{stem}.md"
        _write_utf8_atomic(review_job_dir / Path(rel_p), body)
        written_files[f"atomic:{atm.knowledge_id}"] = rel_p

    # 2. Render 04_实操SOP/*.md (or an honest placeholder README if course contains zero concrete SOPs)
    for sop in bundle.sops:
        stem = sop_stem_map[sop.sop_id]
        first_ev = ev_by_id[sop.evidence_ref_ids[0]]
        fm = _render_frontmatter(
            knowledge_id=sop.sop_id,
            title=sop.title,
            note_type="sop",
            domain=sop.domain,
            tags=list(dict.fromkeys([*base_tags, *sop.tags, "SOP"])),
            source_job_id=bundle.source.job_id,
            source_file=bundle.source.file_name,
            source_timestamp=first_ev.timestamp_hms,
            evidence_status=sop.evidence_status.value,
            content_type=sop.content_type.value,
        )
        step_lines: list[str] = []
        for st in sop.steps:
            ui_badge = "（画面已核实入口）" if st.ui_path_verified_on_screen else "（讲师口述方法，未演示具体后台点击路径）"
            step_lines.append(f"### 步骤 {st.step_number}：{st.title} `[{st.timestamp_hms}]` {ui_badge}")
            step_lines.append(st.action_detail)
            step_lines.append("")
            step_lines.append(_format_evidence_citations(st.evidence_ref_ids, ev_by_id, from_subdir=True))
            step_lines.append("")

        caveat_block = f"\n> [!WARNING] 验证边界提示\n> {sop.verification_caveat}\n" if sop.verification_caveat else ""
        body = "\n".join(
            [
                fm.rstrip(),
                f"# {sop.title}",
                "",
                f"- **内容类型**：{CONTENT_TYPE_ZH[sop.content_type]}",
                f"- **证据状态**：{EVIDENCE_STATUS_ZH[sop.evidence_status]}",
                "- **审核状态**：`pending`",
                caveat_block.rstrip() if caveat_block else "",
                "## 1. 使用场景",
                sop.usage_scenario,
                "",
                "## 2. 前置条件",
                *(f"- {p}" for p in sop.prerequisites),
                "",
                "## 3. 输入与输出",
                "- **输入准备**：" + "；".join(sop.inputs),
                "- **预期产出**：" + "；".join(sop.outputs),
                "",
                "## 4. 标准操作步骤",
                *step_lines,
                "## 5. 注意事项（禁止编造后台路径原则）",
                *(f"- {n}" for n in sop.precautions),
                "",
                "## 6. 验收标准",
                *(f"- [ ] {ac}" for ac in sop.acceptance_criteria),
                "",
                "## 7. 关键证据与画面回溯",
                _format_evidence_citations(sop.evidence_ref_ids, ev_by_id, from_subdir=True, embed_first_image=True),
                "",
            ]
        )
        rel_p = f"04_实操SOP/{stem}.md"
        _write_utf8_atomic(review_job_dir / Path(rel_p), body)
        written_files[f"sop:{sop.sop_id}"] = rel_p

    # 3. Render 05_案例分析/*.md
    for cs in bundle.case_studies:
        stem = case_stem_map[cs.case_id]
        first_ev = ev_by_id[cs.evidence_ref_ids[0]]
        fm = _render_frontmatter(
            knowledge_id=cs.case_id,
            title=cs.title,
            note_type="case_study",
            domain=cs.domain,
            tags=list(dict.fromkeys([*base_tags, *cs.tags, "案例分析"])),
            source_job_id=bundle.source.job_id,
            source_file=bundle.source.file_name,
            source_timestamp=first_ev.timestamp_hms,
            evidence_status=cs.evidence_status.value,
            content_type=cs.content_type.value,
        )
        body = "\n".join(
            [
                fm.rstrip(),
                f"# {cs.title}",
                "",
                f"- **内容类型**：{CONTENT_TYPE_ZH[cs.content_type]}",
                f"- **证据状态**：{EVIDENCE_STATUS_ZH[cs.evidence_status]}",
                "- **审核状态**：`pending`",
                "",
                "## 1. 案例背景",
                cs.scenario_background,
                "",
                "## 2. 原片观察事实",
                *(f"- {f}" for f in cs.observed_facts),
                "",
                "## 3. 核心启示与可迁移经验",
                *(f"- {k}" for k in cs.key_lessons),
                "",
                "## 4. 适用边界与局限",
                *(f"- {lim}" for lim in cs.applicability_and_limits),
                "",
                "## 5. 原始证据回溯",
                _format_evidence_citations(cs.evidence_ref_ids, ev_by_id, from_subdir=True, embed_first_image=True),
                "",
            ]
        )
        rel_p = f"05_案例分析/{stem}.md"
        _write_utf8_atomic(review_job_dir / Path(rel_p), body)
        written_files[f"case:{cs.case_id}"] = rel_p

    # 4. Render 01_课程概览.md
    fm_overview = _render_frontmatter(
        knowledge_id=f"{bundle.bundle_id}_overview",
        title=f"{bundle.course_title} — 课程概览",
        note_type="course_overview",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "课程概览"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.SOURCE_SUPPORTED.value,
    )
    ch_table_lines = [
        "| 章节 | 时间区间 | 章节标题 | 核心摘要 |",
        "| :---: | :---: | :--- | :--- |",
    ]
    for ch in bundle.chapters:
        ch_table_lines.append(
            f"| 第 {ch.index} 章 | `{ch.start_hms} – {ch.end_hms}` | {ch.title} | {ch.summary} |"
        )

    overview_md = "\n".join(
        [
            fm_overview.rstrip(),
            f"# {bundle.course_title} — 课程概览",
            "",
            "> [!NOTE] 一句话核心主旨",
            f"> {bundle.one_sentence_takeaway}",
            "",
            "## 1. 来源与处理元数据",
            f"- **来源视频**：`{bundle.source.file_name}`（SHA-256: `{bundle.source.source_sha256[:16]}...`）",
            f"- **视频时长 / 分辨率**：`{bundle.source.duration_s:.1f} 秒` / `{bundle.source.width}x{bundle.source.height}`",
            f"- **转写来源 / 处理模式**：`{bundle.source.transcript_source}` / `{bundle.source.processing_mode}`",
            f"- **领域配置**：`{bundle.source.domain_id}`",
            "- **当前审核状态**：`pending`（仅位于 `review/` 审核区，未写入正式 Obsidian Vault）",
            "",
            "## 2. 适用人群与学习目标",
            *(f"- {aud}" for aud in bundle.target_audience),
            "",
            "## 3. 课程整体知识体系架构",
            bundle.course_architecture_summary,
            "",
            "## 4. 章节时间轴总览（严格基于真实时间戳）",
            *ch_table_lines,
            "",
            "## 5. 下游导航",
            "- 深度笔记：[[02_核心知识笔记]]",
            "- 批判性评估：[[06_独立判断]]",
            "- 落地执行：[[07_行动方案]]",
            "- 自测检验：[[08_知识测评]]",
            "- 存疑与待核实清单：[[09_待验证问题]]",
            "",
        ]
    )
    _write_utf8_atomic(review_job_dir / "01_课程概览.md", overview_md)
    written_files["overview"] = "01_课程概览.md"

    # 5. Render 02_核心知识笔记.md
    fm_notes = _render_frontmatter(
        knowledge_id=f"{bundle.bundle_id}_core_notes",
        title=f"{bundle.course_title} — 核心知识笔记",
        note_type="core_course_notes",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "核心笔记"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.SOURCE_SUPPORTED.value,
    )
    chapter_blocks: list[str] = []
    for ch in bundle.chapters:
        chapter_blocks.append(f"## 第 {ch.index} 章：{ch.title} (`{ch.start_hms} – {ch.end_hms}`)")
        chapter_blocks.append("")
        chapter_blocks.append(f"**章节摘要**：{ch.summary}")
        chapter_blocks.append("")
        chapter_blocks.append("### 核心知识陈述与证据分级")
        for cid in ch.claim_ids:
            cl = claim_by_id[cid]
            badge = f"`{cl.content_type.value}` × `{cl.evidence_status.value}`"
            chapter_blocks.append(f"- **[{cl.claim_id}]** ({badge}) {cl.statement}")
            if cl.verification_caveat:
                chapter_blocks.append(f"  - ⚠️ *验证边界说明*：{cl.verification_caveat}")
            if cl.visual_conflict_note:
                chapter_blocks.append(f"  - 🔍 *口述与画面差异*：{cl.visual_conflict_note}")
        chapter_blocks.append("")
        if ch.limitations:
            chapter_blocks.append("### 识别或验证限制")
            for lim in ch.limitations:
                chapter_blocks.append(f"- {lim}")
            chapter_blocks.append("")
        chapter_blocks.append("### 本章关联证据（字幕时间戳与关键帧）")
        chapter_blocks.append(
            _format_evidence_citations(ch.evidence_ref_ids, ev_by_id, from_subdir=False, embed_first_image=True)
        )
        chapter_blocks.append("")

    core_notes_md = "\n".join(
        [
            fm_notes.rstrip(),
            f"# {bundle.course_title} — 核心知识笔记",
            "",
            "> [!IMPORTANT] 证据分级阅读提示",
            "> 本笔记严格区分 **内容类型**（讲师观点 / 视频所述平台规则 / 实操方法 / 案例观察 / 模型分析）与 **证据状态**（`source_supported` 原片支持 / `model_inferred` 模型推断 / `unverified` 待验证 / `externally_verified` 外部官方已核实）。**凡讲师口述的平台规则，未经官方现行文档交叉核验前均不等同于平台现行官方规则。**",
            "",
            *chapter_blocks,
        ]
    )
    _write_utf8_atomic(review_job_dir / "02_核心知识笔记.md", core_notes_md)
    written_files["core_notes"] = "02_核心知识笔记.md"

    # 6. Render 06_独立判断.md
    fm_judg = _render_frontmatter(
        knowledge_id=f"{bundle.bundle_id}_judgment",
        title=f"{bundle.course_title} — 独立判断与边界审视",
        note_type="independent_judgment",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "独立判断"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.MODEL_INFERRED.value,
        content_type=ContentType.MODEL_ANALYSIS.value,
    )
    judg_blocks: list[str] = []
    for idx_j, jd in enumerate(bundle.independent_judgments, start=1):
        judg_blocks.extend(
            [
                f"## {idx_j}. {jd.topic}",
                f"- **标识**：`{jd.content_type.value}` × `{jd.evidence_status.value}`（模型独立审视，非视频原文陈述）",
                f"- **原片讲师立场**：{jd.instructor_position}",
                f"- **独立分析判断**：{jd.independent_assessment}",
                "- **潜在盲区与适用风险**：",
                *(f"  - {rk}" for rk in jd.blind_spots_or_risks),
                "- **对应原片依据**：",
                _format_evidence_citations(jd.evidence_ref_ids, ev_by_id, from_subdir=False),
                "",
            ]
        )
    _write_utf8_atomic(
        review_job_dir / "06_独立判断.md",
        "\n".join(
            [
                fm_judg.rstrip(),
                f"# {bundle.course_title} — 独立判断与边界审视",
                "",
                "> [!NOTE] 模型独立分析声明",
                "> 本文全部判断均显式标记为 `model_analysis` × `model_inferred`，旨在帮使用者识别讲师经验结论的适用前提、时效风险与幸存者偏差，绝不冒充视频原话。",
                "",
                *judg_blocks,
            ]
        ),
    )
    written_files["independent_judgment"] = "06_独立判断.md"

    # 7. Render 07_行动方案.md
    ap = bundle.action_plan
    fm_act = _render_frontmatter(
        knowledge_id=ap.plan_id,
        title=ap.title,
        note_type="action_plan",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "行动方案"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.MODEL_INFERRED.value,
        content_type=ContentType.ACTION_RECOMMENDATION.value,
    )

    def _fmt_act_items(items) -> list[str]:
        out: list[str] = []
        for ai in items:
            out.append(
                f"- [ ] **{ai.action}** (`{ai.content_type.value}` × `{ai.evidence_status.value}`)"
            )
            out.append(f"  - *执行依据*：{ai.rationale}")
            if ai.caveat:
                out.append(f"  - *注意边界*：{ai.caveat}")
            for rid in ai.evidence_ref_ids:
                ev = ev_by_id.get(rid)
                if ev:
                    out.append(f"  - *回溯锚点*：`[{ev.timestamp_hms}]` (`{ev.evidence_id}`)")
        return out

    action_md = "\n".join(
        [
            fm_act.rstrip(),
            f"# {ap.title}",
            "",
            f"- **目标业务背景**：{ap.user_business_context}",
            f"- **真实数据红线声明**：{ap.no_fabricated_metrics_disclaimer}",
            "",
            "## 一、视频直接提出的方法（`source_supported` 原片直接支撑）",
            *_fmt_act_items(ap.direct_from_video),
            "",
            "## 二、根据现有证据推导的方法（`model_inferred` 基于原片指标推导）",
            *_fmt_act_items(ap.derived_from_evidence),
            "",
            "## 三、针对用户业务场景的应用建议（`action_recommendation` × `model_inferred`）",
            *_fmt_act_items(ap.user_scenario_recommendations),
            "",
        ]
    )
    _write_utf8_atomic(review_job_dir / "07_行动方案.md", action_md)
    written_files["action_plan"] = "07_行动方案.md"

    # 8. Render 08_知识测评.md
    fm_quiz = _render_frontmatter(
        knowledge_id=f"{bundle.bundle_id}_quiz",
        title=f"{bundle.course_title} — 学习测评（单选）",
        note_type="learning_quiz",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "知识测评"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.SOURCE_SUPPORTED.value,
    )
    quiz_blocks: list[str] = []
    for q_idx, q in enumerate(bundle.quiz_items, start=1):
        quiz_blocks.extend(
            [
                f"## 第 {q_idx} 题（核心考点：{q.core_topic_tag}）",
                "",
                f"**题目**：{q.question}",
                "",
                *(f"- **{opt_k}**. {q.options[opt_k]}" for opt_k in ("A", "B", "C", "D")),
                "",
                "<details><summary>点击展开答案与证据解析</summary>",
                "",
                f"- **正确答案**：**{q.correct_option}**",
                f"- **答案依据**：{q.answer_rationale}",
                f"- **来源时间戳与陈述 ID**：`[{q.source_timestamp_hms}]`（关联 `{q.source_claim_id}` / `{','.join(q.evidence_ref_ids)}`）",
                "- **干扰项解析**：",
                *(f"  - **{wk}**：{wexp}" for wk, wexp in sorted(q.wrong_option_explanations.items())),
                f"- **强化学习建议**：{q.reinforcement_advice}",
                "",
                "</details>",
                "",
            ]
        )
    _write_utf8_atomic(
        review_job_dir / "08_知识测评.md",
        "\n".join(
            [
                fm_quiz.rstrip(),
                f"# {bundle.course_title} — 学习测评",
                "",
                f"- **本轮测评范围**：共 `{len(bundle.quiz_items)}` 道单选题（覆盖 `{len({q.core_topic_tag for q in bundle.quiz_items})}` 个核心知识点，严格遵循 ≤2 核心考点、≤3 题上限与“未经验证平台规则不作为绝对事实答案”规范）。",
                "",
                *quiz_blocks,
            ]
        ),
    )
    written_files["quiz"] = "08_知识测评.md"

    # 9. Render 09_待验证问题.md
    fm_unv = _render_frontmatter(
        knowledge_id=f"{bundle.bundle_id}_unverified",
        title=f"{bundle.course_title} — 待验证问题与存疑记录",
        note_type="unverified_register",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "待验证知识"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.UNVERIFIED.value,
    )
    unv_lines: list[str] = []
    if bundle.unverified_items:
        for u_idx, uv in enumerate(bundle.unverified_items, start=1):
            unv_lines.extend(
                [
                    f"## {u_idx}. [{uv.category}] `[{uv.timestamp_hms}]`",
                    f"- **存疑内容**：{uv.summary}",
                    f"- **建议核验方式**：{uv.verification_suggestion}",
                    "- **原始证据位置**：",
                    _format_evidence_citations(uv.evidence_ref_ids, ev_by_id, from_subdir=False),
                    "",
                ]
            )
    else:
        unv_lines.append("本次提炼未发现额外的未验证平台规则或存疑术语。")

    retained_entries = [
        e for e in (correction_log.get("entries") or []) if isinstance(e, dict) and e.get("applied") is False
    ]
    if retained_entries:
        unv_lines.append("## 附：证据不足保留原文的语音同音候选记录")
        for re_ent in retained_entries:
            unv_lines.append(
                f"- `[{re_ent.get('timestamp_hms')}]` 段 `#{re_ent.get('segment_id')}`：保留原文“{re_ent.get('original_text')}”（候选词：`{re_ent.get('candidate_term')}`，原因：{re_ent.get('reason')}）"
            )
        unv_lines.append("")

    _write_utf8_atomic(
        review_job_dir / "09_待验证问题.md",
        "\n".join(
            [
                fm_unv.rstrip(),
                f"# {bundle.course_title} — 待验证问题与存疑记录",
                "",
                "> [!WARNING] 隔离原则",
                "> 本清单收录所有讲师单方口述但未经平台现行官方文档验证的规则阈值、口述与课件画面差异点、以及因缺乏画面支撑而保留原文的语音同音候选。在完成核实前，不得将下列条目升格为确定性官方规则。",
                "",
                *unv_lines,
            ]
        ),
    )
    written_files["unverified"] = "09_待验证问题.md"

    # 10. Render 00_知识包索引.md
    fm_idx = _render_frontmatter(
        knowledge_id=bundle.bundle_id,
        title=f"{bundle.course_title} — S2 知识草稿包总索引",
        note_type="knowledge_package_index",
        domain=bundle.source.domain_id,
        tags=[*base_tags, "知识包索引"],
        source_job_id=bundle.source.job_id,
        source_file=bundle.source.file_name,
        source_timestamp="00:00:00",
        evidence_status=EvidenceStatus.SOURCE_SUPPORTED.value,
    )
    atomic_links = [
        f"- [[03_原子知识/{atomic_stem_map[a.knowledge_id]}|{a.title}]] (`{a.knowledge_id}`, `{a.evidence_status.value}`)"
        for a in bundle.atomic_notes
    ]
    sop_links = [
        f"- [[04_实操SOP/{sop_stem_map[s.sop_id]}|{s.title}]] (`{s.sop_id}`, `{s.evidence_status.value}`)"
        for s in bundle.sops
    ] or ["- （本课程未演示具体软件后台点击操作流程，按不编造原则未生成虚构后台路径 SOP）"]
    case_links = [
        f"- [[05_案例分析/{case_stem_map[c.case_id]}|{c.title}]] (`{c.case_id}`, `{c.evidence_status.value}`)"
        for c in bundle.case_studies
    ] or ["- （无独立案例记录）"]

    index_md = "\n".join(
        [
            fm_idx.rstrip(),
            f"# {bundle.course_title} — S2 知识草稿包索引",
            "",
            f"- **任务 ID (`job_id`)**：`{bundle.source.job_id}`",
            f"- **审核状态 (`review_status`)**：`pending`（仅保存于本地 `review/{bundle.source.job_id}/`，未写入正式 Obsidian Vault）",
            f"- **章节数 / 核心陈述数 / 原子知识数**：`{len(bundle.chapters)}` / `{len(bundle.claims)}` / `{len(bundle.atomic_notes)}`",
            f"- **SOP 数 / 案例数 / 测评题数 / 待验证项数**：`{len(bundle.sops)}` / `{len(bundle.case_studies)}` / `{len(bundle.quiz_items)}` / `{len(bundle.unverified_items)}`",
            "",
            "## 1. 主干课程文档",
            "- [[01_课程概览]]",
            "- [[02_核心知识笔记]]",
            "- [[06_独立判断]]",
            "- [[07_行动方案]]",
            "- [[08_知识测评]]",
            "- [[09_待验证问题]]",
            "",
            "## 2. 原子知识卡片（`03_原子知识/`）",
            *atomic_links,
            "",
            "## 3. 实操 SOP（`04_实操SOP/`）",
            *sop_links,
            "",
            "## 4. 案例分析（`05_案例分析/`）",
            *case_links,
            "",
            "## 5. 结构化机器可读审计文件",
            "- `knowledge_bundle.json`：完整 10 类知识实体结构化数据",
            "- `normalized_transcript.json`：简繁与术语标准化字幕（原 `transcript.json` 保持只读零修改）",
            "- `correction_log.json`：逐条术语纠偏与存疑保留审计日志",
            "- `evidence_map.json`：证据引用、关键帧副本哈希与口述/画面冲突映射表",
            "- `review_report.json`：12 项确定性质量门禁审核报告",
            "",
        ]
    )
    _write_utf8_atomic(sentinel_index, index_md)
    written_files["index"] = "00_知识包索引.md"

    # 11. Persist machine-readable JSON artifacts
    _write_utf8_atomic(
        review_job_dir / "knowledge_bundle.json",
        json.dumps(bundle.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
    )
    _write_utf8_atomic(
        review_job_dir / "normalized_transcript.json",
        json.dumps(normalized_transcript, ensure_ascii=False, indent=2) + "\n",
    )
    _write_utf8_atomic(
        review_job_dir / "correction_log.json",
        json.dumps(correction_log, ensure_ascii=False, indent=2) + "\n",
    )
    _write_utf8_atomic(
        review_job_dir / "evidence_map.json",
        json.dumps(evidence_map_doc, ensure_ascii=False, indent=2) + "\n",
    )
    written_files["knowledge_bundle_json"] = "knowledge_bundle.json"
    written_files["normalized_transcript_json"] = "normalized_transcript.json"
    written_files["correction_log_json"] = "correction_log.json"
    written_files["evidence_map_json"] = "evidence_map.json"

    return written_files
