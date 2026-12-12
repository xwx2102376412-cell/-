---
name: video-to-obsidian
description: Local evidence-grounded video processing and S2 Obsidian knowledge draft generation skill for Video-to-Obsidian (Windows PowerShell + faster-whisper + Antigravity multimodal review). Stops strictly at review/<job_id>/ in S2 without writing to the formal Obsidian Vault.
---

# Video-to-Obsidian Orchestration Skill (Stage S2)

> Upstream attribution: Incorporates Windows-hardened deterministic subtitle quality & scene-keyframe logic adapted from `Paldom/video-to-skill` (`576f5ea880f965091be26320065dd732ea483e50`, MIT License, Copyright (c) 2026 Paldom).

## 1. Trigger Conditions

Activate this skill when the user provides:
- A local video path (or video inside `inbox/`) to transcribe, extract keyframes, or distill into Obsidian knowledge drafts;
- An existing evidence bundle `job_id` under `workspace/jobs/<job_id>/` to verify and distill into structured S2 Markdown drafts (`review/<job_id>/`).

## 2. Explicit Separation of Responsibilities (No Fake Standalone LLM Claims)

1. **Deterministic Python CLI (`python -m src.cli`)**:
   - Performs media authorization, cross-process `WhisperProcessLock` locking, SQLite state tracking, local `faster-whisper` ASR, FFmpeg keyframe extraction, `manifest.json` SHA-256 verification, Traditional->Simplified script & evidence-gated terminology normalization, untrusted-input credential/injection sanitization, Obsidian Markdown rendering, and the 12-point `review_report.json` quality audit.
   - **Does NOT secretly call external paid OpenAI/Gemini APIs.** Without an Antigravity-session curated spec, `--mode local_extractive` produces a purely extractive baseline draft.
2. **Antigravity Multimodal Session (Agent Duty)**:
   - Performs pixel-level inspection of `frames/*.jpg` (PPT slides, tables, UI menus), speech-vs-visual cross-verification, chapter synthesis, atomic concept distillation, SOP extraction, critical independent judgment, action-plan tailoring, and single-choice quiz authoring, passing a structured JSON spec to `generate-knowledge --curated-spec ...` for deterministic verification and rendering.

## 3. Cloud Model Data-Transfer Authorization Gate (Mandatory)

When `allow_cloud_media_upload = false` (default):
- Before reading real course transcripts or keyframe screenshots into the Antigravity cloud model session, you **MUST** inform the user of:
  1. **Data types**: local subtitle text (`transcript.json`) and selected keyframe JPEGs (`frames/*.jpg`, never the raw `.mp4` video);
  2. **Processing purpose**: visual/speech cross-verification and S2 Obsidian draft generation stored strictly in local `review/<job_id>/`;
  3. **Target service**: active Google Antigravity Cloud Multimodal Session.
- Only after explicit user confirmation may you inspect real course frames/subtitles and pass `--user-cloud-authorized` to `generate-knowledge`. Without authorization, run `--mode local_extractive` or synthetic tests only and report `pending_authorization` (exit code `4`).

## 4. End-to-End Execution Workflow (Windows PowerShell)

```powershell
Set-Location "E:\Video-to-Obsidian"

# Step 1: Build or reuse manifest-sealed S1/S2 video evidence bundle
.\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample.mp4"

# Step 2: Verify cryptographic manifest & timestamp integrity (add --migrate-legacy-s1 for pre-S2 bundles)
.\.venv\Scripts\python.exe -m src.cli verify-evidence --job-id "<job_id>"

# Step 3A: Generate full S2 knowledge draft package from Antigravity multimodal curated spec (after user authorization)
.\.venv\Scripts\python.exe -m src.cli generate-knowledge `
  --job-id "<job_id>" `
  --domain "1688" `
  --curated-spec "<path_to_curated_spec.json>" `
  --user-cloud-authorized `
  --business-context "<user_confirmed_context>"

# Step 3B: Purely local offline extractive draft (zero cloud model usage)
.\.venv\Scripts\python.exe -m src.cli generate-knowledge --job-id "<job_id>" --domain "general" --mode local_extractive
```

## 5. Output Location & S2 Stage Boundaries

- **Output directory**: `review/<job_id>/` (`00_知识包索引.md`, `01_课程概览.md`, `02_核心知识笔记.md`, `03_原子知识/`, `04_实操SOP/`, `05_案例分析/`, `06_独立判断.md`, `07_行动方案.md`, `08_知识测评.md`, `09_待验证问题.md`, `knowledge_bundle.json`, `normalized_transcript.json`, `correction_log.json`, `evidence_map.json`, `review_report.json`, `assets/`).
- **Mandatory S2 Restrictions**:
  - Every note defaults to `review_status: "pending"`.
  - **STOP at `review/<job_id>/`**: S2 NEVER writes or copies notes into the formal Obsidian Vault (`E:\Obsidian-Knowledge-Vault`).
  - Online video downloads default to `disabled` (`online_video_policy = "disabled"`), never read browser cookies, and report `BLOCKED` on auth walls or CAPTCHAs.
  - Raw videos, transcripts, keyframes, and `review/` drafts are strictly local and MUST NEVER be committed to GitHub.
