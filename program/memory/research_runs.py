"""Research runs, in ``working.db`` (migration 16). Research piece 2.

Design of record: ``docs/RESEARCH_DESIGN.md`` R1, R9 piece 2, R13 b. Every function is one plain
database operation in one ``db.transaction()``; nothing here searches, fetches or calls a model.

The row's life (enforced by migration 16's triggers, not only here): :func:`begin` inserts it
``running``; :func:`finish` sets it ``written``, ``stopped`` or ``failed`` once, with its record;
:func:`link_artifact` sets a ``written`` row ``stored`` once, in the same transaction as the
note's ``artifacts`` row. Nothing is ever deleted.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from program.memory import db
from program.memory.db import retry_on_locked

MIN_SCHEMA_VERSION = 16

#: The R5 stops and the unexpected error, exactly migration 16's CHECK list.
STOP_REASONS = (
    "ollama_unavailable", "model_failed", "output_truncated", "no_queries", "no_search_ran",
    "nothing_found", "nothing_selected", "no_page_fetched", "write_budget", "wall_clock",
    "empty_note", "no_citations", "unexpected",
)
BOUNDS_HIT = ("max_queries", "max_fetches", "write_budget", "wall_clock")
FINAL_STATUSES = ("written", "stopped", "failed")


class RunRowError(Exception):
    """A row change the run's life does not allow. Nothing changed."""


@retry_on_locked
def begin(run_id: str, topic: str, origin: dict[str, Any], started_at: str) -> None:
    """Insert the run's row, ``running``, before its first external call."""
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO research_runs (id, topic, origin_kind, origin, status, started_at) "
            "VALUES (?, ?, ?, ?, 'running', ?)",
            (run_id, topic, origin["kind"], json.dumps(origin, sort_keys=True), started_at),
        )


@retry_on_locked
def finish(run_id: str, status: str, record: dict[str, Any], *, stop_reason: str | None = None,
           bound_hit: str | None = None, finished_at: str | None = None) -> None:
    """Record the run's outcome, once. Raises :class:`RunRowError` if it was already recorded."""
    if status not in FINAL_STATUSES:
        raise RunRowError(f"a run finishes as one of {FINAL_STATUSES}, not {status!r}")
    with db.transaction() as conn:
        cursor = conn.execute(
            "UPDATE research_runs SET status = ?, stop_reason = ?, bound_hit = ?, record = ?, "
            "finished_at = ? WHERE id = ? AND status = 'running'",
            (status, stop_reason, bound_hit, json.dumps(record, sort_keys=True),
             finished_at or db.now_iso(), run_id),
        )
        if cursor.rowcount != 1:
            raise RunRowError(f"research run {run_id} is not running; its outcome is recorded")


def link_artifact(conn: sqlite3.Connection, run_id: str, artifact_id: str) -> None:
    """Set a ``written`` run ``stored``, inside the caller's transaction (the artifact's)."""
    cursor = conn.execute(
        "UPDATE research_runs SET status = 'stored', artifact_id = ? "
        "WHERE id = ? AND status = 'written'",
        (artifact_id, run_id),
    )
    if cursor.rowcount != 1:
        raise RunRowError(f"research run {run_id} is not a written, unstored run")


def get(run_id: str) -> sqlite3.Row | None:
    with db.connection() as conn:
        return conn.execute("SELECT * FROM research_runs WHERE id = ?", (run_id,)).fetchone()
