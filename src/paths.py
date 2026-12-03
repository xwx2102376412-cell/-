"""Filesystem boundary guards and non-destructive Vault writer for Video-to-Obsidian."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath

_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class PathBoundaryError(ValueError):
    """Raised when a target path attempts to escape an allowed root directory."""


def _is_link_or_junction(path: Path) -> bool:
    """Detect symlinks and Windows NTFS directory junctions without following them."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junction_fn = getattr(path, "is_junction", None)
    if callable(is_junction_fn):
        try:
            if is_junction_fn():
                return True
        except OSError:
            return True
    return False


def _validate_relative_segments(relative_target: Path | str) -> list[str]:
    if relative_target is None:
        raise PathBoundaryError("Target relative path cannot be None.")
    raw = str(relative_target).strip()
    if not raw or "\x00" in raw:
        raise PathBoundaryError("Target relative path is empty or contains NUL bytes.")

    if raw.startswith(("/", "\\")):
        raise PathBoundaryError(f"Absolute or root-anchored path is forbidden: {relative_target!r}")

    win_path = PureWindowsPath(raw)
    if win_path.is_absolute() or win_path.drive or win_path.root:
        raise PathBoundaryError(f"Drive-prefixed, UNC, or absolute path is forbidden: {relative_target!r}")

    parts = list(win_path.parts)
    if not parts:
        raise PathBoundaryError("Target relative path resolved to zero segments.")

    cleaned: list[str] = []
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise PathBoundaryError(f"Parent traversal ('..') is forbidden: {relative_target!r}")
        if ":" in part:
            raise PathBoundaryError(f"Colon / NTFS alternate data stream is forbidden: {relative_target!r}")
        stem = part.split(".")[0].upper()
        if stem in _WINDOWS_RESERVED_NAMES:
            raise PathBoundaryError(f"Windows reserved device name is forbidden: {part!r}")
        cleaned.append(part)

    if not cleaned:
        raise PathBoundaryError(f"Target path points to vault root itself: {relative_target!r}")
    return cleaned


def resolve_safe_vault_path(vault_root: Path | str, relative_target: Path | str) -> Path:
    """Resolve ``relative_target`` strictly inside ``vault_root``.

    Rejects:
    - Non-existent or non-directory ``vault_root``
    - Absolute paths, UNC shares, drive-relative paths, ADS streams, and ``..`` segments
    - Symlinks or NTFS directory junctions along ``vault_root`` or any existing ancestor/leaf
      whose target resolves outside ``vault_root`` (or writing through a leaf link/junction)
    """
    vault_candidate = Path(vault_root)
    if not vault_candidate.exists() or not vault_candidate.is_dir():
        raise PathBoundaryError(f"Vault root does not exist or is not a directory: {vault_candidate}")

    vault_resolved = vault_candidate.resolve(strict=True)
    segments = _validate_relative_segments(relative_target)

    current = vault_resolved
    for index, seg in enumerate(segments):
        current = current / seg
        is_last = index == len(segments) - 1
        if _is_link_or_junction(current):
            if is_last:
                raise PathBoundaryError(
                    f"Refusing to target symlink or NTFS junction directly: {current}"
                )
            linked_target = current.resolve(strict=False)
            if not linked_target.is_relative_to(vault_resolved):
                raise PathBoundaryError(
                    f"Directory symlink or NTFS junction escapes vault root: {current} -> {linked_target}"
                )

    final_resolved = current.resolve(strict=False)
    if final_resolved == vault_resolved or not final_resolved.is_relative_to(vault_resolved):
        raise PathBoundaryError(
            f"Resolved target path {final_resolved} escapes vault root {vault_resolved}."
        )
    return final_resolved


def safe_write_vault_note(
    vault_root: Path | str,
    relative_target: Path | str,
    content: str,
    *,
    allow_overwrite: bool = False,
) -> Path:
    """Write a UTF-8 note strictly within ``vault_root``.

    By default (``allow_overwrite=False``), uses atomic exclusive creation (``"x"``)
    so existing user notes can never be overwritten.
    """
    target = resolve_safe_vault_path(vault_root, relative_target)
    target.parent.mkdir(parents=True, exist_ok=True)

    # Re-validate after mkdir in case an ancestor changed concurrently.
    target = resolve_safe_vault_path(vault_root, relative_target)

    if _is_link_or_junction(target):
        raise PathBoundaryError(f"Refusing to write through symlink or junction: {target}")
    if target.exists() and target.is_dir():
        raise IsADirectoryError(f"Target path is an existing directory: {target}")

    if not allow_overwrite:
        with target.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
    else:
        with target.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)

    return target
