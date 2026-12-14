"""Runtime configuration, loaded from environment variables (or a .env file)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# Folders we never descend into while scanning (caches, VCS internals, system trash).
DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".idea",
        ".vscode",
        "$RECYCLE.BIN",
        "System Volume Information",
        ".Trash",
        ".Trashes",
    }
)

# Files that mark a folder as a "project" root.
PROJECT_MARKERS: frozenset[str] = frozenset(
    {
        ".git",
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "setup.py",
        "pom.xml",
        "build.gradle",
        "Cargo.toml",
        "go.mod",
        "composer.json",
    }
)
PROJECT_MARKER_SUFFIXES: tuple[str, ...] = (".sln", ".csproj")

MAX_RESULTS_CAP = 500
MAX_TIMEOUT_SEC = 600
CONFIRMATION_TTL_SEC = 600  # a deletion preview is valid for 10 minutes


@dataclass(frozen=True)
class Settings:
    allowed_roots: tuple[Path, ...]
    quarantine_dir: Path
    excluded_dirs: frozenset[str] = DEFAULT_EXCLUDED_DIRS
    confirmation_ttl_sec: int = CONFIRMATION_TTL_SEC


def _split_paths(raw: str) -> list[Path]:
    return [Path(p.strip()).expanduser().resolve() for p in raw.split(os.pathsep) if p.strip()]


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from environment variables.

    CLEANER_ALLOWED_ROOTS   folders the server may scan/delete in (os.pathsep separated).
                            Defaults to the user's home folder.
    CLEANER_QUARANTINE_DIR  where "deleted" items are moved. Defaults to
                            ~/.smart_cleaner/pending_deletion
    """
    env = os.environ if env is None else env
    roots = _split_paths(env.get("CLEANER_ALLOWED_ROOTS", "")) or [Path.home().resolve()]
    quarantine_raw = env.get("CLEANER_QUARANTINE_DIR") or str(
        Path.home() / ".smart_cleaner" / "pending_deletion"
    )
    return Settings(
        allowed_roots=tuple(roots),
        quarantine_dir=Path(quarantine_raw).expanduser().resolve(),
    )
