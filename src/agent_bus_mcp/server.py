"""FastMCP stdio server exposing a local SQLite WAL message bus for CLI agents."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time

try:
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError:
    # In official mcp Python SDK >= 2.0, FastMCP was renamed to MCPServer.
    from mcp.server.mcpserver import MCPServer as FastMCP

from agent_bus_mcp import __version__
from agent_bus_mcp.db import fetch_next_message, get_db_path, init_db, insert_message

POLL_INTERVAL_SEC = 0.5
MAX_TIMEOUT_SEC = 60.0


def configure_logging() -> logging.Logger:
    """Configure package logging strictly to stderr (stdout is reserved for JSON-RPC)."""
    log_level_name = os.environ.get("AGENT_BUS_LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)

    logger = logging.getLogger("agent_bus_mcp")
    logger.setLevel(log_level)
    logger.propagate = False

    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logger.addHandler(handler)

    return logger


logger = configure_logging()

mcp = FastMCP(
    "feliu-agent-bus-mcp",
    instructions=(
        "Local SQLite-backed message bus for coordinating two CLI coding agents "
        "(for example, agy as implementer and codex as reviewer) without copy-pasting "
        "between terminals. Use send_message to post handoffs to a named channel and "
        "wait_for_message to block/poll for the next unread message on a channel. "
        "Always track the last received message id and pass it as after_id, and call "
        "wait_for_message again if a poll returns {\"status\": \"timeout\", \"message\": null}."
    ),
)


@mcp.tool()
def send_message(sender: str, channel: str, payload: str) -> str:
    """Send a message to another local coding agent over a named bus channel.

    Designed for coordinating local CLI coding agents (such as `agy` acting as
    implementer and `codex` acting as reviewer) without manually copy-pasting
    between terminals.

    Args:
        sender: Name of the sending agent (e.g. "agy" or "codex").
        channel: Logical handoff channel name (e.g. "story_ready", "review_feedback").
        payload: Message content (plain text or a JSON-encoded string containing
            branch/commit details, file paths, or review notes).

    Returns:
        JSON string containing the inserted message `id`, `status` ("sent"),
        `sender`, `channel`, and UTC `created_at` timestamp.
    """
    record = insert_message(sender=sender, channel=channel, payload=payload)
    response = {
        "status": "sent",
        "id": record["id"],
        "sender": record["sender"],
        "channel": record["channel"],
        "created_at": record["created_at"],
    }
    logger.info(
        "send_message: id=%d sender=%r channel=%r",
        record["id"],
        sender,
        channel,
    )
    return json.dumps(response)


@mcp.tool()
async def wait_for_message(
    channel: str,
    after_id: int = 0,
    timeout_sec: int = 45,
) -> str:
    """Wait for the next unread message on a channel from another local coding agent.

    Polls the shared SQLite WAL bus every 0.5 seconds for the earliest message
    on `channel` whose `id` is strictly greater than `after_id`.

    IMPORTANT usage guidance for LLMs:
    - Always pass the `id` of the last message you processed on this channel as
      `after_id` so you do not re-read old messages.
    - If no new message arrives before `timeout_sec` expires, this tool returns
      `{"status": "timeout", "message": null}` cleanly instead of hanging.
    - When you receive `{"status": "timeout", "message": null}`, simply call
      `wait_for_message` again with the same `channel` and `after_id` to keep
      waiting for your peer agent (e.g. `agy` <-> `codex` handoffs).

    Args:
        channel: Logical handoff channel name to listen on (e.g. "story_ready",
            "review_feedback").
        after_id: Only return messages with `id > after_id`. Pass the `id` of the
            last message you received on this channel to avoid re-reading history.
            Defaults to 0.
        timeout_sec: Maximum seconds to wait before returning a clean timeout
            response (clamped to 0..60 seconds so the MCP host never kills the
            tool call). Defaults to 45.

    Returns:
        JSON string with `{"status": "ok", "message": {"id", "sender", "channel",
        "payload", "created_at"}}` when a message is found, or
        `{"status": "timeout", "message": null}` if the timeout is reached.
    """
    effective_timeout = min(max(0.0, float(timeout_sec)), MAX_TIMEOUT_SEC)
    deadline = time.monotonic() + effective_timeout
    logger.info(
        "wait_for_message: channel=%r after_id=%d timeout_sec=%.1f",
        channel,
        after_id,
        effective_timeout,
    )

    while True:
        message = fetch_next_message(channel=channel, after_id=after_id)
        if message is not None:
            logger.info(
                "wait_for_message: received id=%d sender=%r channel=%r",
                message["id"],
                message["sender"],
                channel,
            )
            return json.dumps({"status": "ok", "message": message})

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info(
                "wait_for_message: timeout channel=%r after_id=%d",
                channel,
                after_id,
            )
            return json.dumps({"status": "timeout", "message": None})

        await asyncio.sleep(min(POLL_INTERVAL_SEC, remaining))


def _build_arg_parser() -> argparse.ArgumentParser:
    """Build the lightweight CLI parser for --help and --version."""
    parser = argparse.ArgumentParser(
        description=(
            "Minimal local SQLite WAL stdio MCP server for coordinating CLI coding agents."
        )
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"feliu-agent-bus-mcp {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """Entry point for the stdio MCP server."""
    _build_arg_parser().parse_args(argv)
    db_path = init_db(get_db_path())
    logger.info("Starting feliu-agent-bus-mcp stdio server (db=%s)", db_path)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
