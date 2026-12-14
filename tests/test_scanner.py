from itertools import count
from unittest.mock import patch
from pathlib import Path

from smart_cleaner.models import (
    DuplicatesIn,
    EmptyFoldersIn,
    LargeFilesIn,
    OldFilesIn,
    OldProjectsIn,
)
from tests.conftest import write

MB = 1024 * 1024


def test_find_large_files_sorted_and_truncated(scanner, root):
    write(root / "small.bin", b"0" * 10)
    write(root / "a" / "big1.bin", b"1" * (2 * MB))
    write(root / "b" / "big2.bin", b"2" * (3 * MB))
    res = scanner.find_large_files(LargeFilesIn(path=str(root), min_size_mb=1, max_results=1))
    assert res["total_found"] == 2
    assert res["truncated"] is True
    assert res["items"][0]["path"].endswith("big2.bin")


def test_find_duplicates_groups_identical_content_only(scanner, root):
    write(root / "orig.txt", "same content" * 200, age_days=10)
    write(root / "copy" / "orig (1).txt", "same content" * 200, age_days=1)
    write(root / "other.txt", "SAME CONTENT" * 200)  # same size, different bytes
    res = scanner.find_duplicates(DuplicatesIn(path=str(root), min_size_kb=0))
    assert res["total_found"] == 1
    group = res["items"][0]
    assert group["suggested_keep"].endswith("orig.txt")  # oldest copy kept
    assert group["duplicates"][0].endswith("orig (1).txt")
    assert res["total_bytes"] == group["size_bytes"]


def test_find_duplicates_ignores_excluded_folders(scanner, root):
    write(root / "a.txt", "dup" * 1000)
    write(root / "node_modules" / "a.txt", "dup" * 1000)
    res = scanner.find_duplicates(DuplicatesIn(path=str(root), min_size_kb=0))
    assert res["total_found"] == 0


def test_find_old_files_uses_age_threshold(scanner, root):
    write(root / "old.doc", b"o" * 100, age_days=400)
    write(root / "new.doc", b"n" * 100, age_days=5)
    res = scanner.find_old_files(OldFilesIn(path=str(root), older_than_days=180))
    assert [Path(i["path"]).name for i in res["items"]] == ["old.doc"]
    assert res["items"][0]["days_unused"] >= 399


def test_find_empty_folders_reports_topmost_only(scanner, root):
    (root / "empty" / "nested" / "deeper").mkdir(parents=True)
    write(root / "full" / "file.txt")
    (root / "full" / "empty_child").mkdir()
    res = scanner.find_empty_folders(EmptyFoldersIn(path=str(root)))
    names = sorted(Path(i["path"]).relative_to(root).as_posix() for i in res["items"])
    assert names == ["empty", "full/empty_child"]


def test_find_old_projects(scanner, root):
    write(root / "old_app" / "package.json", "{}", age_days=300)
    write(root / "old_app" / "index.js", "x", age_days=300)
    write(root / "old_app" / "node_modules" / "lib.js", "y" * 5000, age_days=1)  # cache, not activity
    write(root / "active" / "pyproject.toml", "", age_days=2)
    res = scanner.find_old_projects(OldProjectsIn(path=str(root), inactive_days=180))
    assert len(res["items"]) == 1
    proj = res["items"][0]
    assert proj["path"].endswith("old_app")
    assert proj["size_bytes"] >= 5000  # size includes node_modules


def test_scan_returns_partial_results_on_timeout(scanner, root):
    for i in range(20):
        write(root / f"f{i}.bin", b"z" * (2 * MB))
    ticks = count(start=0, step=10)  # fake clock: every call jumps 10 seconds
    with patch("smart_cleaner.utils.fs.time.monotonic", side_effect=lambda: next(ticks)):
        res = scanner.find_large_files(LargeFilesIn(path=str(root), min_size_mb=1, timeout_sec=15))
    assert res["timed_out"] is True
    assert res["total_found"] < 20
