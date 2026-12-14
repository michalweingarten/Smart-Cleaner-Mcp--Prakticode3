"""Read-only analysis: duplicates, large files, unused files, old projects, empty folders.

Nothing in this module changes the filesystem.
"""

from __future__ import annotations

import heapq
import logging
import os
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from smart_cleaner.config import PROJECT_MARKER_SUFFIXES, PROJECT_MARKERS, Settings
from smart_cleaner.models import (
    DuplicatesIn,
    EmptyFoldersIn,
    LargeFilesIn,
    OldFilesIn,
    OldProjectsIn,
)
from smart_cleaner.utils.fs import (
    PARTIAL_HASH_BYTES,
    ScanBudget,
    dir_size,
    hash_file,
    human_size,
    iso,
    iter_files,
)
from smart_cleaner.utils.paths import PathGuard

logger = logging.getLogger(__name__)
DAY = 86_400


def _envelope(root: Path, budget: ScanBudget, items: list, total_found: int, max_results: int,
              total_bytes: int, **extra: Any) -> dict[str, Any]:
    return {
        "root": str(root),
        "items": items,
        "returned": len(items),
        "total_found": total_found,
        "truncated": total_found > max_results,
        "timed_out": budget.timed_out,
        "total_bytes": total_bytes,
        "total_human": human_size(total_bytes),
        "files_scanned": budget.files_seen,
        "unreadable_skipped": budget.unreadable,
        **extra,
    }


class ScannerService:
    def __init__(self, settings: Settings, guard: PathGuard) -> None:
        self.settings = settings
        self.guard = guard

    def _excluded(self) -> frozenset[str]:
        # never scan our own quarantine folder
        return self.settings.excluded_dirs | {self.settings.quarantine_dir.name}

    # ------------------------------------------------------------------ large
    def find_large_files(self, req: LargeFilesIn) -> dict[str, Any]:
        root = self.guard.check_scan_dir(req.path)
        budget = ScanBudget(req.timeout_sec)
        threshold = int(req.min_size_mb * 1024 * 1024)
        heap: list[tuple[int, str, float]] = []
        found = total = 0
        for entry in iter_files(root, self._excluded(), budget):
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if st.st_size < threshold:
                continue
            found += 1
            total += st.st_size
            item = (st.st_size, entry.path, st.st_mtime)
            if len(heap) < req.max_results:
                heapq.heappush(heap, item)
            else:
                heapq.heappushpop(heap, item)
        items = [
            {"path": p, "size_bytes": s, "size_human": human_size(s), "modified": iso(m)}
            for s, p, m in sorted(heap, reverse=True)
        ]
        return _envelope(root, budget, items, found, req.max_results, total)

    # -------------------------------------------------------------------- old
    def find_old_files(self, req: OldFilesIn) -> dict[str, Any]:
        root = self.guard.check_scan_dir(req.path)
        budget = ScanBudget(req.timeout_sec)
        now = time.time()
        cutoff = now - req.older_than_days * DAY
        min_bytes = req.min_size_kb * 1024
        matches: list[tuple[int, str, float]] = []
        for entry in iter_files(root, self._excluded(), budget):
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            # Conservative: the most recent of "opened" and "modified" counts as last use.
            last_used = max(st.st_atime, st.st_mtime)
            if last_used <= cutoff and st.st_size >= min_bytes:
                matches.append((st.st_size, entry.path, last_used))
        matches.sort(reverse=True)  # biggest space savings first
        items = [
            {
                "path": p,
                "size_bytes": s,
                "size_human": human_size(s),
                "last_used": iso(lu),
                "days_unused": int((now - lu) // DAY),
            }
            for s, p, lu in matches[: req.max_results]
        ]
        return _envelope(
            root, budget, items, len(matches), req.max_results, sum(m[0] for m in matches),
            note="last_used = later of last-access and last-modified time. Some systems do not "
                 "update access time, so treat this as an estimate.",
        )

    # ------------------------------------------------------------- duplicates
    def find_duplicates(self, req: DuplicatesIn) -> dict[str, Any]:
        root = self.guard.check_scan_dir(req.path)
        budget = ScanBudget(req.timeout_sec)
        min_bytes = max(1, req.min_size_kb * 1024)

        # Stage 1: group by size (cheap)
        by_size: dict[int, list[tuple[str, float]]] = defaultdict(list)
        for entry in iter_files(root, self._excluded(), budget):
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if st.st_size >= min_bytes:
                by_size[st.st_size].append((entry.path, st.st_mtime))

        # Stage 2: partial hash, Stage 3: full hash - only for files that still collide
        groups: list[dict[str, Any]] = []
        for size, files in by_size.items():
            if len(files) < 2 or budget.expired():
                continue
            by_partial: dict[str, list[tuple[str, float]]] = defaultdict(list)
            for path, mtime in files:
                h = hash_file(path, budget, PARTIAL_HASH_BYTES)
                if h:
                    by_partial[h].append((path, mtime))
            for candidates in by_partial.values():
                if len(candidates) < 2:
                    continue
                by_full: dict[str, list[tuple[str, float]]] = defaultdict(list)
                for path, mtime in candidates:
                    h = hash_file(path, budget) if size > PARTIAL_HASH_BYTES else "same-partial"
                    if h:
                        by_full[h].append((path, mtime))
                for digest, same in by_full.items():
                    if len(same) < 2:
                        continue
                    same.sort(key=lambda x: (x[1], len(x[0])))  # oldest copy first = the original
                    groups.append(
                        {
                            "size_bytes": size,
                            "size_human": human_size(size),
                            "copies": len(same),
                            "wasted_bytes": size * (len(same) - 1),
                            "suggested_keep": same[0][0],
                            "duplicates": [p for p, _ in same[1:]],
                        }
                    )

        groups.sort(key=lambda g: g["wasted_bytes"], reverse=True)
        wasted = sum(g["wasted_bytes"] for g in groups)
        return _envelope(
            root, budget, groups[: req.max_results], len(groups), req.max_results, wasted,
            note="suggested_keep is the oldest copy. Only paths in 'duplicates' are candidates "
                 "for deletion. total_bytes = space that would be freed.",
        )

    # ---------------------------------------------------------- empty folders
    def find_empty_folders(self, req: EmptyFoldersIn) -> dict[str, Any]:
        root = self.guard.check_scan_dir(req.path)
        budget = ScanBudget(req.timeout_sec)
        excluded = self._excluded()
        empty: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(root, topdown=False, followlinks=False):
            if budget.expired():
                break
            parts = Path(dirpath).relative_to(root).parts
            if any(part in excluded for part in parts):
                continue
            budget.files_seen += len(filenames)
            children = [os.path.join(dirpath, d) for d in dirnames]
            # A child we never visited (excluded, unreadable, symlink) counts as non-empty.
            if not filenames and all(c in empty for c in children):
                empty.add(dirpath)
        empty.discard(str(root))
        # Report only the top-most empty folder of each empty subtree
        top = sorted(p for p in empty if os.path.dirname(p) not in empty)
        items = [{"path": p} for p in top[: req.max_results]]
        return _envelope(root, budget, items, len(top), req.max_results, 0)

    # ----------------------------------------------------------- old projects
    @staticmethod
    def _project_markers(path: Path) -> list[str]:
        try:
            names = os.listdir(path)
        except OSError:
            return []
        return sorted(
            n for n in names if n in PROJECT_MARKERS or n.endswith(PROJECT_MARKER_SUFFIXES)
        )

    def find_old_projects(self, req: OldProjectsIn) -> dict[str, Any]:
        root = self.guard.check_scan_dir(req.path)
        budget = ScanBudget(req.timeout_sec)
        now = time.time()
        cutoff = now - req.inactive_days * DAY
        excluded = self._excluded()
        found: list[dict[str, Any]] = []
        stack = [root]
        while stack and not budget.expired():
            current = stack.pop()
            markers = self._project_markers(current)
            if markers and current != root:
                # activity = newest source file (ignoring caches/.git); size = everything
                _, newest = dir_size(current, excluded, budget)
                total, _ = dir_size(current, None, budget)
                if newest and newest <= cutoff:
                    found.append(
                        {
                            "path": str(current),
                            "markers": markers,
                            "last_activity": iso(newest),
                            "days_inactive": int((now - newest) // 86_400),
                            "size_bytes": total,
                            "size_human": human_size(total),
                            "has_git": ".git" in markers,
                        }
                    )
                continue  # do not look for nested projects inside a project
            try:
                with os.scandir(current) as it:
                    for e in it:
                        if e.is_dir(follow_symlinks=False) and e.name not in excluded:
                            stack.append(Path(e.path))
            except OSError:
                budget.unreadable += 1
        found.sort(key=lambda x: x["size_bytes"], reverse=True)
        return _envelope(
            root, budget, found[: req.max_results], len(found), req.max_results,
            sum(f["size_bytes"] for f in found),
            note="Projects with has_git=true may contain unpushed work; ask the user before "
                 "suggesting deletion.",
        )
