"""Shared fixtures. Every test runs inside pytest's tmp_path - the real disk is never touched."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from smart_cleaner.config import Settings
from smart_cleaner.services.quarantine import QuarantineService
from smart_cleaner.services.scanner import ScannerService
from smart_cleaner.utils.paths import PathGuard

DAY = 86_400


def write(path: Path, content: bytes | str = b"x", age_days: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    if age_days is not None:
        ts = time.time() - age_days * DAY
        os.utime(path, (ts, ts))
    return path


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "home"
    r.mkdir()
    return r


@pytest.fixture
def settings(tmp_path: Path, root: Path) -> Settings:
    return Settings(allowed_roots=(root.resolve(),), quarantine_dir=(tmp_path / "pending").resolve())


@pytest.fixture
def guard(settings: Settings) -> PathGuard:
    return PathGuard(settings.allowed_roots, settings.quarantine_dir, protected=[])


@pytest.fixture
def scanner(settings: Settings, guard: PathGuard) -> ScannerService:
    return ScannerService(settings, guard)


@pytest.fixture
def quarantine(settings: Settings, guard: PathGuard) -> QuarantineService:
    return QuarantineService(settings, guard)
