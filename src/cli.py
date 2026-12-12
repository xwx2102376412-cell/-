r"""Unified CLI entrypoint for Video-to-Obsidian S1 & S2 pipeline (Task H & S2 Task N).

Usage examples (Windows PowerShell):
    .\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample.mp4"
    .\.venv\Scripts\python.exe -m src.cli verify-evidence --job-id "<job_id>" --migrate-legacy-s1
    .\.venv\Scripts\python.exe -m src.cli generate-knowledge --job-id "<job_id>" --domain 1688
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import ConfigValidationError, load_settings
from .evidence_integrity import (
    EvidenceIntegrityError,
    migrate_legacy_s1_evidence_bundle,
    verify_evidence_bundle_integrity,
)
from .knowledge.distill import generate_knowledge_draft_package
from .knowledge.evidence import UserCloudAuthorization
from .knowledge.rendering import DraftOverwriteProtectionError
from .timeline import process_video_to_evidence_bundle
from .video_input import (
    SecurityPolicyViolationError,
    VideoInputError,
    probe_local_video,
)


def _configure_utf8_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")


def _reject_forbidden_cli_flags(raw_argv: list[str]) -> None:
    for arg in raw_argv:
        low = arg.strip().lower()
        if (
            low.startswith("--cookies")
            or "cookies-from-browser" in low
            or low.startswith("--proxy")
            or low.startswith("--exec")
        ):
            raise SecurityPolicyViolationError(
                "Browser cookie, proxy override, and external execution flags are strictly forbidden by security policy."
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.cli",
        description="Video-to-Obsidian S1/S2 Unified CLI (stops strictly at review/ in S2; zero Vault writes).",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Optional path to TOML configuration file (defaults to config/settings.toml or settings.example.toml).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1. S1 process-video
    proc_p = sub.add_parser(
        "process-video",
        help="Process a local video or policy-permitted online URL into a manifest-sealed local evidence bundle.",
    )
    src_group = proc_p.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--input", dest="input_path", help="Path to an authorized local video file.")
    src_group.add_argument("--url", dest="online_url", help="Verified public online video URL (disabled by default).")
    proc_p.add_argument("--subtitle", default=None, help="Optional explicit manual subtitle (.srt/.vtt) path.")
    proc_p.add_argument("--language", default=None, help="Language hint (default from settings, e.g. 'zh').")
    proc_p.add_argument("--model", default="small", help="Faster-Whisper model name (default: 'small').")
    proc_p.add_argument(
        "--device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="Preferred Whisper compute device (default: 'auto' with automatic CPU INT8 fallback).",
    )
    proc_p.add_argument("--max-frames", type=int, default=None, help="Optional upper bound on extracted keyframes.")
    proc_p.add_argument("--no-ocr", action="store_true", help="Disable optional Tesseract OCR indexing.")
    proc_p.add_argument("--force", action="store_true", help="Force reprocessing instead of reusing cached job.")

    # 2. S1 probe
    probe_p = sub.add_parser("probe", help="Inspect local video metadata without running Whisper or keyframe extraction.")
    probe_p.add_argument("--input", dest="input_path", required=True, help="Path to an authorized local video file.")

    # 3. S2 verify-evidence
    ver_p = sub.add_parser("verify-evidence", help="Verify S1/S2 evidence bundle manifest, timestamps, and hashes.")
    ver_p.add_argument("--job-id", required=True, help="Job ID under workspace/jobs/<job_id>.")
    ver_p.add_argument(
        "--migrate-legacy-s1",
        action="store_true",
        help="Safely create an honestly stamped migrated manifest.json if validating a pre-S2 legacy bundle.",
    )

    # 4. S2 generate-knowledge
    gen_p = sub.add_parser(
        "generate-knowledge",
        help="Generate S2 Obsidian-compatible knowledge drafts under review/<job_id>/ (zero formal Vault writes).",
    )
    gen_p.add_argument("--job-id", required=True, help="Evidence bundle job_id under workspace/jobs/<job_id>.")
    gen_p.add_argument("--domain", default=None, help="Domain TOML ID under config/domains/ (e.g. general, 1688, ai).")
    gen_p.add_argument(
        "--mode",
        choices=("local_extractive", "antigravity_cloud_multimodal"),
        default="local_extractive",
        help=(
            "Processing tier: 'local_extractive' runs pure local deterministic extraction; "
            "'antigravity_cloud_multimodal' consumes an Antigravity-session curated spec JSON after user consent."
        ),
    )
    gen_p.add_argument(
        "--curated-spec",
        default=None,
        help="Path to structured semantic distillation JSON produced by the authorized Antigravity multimodal session.",
    )
    gen_p.add_argument(
        "--user-cloud-authorized",
        action="store_true",
        help="Record that the user explicitly authorized Antigravity cloud multimodal analysis for this run.",
    )
    gen_p.add_argument(
        "--synthetic-test",
        action="store_true",
        help="Mark input as synthetic non-private test media.",
    )
    gen_p.add_argument(
        "--business-context",
        default="通用学习与实操复盘场景（不预设未经证实的业务数据）",
        help="Optional user-confirmed business context for 07_行动方案.md.",
    )
    gen_p.add_argument(
        "--migrate-legacy-s1",
        action="store_true",
        help="Automatically migrate a legacy S1 bundle lacking manifest.json with honest migration metadata.",
    )
    gen_p.add_argument(
        "--overwrite-draft",
        action="store_true",
        help="Explicitly allow regenerating an existing review/<job_id>/ draft folder.",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    raw_args = list(sys.argv[1:] if argv is None else argv)

    try:
        _reject_forbidden_cli_flags(raw_args)
    except SecurityPolicyViolationError as exc:
        sys.stderr.write(json.dumps({"status": "rejected", "error_code": "SecurityPolicyViolationError", "message": str(exc)}, ensure_ascii=False) + "\n")
        return 2

    parser = build_parser()
    args = parser.parse_args(raw_args)

    try:
        settings = load_settings(args.config)
    except (ConfigValidationError, FileNotFoundError, OSError) as exc:
        sys.stderr.write(json.dumps({"status": "config_error", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False) + "\n")
        return 2

    if args.command == "probe":
        try:
            meta = probe_local_video(args.input_path, settings, explicit_user_input=True)
        except (VideoInputError, FileNotFoundError) as exc:
            sys.stderr.write(json.dumps({"status": "error", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False) + "\n")
            return 1
        sys.stdout.write(json.dumps(meta.to_public_dict(redact_local_path=False), ensure_ascii=False, indent=2) + "\n")
        return 0

    if args.command == "process-video":
        sub_path = Path(args.subtitle) if args.subtitle else None
        try:
            result = process_video_to_evidence_bundle(
                settings,
                input_path=args.input_path,
                online_url=args.online_url,
                explicit_subtitle_path=sub_path,
                preferred_language=args.language,
                model_name=args.model,
                preferred_device=args.device,
                max_frames=args.max_frames,
                enable_ocr=not args.no_ocr,
                force_reprocess=args.force,
                explicit_user_input=True,
            )
        except SecurityPolicyViolationError as exc:
            sys.stderr.write(json.dumps({"status": "rejected", "error_code": "SecurityPolicyViolationError", "message": str(exc)}, ensure_ascii=False) + "\n")
            return 2
        except (VideoInputError, FileNotFoundError, ValueError, RuntimeError) as exc:
            sys.stderr.write(json.dumps({"status": "failed", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False) + "\n")
            return 1

        sys.stdout.write(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2) + "\n")
        if result.status == "blocked":
            return 3
        return 0 if result.status == "completed" else 1

    if args.command == "verify-evidence":
        bdir = settings.workspace_dir / "jobs" / args.job_id
        try:
            if args.migrate_legacy_s1 and bdir.is_dir() and not (bdir / "manifest.json").exists():
                migrate_legacy_s1_evidence_bundle(bdir)
            rep = verify_evidence_bundle_integrity(bdir, require_manifest=True)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(json.dumps({"valid": False, "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False) + "\n")
            return 1
        sys.stdout.write(json.dumps(rep.to_dict(), ensure_ascii=False, indent=2) + "\n")
        return 0 if rep.valid else 1

    if args.command == "generate-knowledge":
        spec_data: dict[str, object] | None = None
        eff_mode = args.mode
        if args.curated_spec:
            spec_p = Path(args.curated_spec)
            if not spec_p.is_file():
                sys.stderr.write(json.dumps({"status": "error", "error_code": "FileNotFoundError", "message": f"Curated spec file not found: {spec_p}"}, ensure_ascii=False) + "\n")
                return 1
            spec_data = json.loads(spec_p.read_text(encoding="utf-8"))
            eff_mode = "antigravity_cloud_multimodal"

        user_auth = (
            UserCloudAuthorization(granted=True)
            if args.user_cloud_authorized
            else None
        )
        try:
            outcome = generate_knowledge_draft_package(
                settings,
                job_id=args.job_id,
                domain_id=args.domain,
                mode=eff_mode,
                curated_spec=spec_data,
                user_cloud_authorization=user_auth,
                is_synthetic_test_data=args.synthetic_test,
                user_business_context=args.business_context,
                auto_migrate_legacy_s1=args.migrate_legacy_s1,
                overwrite_existing=args.overwrite_draft,
            )
        except (EvidenceIntegrityError, DraftOverwriteProtectionError, FileNotFoundError, ValueError) as exc:
            sys.stderr.write(json.dumps({"status": "failed", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False) + "\n")
            return 1

        sys.stdout.write(json.dumps(outcome.to_summary_dict(), ensure_ascii=False, indent=2) + "\n")
        if outcome.status == "pending_authorization":
            return 4
        return 0 if outcome.status == "completed" else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
