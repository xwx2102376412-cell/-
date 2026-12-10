"""Local video validation, FFprobe metadata inspection, and safe online URL acquisition (Task D).

Security invariants:
- Original local video files are opened strictly read-only and NEVER modified or deleted.
- Input paths must be explicitly supplied by the user or reside in configured ``inbox_dir``;
  whole-disk scanning is strictly prohibited.
- Symlinks, NTFS junctions, reparse points, and Vault-internal paths are rejected as media inputs.
- Online URL acquisition via ``yt-dlp`` strictly forbids ``--cookies-from-browser`` / ``--cookies``;
  authentication walls, bot checks, CAPTCHAs, or HTTP 401/403/429 challenges raise
  ``SourceBlockedError`` (status ``blocked``) without attempting any bypass.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .config import Settings
from .paths import PathBoundaryError, is_reparse_point, validate_no_reparse_in_ancestors

SUPPORTED_VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".mp4",
        ".mkv",
        ".mov",
        ".webm",
        ".avi",
        ".m4v",
        ".flv",
        ".wmv",
        ".ts",
    }
)

DEFAULT_MAX_VIDEO_BYTES: int = 25 * 1024 * 1024 * 1024  # 25 GB safety ceiling


class VideoInputError(ValueError):
    """Base error for invalid, unauthorized, or unreadable video inputs."""


class UnauthorizedMediaPathError(VideoInputError):
    """Raised when an input path violates authorization or boundary constraints."""


class CorruptedMediaError(VideoInputError):
    """Raised when FFprobe cannot parse valid media container/stream metadata."""


class SecurityPolicyViolationError(VideoInputError):
    """Raised when prohibited flags (such as browser cookie extraction) are requested."""


class SourceBlockedError(RuntimeError):
    """Raised when an online video requires login, CAPTCHA, bot check, or restricted access."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class AudioStreamInfo:
    index: int
    codec_name: str
    channels: int
    sample_rate: int | None
    language: str | None


@dataclass(frozen=True)
class SubtitleStreamInfo:
    index: int
    codec_name: str
    language: str | None
    title: str | None
    is_text_based: bool
    is_auto_translated: bool


@dataclass(frozen=True)
class MediaMetadata:
    """Normalized, verified metadata for a local or downloaded video."""

    source_type: str  # "local_file" | "online_url"
    local_path: Path
    original_url: str | None
    file_name: str
    extension: str
    size_bytes: int
    mtime_ns: int
    sha256: str
    format_name: str
    duration_s: float
    width: int | None
    height: int | None
    fps: float | None
    has_video: bool
    has_audio: bool
    video_codec: str | None
    audio_streams: tuple[AudioStreamInfo, ...]
    subtitle_streams: tuple[SubtitleStreamInfo, ...]
    chapters: tuple[dict[str, object], ...]

    def to_public_dict(self, *, redact_local_path: bool = False) -> dict[str, object]:
        display_path = self.file_name if redact_local_path else str(self.local_path)
        return {
            "source_type": self.source_type,
            "source_path": display_path,
            "original_url": self.original_url,
            "file_name": self.file_name,
            "extension": self.extension,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "format_name": self.format_name,
            "duration_s": round(self.duration_s, 3),
            "width": self.width,
            "height": self.height,
            "fps": round(self.fps, 3) if self.fps is not None else None,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
            "video_codec": self.video_codec,
            "audio_streams": [
                {
                    "index": a.index,
                    "codec_name": a.codec_name,
                    "channels": a.channels,
                    "sample_rate": a.sample_rate,
                    "language": a.language,
                }
                for a in self.audio_streams
            ],
            "subtitle_streams": [
                {
                    "index": s.index,
                    "codec_name": s.codec_name,
                    "language": s.language,
                    "title": s.title,
                    "is_text_based": s.is_text_based,
                    "is_auto_translated": s.is_auto_translated,
                }
                for s in self.subtitle_streams
            ],
            "chapters": list(self.chapters),
        }


_TEXT_SUBTITLE_CODECS: frozenset[str] = frozenset(
    {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}
)


def compute_file_sha256(file_path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Compute streaming SHA-256 digest without loading entire video into RAM."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_forbidden_system_or_vault_location(candidate: Path, settings: Settings) -> str | None:
    norm_cand = Path(os.path.normcase(os.path.normpath(str(candidate))))
    norm_vault = Path(os.path.normcase(os.path.normpath(str(settings.vault_path))))
    if norm_cand == norm_vault or norm_cand.is_relative_to(norm_vault):
        return "Formal Obsidian Vault files cannot be used as raw video inputs."

    win_dir = os.environ.get("SystemRoot") or r"C:\Windows"
    for sys_root_raw in (win_dir, os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
        if not sys_root_raw:
            continue
        norm_sys = Path(os.path.normcase(os.path.normpath(sys_root_raw)))
        if norm_cand == norm_sys or norm_cand.is_relative_to(norm_sys):
            return f"System directory path is unauthorized for media input: {sys_root_raw}"
    return None


def authorize_local_video_path(
    raw_input_path: Path | str,
    settings: Settings,
    *,
    explicit_user_input: bool = True,
    extra_allowed_roots: tuple[Path, ...] = (),
) -> Path:
    """Validate authorization, reparse-point safety, existence, and readability of a local video."""
    if raw_input_path is None or not str(raw_input_path).strip():
        raise VideoInputError("Video input path cannot be empty.")

    raw_text = str(raw_input_path).strip()
    if "\x00" in raw_text or raw_text.startswith("\\\\"):
        raise UnauthorizedMediaPathError(f"UNC or NUL-containing media path is forbidden: {raw_input_path!r}")

    candidate_raw = Path(raw_text)
    if not candidate_raw.is_absolute():
        candidate_raw = settings.project_root / candidate_raw

    lexical = Path(os.path.abspath(candidate_raw))
    if is_reparse_point(lexical):
        raise UnauthorizedMediaPathError(f"Video file cannot be a symlink or reparse point: {lexical}")

    if not lexical.exists():
        raise FileNotFoundError(f"Video file does not exist: {lexical}")
    if lexical.is_dir():
        raise VideoInputError(
            f"Directory input is not allowed (automatic directory/disk scanning is disabled): {lexical}"
        )
    if not lexical.is_file():
        raise VideoInputError(f"Input path is not a regular file: {lexical}")

    try:
        verified_parent = validate_no_reparse_in_ancestors(lexical.parent, require_exists=True)
    except PathBoundaryError as exc:
        raise UnauthorizedMediaPathError(f"Unsafe ancestor path on video input: {exc}") from exc

    verified_file = verified_parent / lexical.name
    if is_reparse_point(verified_file):
        raise UnauthorizedMediaPathError(f"Video file is a reparse point: {verified_file}")

    violation = _is_forbidden_system_or_vault_location(verified_file, settings)
    if violation:
        raise UnauthorizedMediaPathError(violation)

    allowed_roots = [
        settings.inbox_dir,
        settings.workspace_dir,
        *extra_allowed_roots,
    ]
    in_configured_root = any(
        Path(os.path.normcase(str(verified_file))).is_relative_to(Path(os.path.normcase(str(root))))
        for root in allowed_roots
    )
    if not explicit_user_input and not in_configured_root:
        raise UnauthorizedMediaPathError(
            f"Non-interactive media input must reside within authorized directories ({settings.inbox_dir}): "
            f"{verified_file}"
        )

    ext = verified_file.suffix.lower()
    if ext not in SUPPORTED_VIDEO_EXTENSIONS:
        raise VideoInputError(
            f"Unsupported video extension {ext!r} for {verified_file.name}. "
            f"Supported: {sorted(SUPPORTED_VIDEO_EXTENSIONS)}"
        )

    try:
        with verified_file.open("rb") as fh:
            header = fh.read(16)
    except OSError as exc:
        raise VideoInputError(f"Video file is not readable: {verified_file} ({exc})") from exc

    size_bytes = verified_file.stat().st_size
    if size_bytes <= 0 or not header:
        raise CorruptedMediaError(f"Video file is empty (0 bytes): {verified_file}")
    if size_bytes > DEFAULT_MAX_VIDEO_BYTES:
        raise VideoInputError(
            f"Video file exceeds safety size limit ({size_bytes} > {DEFAULT_MAX_VIDEO_BYTES} bytes)."
        )

    return verified_file


def _parse_frame_rate(raw_rate: str | None) -> float | None:
    if not raw_rate or raw_rate in ("0/0", "N/A"):
        return None
    if "/" in raw_rate:
        num_s, _, den_s = raw_rate.partition("/")
        try:
            num, den = float(num_s), float(den_s)
            return (num / den) if den > 0 else None
        except ValueError:
            return None
    try:
        val = float(raw_rate)
        return val if val > 0 else None
    except ValueError:
        return None


def probe_local_video(
    raw_input_path: Path | str,
    settings: Settings,
    *,
    explicit_user_input: bool = True,
    extra_allowed_roots: tuple[Path, ...] = (),
    source_type: str = "local_file",
    original_url: str | None = None,
) -> MediaMetadata:
    """Authorize, hash, and inspect a local video file with ``ffprobe``."""
    verified_file = authorize_local_video_path(
        raw_input_path,
        settings,
        explicit_user_input=explicit_user_input,
        extra_allowed_roots=extra_allowed_roots,
    )

    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin:
        raise RuntimeError("ffprobe executable is not available on PATH.")

    stat_snap = verified_file.stat()
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-show_chapters",
            "-of",
            "json",
            str(verified_file),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if proc.returncode != 0:
        raise CorruptedMediaError(
            f"ffprobe failed to parse media file '{verified_file.name}': {proc.stderr.strip()[:300]}"
        )

    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise CorruptedMediaError(f"ffprobe returned malformed JSON for '{verified_file.name}'.") from exc

    streams = payload.get("streams") or []
    fmt = payload.get("format") or {}
    if not streams:
        raise CorruptedMediaError(f"No media streams found in '{verified_file.name}'.")

    raw_dur = fmt.get("duration")
    duration_s: float | None = None
    if raw_dur is not None:
        try:
            duration_s = float(raw_dur)
        except (TypeError, ValueError):
            duration_s = None

    if duration_s is None:
        for st in streams:
            if st.get("duration") is not None:
                try:
                    duration_s = max(duration_s or 0.0, float(st["duration"]))
                except (TypeError, ValueError):
                    pass

    if duration_s is None or duration_s <= 0:
        raise CorruptedMediaError(f"Invalid or zero duration detected in '{verified_file.name}'.")

    video_streams_raw = [s for s in streams if s.get("codec_type") == "video"]
    # Filter out attached cover-art MJPEG/PNG pictures when identifying primary video stream
    real_video_streams = [
        s
        for s in video_streams_raw
        if not ((s.get("disposition") or {}).get("attached_pic") == 1)
    ]
    if not real_video_streams:
        raise CorruptedMediaError(f"No playable video stream found in '{verified_file.name}'.")

    primary_v = real_video_streams[0]
    width = int(primary_v["width"]) if primary_v.get("width") else None
    height = int(primary_v["height"]) if primary_v.get("height") else None
    fps = _parse_frame_rate(primary_v.get("avg_frame_rate")) or _parse_frame_rate(
        primary_v.get("r_frame_rate")
    )
    video_codec = primary_v.get("codec_name")

    audio_list: list[AudioStreamInfo] = []
    for s in streams:
        if s.get("codec_type") != "audio":
            continue
        tags = s.get("tags") or {}
        sr_raw = s.get("sample_rate")
        audio_list.append(
            AudioStreamInfo(
                index=int(s.get("index", len(audio_list))),
                codec_name=str(s.get("codec_name") or "unknown"),
                channels=int(s.get("channels") or 0),
                sample_rate=int(sr_raw) if sr_raw and str(sr_raw).isdigit() else None,
                language=tags.get("language"),
            )
        )

    sub_list: list[SubtitleStreamInfo] = []
    for s in streams:
        if s.get("codec_type") != "subtitle":
            continue
        codec = str(s.get("codec_name") or "unknown").lower()
        tags = s.get("tags") or {}
        title = tags.get("title")
        lang = tags.get("language")
        low_title = (title or "").lower()
        is_auto_trans = (
            "auto-translat" in low_title
            or "machine translat" in low_title
            or "机器翻译" in low_title
            or "自动翻译" in low_title
        )
        sub_list.append(
            SubtitleStreamInfo(
                index=int(s.get("index", len(sub_list))),
                codec_name=codec,
                language=lang,
                title=title,
                is_text_based=(codec in _TEXT_SUBTITLE_CODECS),
                is_auto_translated=is_auto_trans,
            )
        )

    chapters_out: list[dict[str, object]] = []
    for ch in payload.get("chapters") or []:
        try:
            st_s = float(ch.get("start_time", 0.0))
            en_s = float(ch.get("end_time", st_s))
        except (TypeError, ValueError):
            continue
        ch_title = (ch.get("tags") or {}).get("title") or ""
        chapters_out.append(
            {
                "start_ms": int(st_s * 1000),
                "end_ms": int(en_s * 1000),
                "title": str(ch_title),
            }
        )

    sha256_hex = compute_file_sha256(verified_file)

    return MediaMetadata(
        source_type=source_type,
        local_path=verified_file,
        original_url=original_url,
        file_name=verified_file.name,
        extension=verified_file.suffix.lower(),
        size_bytes=stat_snap.st_size,
        mtime_ns=stat_snap.st_mtime_ns,
        sha256=sha256_hex,
        format_name=str(fmt.get("format_name") or "unknown"),
        duration_s=duration_s,
        width=width,
        height=height,
        fps=fps,
        has_video=True,
        has_audio=len(audio_list) > 0,
        video_codec=video_codec,
        audio_streams=tuple(audio_list),
        subtitle_streams=tuple(sub_list),
        chapters=tuple(chapters_out),
    )


def validate_online_url(url: str, *, extra_ytdlp_args: list[str] | None = None) -> str:
    """Validate URL scheme, block SSRF local targets, and hard-reject browser cookie flags."""
    if extra_ytdlp_args:
        for arg in extra_ytdlp_args:
            low_arg = arg.strip().lower()
            if "--cookies" in low_arg or "cookies-from-browser" in low_arg:
                raise SecurityPolicyViolationError(
                    "Browser cookie access (--cookies / --cookies-from-browser) is strictly prohibited."
                )

    clean = (url or "").strip()
    if not clean:
        raise VideoInputError("Online video URL cannot be empty.")

    parsed = urlparse(clean)
    if parsed.scheme.lower() not in ("http", "https"):
        raise UnauthorizedMediaPathError(
            f"Only http:// and https:// video URLs are permitted, got scheme {parsed.scheme!r}."
        )
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise VideoInputError(f"URL is missing a valid hostname: {clean!r}")

    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise UnauthorizedMediaPathError(f"Localhost / loopback URLs are forbidden: {host}")

    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        # Hostname is a domain name rather than a literal IP address.
        ip_obj = None

    if ip_obj is not None and (
        ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
    ):
        raise UnauthorizedMediaPathError(f"Private, loopback, or reserved IP URL is forbidden: {host}")

    return clean


def _classify_ytdlp_failure(stderr_text: str) -> None:
    low = stderr_text.lower()
    if any(k in low for k in ("sign in to confirm", "not a bot", "captcha", "verify you are human", "turnstile")):
        raise SourceBlockedError(
            "captcha_or_bot_check",
            "Target platform presented a bot check or CAPTCHA challenge; automatic bypass is prohibited.",
        )
    if any(
        k in low
        for k in (
            "private video",
            "members-only",
            "login required",
            "sign in",
            "age-restricted",
            "http error 401",
            "http error 403",
        )
    ):
        raise SourceBlockedError(
            "authentication_or_access_restricted",
            "Online video requires authentication, membership, or restricted access; browser cookie reading is prohibited.",
        )
    if "429" in low or "too many requests" in low:
        raise SourceBlockedError(
            "rate_limited",
            "Online platform rate-limited the request (HTTP 429); stopping without bypass.",
        )
    raise VideoInputError(f"yt-dlp failed to acquire online video: {stderr_text.strip()[:350]}")


def acquire_online_video(
    url: str,
    download_dir: Path,
    settings: Settings,
    *,
    extra_ytdlp_args: list[str] | None = None,
    timeout_s: int = 300,
) -> tuple[MediaMetadata, dict[str, object]]:
    """Safely download a public online video (<=720p) and probe metadata without browser cookies."""
    if settings.allow_browser_cookies:
        raise SecurityPolicyViolationError(
            "Configuration allow_browser_cookies=true violates S1 security policy and is rejected."
        )
    clean_url = validate_online_url(url, extra_ytdlp_args=extra_ytdlp_args)

    ytdlp_bin = shutil.which("yt-dlp") or str(settings.project_root / ".venv" / "Scripts" / "yt-dlp.exe")
    if not Path(ytdlp_bin).is_file():
        raise RuntimeError("yt-dlp is not installed in .venv or PATH.")

    download_dir.mkdir(parents=True, exist_ok=True)

    meta_cmd = [
        ytdlp_bin,
        "--no-cookies-from-browser",
        "--dump-json",
        "--skip-download",
        "--no-playlist",
        *(extra_ytdlp_args or []),
        clean_url,
    ]
    meta_proc = subprocess.run(
        meta_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    if meta_proc.returncode != 0:
        _classify_ytdlp_failure(meta_proc.stderr)

    try:
        first_json_line = next(ln for ln in meta_proc.stdout.splitlines() if ln.strip().startswith("{"))
        remote_info = json.loads(first_json_line)
    except (StopIteration, json.JSONDecodeError) as exc:
        raise VideoInputError("yt-dlp returned unparseable metadata JSON.") from exc

    out_tmpl = str(download_dir / "online_media.%(ext)s")
    dl_cmd = [
        ytdlp_bin,
        "--no-cookies-from-browser",
        "--no-playlist",
        "-f",
        "bv*[height<=720]+ba/b[height<=720]/b",
        "--merge-output-format",
        "mp4",
        "-o",
        out_tmpl,
        *(extra_ytdlp_args or []),
        clean_url,
    ]
    dl_proc = subprocess.run(
        dl_cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        check=False,
    )
    if dl_proc.returncode != 0:
        _classify_ytdlp_failure(dl_proc.stderr)

    candidates = [
        p
        for p in sorted(download_dir.glob("online_media.*"))
        if p.is_file() and p.suffix.lower() in SUPPORTED_VIDEO_EXTENSIONS
    ]
    if not candidates:
        raise VideoInputError("yt-dlp finished without producing a supported local video file.")

    media_meta = probe_local_video(
        candidates[0],
        settings,
        explicit_user_input=True,
        extra_allowed_roots=(download_dir,),
        source_type="online_url",
        original_url=clean_url,
    )
    return media_meta, remote_info
