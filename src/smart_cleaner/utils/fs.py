"""Low-level filesystem helpers: a time-bounded directory walk, hashing, size formatting."""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

CHUNK = 1024 * 1024  # 1 MB
PARTIAL_HASH_BYTES = 64 * 1024


@dataclass
class ScanBudget:
    """Cooperative timeout: long loops call `expired()` and stop early when it returns True."""

    timeout_sec: float
    started: float = field(default_factory=lambda: time.monotonic())
    timed_out: bool = False
    files_seen: int = 0
    unreadable: int = 0

    def expired(self) -> bool:
        if not self.timed_out and time.monotonic() - self.started > self.timeout_sec:
            self.timed_out = True
            logger.warning("Scan budget of %ss exhausted; returning partial results", self.timeout_sec)
        return self.timed_out


def iter_files(root: Path, excluded: frozenset[str], budget: ScanBudget) -> Iterator[os.DirEntry]:
    """Yield regular files under root (no symlinks, skipping excluded folder names)."""
    stack = [str(root)]
    while stack:
        if budget.expired():
            return
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if budget.expired():
                        return
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if entry.name not in excluded:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            budget.files_seen += 1
                            yield entry
                    except OSError:
                        budget.unreadable += 1
        except OSError:
            budget.unreadable += 1


def hash_file(path: str, budget: ScanBudget, limit: int | None = None) -> str | None:
    """SHA-256 of the file (or of its first `limit` bytes). None if unreadable or out of time."""
    h = hashlib.sha256()
    remaining = limit
    try:
        with open(path, "rb") as f:
            while True:
                if budget.expired():
                    return None
                size = CHUNK if remaining is None else min(CHUNK, remaining)
                if size <= 0:
                    break
                chunk = f.read(size)
                if not chunk:
                    break
                h.update(chunk)
                if remaining is not None:
                    remaining -= len(chunk)
    except OSError:
        budget.unreadable += 1
        return None
    return h.hexdigest()


def dir_size(path: Path, excluded: frozenset[str] | None, budget: ScanBudget) -> tuple[int, float]:
    """Total size and newest mtime of files under path. excluded=None counts everything."""
    total, newest = 0, 0.0
    for entry in iter_files(path, excluded or frozenset(), budget):
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        total += st.st_size
        newest = max(newest, st.st_mtime)
    return total, newest


def human_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num_bytes) < 1024 or unit == "TB":
            return f"{num_bytes:.0f} {unit}" if unit == "B" else f"{num_bytes:.1f} {unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f} TB"  # pragma: no cover


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")
