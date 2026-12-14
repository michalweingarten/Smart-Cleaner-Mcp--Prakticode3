"""Path normalization and safety checks.

The LLM can send *any* string as a path, so every path goes through PathGuard:
  * expanded (~) and made absolute
  * must be inside one of the allowed roots
  * deletion targets may not be an allowed root itself, a system folder,
    the quarantine folder, or a symbolic link
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from smart_cleaner.errors import CleanerError, ErrorCode

_WINDOWS_PROTECTED = [
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
]
_POSIX_PROTECTED = [
    "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/sbin",
    "/sys", "/usr", "/var", "/System", "/Library", "/Applications",
]


def _norm(p: Path | str) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def is_within(child: Path, parent: Path) -> bool:
    """True if child == parent or child is somewhere under parent (case-insensitive on Windows)."""
    c, p = _norm(child), _norm(parent)
    if c == p:
        return True
    prefix = p if p.endswith(os.sep) else p + os.sep
    return c.startswith(prefix)


def default_protected_paths() -> list[Path]:
    raw = _WINDOWS_PROTECTED if sys.platform == "win32" else _POSIX_PROTECTED
    return [Path(p) for p in raw]


class PathGuard:
    def __init__(
        self,
        allowed_roots: tuple[Path, ...],
        quarantine_dir: Path,
        protected: list[Path] | None = None,
    ) -> None:
        self.allowed_roots = allowed_roots
        self.quarantine_dir = quarantine_dir
        self.protected = default_protected_paths() if protected is None else protected

    # ---- helpers -------------------------------------------------------
    @staticmethod
    def _absolute(raw: str) -> Path:
        if "\x00" in raw:
            raise CleanerError(ErrorCode.INVALID_INPUT, "Path contains a NUL character.")
        return Path(os.path.abspath(os.path.expanduser(raw.strip())))

    def _require_allowed(self, path: Path) -> None:
        if not any(is_within(path, root) for root in self.allowed_roots):
            roots = ", ".join(str(r) for r in self.allowed_roots)
            raise CleanerError(
                ErrorCode.PATH_NOT_ALLOWED,
                f"'{path}' is outside the folders this server may access.",
                f"Use a path inside: {roots}. The user can change CLEANER_ALLOWED_ROOTS.",
            )

    # ---- public checks --------------------------------------------------
    def check_scan_dir(self, raw: str) -> Path:
        path = self._absolute(raw)
        if not path.exists():
            raise CleanerError(
                ErrorCode.PATH_NOT_FOUND,
                f"Folder not found: '{path}'.",
                "Check the spelling, or ask the user for the exact folder path.",
            )
        path = path.resolve()
        if not path.is_dir():
            raise CleanerError(
                ErrorCode.NOT_A_DIRECTORY,
                f"'{path}' is a file, not a folder.",
                "Pass the folder that contains it.",
            )
        self._require_allowed(path)
        return path

    def check_delete_target(self, raw: str) -> Path:
        path = self._absolute(raw)
        if path.is_symlink():
            raise CleanerError(
                ErrorCode.PROTECTED_PATH,
                f"'{path}' is a symbolic link; links are never moved.",
                "Remove links manually if needed.",
            )
        if not path.exists():
            raise CleanerError(
                ErrorCode.PATH_NOT_FOUND,
                f"Not found: '{path}'.",
                "It may already be deleted. Re-run the scan to get fresh paths.",
            )
        real = path.resolve()
        self._require_allowed(real)
        if any(_norm(real) == _norm(root) for root in self.allowed_roots):
            raise CleanerError(
                ErrorCode.PROTECTED_PATH,
                f"'{real}' is an allowed root folder and cannot be deleted as a whole.",
                "Select specific files or sub-folders instead.",
            )
        if real.parent == real:
            raise CleanerError(ErrorCode.PROTECTED_PATH, "A drive root cannot be deleted.")
        if any(is_within(real, p) for p in self.protected):
            raise CleanerError(
                ErrorCode.PROTECTED_PATH,
                f"'{real}' is inside a protected system folder.",
                "System folders are never touched by this server.",
            )
        if is_within(real, self.quarantine_dir) or is_within(self.quarantine_dir, real):
            raise CleanerError(
                ErrorCode.PROTECTED_PATH,
                f"'{real}' is (or contains) the pending-deletion folder.",
                "Use purge_pending_deletion to empty the pending-deletion folder.",
            )
        return real
