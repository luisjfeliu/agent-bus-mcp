"""Tests for agent-bus-mcp storage, tools, and stdio MCP protocol behavior."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from agent_bus_mcp import __version__, server as server_module
from agent_bus_mcp.db import DEFAULT_DB_PATH, fetch_next_message, get_db_path, init_db, insert_message
from agent_bus_mcp.server import send_message, wait_for_message


def test_wait_for_message_clamps_timeout_to_max(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("AGENT_BUS_DB_PATH", str(db_path))
    monkeypatch.setattr(server_module, "MAX_TIMEOUT_SEC", 0.2)
    init_db(db_path)

    result = json.loads(asyncio.run(wait_for_message("empty", after_id=0, timeout_sec=300)))
    assert result == {"status": "timeout", "message": None}


def test_default_db_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_BUS_DB_PATH", raising=False)
    assert get_db_path() == Path.home() / ".local" / "share" / "agent-bus" / "bus.db"
    assert DEFAULT_DB_PATH == get_db_path()


def test_init_db_enables_wal_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / "bus.db"
    resolved = init_db(db_path)

    assert resolved == db_path
    assert db_path.exists()

    conn = sqlite3.connect(db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    finally:
        conn.close()

    assert journal_mode.lower() == "wal"


def test_send_and_wait_fifo_with_after_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("AGENT_BUS_DB_PATH", str(db_path))
    init_db(db_path)

    sent1 = json.loads(send_message("agy", "story_ready", "PR #12 ready"))
    sent2 = json.loads(send_message("agy", "story_ready", "PR #13 ready"))
    sent_other = json.loads(send_message("codex", "review_feedback", "Looks good"))

    assert sent1["status"] == "sent"
    assert sent2["id"] > sent1["id"]
    assert sent_other["channel"] == "review_feedback"

    first = json.loads(asyncio.run(wait_for_message("story_ready", after_id=0, timeout_sec=1)))
    assert first["status"] == "ok"
    assert first["message"]["id"] == sent1["id"]
    assert first["message"]["payload"] == "PR #12 ready"

    second = json.loads(
        asyncio.run(wait_for_message("story_ready", after_id=first["message"]["id"], timeout_sec=1))
    )
    assert second["status"] == "ok"
    assert second["message"]["id"] == sent2["id"]
    assert second["message"]["payload"] == "PR #13 ready"

    timed_out = json.loads(
        asyncio.run(
            wait_for_message("story_ready", after_id=second["message"]["id"], timeout_sec=1)
        )
    )
    assert timed_out == {"status": "timeout", "message": None}


def test_wait_for_message_receives_async_insert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "bus.db"
    monkeypatch.setenv("AGENT_BUS_DB_PATH", str(db_path))
    init_db(db_path)

    async def run_scenario() -> dict:
        waiter = asyncio.create_task(
            wait_for_message("review_feedback", after_id=0, timeout_sec=5)
        )
        await asyncio.sleep(0.3)
        insert_message("codex", "review_feedback", "Fix edge case in parser", db_path=db_path)
        raw = await waiter
        return json.loads(raw)

    result = asyncio.run(run_scenario())
    assert result["status"] == "ok"
    assert result["message"]["sender"] == "codex"
    assert result["message"]["payload"] == "Fix edge case in parser"


def test_stdio_mcp_end_to_end_between_two_clients(tmp_path: Path) -> None:
    """Verify two separate stdio MCP server processes communicate via SQLite WAL."""
    db_path = tmp_path / "shared_bus.db"
    env = {
        "AGENT_BUS_DB_PATH": str(db_path),
        "AGENT_BUS_LOG_LEVEL": "DEBUG",
    }
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "agent_bus_mcp"],
        env=env,
    )

    async def run_e2e() -> None:
        async with stdio_client(server_params) as (r1, w1), ClientSession(r1, w1) as agy_session:
            await agy_session.initialize()
            tools = await agy_session.list_tools()
            tools_by_name = {t.name: t for t in tools.tools}
            assert set(tools_by_name) == {"send_message", "wait_for_message"}
            wait_desc = tools_by_name["wait_for_message"].description or ""
            assert "after_id" in wait_desc
            assert "timeout" in wait_desc

            async with stdio_client(server_params) as (r2, w2), ClientSession(
                r2, w2
            ) as codex_session:
                await codex_session.initialize()

                # Codex starts waiting before agy posts
                wait_task = asyncio.create_task(
                    codex_session.call_tool(
                        "wait_for_message",
                        {"channel": "story_ready", "after_id": 0, "timeout_sec": 5},
                    )
                )
                await asyncio.sleep(0.3)

                send_res = await agy_session.call_tool(
                    "send_message",
                    {
                        "sender": "agy",
                        "channel": "story_ready",
                        "payload": "Implemented login flow on branch feat/login",
                    },
                )
                send_data = json.loads(send_res.content[0].text)
                assert send_data["status"] == "sent"

                wait_res = await wait_task
                wait_data = json.loads(wait_res.content[0].text)
                assert wait_data["status"] == "ok"
                assert wait_data["message"]["id"] == send_data["id"]
                assert wait_data["message"]["sender"] == "agy"
                assert "feat/login" in wait_data["message"]["payload"]

                # Subsequent wait with after_id times out cleanly
                timeout_res = await codex_session.call_tool(
                    "wait_for_message",
                    {
                        "channel": "story_ready",
                        "after_id": wait_data["message"]["id"],
                        "timeout_sec": 1,
                    },
                )
                timeout_data = json.loads(timeout_res.content[0].text)
                assert timeout_data == {"status": "timeout", "message": None}

    asyncio.run(run_e2e())


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_cli_help_does_not_initialize_db(tmp_path: Path, flag: str) -> None:
    db_path = tmp_path / "should_not_exist.db"
    env = os.environ.copy()
    env["AGENT_BUS_DB_PATH"] = str(db_path)

    proc = subprocess.run(
        [sys.executable, "-m", "agent_bus_mcp", flag],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0
    assert "usage:" in proc.stdout.lower()
    assert "SQLite WAL stdio MCP server" in proc.stdout
    assert not db_path.exists()


@pytest.mark.parametrize("flag", ["--version", "-V"])
def test_cli_version_does_not_initialize_db(tmp_path: Path, flag: str) -> None:
    db_path = tmp_path / "should_not_exist.db"
    env = os.environ.copy()
    env["AGENT_BUS_DB_PATH"] = str(db_path)

    proc = subprocess.run(
        [sys.executable, "-m", "agent_bus_mcp", flag],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert proc.returncode == 0
    assert proc.stdout.strip() == f"feliu-agent-bus-mcp {__version__}"
    assert not db_path.exists()
