"""Safe deletion: two-step confirmation + a "pending deletion" (quarantine) folder.

Flow:
  1. preview(paths)            -> validates paths, returns a list + confirmation_token
  2. (the user approves in the chat)
  3. move(paths, token)        -> moves items into the quarantine folder, records a manifest
  4. restore(ids) / purge(ids) -> undo, or delete permanently (purge also needs a token)
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from smart_cleaner.config import Settings
from smart_cleaner.errors import CleanerError, ErrorCode
from smart_cleaner.models import PurgeIn, RestoreIn, SafeDeleteIn
from smart_cleaner.utils.fs import ScanBudget, dir_size, human_size, iso
from smart_cleaner.utils.paths import PathGuard

logger = logging.getLogger(__name__)
MANIFEST = "manifest.json"


@dataclass(frozen=True)
class _Pending:
    action: str
    targets: frozenset[str]
    expires: float


class QuarantineService:
    def __init__(self, settings: Settings, guard: PathGuard) -> None:
        self.settings = settings
        self.guard = guard
        self.dir = settings.quarantine_dir
        self._tokens: dict[str, _Pending] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ manifest
    def _manifest_path(self) -> Path:
        return self.dir / MANIFEST

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            return json.loads(self._manifest_path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self._manifest_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self._manifest_path())  # atomic

    # -------------------------------------------------------------- tokens
    def _issue_token(self, action: str, targets: set[str]) -> str:
        now = time.time()
        self._tokens = {t: p for t, p in self._tokens.items() if p.expires > now}
        token = secrets.token_urlsafe(9)
        self._tokens[token] = _Pending(action, frozenset(targets), now + self.settings.confirmation_ttl_sec)
        return token

    def _consume_token(self, token: str, action: str, targets: set[str]) -> None:
        pending = self._tokens.get(token)
        if pending is None or pending.expires < time.time():
            self._tokens.pop(token, None)
            raise CleanerError(
                ErrorCode.INVALID_TOKEN,
                "The confirmation token is unknown or expired.",
                "Call again with confirm=false to get a fresh preview and token, then ask the user.",
            )
        if pending.action != action or pending.targets != frozenset(targets):
            raise CleanerError(
                ErrorCode.INVALID_TOKEN,
                "The items do not match the list the user approved.",
                "Send exactly the same list that was shown in the preview, or request a new preview.",
            )
        del self._tokens[token]

    # -------------------------------------------------------------- delete
    def _validate(self, paths: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        accepted, rejected = [], []
        for raw in paths:
            try:
                p = self.guard.check_delete_target(raw)
            except CleanerError as e:
                rejected.append({"path": raw, **e.to_dict()})
                continue
            if p.is_dir():
                size, _ = dir_size(p, None, ScanBudget(30))
                kind = "folder"
            else:
                size, kind = p.stat().st_size, "file"
            accepted.append({"path": str(p), "type": kind, "size_bytes": size, "size_human": human_size(size)})
        # drop items already covered by a selected parent folder
        folders = [Path(a["path"]) for a in accepted if a["type"] == "folder"]
        accepted = [a for a in accepted if not any(f in Path(a["path"]).parents for f in folders)]
        return accepted, rejected

    def safe_delete(self, req: SafeDeleteIn) -> dict[str, Any]:
        with self._lock:
            accepted, rejected = self._validate(req.paths)
            if not accepted:
                codes = {r["code"] for r in rejected}
                raise CleanerError(
                    ErrorCode(codes.pop()) if len(codes) == 1 else ErrorCode.INVALID_INPUT,
                    "None of the given paths can be deleted.",
                    "See 'rejected' details: " + "; ".join(f"{r['path']}: {r['code']}" for r in rejected),
                )
            targets = {a["path"] for a in accepted}
            total = sum(a["size_bytes"] for a in accepted)

            if not req.confirm:
                token = self._issue_token("delete", targets)
                return {
                    "status": "awaiting_user_confirmation",
                    "confirmation_token": token,
                    "expires_in_sec": self.settings.confirmation_ttl_sec,
                    "items": accepted,
                    "rejected": rejected,
                    "total_bytes": total,
                    "total_human": human_size(total),
                    "instructions": "Show this list to the user and ask for explicit approval. "
                                    "Only after they say yes, call safe_delete again with the same "
                                    "paths, confirm=true and this confirmation_token.",
                }

            self._consume_token(req.confirmation_token or "", "delete", targets)
            manifest = self._load()
            moved, failed = [], []
            for item in accepted:
                item_id = uuid.uuid4().hex[:10]
                src = Path(item["path"])
                dest = self.dir / item_id / src.name
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dest))
                except OSError as e:
                    logger.warning("Could not move %s: %s", src, e)
                    shutil.rmtree(dest.parent, ignore_errors=True)
                    failed.append({"path": str(src), "code": ErrorCode.PERMISSION_DENIED.value,
                                   "message": str(e), "hint": "Close programs using it, or check permissions."})
                    continue
                manifest[item_id] = {
                    "original_path": str(src),
                    "stored_at": str(dest),
                    "type": item["type"],
                    "size_bytes": item["size_bytes"],
                    "moved_at": iso(time.time()),
                }
                moved.append({"item_id": item_id, **item})
                logger.info("Moved to pending deletion: %s -> %s", src, dest)
            self._save(manifest)
            return {
                "status": "moved_to_pending_deletion",
                "pending_folder": str(self.dir),
                "moved": moved,
                "failed": failed,
                "rejected": rejected,
                "total_bytes": sum(m["size_bytes"] for m in moved),
                "total_human": human_size(sum(m["size_bytes"] for m in moved)),
                "note": "Nothing was permanently deleted. Use restore_from_pending to undo, "
                        "or purge_pending_deletion to free the space.",
            }

    # ---------------------------------------------------------------- list
    def list_pending(self) -> dict[str, Any]:
        with self._lock:
            manifest = self._load()
        items = [{"item_id": k, **v} for k, v in sorted(manifest.items(), key=lambda kv: kv[1]["moved_at"])]
        total = sum(i["size_bytes"] for i in items)
        return {"pending_folder": str(self.dir), "items": items, "count": len(items),
                "total_bytes": total, "total_human": human_size(total)}

    # ------------------------------------------------------------- restore
    def restore(self, req: RestoreIn) -> dict[str, Any]:
        with self._lock:
            manifest = self._load()
            restored, failed = [], []
            for item_id in dict.fromkeys(req.item_ids):
                entry = manifest.get(item_id)
                if entry is None:
                    failed.append({"item_id": item_id, "code": ErrorCode.ITEM_NOT_FOUND.value,
                                   "message": "No such item in pending deletion.",
                                   "hint": "Call list_pending_deletion to see valid item_ids."})
                    continue
                original = Path(entry["original_path"])
                if original.exists():
                    failed.append({"item_id": item_id, "code": ErrorCode.ALREADY_EXISTS.value,
                                   "message": f"'{original}' already exists; not overwriting.",
                                   "hint": "Rename or move the existing item first."})
                    continue
                try:
                    original.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(entry["stored_at"], str(original))
                    shutil.rmtree(Path(entry["stored_at"]).parent, ignore_errors=True)
                except OSError as e:
                    failed.append({"item_id": item_id, "code": ErrorCode.PERMISSION_DENIED.value,
                                   "message": str(e), "hint": "Check permissions on the original folder."})
                    continue
                del manifest[item_id]
                restored.append({"item_id": item_id, "path": str(original)})
            self._save(manifest)
        return {"restored": restored, "failed": failed}

    # --------------------------------------------------------------- purge
    def purge(self, req: PurgeIn) -> dict[str, Any]:
        with self._lock:
            manifest = self._load()
            ids = list(manifest) if req.item_ids is None else list(dict.fromkeys(req.item_ids))
            unknown = [i for i in ids if i not in manifest]
            if unknown:
                raise CleanerError(ErrorCode.ITEM_NOT_FOUND, f"Unknown item_ids: {unknown}",
                                   "Call list_pending_deletion to see valid item_ids.")
            if not ids:
                return {"status": "nothing_to_purge", "purged": [], "total_bytes": 0, "total_human": "0 B"}
            total = sum(manifest[i]["size_bytes"] for i in ids)
            if not req.confirm:
                token = self._issue_token("purge", set(ids))
                return {
                    "status": "awaiting_user_confirmation",
                    "confirmation_token": token,
                    "items": [{"item_id": i, **manifest[i]} for i in ids],
                    "total_bytes": total,
                    "total_human": human_size(total),
                    "instructions": "PERMANENT deletion. Show the list to the user and get explicit "
                                    "approval, then call again with confirm=true and this token.",
                }
            self._consume_token(req.confirmation_token or "", "purge", set(ids))
            purged = []
            for i in ids:
                shutil.rmtree(Path(manifest[i]["stored_at"]).parent, ignore_errors=True)
                purged.append({"item_id": i, "original_path": manifest[i]["original_path"]})
                del manifest[i]
                logger.info("Permanently deleted pending item %s", i)
            self._save(manifest)
        return {"status": "purged", "purged": purged, "total_bytes": total, "total_human": human_size(total)}
