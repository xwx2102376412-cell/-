"""Pre-commit and CI repository security & privacy scanner (Section 8).

Verifies that Git tracked files and staged index entries NEVER contain:
- Raw video or audio files
- Real course subtitles, transcripts, or timelines
- Video keyframes or private screenshots
- Formal Obsidian Vault notes
- Whisper / ML model weights
- Private configuration files (e.g., config/settings.toml, .env)
- API keys, tokens, passwords, or private keys
- Unredacted system logs or host/user identity leaks
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

FORBIDDEN_EXTENSIONS: frozenset[str] = frozenset(
    {
        # Video & audio
        ".mp4",
        ".mkv",
        ".mov",
        ".webm",
        ".avi",
        ".m4v",
        ".flv",
        ".wmv",
        ".ts",
        ".mp3",
        ".m4a",
        ".wav",
        ".aac",
        ".ogg",
        ".opus",
        ".flac",
        # Subtitles
        ".srt",
        ".vtt",
        ".ass",
        ".ssa",
        ".lrc",
        # Keyframes & screenshots
        ".jpg",
        ".jpeg",
        ".png",
        ".webp",
        ".bmp",
        # Model weights & SQLite DBs & logs & keys
        ".bin",
        ".gguf",
        ".onnx",
        ".pt",
        ".pth",
        ".ckpt",
        ".safetensors",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".log",
        ".pem",
        ".key",
        ".pfx",
        ".p12",
        ".tmp",
    }
)

FORBIDDEN_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "config/settings.toml",
        ".env",
    }
)

FORBIDDEN_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|/)obsidian-knowledge-vault(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)\.venv(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)venv(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)frames(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)screenshots(/|$)", re.IGNORECASE),
    re.compile(r"(^|/)[^/]*transcript[^/]*\.json$", re.IGNORECASE),
    re.compile(r"(^|/)[^/]*timeline[^/]*\.json$", re.IGNORECASE),
    re.compile(r"(^|/)[^/]*cookies[^/]*\.txt$", re.IGNORECASE),
    re.compile(r"(^|/)[^/]*credentials[^/]*\.json$", re.IGNORECASE),
)

SECRET_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI API Key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{25,}\b")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_-]{32,}\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PRIVATE )?KEY-----")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
)

# Standard CI runner usernames/hostnames on GitHub-hosted Windows runners are public environment defaults,
# not personal user PII (e.g. runneradmin). Only block local interactive usernames outside CI.
_CI_DEFAULT_IDENTITIES = frozenset({"runneradmin", "fv-az", "system", "administrator"})

MAX_ALLOWED_FILE_BYTES = 512 * 1024  # 512 KB


def scan_relative_path(rel_posix: str) -> list[str]:
    """Check whether a repository-relative POSIX path violates upload restrictions."""
    violations: list[str] = []
    norm = rel_posix.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.lstrip("/")
    low = norm.lower()
    basename_low = Path(norm).name.lower()

    if (
        low in FORBIDDEN_EXACT_PATHS
        or basename_low == ".env"
        or basename_low.startswith(".env.")
        or low.endswith(".local.toml")
        or low.endswith(".secret.toml")
        or ("secret" in basename_low and not basename_low.endswith(".py"))
    ):
        violations.append(f"Forbidden private configuration or secret file: {norm}")

    ext = Path(norm).suffix.lower()
    if ext in FORBIDDEN_EXTENSIONS:
        violations.append(f"Forbidden media/model/log/key file extension ({ext}): {norm}")

    for pat in FORBIDDEN_PATH_PATTERNS:
        if pat.search(norm):
            violations.append(f"Forbidden path pattern ({pat.pattern}) matched: {norm}")
            break

    # Block real notes accidentally placed inside runtime directories while allowing .gitkeep
    for stage_prefix in ("inbox/", "workspace/", "review/", "archive/", "failed/", "logs/", "data/"):
        if low.startswith(stage_prefix) and Path(norm).name != ".gitkeep":
            violations.append(f"Runtime artefact inside '{stage_prefix}' must not be committed: {norm}")

    return violations


def scan_text_content(
    rel_posix: str,
    text: str,
    *,
    local_username: str | None = None,
    local_hostname: str | None = None,
) -> list[str]:
    """Scan file text for credentials and unredacted local user/host identifiers."""
    violations: list[str] = []
    for label, pattern in SECRET_CONTENT_PATTERNS:
        if pattern.search(text):
            violations.append(f"Secret pattern ({label}) detected in {rel_posix}")

    for kind, ident in (("OS username", local_username), ("OS hostname", local_hostname)):
        if not ident:
            continue
        ident_clean = ident.strip()
        if len(ident_clean) < 3:
            continue
        if ident_clean.lower() in _CI_DEFAULT_IDENTITIES or ident_clean.lower().startswith("fv-az"):
            continue
        if re.search(re.escape(ident_clean), text, flags=re.IGNORECASE):
            violations.append(f"Unredacted local {kind} leaked in {rel_posix}")

    return violations


def audit_git_repository(repo_root: Path) -> list[str]:
    """Audit all Git tracked and staged files under ``repo_root``."""
    git_bin = shutil.which("git")
    if not git_bin:
        return ["git executable not found on PATH"]

    tracked_proc = subprocess.run(
        [git_bin, "-c", "core.quotepath=false", "-C", str(repo_root), "ls-files"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    staged_proc = subprocess.run(
        [
            git_bin,
            "-c",
            "core.quotepath=false",
            "-C",
            str(repo_root),
            "diff",
            "--cached",
            "--name-only",
            "--diff-filter=ACMR",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if tracked_proc.returncode != 0:
        return [f"git ls-files failed: {tracked_proc.stderr.strip()}"]
    if staged_proc.returncode != 0:
        return [f"git diff --cached failed: {staged_proc.stderr.strip()}"]

    candidate_paths = sorted(
        {
            ln.strip()
            for ln in (tracked_proc.stdout.splitlines() + staged_proc.stdout.splitlines())
            if ln.strip()
        }
    )

    is_ci = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    local_user = None if is_ci else os.environ.get("USERNAME")
    local_host = None if is_ci else os.environ.get("COMPUTERNAME")

    all_violations: list[str] = []
    for rel in candidate_paths:
        all_violations.extend(scan_relative_path(rel))
        full_path = repo_root / rel
        if not full_path.is_file():
            continue
        size = full_path.stat().st_size
        if size > MAX_ALLOWED_FILE_BYTES:
            all_violations.append(
                f"File exceeds {MAX_ALLOWED_FILE_BYTES} bytes limit ({size} bytes): {rel}"
            )
            continue
        try:
            content = full_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            all_violations.append(f"Non-UTF8 or binary file tracked in repository: {rel}")
            continue
        all_violations.extend(
            scan_text_content(
                rel,
                content,
                local_username=local_user,
                local_hostname=local_host,
            )
        )

    return all_violations


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Audit Git tracked/staged files against S0-S5 security rules.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Path to Git repository root.",
    )
    args = parser.parse_args(argv)

    violations = audit_git_repository(args.repo_root.resolve())
    if violations:
        sys.stderr.write("[repo-security-check] FAILED with violations:\n")
        for v in violations:
            sys.stderr.write(f"  - {v}\n")
        return 1

    sys.stdout.write("[repo-security-check] PASS: zero forbidden files, credentials, or PII leaks.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
