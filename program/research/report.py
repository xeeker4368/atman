"""The research report: what was researched on one night, rendered from the rows. Research piece 3.

Design of record: ``docs/RESEARCH_DESIGN.md`` R9 (piece 3), R14 and R15. **Written by code, never
by the model, and never read into a prompt or indexed** (R12 l): nothing in ``program/`` imports
this module except ``scripts/research.py``.

**Read-only.** :func:`open_read_only` opens ``working.db`` with ``mode=ro``: it never creates,
migrates or writes a store, and refuses one below migration 16. :func:`render_report` reads
``research_runs`` and, for each run, its ``artifacts`` row, its ``chunks`` (indexed or held) and
the ``brave_calls`` made while it ran. It makes no model call and no network call.

**A night** is the one that began on a local date: runs started from local noon that day to local
noon the next (:data:`NIGHT_STARTS_AT`), so an evening run and a run in the early hours land in
the same night's report. Manual runs are included and labelled by their origin (R9).

**The labels are R14's and R15's own words**: the per-run items and the totals are R14's lists,
named as R14 names them; the line at the top is R15's; the bounds read as R14's example
(``searches 2 of 3, fetches 4 of 4, 412 s of 900 s, model calls 4 of 4``). Codes (a stop reason, a
fetch outcome, a status) are printed as stored, not reworded. What R14 lists but cannot exist yet
is left out rather than imitated: the candidate's reason and its approval (the queue, piece 6),
the command to index (piece 5), the nightly limit (piece 9) and the stored report file (piece 10).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from program import config
from program.memory import db, research_runs

#: A night runs from local noon on the date it began to local noon the next day.
NIGHT_STARTS_AT = time(12, 0)

#: R15's line, said once at the top of every report.
REASON_CAVEAT = "A stated reason is the model's explanation at the time, not a verified cause."

_SUMMARY = re.compile(r"^Summary:", re.MULTILINE)


class ReportError(Exception):
    """A store the report will not read. Nothing was opened for writing."""


def open_read_only() -> sqlite3.Connection:
    """``working.db``, read-only (``mode=ro``), at migration 16 or later. Never creates a store."""
    working = db.working_path()
    if not working.exists():
        raise ReportError(f"there is no store at {working}. This command never creates one: "
                          f"databases are created and migrated by the server's startup.")
    try:
        conn = sqlite3.connect(f"file:{working}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise ReportError(f"cannot open {working} read-only: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
    except sqlite3.OperationalError as exc:
        conn.close()
        if "no such table" not in str(exc):
            raise ReportError(f"cannot read the schema version of {working}: {exc}") from exc
        version = 0
    if version < research_runs.MIN_SCHEMA_VERSION:
        conn.close()
        raise ReportError(
            f"this store is at schema version {version}; the research report needs version "
            f"{research_runs.MIN_SCHEMA_VERSION}. This command never migrates: migrations run "
            f"only when the server starts.")
    return conn


def default_night(now: datetime | None = None, tz: ZoneInfo | None = None) -> date:
    """Last night: the night that began on yesterday's local date."""
    tz = tz or ZoneInfo(config.timezone())
    now = now or datetime.now(timezone.utc)
    return now.astimezone(tz).date() - timedelta(days=1)


def night_window(night: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The night's start and end, as aware local datetimes (the end is excluded)."""
    start = datetime.combine(night, NIGHT_STARTS_AT, tzinfo=tz)
    end = datetime.combine(night + timedelta(days=1), NIGHT_STARTS_AT, tzinfo=tz)
    return start, end


def _day(day: date) -> str:
    return f"{day:%A} {day.day} {day:%B %Y}"


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _local(text: str, tz: ZoneInfo) -> datetime:
    return datetime.fromisoformat(text).astimezone(tz)


@dataclass(frozen=True)
class _Run:
    row: sqlite3.Row
    record: dict[str, Any] | None
    artifact: sqlite3.Row | None
    chunks: int
    brave_calls: int


def _runs(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[_Run]:
    rows = conn.execute(
        "SELECT * FROM research_runs WHERE started_at >= ? AND started_at < ? "
        "ORDER BY started_at, rowid", (_utc(start), _utc(end))).fetchall()
    runs = []
    for row in rows:
        record = json.loads(row["record"]) if row["record"] else None
        artifact = None
        chunks = 0
        if row["artifact_id"]:
            artifact = conn.execute("SELECT * FROM artifacts WHERE id = ?",
                                    (row["artifact_id"],)).fetchone()
            chunks = conn.execute("SELECT COUNT(*) FROM chunks WHERE artifact_id = ?",
                                  (row["artifact_id"],)).fetchone()[0]
        brave_calls = 0
        if row["finished_at"]:
            brave_calls = conn.execute(
                "SELECT COUNT(*) FROM brave_calls WHERE called_at >= ? AND called_at <= ?",
                (row["started_at"], row["finished_at"])).fetchone()[0]
        runs.append(_Run(row, record, artifact, chunks, brave_calls))
    return runs


def _summary(note_text: str | None) -> str | None:
    """The note's own "Summary:" paragraph (S10 asks the write call to open with one)."""
    if not note_text:
        return None
    match = _SUMMARY.search(note_text)
    if not match:
        return None
    return note_text[match.start():].split("\n\n", 1)[0].strip()


def _bounds_line(record: dict[str, Any], row: sqlite3.Row) -> str:
    values, used = record["bounds"]["values"], record["bounds"]["used"]
    seconds = (datetime.fromisoformat(row["finished_at"])
               - datetime.fromisoformat(row["started_at"])).total_seconds()
    return (f"searches {used.get('queries', 0)} of {values['max_queries']}, "
            f"fetches {used.get('fetches', 0)} of {values['max_fetches']}, "
            f"{seconds:.0f} s of {values['wall_clock_seconds']:.0f} s, "
            f"model calls {used.get('model_calls', 0)} of {values['max_model_calls']}")


def _refusals_and_failures(run: _Run) -> list[str]:
    row, record = run.row, run.record or {}
    found = []
    if row["stop_reason"]:
        found.append(f"{row['status']}: {row['stop_reason']}"
                     + (f" ({record['error_type']})" if record.get("error_type") else ""))
    for search in record.get("searches", []):
        if search.get("outcome") == "failed":
            found.append(f"search failed: {search['query']}")
    for fetch in record.get("fetches", []):
        if fetch.get("outcome") not in (None, "ok"):
            found.append(f"fetch {fetch['outcome']}: {fetch['url']}")
    check = record.get("check") or {}
    if check.get("status") == "unavailable":
        found.append(f"gate verdict: unavailable ({check.get('error_type')})")
    return found


def _render_run(number: int, run: _Run, tz: ZoneInfo) -> list[str]:
    row, record = run.row, run.record
    origin = json.loads(row["origin"])
    lines = [f"{number}. {row['topic']}",
             f"   origin: {origin.get('kind')} (started by {origin.get('started_by')})",
             f"   started {_local(row['started_at'], tz):%H:%M}, status {row['status']}"]
    if record is None:   # still running, or killed before it finished
        return lines
    sources = record.get("sources_used") or []
    lines.append("   sources used:" + ("" if sources else " none"))
    for source in sources:
        lines.append(f"     [S{source['n']}] {source.get('title') or source['url']} — "
                     f"{source['url']}")
    if run.artifact is not None:
        summary = _summary(run.artifact["extracted_text"])
        lines.append(f"   the entity's summary: {summary if summary else 'none'}")
        state = "indexed" if run.chunks else "held for review"
        lines.append(f"   stored: {run.artifact['id']}, workspace/research/"
                     f"{run.artifact['storage_path']} ({state})")
    stopped_by = record["bounds"].get("stopped_by")
    lines.append(f"   bounds: {_bounds_line(record, row)}; "
                 f"stopped by: {stopped_by if stopped_by else 'none'}")
    problems = _refusals_and_failures(run)
    lines.append("   refusals and failures:" + ("" if problems else " none"))
    lines.extend(f"     {p}" for p in problems)
    return lines


def _totals(runs: list[_Run]) -> list[str]:
    records = [r.record or {} for r in runs]
    stored = [r for r in runs if r.artifact is not None]
    model_seconds = sum(call.get("seconds") or 0 for rec in records
                        for call in rec.get("model_calls", []))
    return [
        "Totals:",
        f"  runs attempted {len(runs)}",
        f"  notes stored {len(stored)}",
        f"  held for review {sum(1 for r in stored if not r.chunks)}",
        f"  sources used {sum(len(rec.get('sources_used') or []) for rec in records)}",
        f"  searches {sum(len(rec.get('searches') or []) for rec in records)}",
        f"  fetches {sum(len(rec.get('fetches') or []) for rec in records)}",
        f"  Brave calls {sum(r.brave_calls for r in runs)}",
        f"  model seconds {model_seconds:.0f}",
    ]


def _held_from_earlier(conn: sqlite3.Connection, start: datetime, tz: ZoneInfo) -> list[str]:
    rows = conn.execute(
        "SELECT r.id AS run_id, r.started_at, r.artifact_id FROM research_runs r "
        "WHERE r.status = 'stored' AND r.started_at < ? AND NOT EXISTS "
        "(SELECT 1 FROM chunks c WHERE c.artifact_id = r.artifact_id) "
        "ORDER BY r.started_at", (_utc(start),)).fetchall()
    if not rows:
        return []
    lines = ["Still held from earlier nights:"]
    for row in rows:
        began = _local(row["started_at"], tz)
        night = began.date() if began.time() >= NIGHT_STARTS_AT else began.date() - timedelta(1)
        lines.append(f"  {row['artifact_id']} (night of {_day(night)})")
    return lines


def render_report(night: date, conn: sqlite3.Connection | None = None,
                  tz: ZoneInfo | None = None) -> str:
    """The report for the night that began on ``night`` (local), from the rows, as text."""
    tz = tz or ZoneInfo(config.timezone())
    own = conn is None
    conn = conn or open_read_only()
    try:
        start, end = night_window(night, tz)
        runs = _runs(conn, start, end)
        lines = [f"Research report: the night of {_day(night)}",
                 f"(runs started from {start:%H:%M} {_day(start.date())} to {end:%H:%M} "
                 f"{_day(end.date())}, {tz.key})",
                 REASON_CAVEAT, ""]
        if not runs:
            lines.append("No research runs.")
        for number, run in enumerate(runs, start=1):
            lines.extend(_render_run(number, run, tz))
            lines.append("")
        if runs:
            lines.extend(_totals(runs))
        held = _held_from_earlier(conn, start, tz)
        if held:
            lines.append("")
            lines.extend(held)
        return "\n".join(lines).rstrip() + "\n"
    finally:
        if own:
            conn.close()
