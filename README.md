# Smart Cleaner MCP Server

An MCP server that scans your computer for clutter — **duplicate files, large files, files unused for half a year, old code projects and empty folders** — shows a report, and deletes **only after explicit user approval**, by moving items to a reversible *pending-deletion* folder.

## Tools

| Tool | What it does | Changes files? |
|---|---|---|
| `find_duplicates` | Groups identical files (size → partial hash → full SHA-256), suggests which copy to keep | No |
| `find_large_files` | Largest files above `min_size_mb` | No |
| `find_old_files` | Files not opened/modified for `older_than_days` (default 180) | No |
| `find_empty_folders` | Top-most empty folders | No |
| `find_old_projects` | Project folders (`.git`, `package.json`, `pyproject.toml`, `*.sln`…) inactive for `inactive_days` | No |
| `safe_delete` | **Two-step**: preview + token → user approves → move to pending folder | Moves (reversible) |
| `list_pending_deletion` | What is waiting in the pending folder | No |
| `restore_from_pending` | Undo: move items back (never overwrites) | Moves back |
| `purge_pending_deletion` | **Two-step** permanent delete of pending items | Yes (permanent) |

All tools return the same envelope:

```json
{ "ok": true,  "data": { ... }, "error": null }
{ "ok": false, "data": null, "error": { "code": "PATH_NOT_ALLOWED", "message": "...", "hint": "..." } }
```

Error codes: `INVALID_INPUT`, `PATH_NOT_FOUND`, `NOT_A_DIRECTORY`, `PATH_NOT_ALLOWED`, `PROTECTED_PATH`, `PERMISSION_DENIED`, `TIMEOUT`, `INVALID_TOKEN`, `ITEM_NOT_FOUND`, `ALREADY_EXISTS`, `INTERNAL_ERROR`.

## How safe deletion works

```
find_* (read-only report)
   → safe_delete(paths)                       # nothing moves; returns list + confirmation_token
   → the model shows the list, the user says "yes"
   → safe_delete(paths, confirm=true, token)  # items move to the pending-deletion folder
   → restore_from_pending(ids)  or  purge_pending_deletion (again two-step)
```

The token is single-use, expires after 10 minutes, and only matches the exact list that was previewed.

## Safety

- The server only works inside `CLEANER_ALLOWED_ROOTS` (default: your home folder). `..` tricks are resolved before checking.
- Never touches system folders, symbolic links, an allowed root as a whole, or its own pending folder.
- No shell commands are executed at all.
- Every scan has a time budget (`timeout_sec`) and a result limit (`max_results`); partial results are flagged with `timed_out` / `truncated`.
- Logs go to **stderr** only (stdout is the MCP channel).

## Setup

```bash
git clone https://github.com/michalweingarten/Smart-Cleaner-Mcp--Prakticode3.git
cd Smart-Cleaner-Mcp--Prakticode3
python -m venv venv
venv\Scripts\activate            # macOS/Linux: source venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env            # macOS/Linux: cp .env.example .env  — then edit
```

## Test without an AI (MCP Inspector)

```bash
npx @modelcontextprotocol/inspector venv\Scripts\python.exe -m smart_cleaner
```

Connect → Tools → List Tools → pick a tool → Run.

## Connect to Claude Desktop

Settings → Developer → Edit Config (`%APPDATA%\Claude\claude_desktop_config.json`), then paste and adjust:

```json
{
  "mcpServers": {
    "smart-cleaner": {
      "command": "C:\\Users\\me\\smart-cleaner-mcp\\venv\\Scripts\\python.exe",
      "args": ["-m", "smart_cleaner"],
      "env": {
        "CLEANER_ALLOWED_ROOTS": "C:\\Users\\me\\Downloads;C:\\Users\\me\\Documents"
      }
    }
  }
}
```

Fully quit Claude Desktop (also from the tray) and reopen it. Try: *"Find duplicate files in my Downloads folder and give me a report."*

Claude Code: `claude mcp add smart-cleaner -- /path/to/venv/bin/python -m smart_cleaner`

## Run the tests

```bash
pytest -v
```

The tests run on temporary folders only (`tmp_path`) and use mocks for clocks and filesystem failures, so they need no setup and never touch real files.

## Project structure

```
src/smart_cleaner/
  server.py            # entry point: MCP tool definitions only
  models.py            # Pydantic input validation
  errors.py            # error codes + {ok, data, error} envelope
  config.py            # settings from environment variables
  services/scanner.py  # read-only analysis
  services/quarantine.py  # two-step delete, restore, purge
  utils/paths.py       # path normalization & safety guard
  utils/fs.py          # time-bounded walk, hashing, formatting
tests/                 # pytest suite
```

## Notes

- "Last used" = the later of last-access and last-modified time. Windows does not always update access time, so it is an estimate.
- Projects with `has_git: true` may contain unpushed work — check before deleting.
