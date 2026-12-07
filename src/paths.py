"""Filesystem boundary guards and non-destructive Vault writer for Video-to-Obsidian.

Security & Concurrency Limitations (TOCTOU Disclosure)
------------------------------------------------------
This module enforces user-space path boundary validation on Windows:
1. Walks the Vault root's entire ancestor chain from the drive anchor down to the
   Vault root itself, rejecting symlinks, NTFS directory junctions, mount points,
   and any ``FILE_ATTRIBUTE_REPARSE_POINT`` reparse tag.
2. Validates every relative path segment against ``..`` traversal, drive-relative
   syntax, Windows reserved device names, trailing spaces/periods, control characters,
   illegal characters, and NTFS Alternate Data Streams (``:``).
3. Creates missing Vault subdirectories one level at a time after checking each
   existing level is not a reparse point, and opens new files with kernel-atomic
   ``os.O_CREAT | os.O_EXCL`` so existing notes or hard links are never clobbered.
4. Rejects overwriting existing files unless BOTH ``allow_overwrite=True`` AND
   ``overwrite_authorized=True`` are explicitly supplied, and even then refuses to
   overwrite any file with ``st_nlink > 1`` (hard link) or any reparse point.

Residual Limitation:
Standard Python on Windows opens paths via Win32 path strings rather than POSIX
directory-descriptor-relative ``openat(..., O_NOFOLLOW)`` or native NT kernel
``OBJ_DONT_REPARSE`` handles. Therefore, while re-validation immediately before
``os.open(..., O_CREAT | O_EXCL)`` and ``os.fstat`` checks narrow the race window,
this user-mode guard CANNOT claim mathematical immunity against a privileged or
concurrent local attacker actively swapping an intermediate directory for a junction
at the exact microsecond between ``lstat`` and ``os.open``.
"""

from __future__ import annotations

import os
import stat
import uuid
from pathlib import Path, PureWindowsPath

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        "CONIN$",
        "CONOUT$",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        "COM\xb9",
        "COM\xb2",
        "COM\xb3",
        "LPT\xb9",
        "LPT\xb2",
        "LPT\xb3",
    }
)

_WINDOWS_ILLEGAL_CHARS = frozenset('<>:"/\\|?*')
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


class PathBoundaryError(ValueError):
    """Raised when a path violates Vault boundary, reparse-point, or filename safety rules."""


def is_reparse_point(path: Path | str) -> bool:
    """Return True if ``path`` is a symlink, NTFS junction, mount point, or reparse point.

    Uses ``os.lstat`` (does not follow links) to inspect ``st_file_attributes`` on
    Windows in addition to ``Path.is_symlink()`` and ``Path.is_junction()``.
    """
    p = Path(path)
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return False
    except OSError:
        # Unreadable metadata on an existing entry is treated conservatively as unsafe.
        return True

    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True

    try:
        if p.is_symlink():
            return True
    except OSError:
        return True

    is_junction_fn = getattr(p, "is_junction", None)
    if callable(is_junction_fn):
        try:
            if is_junction_fn():
                return True
        except OSError:
            return True
    return False


def _strip_extended_prefix(raw_path: str) -> str:
    if raw_path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + raw_path[8:]
    if raw_path.startswith("\\\\?\\"):
        return raw_path[4:]
    return raw_path


def validate_no_reparse_in_ancestors(target_dir: Path | str, *, require_exists: bool = True) -> Path:
    """Verify ``target_dir`` and every existing ancestor from drive root are free of reparse points.

    Also verifies that ``resolve()`` does not redirect ``target_dir`` to another volume/path
    (e.g., via ``subst`` drives or volume mount points).
    """
    if target_dir is None or not str(target_dir).strip():
        raise PathBoundaryError("Directory path cannot be empty.")

    raw_text = str(target_dir)
    if raw_text != raw_text.strip() or "\x00" in raw_text:
        raise PathBoundaryError(f"Directory path has illegal whitespace or NUL byte: {target_dir!r}")

    win_probe = PureWindowsPath(raw_text)
    if (win_probe.drive and not win_probe.root) or (not win_probe.drive and win_probe.root and os.name == "nt"):
        raise PathBoundaryError(f"Drive-relative or root-only path is forbidden: {target_dir!r}")
    if raw_text.startswith("\\\\"):
        raise PathBoundaryError(f"UNC network path is forbidden for local boundary root: {target_dir!r}")

    lexical = Path(os.path.abspath(raw_text))
    parts = lexical.parts
    if not parts:
        raise PathBoundaryError(f"Invalid directory path: {target_dir!r}")

    # Verify drive anchor itself is not a subst virtual drive redirecting elsewhere.
    anchor = Path(parts[0])
    if anchor.exists():
        try:
            anchor_resolved = anchor.resolve(strict=True)
        except OSError as exc:
            raise PathBoundaryError(f"Failed to resolve drive anchor {anchor}: {exc}") from exc
        norm_anc = os.path.normcase(os.path.normpath(_strip_extended_prefix(str(anchor))))
        norm_anc_res = os.path.normcase(os.path.normpath(_strip_extended_prefix(str(anchor_resolved))))
        if norm_anc != norm_anc_res:
            raise PathBoundaryError(
                f"Drive anchor redirects across boundary ({anchor} -> {anchor_resolved}); "
                "subst virtual drives are forbidden."
            )

    # Walk from drive anchor (e.g. 'E:\\') through each component, rejecting any reparse point
    # while expanding legitimate Windows 8.3 short names (e.g. RUNNER~1 -> runneradmin in CI %TEMP%).
    current = anchor
    for seg in parts[1:]:
        validate_single_segment_name(seg)
        probe = current / seg
        if is_reparse_point(probe):
            raise PathBoundaryError(
                f"Reparse point / symlink / NTFS junction is forbidden in boundary path: {probe}"
            )
        if probe.exists():
            if not probe.is_dir():
                raise PathBoundaryError(f"Expected directory but found non-directory along path: {probe}")
            try:
                probe_resolved = probe.resolve(strict=True)
            except OSError as exc:
                raise PathBoundaryError(f"Failed to resolve directory {probe}: {exc}") from exc
            clean_resolved = Path(_strip_extended_prefix(str(probe_resolved)))
            if (
                os.path.normcase(clean_resolved.drive) != os.path.normcase(anchor.drive)
                or len(clean_resolved.parts) != len(probe.parts)
            ):
                raise PathBoundaryError(
                    f"Directory component redirected unexpectedly ({probe} -> {clean_resolved}); "
                    "mount points and junctions are forbidden."
                )
            current = clean_resolved
        else:
            current = probe

    if require_exists:
        if not current.exists() or not current.is_dir():
            raise PathBoundaryError(f"Directory does not exist or is not a directory: {current}")
        try:
            resolved = Path(_strip_extended_prefix(str(current.resolve(strict=True))))
        except OSError as exc:
            raise PathBoundaryError(f"Failed to resolve directory {current}: {exc}") from exc

        norm_cur = os.path.normcase(os.path.normpath(str(current)))
        norm_res = os.path.normcase(os.path.normpath(str(resolved)))
        if norm_cur != norm_res:
            raise PathBoundaryError(
                f"Directory path redirected across boundary ({current} -> {resolved}); "
                "subst drives, mount points, and junctions are forbidden."
            )
        return resolved

    return current


def validate_vault_root(vault_root: Path | str) -> Path:
    """Validate that ``vault_root`` exists, is a real directory, and has no reparse ancestors."""
    return validate_no_reparse_in_ancestors(vault_root, require_exists=True)


def validate_single_segment_name(seg: str) -> None:
    """Validate a single Windows path segment against illegal names, chars, and trailing space/dot."""
    if seg in ("", ".", ".."):
        raise PathBoundaryError(f"Empty, current, or parent traversal segment is forbidden: {seg!r}")
    if seg.endswith(" ") or seg.endswith("."):
        raise PathBoundaryError(
            f"Segment with trailing space or trailing period is forbidden on Windows: {seg!r}"
        )
    for ch in seg:
        if ord(ch) < 32 or ch in _WINDOWS_ILLEGAL_CHARS:
            raise PathBoundaryError(f"Segment contains illegal or control character ({ch!r}): {seg!r}")

    stem = seg.split(".")[0].strip().upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise PathBoundaryError(f"Windows reserved device name is forbidden: {seg!r}")


def _validate_relative_segments(relative_target: Path | str) -> list[str]:
    if relative_target is None or not isinstance(relative_target, (str, Path)):
        raise PathBoundaryError("Target relative path must be a str or Path.")

    raw = str(relative_target)
    if not raw or not raw.strip() or "\x00" in raw:
        raise PathBoundaryError("Target relative path is empty or contains NUL bytes.")

    if raw.startswith(("/", "\\")) or raw.endswith(("/", "\\")):
        raise PathBoundaryError(
            f"Target relative file path cannot start or end with a slash: {relative_target!r}"
        )

    win_path = PureWindowsPath(raw)
    if win_path.is_absolute() or win_path.drive or win_path.root:
        raise PathBoundaryError(
            f"Drive-prefixed, UNC, or absolute path is forbidden: {relative_target!r}"
        )

    raw_parts = raw.replace("\\", "/").split("/")
    cleaned: list[str] = []
    for part in raw_parts:
        if part == "":
            raise PathBoundaryError(f"Empty path segment ('//') is forbidden: {relative_target!r}")
        validate_single_segment_name(part)
        cleaned.append(part)

    if not cleaned:
        raise PathBoundaryError(f"Target path points to vault root itself: {relative_target!r}")
    return cleaned


def resolve_safe_vault_path(vault_root: Path | str, relative_target: Path | str) -> Path:
    """Resolve ``relative_target`` strictly inside a verified real ``vault_root``."""
    vault_resolved = validate_vault_root(vault_root)
    segments = _validate_relative_segments(relative_target)

    current = vault_resolved
    for index, seg in enumerate(segments):
        current = current / seg
        is_last = index == len(segments) - 1
        if is_reparse_point(current):
            raise PathBoundaryError(
                f"Reparse point / symlink / NTFS junction is forbidden inside Vault: {current}"
            )
        if not is_last and current.exists() and not current.is_dir():
            raise PathBoundaryError(f"Intermediate path component is not a directory: {current}")

    lexical_target = Path(os.path.abspath(current))
    resolved_target = lexical_target.resolve(strict=False)
    norm_lex = os.path.normcase(os.path.normpath(_strip_extended_prefix(str(lexical_target))))
    norm_res = os.path.normcase(os.path.normpath(_strip_extended_prefix(str(resolved_target))))
    if norm_lex != norm_res:
        raise PathBoundaryError(
            f"Target path resolution diverged from lexical path ({lexical_target} -> {resolved_target})."
        )
    if resolved_target == vault_resolved or not resolved_target.is_relative_to(vault_resolved):
        raise PathBoundaryError(
            f"Resolved target path {resolved_target} escapes vault root {vault_resolved}."
        )
    return lexical_target


def _ensure_safe_subdirs(vault_resolved: Path, dir_segments: list[str]) -> Path:
    """Create missing Vault subdirectories one level at a time while checking for reparse points."""
    current = vault_resolved
    for seg in dir_segments:
        current = current / seg
        if is_reparse_point(current):
            raise PathBoundaryError(f"Refusing to traverse reparse point directory: {current}")
        if current.exists():
            if not current.is_dir():
                raise PathBoundaryError(f"Cannot create subdirectory over existing file: {current}")
        else:
            try:
                current.mkdir(exist_ok=False)
            except FileExistsError:
                if is_reparse_point(current) or not current.is_dir():
                    raise PathBoundaryError(
                        f"Concurrent path mutation detected at directory: {current}"
                    ) from None
        if is_reparse_point(current):
            raise PathBoundaryError(f"Directory became a reparse point after creation: {current}")
    return current


def _write_exclusive_file(target: Path, payload: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
    fd = os.open(str(target), flags, 0o666)
    wrote_ok = False
    try:
        st = os.fstat(fd)
        if st.st_nlink > 1:
            raise PathBoundaryError(f"Unexpected hard link count ({st.st_nlink}) on new file: {target}")
        view = memoryview(payload)
        total = 0
        while total < len(payload):
            written = os.write(fd, view[total:])
            if written <= 0:
                raise OSError(f"Short write on {target}")
            total += written
        os.fsync(fd)
        wrote_ok = True
    finally:
        os.close(fd)
        if not wrote_ok:
            try:
                os.unlink(target)
            except OSError:
                pass


def safe_write_vault_note(
    vault_root: Path | str,
    relative_target: Path | str,
    content: str,
    *,
    allow_overwrite: bool = False,
    overwrite_authorized: bool = False,
) -> Path:
    """Write a UTF-8 note strictly within ``vault_root``.

    - Default (``allow_overwrite=False``): atomic exclusive creation (``O_CREAT | O_EXCL``),
      raising ``FileExistsError`` if the target already exists.
    - If ``allow_overwrite=True`` without ``overwrite_authorized=True``: raises ``PermissionError``
      (S0 default policy forbids unapproved overwrites).
    - Even with explicit overwrite authorization, refuses to overwrite directories,
      reparse points, or files with multiple hard links (``st_nlink > 1``).
    """
    if not isinstance(content, str):
        raise TypeError("Note content must be a str.")
    if allow_overwrite and not overwrite_authorized:
        raise PermissionError(
            "Overwriting existing Vault notes is forbidden without explicit authorization "
            "(overwrite_authorized=True)."
        )

    vault_resolved = validate_vault_root(vault_root)
    segments = _validate_relative_segments(relative_target)
    parent_dir = _ensure_safe_subdirs(vault_resolved, segments[:-1])

    # Re-validate full root + ancestor + target chain immediately prior to open.
    target = resolve_safe_vault_path(vault_resolved, relative_target)
    if target.parent != parent_dir:
        raise PathBoundaryError("Parent directory resolution mismatch.")

    if is_reparse_point(target):
        raise PathBoundaryError(f"Refusing to write through symlink or reparse point: {target}")

    try:
        existing_st = os.lstat(target)
    except FileNotFoundError:
        existing_st = None

    if existing_st is not None:
        if (getattr(existing_st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT) or stat.S_ISLNK(
            existing_st.st_mode
        ):
            raise PathBoundaryError(f"Target is a symlink or reparse point: {target}")
        if stat.S_ISDIR(existing_st.st_mode):
            raise IsADirectoryError(f"Target path is an existing directory: {target}")
        if not allow_overwrite:
            raise FileExistsError(f"Refusing to overwrite existing Vault note: {target}")
        if existing_st.st_nlink > 1:
            raise PathBoundaryError(
                f"Refusing to overwrite hard-linked file (st_nlink={existing_st.st_nlink}): {target}"
            )

    encoded = content.replace("\r\n", "\n").encode("utf-8")

    if not allow_overwrite:
        _write_exclusive_file(target, encoded)
    else:
        # Safe authorized replacement via exclusive sibling temp file + atomic replace.
        tmp_name = f"._tmp_{target.name}_{uuid.uuid4().hex}.part"
        validate_single_segment_name(tmp_name)
        tmp_path = parent_dir / tmp_name
        try:
            _write_exclusive_file(tmp_path, encoded)
            # Re-check target immediately before replace to ensure no hard link / junction appeared.
            try:
                recheck_st = os.lstat(target)
            except FileNotFoundError:
                recheck_st = None
            if recheck_st is not None:
                if (
                    getattr(recheck_st, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
                ) or stat.S_ISLNK(recheck_st.st_mode):
                    raise PathBoundaryError(f"Target became a reparse point prior to replace: {target}")
                if stat.S_ISDIR(recheck_st.st_mode):
                    raise IsADirectoryError(f"Target became a directory prior to replace: {target}")
                if recheck_st.st_nlink > 1:
                    raise PathBoundaryError(
                        f"Refusing to overwrite hard-linked file (st_nlink={recheck_st.st_nlink}): {target}"
                    )
            os.replace(tmp_path, target)
        finally:
            if tmp_path.exists():
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # Post-write sanity check that ancestor chain was not swapped to a reparse point.
    validate_vault_root(vault_resolved)
    return target
