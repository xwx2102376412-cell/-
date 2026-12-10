"""Video-to-Obsidian S0/S1 configuration, boundary guards, and video evidence engine."""

from .config import (
    ALLOWED_RETENTION_MODES,
    ALLOWED_REVIEW_MODES,
    ConfigValidationError,
    Settings,
    load_settings,
)
from .paths import (
    PathBoundaryError,
    is_reparse_point,
    resolve_safe_vault_path,
    safe_write_vault_note,
    validate_vault_root,
)

__all__ = [
    "ALLOWED_RETENTION_MODES",
    "ALLOWED_REVIEW_MODES",
    "ConfigValidationError",
    "PathBoundaryError",
    "Settings",
    "is_reparse_point",
    "load_settings",
    "resolve_safe_vault_path",
    "safe_write_vault_note",
    "validate_vault_root",
]
