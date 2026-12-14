"""Smart Cleaner MCP server - entry point and tool definitions.

This file only *defines tools*: it validates input, delegates to the services,
and wraps the result in the {ok, data, error} envelope. No business logic here.
"""


import asyncio
import logging
import os
import sys
from collections.abc import Callable
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ValidationError
from typer import confirm

from smart_cleaner.config import Settings, load_settings
from smart_cleaner.errors import CleanerError, ErrorCode, fail, ok
from smart_cleaner.models import (
    DuplicatesIn,
    EmptyFoldersIn,
    LargeFilesIn,
    OldFilesIn,
    OldProjectsIn,
    PurgeIn,
    RestoreIn,
    SafeDeleteIn,
)
from smart_cleaner.services import quarantine
from smart_cleaner.services.quarantine import QuarantineService
from smart_cleaner.services.scanner import ScannerService
from smart_cleaner.utils import paths
from smart_cleaner.utils.paths import PathGuard

logger = logging.getLogger("smart_cleaner")

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True)
MOVES = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False)

SCAN_PARAMS = """
Parameters:
- path: folder to scan (absolute, or starting with ~). If unknown, ask the user.
- max_results: how many items to return (1-500, default 50).
- timeout_sec: scan time budget (1-600, default 60). On timeout, partial results are returned with timed_out=true."""

RETURNS = """
Returns: {ok, data, error}. data has items, total_found, truncated, timed_out, total_bytes, total_human.
On failure error = {code, message, hint}; follow the hint."""


def _format_validation(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, err['loc'])) or 'input'}: {err['msg']}" for err in e.errors())


async def _run(model_cls: type[BaseModel], fn: Callable[[Any], dict], raw: dict, timeout: float = 600) -> dict[str, Any]:
    """Validate -> run blocking work in a thread (keeps the event loop free) -> envelope."""
    try:
        req = model_cls(**raw)
    except ValidationError as e:
        return fail(ErrorCode.INVALID_INPUT, _format_validation(e), "Fix the listed parameters and call again.")
    try:
        result = await asyncio.wait_for(asyncio.to_thread(fn, req), timeout=timeout + 10)
        return ok(result)
    except CleanerError as e:
        return {"ok": False, "data": None, "error": e.to_dict()}
    except asyncio.TimeoutError:
        return fail(ErrorCode.TIMEOUT, "The operation took too long.", "Scan a smaller folder or raise timeout_sec.")
    except PermissionError as e:
        return fail(ErrorCode.PERMISSION_DENIED, str(e), "Choose a folder the user can read.")
    except Exception:  # last line of defense: never crash the server
        logger.exception("Unexpected error in %s", getattr(fn, "__name__", fn))
        return fail(ErrorCode.INTERNAL_ERROR, "Unexpected server error.", "Check the server log (stderr).")


def build_server(settings: Settings) -> FastMCP:
    guard = PathGuard(settings.allowed_roots, settings.quarantine_dir)
    scanner = ScannerService(settings, guard)
    quarantine = QuarantineService(settings, guard)
    mcp = FastMCP("smart-cleaner")

    # ------------------------------------------------------------ scanning
    @mcp.tool(annotations=READ_ONLY, description="""Find identical files (same content, compared by SHA-256) under a folder.
Use when: the user wants to free space, asks about duplicate/copied files, or wants a cleanup report.
Read-only: never deletes anything.
- min_size_kb: ignore files smaller than this (default 1).""" + SCAN_PARAMS + RETURNS + """
Each item: size, copies, wasted_bytes, suggested_keep (oldest copy), duplicates (deletion candidates).""")
    async def find_duplicates(path: str, min_size_kb: int = 1, max_results: int = 50, timeout_sec: int = 60) -> dict[str, Any]:
        return await _run(DuplicatesIn, scanner.find_duplicates, dict(path=path, min_size_kb=min_size_kb, max_results=max_results, timeout_sec=timeout_sec), timeout_sec)

    @mcp.tool(annotations=READ_ONLY, description="""Find the biggest files under a folder, largest first.
Use when: the user asks what takes up disk space, or wants to free space quickly.
Read-only: never deletes anything.
- min_size_mb: only files at least this big (default 100).""" + SCAN_PARAMS + RETURNS)
    async def find_large_files(path: str, min_size_mb: float = 100, max_results: int = 50, timeout_sec: int = 60) -> dict[str, Any]:
        return await _run(LargeFilesIn, scanner.find_large_files, dict(path=path, min_size_mb=min_size_mb, max_results=max_results, timeout_sec=timeout_sec), timeout_sec)

    @mcp.tool(annotations=READ_ONLY, description="""Find files not opened or modified for a long time (default: 180 days = half a year), biggest first.
Use when: the user asks about forgotten, unused or old files.
Read-only. Note: 'last used' is an estimate because some systems do not record access time.
- older_than_days: unused for at least this many days (default 180).
- min_size_kb: ignore smaller files (default 0).""" + SCAN_PARAMS + RETURNS)
    async def find_old_files(path: str, older_than_days: int = 180, min_size_kb: int = 0,
                             max_results: int = 50, timeout_sec: int = 60) -> dict[str, Any]:
        return await _run(OldFilesIn, scanner.find_old_files, dict(path=path, older_than_days=older_than_days, min_size_kb=min_size_kb, max_results=max_results, timeout_sec=timeout_sec), timeout_sec)

    @mcp.tool(annotations=READ_ONLY, description="""Find empty folders (folders with no files at any depth). Only the top-most empty folder of each empty tree is listed.
Use when: the user wants to tidy up folder structure.
Read-only. Folders inside .git, node_modules, etc. are ignored.""" + SCAN_PARAMS + RETURNS)
    async def find_empty_folders(path: str, max_results: int = 50, timeout_sec: int = 60) -> dict[str, Any]:
        return await _run(EmptyFoldersIn, scanner.find_empty_folders, dict(path=path, max_results=max_results, timeout_sec=timeout_sec), timeout_sec)

    @mcp.tool(annotations=READ_ONLY, description="""Find old code projects (folders containing .git, package.json, pyproject.toml, *.sln, etc.) with no file changes for a long time, biggest first.
Use when: the user asks about old/abandoned projects or developer clutter.
Read-only. Warn the user when has_git=true: the project may contain work that was never pushed.
- inactive_days: no changes for at least this many days (default 180).""" + SCAN_PARAMS + RETURNS)
    async def find_old_projects(path: str, inactive_days: int = 180, max_results: int = 50, timeout_sec: int = 60) -> dict[str, Any]:
        return await _run(OldProjectsIn, scanner.find_old_projects, dict(path=path, inactive_days=inactive_days, max_results=max_results, timeout_sec=timeout_sec), timeout_sec)

    # ------------------------------------------------------------ deletion
    @mcp.tool(annotations=MOVES, description="""Safely 'delete' files or folders by MOVING them to a pending-deletion folder (fully reversible). Always two steps:
1) Call with confirm=false (default). Nothing is moved. You get the list, total size and a confirmation_token.
2) Show that list to the user and ask for explicit approval. ONLY if the user clearly says yes, call again with the SAME paths, confirm=true and the confirmation_token.
Never set confirm=true without the user's approval in this conversation. Never invent a token.
Use when: the user wants to remove items found by the find_* tools.
- paths: list of absolute paths (1-200). Symlinks, system folders and allowed-root folders are refused.
Returns: step 1 -> items, rejected, confirmation_token. Step 2 -> moved (with item_id), failed, rejected.
Errors: INVALID_TOKEN (token expired or list changed: repeat step 1), PATH_NOT_ALLOWED, PROTECTED_PATH.""")
    async def safe_delete(paths: list[str] | str, confirm: bool = False, confirmation_token: str | None = None) -> dict[str, Any]:
        return await _run(SafeDeleteIn, quarantine.safe_delete, dict(paths=[paths] if isinstance(paths, str) else paths, confirm=confirm, confirmation_token=confirmation_token))

    @mcp.tool(annotations=READ_ONLY, description="""List everything currently in the pending-deletion folder, with item_id, original path, size and when it was moved.
Use when: the user asks what was deleted, wants to undo, or wants to empty the pending-deletion folder.
Returns: items, count, total_bytes, total_human.""")
    async def list_pending_deletion() -> dict[str, Any]:
        return await _run(_NoInput, lambda _: quarantine.list_pending(), {})

    @mcp.tool(annotations=MOVES, description="""Undo a deletion: move items from the pending-deletion folder back to their original location.
Use when: the user regrets a deletion or asks to restore something.
- item_ids: ids from safe_delete or list_pending_deletion.
Never overwrites: if the original path is taken again, that item fails with ALREADY_EXISTS.
Returns: restored, failed.""")
    async def restore_from_pending(item_ids: list[str] | str) -> dict[str, Any]:
        return await _run(RestoreIn, quarantine.restore, dict(item_ids=[item_ids] if isinstance(item_ids, str) else item_ids))

    @mcp.tool(annotations=DESTRUCTIVE, description="""PERMANENTLY delete items from the pending-deletion folder to actually free disk space. Cannot be undone. Two steps, like safe_delete:
1) Call with confirm=false to get the list and a confirmation_token.
2) Only after the user explicitly approves, call again with confirm=true and the token.
- item_ids: specific ids, or omit to purge everything in the pending-deletion folder.
Use when: the user explicitly asks to empty the pending-deletion folder / free the space for good.""")
    async def purge_pending_deletion(item_ids: list[str] | None = None, confirm: bool = False,
                                     confirmation_token: str | None = None) -> dict[str, Any]:
        return await _run(PurgeIn, quarantine.purge, dict(item_ids=item_ids, confirm=confirm, confirmation_token=confirmation_token))

    return mcp


class _NoInput(BaseModel):
    pass


def main() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:  # python-dotenv is optional
        pass
    # IMPORTANT: stdout is the MCP channel; logs must go to stderr only.
    logging.basicConfig(
        stream=sys.stderr,
        level=os.environ.get("CLEANER_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = load_settings()
    logger.info("Allowed roots: %s | pending folder: %s",
                [str(r) for r in settings.allowed_roots], settings.quarantine_dir)
    build_server(settings).run()  # stdio transport by default


if __name__ == "__main__":
    main()
