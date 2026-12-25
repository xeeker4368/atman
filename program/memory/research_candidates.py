"""The research queue, in ``working.db`` (migration 17). Research piece 6.

Design of record: ``docs/RESEARCH_DESIGN.md`` R9 row 6, R12 s, R13, R15. Every function is a plain
database operation; nothing here searches, calls a model or runs research.

**An item's life** (enforced by migration 17's trigger, not only here): it is added ``proposed``;
Lyle approves or rejects it; :func:`claim` makes an approved item ``running`` in the transaction
that inserts its run's row; :func:`settle` makes it ``done`` with its note, or ``failed`` with any
run that stored none. **Starting a run uses up the approval**: a failed item runs again only when
Lyle approves it again (R12 s), and every attempt keeps its own ``research_runs`` row.

**A decision and its ``approval_log`` row are one transaction.** Who approved an item, and when,
is read from that log (:func:`approval`) and stored nowhere else.

**An item left ``running``** by a run that was killed is recovered only through :func:`approve`
with ``recovering=True``. The caller must hold the store lock first: every run holds it, so having
it proves no run is alive.
"""

from __future__ import annotations

import sqlite3

from program.memory import db
from program.memory.db import retry_on_locked
from program.settings.permissions import OPERATOR_ID

#: The ``approval_log`` capability and subject of every decision (``db.APPROVAL_DECISIONS``).
CAPABILITY = "research.queue"
SUBJECT_KIND = "research_candidate"

OPEN_STATUSES = ("proposed", "approved", "running", "failed")


class CandidateError(Exception):
    """Something asked of an item that cannot be done. The message says why; nothing changed."""


class StillRunning(CandidateError):
    """The item is ``running``: a run is in progress, or one was killed."""


def by_prefix(conn: sqlite3.Connection, prefix: str) -> sqlite3.Row:
    """The one item whose id starts with ``prefix``."""
    prefix = (prefix or "").strip()
    if not prefix:
        raise CandidateError("give an item id")
    escaped = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    rows = conn.execute("SELECT * FROM research_candidates WHERE id LIKE ? ESCAPE '!'",
                        (escaped + "%",)).fetchall()
    if not rows:
        raise CandidateError(f"no research item has an id starting {prefix!r}")
    if len(rows) > 1:
        raise CandidateError(f"{prefix!r} matches {len(rows)} items; give more of the id")
    return rows[0]


def approval(conn: sqlite3.Connection, candidate_id: str) -> sqlite3.Row | None:
    """The item's latest approval, from the log: ``decided_by`` and ``created_at``."""
    return conn.execute(
        "SELECT decided_by, created_at FROM approval_log WHERE capability = ? "
        "AND subject_kind = ? AND subject_id = ? AND decision = 'approved' "
        "ORDER BY rowid DESC LIMIT 1", (CAPABILITY, SUBJECT_KIND, candidate_id)).fetchone()


def listing(conn: sqlite3.Connection, include_closed: bool = False) -> list[sqlite3.Row]:
    """The queue, oldest first: open items, or every item."""
    where = "" if include_closed else (
        f"WHERE status IN ({', '.join('?' * len(OPEN_STATUSES))}) ")
    return conn.execute(f"SELECT * FROM research_candidates {where}ORDER BY created_at, id",
                        () if include_closed else OPEN_STATUSES).fetchall()


# --- Lyle's commands ---------------------------------------------------------------------------

@retry_on_locked
def add(topic: str) -> str:
    """Lyle's own topic, ``proposed`` like any other. The caller has checked it
    (``executor.check_topic``). Returns the item's id."""
    candidate_id = db.new_id()
    with db.transaction() as conn:
        conn.execute("INSERT INTO research_candidates (id, topic, proposed_by, status, created_at) "
                     "VALUES (?, ?, 'operator', 'proposed', ?)",
                     (candidate_id, topic, db.now_iso()))
    return candidate_id


def _move(conn: sqlite3.Connection, candidate_id: str, old: str, new: str) -> bool:
    return conn.execute("UPDATE research_candidates SET status = ? WHERE id = ? AND status = ?",
                        (new, candidate_id, old)).rowcount == 1


@retry_on_locked
def approve(prefix: str, *, recovering: bool = False) -> sqlite3.Row:
    """Approve a ``proposed`` or ``failed`` item, or, ``recovering``, one a killed run left
    ``running`` (the caller holds the store lock). Returns the item as it was."""
    with db.transaction() as conn:
        item = by_prefix(conn, prefix)
        status, detail = item["status"], {"from": item["status"]}
        if status == "running":
            if not recovering:
                raise StillRunning(f"item {item['id'][:8]} is running")
            run = conn.execute("SELECT id FROM research_runs WHERE candidate_id = ? "
                               "ORDER BY rowid DESC LIMIT 1", (item["id"],)).fetchone()
            detail["unfinished_run"] = run["id"] if run is not None else None
            _move(conn, item["id"], "running", "failed")
            status = "failed"
        if (status not in ("proposed", "failed")
                or not _move(conn, item["id"], status, "approved")):
            raise CandidateError(f"item {item['id'][:8]} is already {item['status']}")
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id=item["id"], decision="approved", decided_by=OPERATOR_ID,
                           detail=detail)
    return item


@retry_on_locked
def reject(prefix: str, reason: str | None = None) -> sqlite3.Row:
    """Reject a ``proposed``, ``approved`` or ``failed`` item. Returns the item as it was."""
    with db.transaction() as conn:
        item = by_prefix(conn, prefix)
        if item["status"] == "running":
            raise StillRunning(f"item {item['id'][:8]} is running")
        if (item["status"] not in ("proposed", "approved", "failed")
                or not _move(conn, item["id"], item["status"], "rejected")):
            raise CandidateError(f"item {item['id'][:8]} is already {item['status']}")
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id=item["id"], decision="rejected", decided_by=OPERATOR_ID,
                           detail={"from": item["status"],
                                   **({"reason": reason} if reason else {})})
    return item


# --- A run's hold on its item (``research_runs`` calls these inside its own transactions) -------

def claim(conn: sqlite3.Connection, candidate_id: str, topic: str) -> None:
    """Take an approved item for one run, in the transaction that inserts the run's row."""
    taken = conn.execute(
        "UPDATE research_candidates SET status = 'running' "
        "WHERE id = ? AND topic = ? AND status = 'approved'", (candidate_id, topic)).rowcount
    if taken != 1:
        raise CandidateError(f"item {candidate_id[:8]} is not an approved item with this topic; "
                             f"no run was started")


def settle(conn: sqlite3.Connection, candidate_id: str, status: str) -> bool:
    """The run's outcome on its item: ``done`` or ``failed``. ``False`` if it was not running."""
    return _move(conn, candidate_id, "running", status)


@retry_on_locked
def fail(candidate_id: str) -> None:
    """The run wrote a note that could not be stored. Changes only a ``running`` item."""
    with db.transaction() as conn:
        settle(conn, candidate_id, "failed")
