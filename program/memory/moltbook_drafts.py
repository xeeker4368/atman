"""Moltbook drafts and posts, in ``working.db`` (migrations 13 to 15). Moltbook build, piece 2.

Design of record: ``docs/MOLTBOOK_POST_DESIGN.md`` P3 (the queue and the ceiling), P5 (Lyle's
command) and P11 (posting without approval). Every function here is a plain database operation in
one ``db.transaction()``; nothing here sends anything or reads the key (``moltbook_post.send`` does,
piece 4).

**The ceiling is in the database**, so it survives a restart: a send is *reserved* by one
conditional statement before anything is sent, and every reserved row counts toward its local day,
whether the send then succeeded, failed or got no answer (the ``brave_calls`` precedent).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from program import config
from program.memory import db
from program.memory.db import retry_on_locked
from program.settings.permissions import OPERATOR_ID

#: The ``approval_log`` capability for every posting decision (``db.APPROVAL_DECISIONS``).
CAPABILITY = "moltbook.post"
SUBJECT_KIND = "moltbook_draft"
MIN_SCHEMA_VERSION = 15

#: ``approval_log.decided_by`` for a row written with approval off: nobody decided (#59).
NOBODY = "nobody (approval off)"
#: ``approval_log.decided_by`` for a ``submitted_hidden`` row: Moltbook held the post, nobody here
#: decided anything (Job L).
MOLTBOOK_HELD = "moltbook (verification pending)"


class DraftError(Exception):
    """Something asked of a draft that cannot be done. The message says why; nothing changed."""


def local_day(now: datetime | None = None) -> str:
    """Today in the household's timezone (``app.timezone``), ``YYYY-MM-DD``."""
    zone = ZoneInfo(config.timezone())
    moment = (now or datetime.now(zone)).astimezone(zone)
    return moment.date().isoformat()


def _count_today_sql() -> str:
    return ("(SELECT count(*) FROM moltbook_drafts "
            "WHERE local_day = :day AND send_state IS NOT NULL)")


def count_today(now: datetime | None = None) -> int:
    with db.connection() as conn:
        return conn.execute("SELECT " + _count_today_sql(), {"day": local_day(now)}).fetchone()[0]


# --- the queue path (approval required) --------------------------------------------------------


@dataclass(frozen=True)
class Queued:
    """The outcome of :func:`queue_draft`: ``draft_id`` is set when a draft was saved."""

    draft_id: str | None
    pending: int


@retry_on_locked
def queue_draft(*, title: str, content: str, submolt: str | None, user_id: str,
                max_pending: int | None = None) -> Queued:
    """Save one pending draft, **unless** ``max_pending`` drafts already wait (P3).

    One conditional ``INSERT … SELECT … WHERE (pending) < max``, so two turns at once cannot both
    pass the cap. Returns the new id, or ``None`` with the pending count when it was full."""
    limit = config.moltbook_max_pending() if max_pending is None else max_pending
    draft_id = db.new_id()
    with db.transaction() as conn:
        cur = conn.execute(
            """INSERT INTO moltbook_drafts (id, title, content, submolt, user_id, status,
                                            created_at)
               SELECT :id, :title, :content, :submolt, :user, 'pending', :now
               WHERE (SELECT count(*) FROM moltbook_drafts WHERE status = 'pending') < :limit""",
            {"id": draft_id, "title": title, "content": content, "submolt": submolt,
             "user": user_id, "now": db.now_iso(), "limit": limit})
        pending = conn.execute(
            "SELECT count(*) FROM moltbook_drafts WHERE status = 'pending'").fetchone()[0]
    return Queued(draft_id if cur.rowcount == 1 else None, pending)


@dataclass(frozen=True)
class Reserved:
    """``ok``: the draft is approved and its send reserved. Otherwise ``reason`` says why not."""

    draft_id: str
    ok: bool
    reason: str = ""


@retry_on_locked
def approve_and_reserve(draft_prefix: str, *, posts_per_day: int | None = None,
                        now: datetime | None = None) -> Reserved:
    """Lyle's approval: mark the draft approved and reserve its send, **in one statement and one
    transaction with its ``approval_log`` row** (P3, P5). Approval and sending are one act: when
    today's ceiling is reached, nothing changes and the draft stays pending."""
    ceiling = config.moltbook_posts_per_day() if posts_per_day is None else posts_per_day
    day = local_day(now)
    with db.transaction() as conn:
        draft = by_prefix(conn, draft_prefix)
        if draft["status"] != "pending":
            raise DraftError(f"draft {draft['id'][:8]} is already {draft['status']}; decisions "
                             f"are final.")
        cur = conn.execute(
            f"""UPDATE moltbook_drafts
                   SET status = 'approved', decided_at = :now, send_state = 'sending',
                       local_day = :day
                 WHERE id = :id AND status = 'pending' AND {_count_today_sql()} < :ceiling""",
            {"id": draft["id"], "now": db.now_iso(), "day": day, "ceiling": ceiling})
        if cur.rowcount != 1:
            return Reserved(draft["id"], False,
                            f"today's limit of {ceiling} post(s) is used; the draft stays pending")
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id=draft["id"], decision="approved", decided_by=OPERATOR_ID,
                           detail={"local_day": day})
    return Reserved(draft["id"], True)


@retry_on_locked
def reject(draft_prefix: str, reason: str | None = None) -> str:
    """Reject a pending draft, with its ``approval_log`` row in the same transaction."""
    with db.transaction() as conn:
        draft = by_prefix(conn, draft_prefix)
        cur = conn.execute(
            "UPDATE moltbook_drafts SET status = 'rejected', decided_at = ? "
            "WHERE id = ? AND status = 'pending'", (db.now_iso(), draft["id"]))
        if cur.rowcount != 1:
            raise DraftError(f"draft {draft['id'][:8]} is already {draft['status']}; decisions "
                             f"are final.")
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id=draft["id"], decision="rejected", decided_by=OPERATOR_ID,
                           detail={"reason": reason} if reason else {})
    return draft["id"]


# --- the immediate path (approval off) ---------------------------------------------------------


@retry_on_locked
def reserve_immediate(*, title: str, content: str, submolt: str | None, user_id: str,
                      posts_per_day: int | None = None, now: datetime | None = None
                      ) -> str | None:
    """Approval off (P11 step 1): insert an ``immediate`` row already reserved for sending, under
    the ceiling, by one conditional ``INSERT … SELECT``. Returns its id, or ``None`` (and writes a
    ``refused_ceiling`` log line) when the ceiling is reached. Either way a log line is written."""
    ceiling = config.moltbook_posts_per_day() if posts_per_day is None else posts_per_day
    day, draft_id = local_day(now), db.new_id()
    with db.transaction() as conn:
        cur = conn.execute(
            f"""INSERT INTO moltbook_drafts (id, title, content, submolt, user_id, status,
                                             send_state, local_day, created_at)
                SELECT :id, :title, :content, :submolt, :user, 'immediate', 'sending', :day, :now
                 WHERE {_count_today_sql()} < :ceiling""",
            {"id": draft_id, "title": title, "content": content, "submolt": submolt,
             "user": user_id, "day": day, "now": db.now_iso(), "ceiling": ceiling})
        if cur.rowcount != 1:
            db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                               subject_id="none", decision="refused_ceiling", decided_by=NOBODY,
                               detail={"local_day": day, "posts_per_day": ceiling})
            return None
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id=draft_id, decision="posted_without_approval",
                           decided_by=NOBODY, detail={"local_day": day})
    return draft_id


@retry_on_locked
def record_refused_after_untrusted(tools_read: list[str], user_id: str) -> None:
    """Approval off, a post after untrusted text this turn (P11 step 0; #59, #61): no row, no
    reservation, one log line naming which tools ran (``None`` recorded as not known)."""
    with db.transaction() as conn:
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id="none", decision="refused_after_untrusted_read",
                           decided_by=NOBODY,
                           detail={"tools_read": tools_read, "user_id": user_id})


@retry_on_locked
def record_refused_verify_stopped(failures: int, user_id: str) -> None:
    """Approval off, a post refused while answering challenges is stopped (Job N): no row, no
    reservation (the ceiling is not used), one log line."""
    with db.transaction() as conn:
        db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                           subject_id="none", decision="refused_verify_stopped",
                           decided_by=NOBODY,
                           detail={"failures_in_a_row": failures, "user_id": user_id})


# --- after a send ------------------------------------------------------------------------------

#: ``submitted_hidden``: Moltbook took the post but holds it hidden until a verification challenge
#: is answered, which nothing here does (Job L). It counts toward the ceiling like every send.
SEND_OUTCOMES = ("sent", "failed", "unknown", "submitted_hidden")

#: Stop answering verification challenges after this many failures in a row, until Lyle resets it
#: (Lyle's ruling, Job M). Moltbook suspends the account at ten (skill.md).
VERIFY_STOP_AFTER = 3
#: How each recorded challenge ends (``moltbook_verifications.result``, migration 15). Only
#: ``published`` and ``reset`` are not failures.
VERIFY_RESULTS = ("published", "wrong", "expired", "invalid_code", "already_used", "rate_limited",
                  "rejected", "no_answer", "not_sent", "unsolved", "stopped", "no_challenge")


@dataclass(frozen=True)
class Verification:
    """One challenge's end, written with the send's outcome in one transaction."""

    result: str
    status: int | None = None
    detail: str | None = None


def _consecutive_failures(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT count(*) FROM moltbook_verifications WHERE failure = 1 AND rowid > "
        "(SELECT coalesce(max(rowid), 0) FROM moltbook_verifications WHERE failure = 0)"
    ).fetchone()[0]


def consecutive_verification_failures() -> int:
    """Failed challenges since the last success or reset, from the log (derived, never stored)."""
    with db.connection() as conn:
        return _consecutive_failures(conn)


def verification_stopped() -> bool:
    """Whether answering is stopped: :data:`VERIFY_STOP_AFTER` failures in a row."""
    return consecutive_verification_failures() >= VERIFY_STOP_AFTER


@retry_on_locked
def reset_verification(reason: str | None = None) -> int:
    """Lyle's ``reset-verify``: a ``reset`` row and its ``approval_log`` row, in one transaction.
    Returns how many failures in a row it cleared."""
    with db.transaction() as conn:
        cleared = _consecutive_failures(conn)
        conn.execute(
            "INSERT INTO moltbook_verifications (id, draft_id, result, failure, detail, "
            "created_at) VALUES (?, NULL, 'reset', 0, ?, ?)",
            (db.new_id(), reason, db.now_iso()))
        db.record_approval(conn, capability=CAPABILITY, subject_kind="moltbook_verification",
                           subject_id="none", decision="verify_reset", decided_by=OPERATOR_ID,
                           detail={"cleared": cleared, **({"reason": reason} if reason else {})})
    return cleared


@retry_on_locked
def record_outcome(draft_id: str, outcome: str, *, post_id: str | None = None,
                   error: str | None = None, verification: Verification | None = None) -> None:
    """Fill in a reserved send's outcome. Only a ``sending`` row moves, and only once.

    ``submitted_hidden`` also writes an ``approval_log`` row in the same transaction, naming the
    post id and nothing from Moltbook's challenge. A ``verification`` (Job M) is appended to
    ``moltbook_verifications`` in the same transaction too."""
    if outcome not in SEND_OUTCOMES:
        raise ValueError(f"unknown send outcome {outcome!r}")
    if verification is not None and verification.result not in VERIFY_RESULTS:
        raise ValueError(f"unknown verification result {verification.result!r}")
    with db.transaction() as conn:
        cur = conn.execute(
            "UPDATE moltbook_drafts SET send_state = ?, post_id = ?, send_error = ?, sent_at = ? "
            "WHERE id = ? AND send_state = 'sending'",
            (outcome, post_id, error, db.now_iso(), draft_id))
        if cur.rowcount != 1:
            raise DraftError(f"draft {draft_id[:8]} has no send in progress to record.")
        if verification is not None:
            conn.execute(
                "INSERT INTO moltbook_verifications (id, draft_id, result, failure, status, "
                "detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (db.new_id(), draft_id, verification.result,
                 0 if verification.result == "published" else 1, verification.status,
                 verification.detail, db.now_iso()))
        if outcome == "submitted_hidden":
            db.record_approval(conn, capability=CAPABILITY, subject_kind=SUBJECT_KIND,
                               subject_id=draft_id, decision="submitted_hidden",
                               decided_by=MOLTBOOK_HELD,
                               detail={"post_id": post_id,
                                       "verification": verification.result if verification
                                       else "pending"})


# --- reading -----------------------------------------------------------------------------------


def by_prefix(conn: sqlite3.Connection, prefix: str) -> sqlite3.Row:
    prefix = (prefix or "").strip()
    if not prefix:
        raise DraftError("give a draft id.")
    escaped = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    rows = conn.execute("SELECT * FROM moltbook_drafts WHERE id LIKE ? ESCAPE '!'",
                        (escaped + "%",)).fetchall()
    if not rows:
        raise DraftError(f"no draft has an id starting {prefix!r}.")
    if len(rows) > 1:
        raise DraftError(f"{prefix!r} matches {len(rows)} drafts; give more of the id.")
    return rows[0]


def get(draft_id: str) -> sqlite3.Row | None:
    with db.connection() as conn:
        return conn.execute("SELECT * FROM moltbook_drafts WHERE id = ?", (draft_id,)).fetchone()


def get_by_ids(ids) -> dict[str, sqlite3.Row]:
    """The rows that exist for these ids, keyed by id (what a receipt reads)."""
    ids = list(ids)
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    with db.connection() as conn:
        rows = conn.execute(f"SELECT * FROM moltbook_drafts WHERE id IN ({marks})", ids)
        return {row["id"]: row for row in rows.fetchall()}


def listing(include_decided: bool = False) -> list[sqlite3.Row]:
    where = "" if include_decided else "WHERE status = 'pending'"
    with db.connection() as conn:
        return conn.execute(
            f"SELECT * FROM moltbook_drafts {where} ORDER BY created_at").fetchall()


def source_turn(draft_id: str) -> dict[str, Any] | None:
    """The assistant reply whose stored trace records this draft, with its conversation, speaker
    and gate verdict: how ``review`` shows where a draft came from (P3: no conversation column).

    ``None`` when no stored reply names it (the turn may not have finished saving)."""
    with db.connection() as conn:
        reply = conn.execute(
            """SELECT m.id, m.conversation_id, m.content, m.timestamp, m.tool_trace,
                      m.integrity_check, c.user_id AS owner_id, u.name AS owner
                 FROM messages m JOIN conversations c ON c.id = m.conversation_id
                 LEFT JOIN users u ON u.id = c.user_id
                WHERE m.role = 'assistant' AND m.tool_trace LIKE ?
                ORDER BY m.timestamp DESC LIMIT 1""",
            (f'%"id": "{draft_id}"%',)).fetchone()
    return dict(reply) if reply else None


def require_schema() -> int:
    """Refuse a store ``scripts.moltbook`` must not touch; return its schema version.

    **Never migrates and never creates** (P5, as ``scripts.note``): opens ``working.db``
    read-only. A missing store or one below :data:`MIN_SCHEMA_VERSION` is refused."""
    working, archive = db.working_path(), db.archive_path()
    for path in (working, archive):
        if not path.exists():
            raise DraftError(f"there is no store at {path}. This command never creates one: "
                             f"databases are created and migrated by the server's startup.")
    conn = sqlite3.connect(f"file:{working}?mode=ro", uri=True)
    try:
        try:
            version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise DraftError(f"cannot read the schema version of {working}: {exc}") from exc
            version = 0
    finally:
        conn.close()
    if version < MIN_SCHEMA_VERSION:
        raise DraftError(
            f"this store is at schema version {version}; Moltbook posting needs version "
            f"{MIN_SCHEMA_VERSION}. This command never migrates: migrations run only when the "
            f"server starts.")
    return version
