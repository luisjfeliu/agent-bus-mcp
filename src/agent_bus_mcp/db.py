"""SQLite WAL storage layer for agent-bus-mcp."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any

logger = logging.getLogger("agent_bus_mcp")

DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "agent-bus" / "bus.db"
BUSY_TIMEOUT_MS = 5000

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sender TEXT NOT NULL,
    channel TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_channel_id
    ON messages (channel, id);
"""


def get_db_path() -> Path:
    """Resolve the SQLite database path, honoring AGENT_BUS_DB_PATH if set."""
    env_path = os.environ.get("AGENT_BUS_DB_PATH")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_DB_PATH


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS};")
    return conn


def init_db(db_path: Path | None = None) -> Path:
    """Create the database directory, enable WAL mode, and ensure the schema exists."""
    resolved_path = db_path if db_path is not None else get_db_path()
    resolved_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(_connect(resolved_path)) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode=WAL;").fetchone()[0]
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.executescript(SCHEMA_SQL)
        conn.commit()

    logger.debug("Initialized SQLite bus at %s (journal_mode=%s)", resolved_path, journal_mode)
    return resolved_path


def insert_message(
    sender: str,
    channel: str,
    payload: str,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Insert a message into the bus and return the stored record."""
    resolved_path = db_path if db_path is not None else get_db_path()
    if not resolved_path.exists():
        init_db(resolved_path)

    created_at = datetime.now(timezone.utc).isoformat()
    with closing(_connect(resolved_path)) as conn:
        cursor = conn.execute(
            "INSERT INTO messages (sender, channel, payload, created_at) VALUES (?, ?, ?, ?)",
            (sender, channel, payload, created_at),
        )
        conn.commit()
        message_id = int(cursor.lastrowid)

    logger.debug(
        "Inserted message id=%d sender=%r channel=%r bytes=%d",
        message_id,
        sender,
        channel,
        len(payload.encode("utf-8")),
    )
    return {
        "id": message_id,
        "sender": sender,
        "channel": channel,
        "payload": payload,
        "created_at": created_at,
    }


def fetch_next_message(
    channel: str,
    after_id: int = 0,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Fetch the earliest message on `channel` with `id > after_id`, or None."""
    resolved_path = db_path if db_path is not None else get_db_path()
    if not resolved_path.exists():
        init_db(resolved_path)

    with closing(_connect(resolved_path)) as conn:
        row = conn.execute(
            """
            SELECT id, sender, channel, payload, created_at
            FROM messages
            WHERE channel = ? AND id > ?
            ORDER BY id ASC
            LIMIT 1
            """,
            (channel, after_id),
        ).fetchone()

    if row is None:
        return None

    return {
        "id": int(row["id"]),
        "sender": str(row["sender"]),
        "channel": str(row["channel"]),
        "payload": str(row["payload"]),
        "created_at": str(row["created_at"]),
    }
