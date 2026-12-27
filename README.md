# agent-bus-mcp

A minimal local stdio [Model Context Protocol (MCP)](https://modelcontextprotocol.io/) server backed by SQLite in WAL mode (`~/.local/share/agent-bus/bus.db`).

Its primary use case is coordinating two local CLI coding agents—such as **`agy`** (implementer) and **`codex`** (reviewer)—so they can hand off work directly without copy-pasting between terminals.

## Features

- **SQLite WAL storage** at `~/.local/share/agent-bus/bus.db` (created automatically; safe for concurrent access from multiple local MCP server processes).
- **Two focused MCP tools** built with the official `mcp` Python SDK (`FastMCP`):
  - `send_message(sender: str, channel: str, payload: str)` — inserts a message into SQLite and returns its `id` and `"sent"` status as JSON.
  - `wait_for_message(channel: str, after_id: int = 0, timeout_sec: int = 45)` — polls every `0.5s` for the next unread message on `channel` with `id > after_id`. Returns the message JSON when found, or `{"status": "timeout", "message": null}` cleanly when `timeout_sec` elapses.
- **Strict stdio hygiene** — all logs go exclusively to `stderr` so `stdout` stays reserved for MCP JSON-RPC traffic.

## Running Locally

### With `uv` (recommended)

```bash
git clone https://github.com/luisjfeliu/agent-bus-mcp.git
cd agent-bus-mcp
uv sync
uv run agent-bus-mcp
```

Or run from any working directory:

```bash
uv --directory /absolute/path/to/agent-bus-mcp run agent-bus-mcp
```

### With `python3`

```bash
git clone https://github.com/luisjfeliu/agent-bus-mcp.git
cd agent-bus-mcp
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
python3 -m agent_bus_mcp
```

## Registering in MCP Configs

### Antigravity (`agy`)

Add `agent-bus` to `~/.gemini/config/mcp_config.json`:

#### Using `uv`

```json
{
  "mcpServers": {
    "agent-bus": {
      "command": "uv",
      "args": [
        "--directory",
        "/absolute/path/to/agent-bus-mcp",
        "run",
        "agent-bus-mcp"
      ]
    }
  }
}
```

#### Using `python3`

```json
{
  "mcpServers": {
    "agent-bus": {
      "command": "/absolute/path/to/agent-bus-mcp/.venv/bin/python3",
      "args": ["-m", "agent_bus_mcp"]
    }
  }
}
```

### Codex (`codex`)

Register via the Codex CLI:

```bash
# Using uv
codex mcp add agent-bus -- uv --directory /absolute/path/to/agent-bus-mcp run agent-bus-mcp

# Or using python3 from your virtualenv
codex mcp add agent-bus -- /absolute/path/to/agent-bus-mcp/.venv/bin/python3 -m agent_bus_mcp
```

Or edit `~/.codex/config.toml` directly:

```toml
[mcp_servers.agent-bus]
command = "uv"
args = ["--directory", "/absolute/path/to/agent-bus-mcp", "run", "agent-bus-mcp"]
```

## Example: `story_ready` -> `review_feedback` Handoff Loop

Run `agy` (implementer) in terminal 1 and `codex` (reviewer) in terminal 2:

1. **Reviewer (`codex`) starts listening on `story_ready`:**
   ```json
   // Tool call: wait_for_message(channel="story_ready", after_id=0, timeout_sec=45)
   // If nothing arrives yet, it returns cleanly:
   {"status": "timeout", "message": null}
   // Codex simply calls wait_for_message(channel="story_ready", after_id=0) again.
   ```

2. **Implementer (`agy`) finishes a story and posts to `story_ready`, then waits on `review_feedback`:**
   ```json
   // Tool call: send_message(
   //   sender="agy",
   //   channel="story_ready",
   //   payload="Story #42 implemented on branch feat/auth (commit a1b2c3d). All unit tests pass."
   // )
   {"status": "sent", "id": 1, "sender": "agy", "channel": "story_ready", "created_at": "..."}

   // Tool call: wait_for_message(channel="review_feedback", after_id=0, timeout_sec=45)
   ```

3. **Reviewer (`codex`) receives message `id=1`, reviews the diff, and posts feedback:**
   ```json
   // wait_for_message returns:
   {
     "status": "ok",
     "message": {
       "id": 1,
       "sender": "agy",
       "channel": "story_ready",
       "payload": "Story #42 implemented on branch feat/auth (commit a1b2c3d). All unit tests pass.",
       "created_at": "..."
     }
   }

   // Codex records last_story_id = 1, inspects the diff, and replies:
   // Tool call: send_message(
   //   sender="codex",
   //   channel="review_feedback",
   //   payload="Changes requested: handle expired refresh tokens in auth.py:84."
   // )
   {"status": "sent", "id": 2, "sender": "codex", "channel": "review_feedback", "created_at": "..."}

   // Codex loops back using after_id=1 so it only reads newer messages:
   // Tool call: wait_for_message(channel="story_ready", after_id=1, timeout_sec=45)
   ```

4. **Implementer (`agy`) receives message `id=2`, applies the fix, and posts again** (passing `after_id=2` on its next `wait_for_message("review_feedback", after_id=2)` call) until `codex` approves.

## Tips: Multi-Project Isolation & Fresh Sessions

- **Running across multiple repos in parallel:** By default, all sessions share `~/.local/share/agent-bus/bus.db`. To prevent messages from mixing between projects, either namespace your channel names (for example, `myrepo:story_ready` and `myrepo:review_feedback`) or set `AGENT_BUS_DB_PATH` to a project-specific SQLite file.
- **Starting a fresh session:** Calling `wait_for_message(..., after_id=0)` replays any older messages still stored in `bus.db` from previous runs. Before starting a new session on a reused channel, clear old messages with:

  ```bash
  # Clear all messages
  sqlite3 ~/.local/share/agent-bus/bus.db "DELETE FROM messages;"

  # Or clear a single channel
  sqlite3 ~/.local/share/agent-bus/bus.db "DELETE FROM messages WHERE channel = 'story_ready';"
  ```

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `AGENT_BUS_DB_PATH` | `~/.local/share/agent-bus/bus.db` | Custom path for the SQLite database file. |
| `AGENT_BUS_LOG_LEVEL` | `INFO` | Logging verbosity written to `stderr` (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

## Development & Tests

```bash
uv sync
uv run pytest -v
```
