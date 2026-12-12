"""Pre-commit and CI repository security & privacy scanner (S0-R01 hardened).

Reads actual staged Git index entries via NUL-delimited ``git ls-files --stage -z``
and inspects exact staged blob bytes from the Git object database via ``git cat-file --batch``,
rather than trusting working-tree files alone.

Also separately inspects unstaged working-tree modifications and untracked non-ignored files
so callers can clearly distinguish blocking staged/index violations from unstaged worktree warnings.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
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
    re.compile(r"(^|/)knowledge_bundle\.json$", re.IGNORECASE),
    re.compile(r"(^|/)correction_log\.json$", re.IGNORECASE),
    re.compile(r"(^|/)evidence_map\.json$", re.IGNORECASE),
    re.compile(r"(^|/)review_report\.json$", re.IGNORECASE),
    re.compile(r"(^|/)[^/]*cookies[^/]*\.txt$", re.IGNORECASE),
    re.compile(r"(^|/)[^/]*credentials[^/]*\.json$", re.IGNORECASE),
)

SECRET_CONTENT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("OpenAI API Key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{25,}\b")),
    ("Google API Key", re.compile(r"\bAIza[0-9A-Za-z_-]{32,}\b")),
    ("AWS Access Key ID", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Private Key Header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PRIVATE )?KEY-----")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
)

_CI_DEFAULT_IDENTITIES = frozenset({"runneradmin", "fv-az", "system", "administrator"})
MAX_ALLOWED_FILE_BYTES = 512 * 1024  # 512 KB


@dataclass(frozen=True)
class IndexEntry:
    """Represents a single entry in the Git index (staging area)."""

    mode: str
    blob_sha: str
    stage: str
    path: str


@dataclass(frozen=True)
class RepoSecurityScanResult:
    """Structured result separating Git index violations from unstaged worktree warnings."""

    index_violations: tuple[str, ...]
    worktree_warnings: tuple[str, ...]

    @property
    def index_clean(self) -> bool:
        return len(self.index_violations) == 0

    @property
    def worktree_clean(self) -> bool:
        return len(self.worktree_warnings) == 0

    @property
    def status(self) -> str:
        if not self.index_clean:
            return "fail"
        if not self.worktree_clean:
            return "pass_with_worktree_warnings"
        return "pass"

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "index_clean": self.index_clean,
            "worktree_clean": self.worktree_clean,
            "index_violations": list(self.index_violations),
            "worktree_warnings": list(self.worktree_warnings),
        }


def scan_relative_path(rel_posix: str) -> list[str]:
    """Check whether a repository-relative POSIX path violates upload restrictions."""
    violations: list[str] = []
    norm = rel_posix.replace("\\", "/")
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


def _list_git_index_entries_nul(git_bin: str, repo_root: Path) -> list[IndexEntry]:
    """Read all Git index (staging area) entries using NUL-delimited output (``-z``)."""
    proc = subprocess.run(
        [git_bin, "-C", str(repo_root), "ls-files", "--stage", "-z"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git ls-files --stage -z failed: {err}")

    entries: list[IndexEntry] = []
    for raw_record in proc.stdout.split(b"\x00"):
        if not raw_record:
            continue
        meta_bytes, sep, path_bytes = raw_record.partition(b"\t")
        if not sep:
            raise RuntimeError(f"Malformed git ls-files --stage -z record: {raw_record!r}")
        meta_parts = meta_bytes.decode("ascii", errors="strict").split()
        if len(meta_parts) != 3:
            raise RuntimeError(f"Unexpected metadata columns in git index record: {meta_parts!r}")
        rel_path = path_bytes.decode("utf-8", errors="surrogateescape")
        entries.append(
            IndexEntry(
                mode=meta_parts[0],
                blob_sha=meta_parts[1],
                stage=meta_parts[2],
                path=rel_path,
            )
        )
    return entries


def _read_git_blobs_batch(git_bin: str, repo_root: Path, shas: list[str]) -> dict[str, bytes]:
    """Read exact blob bytes from Git object store via ``git cat-file --batch``."""
    unique_shas = sorted(set(shas))
    if not unique_shas:
        return {}

    stdin_payload = ("\n".join(unique_shas) + "\n").encode("ascii")
    proc = subprocess.run(
        [git_bin, "-C", str(repo_root), "cat-file", "--batch"],
        input=stdin_payload,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git cat-file --batch failed: {err}")

    buf = memoryview(proc.stdout)
    pos = 0
    total_len = len(buf)
    blobs: dict[str, bytes] = {}

    while pos < total_len:
        nl = proc.stdout.find(b"\n", pos)
        if nl == -1:
            raise RuntimeError("Truncated header in git cat-file --batch output.")
        header = bytes(buf[pos:nl]).decode("ascii", errors="replace")
        pos = nl + 1

        parts = header.split()
        if len(parts) >= 2 and parts[1] == "missing":
            raise RuntimeError(f"Git index references missing object: {parts[0]}")
        if len(parts) < 3:
            raise RuntimeError(f"Unexpected git cat-file --batch header: {header!r}")

        sha = parts[0]
        size = int(parts[2])
        end_pos = pos + size
        if end_pos > total_len:
            raise RuntimeError(f"Truncated blob payload for {sha} in git cat-file --batch.")
        blobs[sha] = bytes(buf[pos:end_pos])
        # Advance past payload + trailing LF emitted by cat-file --batch
        pos = end_pos + (1 if end_pos < total_len and buf[end_pos] == 10 else 0)

    return blobs


def _list_unstaged_worktree_paths_nul(git_bin: str, repo_root: Path) -> list[str]:
    """List NUL-delimited unstaged modified paths and untracked non-ignored paths in worktree."""
    diff_proc = subprocess.run(
        [git_bin, "-C", str(repo_root), "diff", "--name-only", "--diff-filter=ACMR", "-z"],
        capture_output=True,
        check=False,
    )
    others_proc = subprocess.run(
        [git_bin, "-C", str(repo_root), "ls-files", "--others", "--exclude-standard", "-z"],
        capture_output=True,
        check=False,
    )
    if diff_proc.returncode != 0 or others_proc.returncode != 0:
        raise RuntimeError("Failed to query unstaged working-tree paths via git.")

    paths: set[str] = set()
    for chunk in diff_proc.stdout.split(b"\x00") + others_proc.stdout.split(b"\x00"):
        if chunk:
            paths.add(chunk.decode("utf-8", errors="surrogateescape"))
    return sorted(paths)


def inspect_git_repository(
    repo_root: Path,
    *,
    local_username: str | None = None,
    local_hostname: str | None = None,
) -> RepoSecurityScanResult:
    """Perform index-first (blob-backed) security scan plus separate worktree unstaged scan."""
    git_bin = shutil.which("git")
    if not git_bin:
        return RepoSecurityScanResult(index_violations=("git executable not found on PATH",), worktree_warnings=())

    is_ci = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    eff_user = local_username if local_username is not None else (None if is_ci else os.environ.get("USERNAME"))
    eff_host = local_hostname if local_hostname is not None else (None if is_ci else os.environ.get("COMPUTERNAME"))

    try:
        index_entries = _list_git_index_entries_nul(git_bin, repo_root)
        blob_shas = [e.blob_sha for e in index_entries if e.mode in ("100644", "100755")]
        blob_map = _read_git_blobs_batch(git_bin, repo_root, blob_shas)
        unstaged_paths = _list_unstaged_worktree_paths_nul(git_bin, repo_root)
    except RuntimeError as exc:
        return RepoSecurityScanResult(index_violations=(str(exc),), worktree_warnings=())

    index_violations: list[str] = []
    for entry in index_entries:
        rel = entry.path
        for pv in scan_relative_path(rel):
            index_violations.append(f"[INDEX] {pv}")

        if entry.mode == "120000":
            index_violations.append(f"[INDEX] Symlink entry is forbidden in repository index: {rel}")
            continue
        if entry.mode == "160000":
            continue

        raw_bytes = blob_map.get(entry.blob_sha, b"")
        if len(raw_bytes) > MAX_ALLOWED_FILE_BYTES:
            index_violations.append(
                f"[INDEX] Staged blob exceeds {MAX_ALLOWED_FILE_BYTES} bytes limit ({len(raw_bytes)} bytes): {rel}"
            )
            continue
        try:
            text = raw_bytes.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            index_violations.append(f"[INDEX] Non-UTF8 or binary blob staged in repository index: {rel}")
            continue

        for cv in scan_text_content(rel, text, local_username=eff_user, local_hostname=eff_host):
            index_violations.append(f"[INDEX] {cv}")

    worktree_warnings: list[str] = []
    for rel in unstaged_paths:
        for pv in scan_relative_path(rel):
            worktree_warnings.append(f"[WORKTREE_UNSTAGED] {pv}")
        full_path = repo_root / rel
        if not full_path.is_file():
            continue
        size = full_path.stat().st_size
        if size > MAX_ALLOWED_FILE_BYTES:
            worktree_warnings.append(
                f"[WORKTREE_UNSTAGED] Unstaged file exceeds {MAX_ALLOWED_FILE_BYTES} bytes ({size} bytes): {rel}"
            )
            continue
        try:
            wt_text = full_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            worktree_warnings.append(f"[WORKTREE_UNSTAGED] Non-UTF8 or binary unstaged file: {rel}")
            continue
        for cv in scan_text_content(rel, wt_text, local_username=eff_user, local_hostname=eff_host):
            worktree_warnings.append(f"[WORKTREE_UNSTAGED] {cv}")

    return RepoSecurityScanResult(
        index_violations=tuple(index_violations),
        worktree_warnings=tuple(worktree_warnings),
    )


def audit_git_repository(repo_root: Path) -> list[str]:
    """Backward-compatible helper returning blocking Git index violations."""
    result = inspect_git_repository(repo_root)
    return list(result.index_violations)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Audit Git staged index blobs and worktree against S0-S5 security rules."
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Path to Git repository root.",
    )
    parser.add_argument(
        "--fail-on-worktree",
        action="store_true",
        help="Also exit non-zero if unstaged working-tree warnings are present.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured scan result as JSON.",
    )
    args = parser.parse_args(argv)

    result = inspect_git_repository(args.repo_root.resolve())
    if args.json:
        sys.stdout.write(json.dumps(result.to_dict(), ensure_ascii=False, indent=2) + "\n")
    else:
        if not result.index_clean:
            sys.stderr.write("[repo-security-check] FAILED — staged Git index contains violations:\n")
            for v in result.index_violations:
                sys.stderr.write(f"  - {v}\n")
        else:
            sys.stdout.write("[repo-security-check] PASS (Git index clean: zero staged violations).\n")

        if not result.worktree_clean:
            stream = sys.stderr if args.fail_on_worktree else sys.stdout
            stream.write(
                "[repo-security-check] NOTICE — unstaged working-tree findings (not in Git index):\n"
            )
            for w in result.worktree_warnings:
                stream.write(f"  - {w}\n")

    if not result.index_clean:
        return 1
    if args.fail_on_worktree and not result.worktree_clean:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
