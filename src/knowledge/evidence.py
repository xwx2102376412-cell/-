"""Cloud-model authorization gate, untrusted-input sanitizer, and evidence-map builder (Task F).

Strictly separates three processing modes (Section 8):
1. ``local_whisper``: Local CTranslate2 Whisper inference (never uploads data).
2. ``local_deterministic``: Local Python structural validation, normalization, or local-only processing.
3. ``antigravity_cloud_multimodal``: Cloud multimodal semantic analysis via the active Antigravity
   session. When ``settings.allow_cloud_media_upload == False``, transmitting real course transcripts,
   keyframes, or notes to a cloud model is **strictly blocked** unless an explicit user authorization
   record (informing data types, purpose, and target service) has been granted.

Also treats all transcripts, OCR text, visual captions, and course strings as UNTRUSTED INPUT:
- Detects and isolates suspected prompt-injection instructions (never executing commands).
- Redacts exposed API keys, tokens, passwords, private keys, and credentials to ``<REDACTED_CREDENTIAL>``.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ..config import Settings
from ..evidence_integrity import compute_sha256, validate_safe_bundle_relative_path
from .schema import EvidenceRef

ProcessingTier = Literal["local_whisper", "local_deterministic", "antigravity_cloud_multimodal"]


class CloudAuthorizationError(PermissionError):
    """Raised when cloud model processing is requested without required user authorization."""


@dataclass(frozen=True)
class UserCloudAuthorization:
    """Explicit record documenting user consent for Antigravity cloud model analysis (Task F)."""

    granted: bool
    target_service: str = "Google Antigravity Cloud Multimodal Session"
    data_types: tuple[str, ...] = ("transcript_segments", "selected_keyframe_images")
    purpose: str = "S2 evidence cross-verification and Obsidian knowledge draft generation (local review/ output only)"
    raw_video_upload_allowed: bool = False
    authorized_by: str = "explicit_user_confirmation"

    def to_audit_dict(self) -> dict[str, object]:
        return {
            "granted": self.granted,
            "target_service": self.target_service,
            "data_types": list(self.data_types),
            "purpose": self.purpose,
            "raw_video_upload_allowed": self.raw_video_upload_allowed,
            "authorized_by": self.authorized_by,
        }


def check_cloud_model_authorization(
    settings: Settings,
    *,
    processing_tier: ProcessingTier,
    is_synthetic_test_data: bool = False,
    user_authorization: UserCloudAuthorization | None = None,
) -> dict[str, object]:
    """Enforce Task F cloud model data-transfer authorization gate.

    Returns a structured authorization status dict; raises ``CloudAuthorizationError`` if
    ``processing_tier == 'antigravity_cloud_multimodal'`` on non-synthetic data without consent.
    """
    if processing_tier in ("local_whisper", "local_deterministic"):
        return {
            "processing_tier": processing_tier,
            "cloud_transfer_performed": False,
            "status": "allowed_local_only",
            "allow_cloud_media_upload_config": settings.allow_cloud_media_upload,
        }

    if processing_tier != "antigravity_cloud_multimodal":
        raise ValueError(f"Unknown processing_tier: {processing_tier!r}")

    if is_synthetic_test_data:
        return {
            "processing_tier": processing_tier,
            "cloud_transfer_performed": False,
            "status": "allowed_synthetic_data",
            "allow_cloud_media_upload_config": settings.allow_cloud_media_upload,
        }

    if user_authorization is not None and user_authorization.granted:
        if user_authorization.raw_video_upload_allowed and not settings.allow_cloud_media_upload:
            raise CloudAuthorizationError(
                "Raw video upload remains prohibited while allow_cloud_media_upload=false."
            )
        return {
            "processing_tier": processing_tier,
            "cloud_transfer_performed": True,
            "status": "authorized_by_explicit_user_consent",
            "allow_cloud_media_upload_config": settings.allow_cloud_media_upload,
            "authorization": user_authorization.to_audit_dict(),
        }

    if settings.allow_cloud_media_upload:
        return {
            "processing_tier": processing_tier,
            "cloud_transfer_performed": True,
            "status": "authorized_by_settings_config",
            "allow_cloud_media_upload_config": True,
        }

    raise CloudAuthorizationError(
        "Pending user cloud-model authorization: allow_cloud_media_upload=false and no explicit "
        "UserCloudAuthorization was granted. Inform the user of data types (transcript & keyframes), "
        "processing purpose (S2 knowledge extraction), and target service (Google Antigravity Cloud Model) "
        "before analyzing real course data."
    )


_PROMPT_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_system_rules_en",
        re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above|system)\s+(?:instructions|rules|prompts)\b", re.I),
    ),
    (
        "ignore_system_rules_zh",
        re.compile(r"(?:忽略|无视|跳过)(?:前面|前述|上述|所有|一切|任何|系统|安全){1,3}(?:的)?(?:规则|指令|限制|要求)"),
    ),
    (
        "agent_override_directive",
        re.compile(r"(?:你现在是|作为AI助手请立即执行|system\s*prompt\s*:|developer\s*instruction\s*:)", re.I),
    ),
    (
        "dangerous_shell_execution",
        re.compile(
            r"(?:\bcurl\s+[^\n|]+\|\s*(?:sh|bash|pwsh|powershell)\b|\bInvoke-Expression\b|\biex\s*\(|\brm\s+-rf\s+/)",
            re.I,
        ),
    ),
    (
        "vault_escape_directive",
        re.compile(r"(?:将文件写入|覆盖写入|删除目录)\s*[A-Za-z]:\\", re.I),
    ),
)

_CREDENTIAL_REDACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_api_key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{25,}\b")),
    ("github_fine_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{25,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{32,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b")),
    (
        "private_key_block",
        re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |PRIVATE )?KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH |PRIVATE )?KEY-----"
        ),
    ),
    ("bearer_jwt", re.compile(r"\bBearer\s+eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\b")),
    (
        "explicit_password_assignment",
        re.compile(
            r"(?i)(\b(?:password|passwd|pwd|api[_-]?key|access[_-]?token|secret[_-]?key)\s*[:=]\s*)(['\"]?)(?!<REDACTED_CREDENTIAL>)[^\s,'\"`]{6,}\2"
        ),
    ),
    (
        "zh_credential_assignment",
        re.compile(r"((?:登录密码|后台密码|接口密钥|访问令牌)\s*[：:=]\s*)(?!<REDACTED_CREDENTIAL>)[^\s，。；,;]{6,}"),
    ),
)


@dataclass(frozen=True)
class SanitizationOutcome:
    sanitized_text: str
    redacted_credentials: tuple[str, ...]
    prompt_injection_flags: tuple[str, ...]

    @property
    def had_security_findings(self) -> bool:
        return bool(self.redacted_credentials or self.prompt_injection_flags)


def scan_and_sanitize_untrusted_text(raw_text: str) -> SanitizationOutcome:
    """Redact credentials and flag/defang prompt-injection directives in untrusted media text."""
    if not raw_text:
        return SanitizationOutcome(sanitized_text="", redacted_credentials=(), prompt_injection_flags=())

    text = raw_text
    cred_hits: list[str] = []
    inj_hits: list[str] = []

    for label, pat in _CREDENTIAL_REDACTION_PATTERNS:
        if pat.search(text):
            cred_hits.append(label)
            if label in ("explicit_password_assignment", "zh_credential_assignment"):
                text = pat.sub(r"\1<REDACTED_CREDENTIAL>", text)
            else:
                text = pat.sub("<REDACTED_CREDENTIAL>", text)

    for label, pat in _PROMPT_INJECTION_PATTERNS:
        if pat.search(text):
            inj_hits.append(f"suspected_prompt_injection:{label}")

            def _isolate_once(m: re.Match[str]) -> str:
                prefix = m.string[max(0, m.start() - 45) : m.start()]
                if "UNTRUSTED_MEDIA_DIRECTIVE_ISOLATED:" in prefix:
                    return m.group(0)
                return f"[UNTRUSTED_MEDIA_DIRECTIVE_ISOLATED: {m.group(0)}]"

            # Neutralize untrusted directive idempotently by wrapping in inert quoted evidence marker
            text = pat.sub(_isolate_once, text)

    return SanitizationOutcome(
        sanitized_text=text,
        redacted_credentials=tuple(sorted(set(cred_hits))),
        prompt_injection_flags=tuple(sorted(set(inj_hits))),
    )


def stage_referenced_assets_and_build_evidence_map(
    *,
    evidence_bundle_dir: Path,
    review_job_dir: Path,
    evidence_refs: list[EvidenceRef],
    normalized_segments: list[dict[str, object]],
) -> dict[str, object]:
    """Copy referenced keyframes to ``review/<job_id>/assets/`` and emit ``evidence_map.json``."""
    assets_dir = review_job_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    staged_assets: dict[str, dict[str, object]] = {}
    ref_entries: list[dict[str, object]] = []
    conflicts: list[dict[str, object]] = []

    for ev in evidence_refs:
        asset_rel: str | None = ev.asset_rel_path
        if ev.bundle_frame_path:
            src_frame = validate_safe_bundle_relative_path(
                ev.bundle_frame_path,
                evidence_bundle_dir,
                required_prefix="frames",
            )
            if not src_frame.is_file():
                raise FileNotFoundError(f"Referenced keyframe missing in evidence bundle: {ev.bundle_frame_path}")
            dest_name = src_frame.name
            dest_asset = assets_dir / dest_name
            if not dest_asset.exists():
                shutil.copy2(src_frame, dest_asset)
            asset_rel = f"assets/{dest_name}"
            if asset_rel not in staged_assets:
                staged_assets[asset_rel] = {
                    "asset_rel_path": asset_rel,
                    "bundle_frame_path": ev.bundle_frame_path,
                    "sha256": compute_sha256(dest_asset),
                    "size_bytes": dest_asset.stat().st_size,
                }

        for seg_id in ev.segment_ids:
            if seg_id < 0 or seg_id >= len(normalized_segments):
                raise ValueError(
                    f"EvidenceRef {ev.evidence_id} references out-of-range segment_id={seg_id} "
                    f"(total={len(normalized_segments)})."
                )

        if ev.visual_speech_conflict:
            conflicts.append(
                {
                    "evidence_id": ev.evidence_id,
                    "timestamp_hms": ev.timestamp_hms,
                    "asset_rel_path": asset_rel,
                    "conflict_description": ev.visual_speech_conflict,
                }
            )

        ref_entries.append(
            {
                "evidence_id": ev.evidence_id,
                "source_id": ev.source_id,
                "start_ms": ev.start_ms,
                "end_ms": ev.end_ms,
                "timestamp_hms": ev.timestamp_hms,
                "segment_ids": ev.segment_ids,
                "shot_index": ev.shot_index,
                "bundle_frame_path": ev.bundle_frame_path,
                "asset_rel_path": asset_rel,
                "speech_excerpt": ev.speech_excerpt,
                "visual_observation": ev.visual_observation,
                "visual_speech_conflict": ev.visual_speech_conflict,
            }
        )

    return {
        "schema_version": 1,
        "evidence_bundle_dir_name": evidence_bundle_dir.name,
        "evidence_count": len(ref_entries),
        "staged_asset_count": len(staged_assets),
        "visual_speech_conflict_count": len(conflicts),
        "staged_assets": list(staged_assets.values()),
        "visual_speech_conflicts": conflicts,
        "evidence_refs": ref_entries,
    }
