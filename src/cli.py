r"""Unified CLI entrypoint for Video-to-Obsidian S1 evidence pipeline (Task H).

Usage examples (Windows PowerShell):
    .\.venv\Scripts\python.exe -m src.cli process-video --input "inbox\sample.mp4"
    .\.venv\Scripts\python.exe -m src.cli process-video --url "https://example.com/video"
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import ConfigValidationError, load_settings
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
        if low.startswith("--cookies") or "cookies-from-browser" in low:
            raise SecurityPolicyViolationError(
                "Browser cookie flags (--cookies / --cookies-from-browser) are strictly forbidden by security policy."
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.cli",
        description="Video-to-Obsidian S1 Video Processing & Evidence Bundle CLI (no Vault writes in S1).",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Optional path to TOML configuration file (defaults to config/settings.toml or settings.example.toml).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    proc_p = sub.add_parser(
        "process-video",
        help="Process a local video or authorized online URL into a standardized local evidence bundle.",
    )
    src_group = proc_p.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--input", dest="input_path", help="Path to an authorized local video file.")
    src_group.add_argument("--url", dest="online_url", help="Supported public online video URL (http/https).")

    proc_p.add_argument("--subtitle", default=None, help="Optional explicit manual subtitle (.srt/.vtt) path.")
    proc_p.add_argument("--lang", default=None, help="Preferred language code (default from settings, e.g. 'zh').")
    proc_p.add_argument("--model", default="small", help="Faster-Whisper model name (default: 'small').")
    proc_p.add_argument(
        "--device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
        help="Preferred inference device ('auto' tries CUDA int8_float16 then degrades to CPU int8).",
    )
    proc_p.add_argument("--max-frames", type=int, default=None, help="Optional cap on extracted keyframes.")
    proc_p.add_argument("--no-ocr", action="store_true", help="Disable optional Tesseract OCR auxiliary indexing.")
    proc_p.add_argument(
        "--force",
        action="store_true",
        help="Re-run processing instead of reusing an existing completed evidence bundle for identical SHA-256.",
    )

    probe_p = sub.add_parser("probe-video", help="Validate and inspect local video metadata via ffprobe.")
    probe_p.add_argument("--input", dest="input_path", required=True, help="Path to local video file.")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_stdio()
    eff_argv = list(sys.argv[1:] if argv is None else argv)

    try:
        _reject_forbidden_cli_flags(eff_argv)
    except SecurityPolicyViolationError as sec_exc:
        sys.stderr.write(
            json.dumps({"status": "error", "error_code": "SecurityPolicyViolationError", "message": str(sec_exc)}, ensure_ascii=False)
            + "\n"
        )
        return 2

    parser = build_parser()
    args = parser.parse_args(eff_argv)

    try:
        settings = load_settings(args.config)
    except (ConfigValidationError, FileNotFoundError, OSError) as cfg_exc:
        sys.stderr.write(
            json.dumps({"status": "error", "error_code": type(cfg_exc).__name__, "message": str(cfg_exc)}, ensure_ascii=False)
            + "\n"
        )
        return 1

    if args.command == "probe-video":
        try:
            meta = probe_local_video(args.input_path, settings, explicit_user_input=True)
            sys.stdout.write(json.dumps(meta.to_public_dict(redact_local_path=False), ensure_ascii=False, indent=2) + "\n")
            return 0
        except (VideoInputError, FileNotFoundError, RuntimeError) as exc:
            sys.stderr.write(
                json.dumps({"status": "error", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False)
                + "\n"
            )
            return 1

    if args.command == "process-video":
        sub_path = Path(args.subtitle) if args.subtitle else None
        try:
            result = process_video_to_evidence_bundle(
                settings,
                input_path=args.input_path,
                online_url=args.online_url,
                explicit_subtitle_path=sub_path,
                preferred_language=args.lang,
                model_name=args.model,
                preferred_device=args.device,
                max_frames=args.max_frames,
                enable_ocr=not args.no_ocr,
                force_reprocess=args.force,
                explicit_user_input=True,
            )
        except (VideoInputError, FileNotFoundError, RuntimeError, ValueError) as exc:
            sys.stderr.write(
                json.dumps({"status": "failed", "error_code": type(exc).__name__, "message": str(exc)}, ensure_ascii=False)
                + "\n"
            )
            return 1

        sys.stdout.write(json.dumps(result.to_summary_dict(), ensure_ascii=False, indent=2) + "\n")
        if result.status == "blocked":
            return 3
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
