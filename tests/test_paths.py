from pathlib import Path

import pytest

from smart_cleaner.errors import CleanerError, ErrorCode
from smart_cleaner.utils.paths import PathGuard, is_within
from tests.conftest import write


def _code(fn, *args) -> ErrorCode:
    with pytest.raises(CleanerError) as exc:
        fn(*args)
    return exc.value.code


def test_is_within():
    assert is_within(Path("/a/b/c"), Path("/a/b"))
    assert is_within(Path("/a/b"), Path("/a/b"))
    assert not is_within(Path("/a/bc"), Path("/a/b"))  # prefix trick must not pass


def test_scan_outside_allowed_root_is_refused(guard, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    assert _code(guard.check_scan_dir, str(outside)) == ErrorCode.PATH_NOT_ALLOWED


def test_dot_dot_escape_is_refused(guard, root, tmp_path):
    (tmp_path / "secret").mkdir()
    assert _code(guard.check_scan_dir, str(root / ".." / "secret")) == ErrorCode.PATH_NOT_ALLOWED


def test_missing_and_file_paths(guard, root):
    assert _code(guard.check_scan_dir, str(root / "nope")) == ErrorCode.PATH_NOT_FOUND
    f = write(root / "a.txt")
    assert _code(guard.check_scan_dir, str(f)) == ErrorCode.NOT_A_DIRECTORY


def test_delete_refuses_root_quarantine_and_symlink(guard, root, settings):
    assert _code(guard.check_delete_target, str(root)) == ErrorCode.PROTECTED_PATH
    target = write(root / "real.txt")
    link = root / "link.txt"
    link.symlink_to(target)
    assert _code(guard.check_delete_target, str(link)) == ErrorCode.PROTECTED_PATH


def test_delete_refuses_protected_system_folder(settings, root):
    system = root / "Windows"
    write(system / "kernel.dll")
    guard = PathGuard(settings.allowed_roots, settings.quarantine_dir, protected=[system])
    assert _code(guard.check_delete_target, str(system / "kernel.dll")) == ErrorCode.PROTECTED_PATH
