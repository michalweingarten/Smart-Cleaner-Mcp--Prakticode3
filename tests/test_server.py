"""Tests through the MCP layer: tool registration, schemas and the {ok, data, error} envelope."""

import json

from smart_cleaner.server import build_server
from tests.conftest import write

EXPECTED_TOOLS = {
    "find_duplicates", "find_large_files", "find_old_files", "find_empty_folders",
    "find_old_projects", "safe_delete", "list_pending_deletion", "restore_from_pending",
    "purge_pending_deletion",
}


async def _call(server, name, args):
    result = await server.call_tool(name, args)
    # FastMCP returns (content, structured) for dict-returning tools
    if isinstance(result, tuple):
        return result[1].get("result", result[1])
    return json.loads(result[0].text)


async def test_all_tools_registered_with_descriptions(settings):
    tools = {t.name: t for t in await build_server(settings).list_tools()}
    assert set(tools) == EXPECTED_TOOLS
    for t in tools.values():
        assert "Use when" in t.description
    assert tools["find_large_files"].inputSchema["required"] == ["path"]
    assert tools["purge_pending_deletion"].annotations.destructiveHint is True


async def test_invalid_input_returns_structured_error(settings, root):
    res = await _call(build_server(settings), "find_old_files", {"path": str(root), "older_than_days": 0})
    assert res["ok"] is False
    assert res["error"]["code"] == "INVALID_INPUT"
    assert "older_than_days" in res["error"]["message"]


async def test_confirm_without_token_is_rejected(settings, root):
    f = write(root / "a.txt")
    res = await _call(build_server(settings), "safe_delete", {"paths": [str(f)], "confirm": True})
    assert res["error"]["code"] == "INVALID_INPUT"
    assert f.exists()


async def test_end_to_end_scan_then_safe_delete(settings, root):
    server = build_server(settings)
    write(root / "x.bin", b"1" * 5000)
    dup = write(root / "copy" / "x.bin", b"1" * 5000)
    scan = await _call(server, "find_duplicates", {"path": str(root), "min_size_kb": 0})
    assert scan["ok"] and scan["data"]["total_found"] == 1
    preview = await _call(server, "safe_delete", {"paths": [str(dup)]})
    token = preview["data"]["confirmation_token"]
    done = await _call(server, "safe_delete", {"paths": [str(dup)], "confirm": True, "confirmation_token": token})
    assert done["ok"] and len(done["data"]["moved"]) == 1
    assert not dup.exists()


async def test_path_outside_root_gives_hint(settings, tmp_path):
    res = await _call(build_server(settings), "find_large_files", {"path": str(tmp_path)})
    assert res["error"]["code"] == "PATH_NOT_ALLOWED"
    assert res["error"]["hint"]
