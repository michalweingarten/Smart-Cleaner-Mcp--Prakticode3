from unittest.mock import patch

import pytest

from smart_cleaner.errors import CleanerError, ErrorCode
from smart_cleaner.models import PurgeIn, RestoreIn, SafeDeleteIn
from tests.conftest import write


def _preview(q, paths):
    return q.safe_delete(SafeDeleteIn(paths=[str(p) for p in paths]))


def _confirm(q, paths, token):
    return q.safe_delete(SafeDeleteIn(paths=[str(p) for p in paths], confirm=True, confirmation_token=token))


def test_preview_moves_nothing(quarantine, root):
    f = write(root / "a.txt", "hello")
    res = _preview(quarantine, [f])
    assert res["status"] == "awaiting_user_confirmation"
    assert res["confirmation_token"]
    assert f.exists()


def test_confirm_moves_to_pending_and_restore_brings_back(quarantine, root, settings):
    f = write(root / "docs" / "a.txt", "hello")
    token = _preview(quarantine, [f])["confirmation_token"]
    moved = _confirm(quarantine, [f], token)["moved"]
    assert not f.exists()
    assert quarantine.list_pending()["count"] == 1
    assert (settings.quarantine_dir / moved[0]["item_id"] / "a.txt").exists()

    res = quarantine.restore(RestoreIn(item_ids=[moved[0]["item_id"]]))
    assert res["restored"] and f.read_text() == "hello"
    assert quarantine.list_pending()["count"] == 0


def test_token_cannot_be_reused_or_used_for_other_files(quarantine, root):
    a, b = write(root / "a.txt"), write(root / "b.txt")
    token = _preview(quarantine, [a])["confirmation_token"]
    with pytest.raises(CleanerError) as exc:
        _confirm(quarantine, [a, b], token)  # list changed after approval
    assert exc.value.code == ErrorCode.INVALID_TOKEN
    _confirm(quarantine, [a], token)
    with pytest.raises(CleanerError) as exc:
        _confirm(quarantine, [b], token)  # already consumed
    assert exc.value.code == ErrorCode.INVALID_TOKEN


def test_expired_token_is_rejected(quarantine, root):
    a = write(root / "a.txt")
    token = _preview(quarantine, [a])["confirmation_token"]
    with patch("smart_cleaner.services.quarantine.time.time", return_value=10**12):
        with pytest.raises(CleanerError) as exc:
            _confirm(quarantine, [a], token)
    assert exc.value.code == ErrorCode.INVALID_TOKEN
    assert a.exists()


def test_bad_paths_are_rejected_but_good_ones_kept(quarantine, root, tmp_path):
    good = write(root / "ok.txt")
    outside = write(tmp_path / "outside.txt")
    res = _preview(quarantine, [good, outside, root / "missing.txt"])
    assert [i["path"] for i in res["items"]] == [str(good.resolve())]
    assert {r["code"] for r in res["rejected"]} == {"PATH_NOT_ALLOWED", "PATH_NOT_FOUND"}


def test_move_failure_is_reported_not_raised(quarantine, root):
    f = write(root / "locked.txt")
    token = _preview(quarantine, [f])["confirmation_token"]
    with patch("smart_cleaner.services.quarantine.shutil.move", side_effect=PermissionError("in use")):
        res = _confirm(quarantine, [f], token)
    assert res["moved"] == [] and res["failed"][0]["code"] == "PERMISSION_DENIED"
    assert f.exists()


def test_restore_never_overwrites(quarantine, root):
    f = write(root / "a.txt", "old")
    token = _preview(quarantine, [f])["confirmation_token"]
    item_id = _confirm(quarantine, [f], token)["moved"][0]["item_id"]
    write(f, "new file with same name")
    res = quarantine.restore(RestoreIn(item_ids=[item_id]))
    assert res["failed"][0]["code"] == "ALREADY_EXISTS"
    assert f.read_text() == "new file with same name"


def test_purge_requires_confirmation(quarantine, root):
    f = write(root / "a.txt")
    _confirm(quarantine, [f], _preview(quarantine, [f])["confirmation_token"])
    preview = quarantine.purge(PurgeIn())
    assert preview["status"] == "awaiting_user_confirmation"
    assert quarantine.list_pending()["count"] == 1
    quarantine.purge(PurgeIn(confirm=True, confirmation_token=preview["confirmation_token"]))
    assert quarantine.list_pending()["count"] == 0


def test_folder_selection_absorbs_its_children(quarantine, root):
    d = root / "old_project"
    f = write(d / "main.py", "print(1)")
    res = _preview(quarantine, [d, f])
    assert [i["type"] for i in res["items"]] == ["folder"]
