"""Video-to-Obsidian S0 core configuration and path boundary package."""

from .config import Settings, load_settings
from .paths import PathBoundaryError, resolve_safe_vault_path, safe_write_vault_note

__all__ = [
    "PathBoundaryError",
    "Settings",
    "load_settings",
    "resolve_safe_vault_path",
    "safe_write_vault_note",
]
