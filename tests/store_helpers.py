"""What a test does to a store that production never may."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager


@contextmanager
def guard_lifted(conn: sqlite3.Connection, trigger: str):
    """Drop one trigger for the body and put the same SQL back.

    For a test that needs time to have passed (it re-dates messages already saved) or a damaged
    store. ``working.db`` refuses both since migration 18.
    """
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?",
                       (trigger,)).fetchone()[0]
    conn.execute(f"DROP TRIGGER {trigger}")
    yield
    conn.execute(sql)


def date_every_message(conn: sqlite3.Connection, timestamp: str) -> None:
    with guard_lifted(conn, "messages_fixed_columns"):
        conn.execute("UPDATE messages SET timestamp = ?", (timestamp,))
