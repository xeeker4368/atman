"""The research report: what was researched on one night, rendered from the rows. Research piece 3.

Design of record: ``docs/RESEARCH_DESIGN.md`` R9 (piece 3), R14 and R15. **Written by code, never
by the model, and never read into a prompt or indexed** (R12 l): nothing in ``program/`` imports
this module except ``scripts/research.py``.

**Read-only.** :func:`open_read_only` opens ``working.db`` with ``mode=ro``: it never creates,
migrates or writes a store, and refuses one below migration 17. :func:`render_report` reads
``research_runs`` and, for each run, its ``artifacts`` row, its ``chunks`` (indexed or held) and
the ``brave_calls`` made while it ran. It makes no model call and no network call.

**A night** is the one that began on a local date: runs started from local noon that day to local
noon the next (:data:`NIGHT_STARTS_AT`), so an evening run and a run in the early hours land in
the same night's report. Manual runs are included and labelled by their origin (R9).

**The labels are R14's and R15's own words**: the per-run items and the totals are R14's lists,
named as R14 names them; the line at the top is R15's; the bounds read as R14's example
(``searches 2 of 3, fetches 4 of 4, 412 s of 900 s, model calls 4 of 4``). Codes (a stop reason, a
fetch outcome, a status) are printed as stored, not reworded. What R14 lists but cannot exist yet
is left out rather than imitated: the nightly limit (piece 9) and the stored report file (piece
10). The command to index a held note is given beside it (piece 5).

**The claim check** (R18, decision #65): :func:`claim_check_lines` prints which citations were
not marked SUPPORTED, and which were never checked, from the run record and the stored note. It
is for Lyle to read; nothing acts on it.

**A queue item's run** also shows how the topic was proposed, the entity's stated reason and the
approval the run used (R14, R15): :func:`proposal_lines`, which ``queue list`` prints too. The
conversation is named by its participant, date and ids; no message is ever quoted.

**Shared with ``show`` and ``list-unindexed``** (piece 4): :func:`find_run`, :func:`render_run`,
:func:`held_notes` and :func:`night_of` render one run, or the held notes, in the report's words.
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
from program.memory import db, research_candidates, research_runs

#: A night runs from local noon on the date it began to local noon the next day.
NIGHT_STARTS_AT = time(12, 0)

#: The command R14 asks a held note's line to give (piece 5).
INDEX_COMMAND = "python -m scripts.research index {id}"

#: R15's line, said once at the top of every report.
REASON_CAVEAT = "A stated reason is the model's explanation at the time, not a verified cause."

#: Operator-facing words beside a stop code. The other codes are printed as stored.
STOP_REASON_WORDS = {"conversation_active": "a conversation was active"}

#: How a queue item's topic was proposed, and R15's two reason labels. For Lyle's terminal only.
PROPOSED_BY_LYLE = "proposed by Lyle (queue add) on {date}"
PROPOSED_IN_CONVERSATION = "proposed by the entity in a conversation with {name} on {date}"
PROPOSED_BY_MINING = ("proposed by the look through recent conversations on {date}, from a "
                      "conversation with {name}")
PROPOSED_SOURCE = "  (conversation {conversation}, message {message})"
REASON_LABEL = "In the entity's words, when it proposed this: {reason}"
NO_REASON = "The entity gave no reason."

#: The claim check's lines (R18: L1 to L9), for Lyle's terminal. None reaches the model.
CLAIMS_FLAGGED = ("Check these sentences: {flagged} of the {checked} citations checked were not "
                  "marked SUPPORTED.")
CLAIMS_LABELS = ("PARTLY: the page says some of it, or only under a condition the sentence leaves "
                 "out. NOT FOUND: the page does not say it. CONTRADICTED: the page says "
                 "otherwise.")
CLAIMS_NONE_FLAGGED = ("Check these sentences: none flagged among the {checked} citations "
                       "checked. That does not make them right.")
CLAIMS_NOT_CHECKED = ("Check these sentences: NOT CHECKED. No sentence in this note was compared "
                      "with its page.")
CLAIMS_COUNTS = ("Citations checked: {checked} of {total}. Sentences that cite no source, never "
                 "checked: {uncited}. The Summary usually cites none.")
CLAIMS_NO_RECORD = "This note has no claim check on record."
CLAIMS_UNCHECKED = "Cited but NOT CHECKED:"
CLAIMS_CAVEAT = ("This check is an aid to reading and is often wrong. In its test it missed 6 of "
                 "28 real problems and wrongly flagged 4 of 61 good sentences; the limit set for "
                 "it was 9. It compares the note with the page, not with the facts. Nothing acts "
                 "on it.")
CLAIMS_NOT_LOCATED = "(this sentence could not be located in the stored note)"
CLAIMS_INTO_MEMORY = ("The note goes into memory as written. Nothing there will show which "
                      "sentences were flagged.")
#: The four labels a check can record (``claims.LABELS``). Anything else reads as not checked.
CLAIM_LABELS = ("SUPPORTED", "PARTLY", "NOT FOUND", "CONTRADICTED")
#: One line per reason a citation was not checked (``claims.REASONS``).
NOT_CHECKED_WORDS = {
    "describes_sources": "the sentence describes its sources",
    "no_such_page": "no page with this number was read",
    "out_of_time": "the check ran out of time",
    "call_failed": "the model call failed",
    "unreadable": "the model's answer could not be read",
    "prompt_size": "the prompt may not have fitted the model",
    "interrupted": "the check was interrupted",
    "error": "the check stopped on an error",
    "other_model": "the chat model is not the one this check was tested with",
}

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
class Run:
    """One ``research_runs`` row with what the report shows beside it."""

    row: sqlite3.Row
    record: dict[str, Any] | None
    artifact: sqlite3.Row | None
    chunks: int
    brave_calls: int
    #: The queue item it ran, or ``None`` for a typed topic.
    item: sqlite3.Row | None = None


def _load(conn: sqlite3.Connection, row: sqlite3.Row) -> Run:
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
    item = find_item(conn, row["candidate_id"]) if row["candidate_id"] else None
    return Run(row, record, artifact, chunks, brave_calls, item)


#: A queue item with its speaker's name.
_ITEMS = ("SELECT c.*, u.name AS speaker FROM research_candidates c "
          "LEFT JOIN users u ON u.id = c.speaker_user_id ")


def find_item(conn: sqlite3.Connection, candidate_id: str) -> sqlite3.Row:
    return conn.execute(_ITEMS + "WHERE c.id = ?", (candidate_id,)).fetchone()


def one_line(text: str) -> str:
    """The entity's words on one line of a terminal, control characters and all."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def proposal_lines(item: sqlite3.Row, tz: ZoneInfo) -> list[str]:
    """How an item was proposed and, separately, the entity's stated reason (R15)."""
    day = _day(_local(item["created_at"], tz).date())
    if item["proposed_by"] == "operator":
        return [PROPOSED_BY_LYLE.format(date=day)]
    words = (PROPOSED_IN_CONVERSATION if item["proposed_by"] == "self_flag"
             else PROPOSED_BY_MINING)
    return [words.format(name=item["speaker"], date=day),
            PROPOSED_SOURCE.format(conversation=item["source_conversation_id"],
                                   message=item["source_message_id"]),
            REASON_LABEL.format(reason=one_line(item["reason"])) if item["reason"] else NO_REASON]


def queue_lines(conn: sqlite3.Connection, tz: ZoneInfo, include_closed: bool) -> list[str]:
    """``queue list``: each item, how it was proposed, and its last run's outcome."""
    rows = research_candidates.listing(conn, include_closed)
    lines = []
    for row in rows:
        item = find_item(conn, row["id"])
        lines.append(f"{item['id'][:8]}  {item['status']}  {one_line(item['topic'])}")
        lines.extend(f"    {line}" for line in proposal_lines(item, tz))
        if item["after_outside_text"] is not None:
            lines.append("    outside text was read first: "
                         + ("yes" if item["after_outside_text"] else "no"))
        last = conn.execute("SELECT id, status, stop_reason FROM research_runs "
                            "WHERE candidate_id = ? ORDER BY rowid DESC LIMIT 1",
                            (item["id"],)).fetchone()
        if last is not None:
            lines.append(f"    last run: {last['id']}, {last['status']}"
                         + (f": {_stop_text(last['stop_reason'])}" if last["stop_reason"] else ""))
        if item["status"] == "running":
            lines.append(f"    if no run is in progress it was cut off: queue approve "
                         f"{item['id'][:8]} recovers it")
    return lines


def _stop_text(code: str) -> str:
    return f"{code} ({STOP_REASON_WORDS[code]})" if code in STOP_REASON_WORDS else code


def _runs(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[Run]:
    rows = conn.execute(
        "SELECT * FROM research_runs WHERE started_at >= ? AND started_at < ? "
        "ORDER BY started_at, rowid", (_utc(start), _utc(end))).fetchall()
    return [_load(conn, row) for row in rows]


def find_run(conn: sqlite3.Connection, ident: str) -> Run | None:
    """A run by its own id, or else by the id of the note it stored. ``None`` if neither."""
    row = conn.execute("SELECT * FROM research_runs WHERE id = ?", (ident,)).fetchone()
    if row is None:
        row = conn.execute("SELECT * FROM research_runs WHERE artifact_id = ?",
                           (ident,)).fetchone()
    return _load(conn, row) if row is not None else None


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


def refusals_and_failures(run: Run) -> list[str]:
    row, record = run.row, run.record or {}
    found = []
    if row["stop_reason"]:
        found.append(f"{row['status']}: {_stop_text(row['stop_reason'])}"
                     + (f" ({record['error_type']})" if record.get("error_type") else ""))
    for search in record.get("searches", []):
        if search.get("outcome") == "failed":
            found.append(f"search failed: {search['query']}")
        if search.get("unusable"):
            found.append(f"{search['unusable']} search result(s) dropped, no usable address "
                         f"(from {', '.join(search['unusable_from'])}): {search['query']}")
    for fetch in record.get("fetches", []):
        if fetch.get("outcome") not in (None, "ok"):
            why = f" (PDF: {fetch['reason']})" if fetch.get("reason") else ""
            found.append(f"fetch {fetch['outcome']}{why}: {fetch['url']}")
    check = record.get("check") or {}
    if check.get("status") == "unavailable":
        found.append(f"gate verdict: unavailable ({check.get('error_type')})")
    return found


def bounds_text(run: Run) -> str | None:
    """``searches 2 of 3, …; stopped by: none``, or ``None`` for a run with no record yet."""
    if run.record is None:
        return None
    stopped_by = run.record["bounds"].get("stopped_by")
    return (f"{_bounds_line(run.record, run.row)}; "
            f"stopped by: {stopped_by if stopped_by else 'none'}")


@dataclass(frozen=True)
class ClaimCounts:
    """Counted from the citations themselves, so an unchecked one can never be counted checked."""

    total: int
    checked: int
    flagged: int


def claim_counts(run: Run) -> ClaimCounts | None:
    """The claim check's counts, or ``None`` for a run with no check on record."""
    citations = ((run.record or {}).get("claim_check") or {}).get("citations")
    if citations is None:
        return None
    checked = [c for c in citations if c.get("result") in CLAIM_LABELS]
    return ClaimCounts(len(citations), len(checked),
                       sum(c["result"] != "SUPPORTED" for c in checked))


def _cited_sentence(note_text: str, citations: list[dict[str, Any]]) -> str:
    """The sentence as the stored note has it. Positions count from the model's own text, which
    follows the header and a blank line (``research_note.compose``). A position whose text does
    not carry every one of its markers is not shown as the sentence."""
    header, gap, body = note_text.partition("\n\n")
    cut = " ".join(body[citations[0]["start"]:citations[0]["end"]].split())
    if all(re.search(rf"\[[^\]]*\bS{c['source']}\b[^\]]*\]", cut) for c in citations):
        return f'"{cut}"'
    return CLAIMS_NOT_LOCATED


def claim_check_lines(run: Run) -> list[str]:
    """"Check these sentences", for Lyle: what was flagged, and what was never checked. Empty for
    a run with no stored note."""
    if run.artifact is None:
        return []
    counts = claim_counts(run)
    if counts is None:
        return [CLAIMS_NOT_CHECKED, CLAIMS_NO_RECORD, CLAIMS_CAVEAT]
    check = run.record["claim_check"]
    sentences: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for citation in check["citations"]:
        sentences.setdefault((citation["start"], citation["end"]), []).append(citation)
    text = run.artifact["extracted_text"] or ""
    flagged, unchecked = [], []
    for citations in sentences.values():
        opening = f"  - {_cited_sentence(text, citations)}"
        results = [c["result"] if c.get("result") in CLAIM_LABELS else None for c in citations]
        if any(result not in (None, "SUPPORTED") for result in results):
            flagged += [opening, "      " + "; ".join(
                f"[S{c['source']}] {result or 'not checked'}"
                for c, result in zip(citations, results))]
        if None in results:
            unchecked.append(opening)
            unchecked += [f"      [S{c['source']}]: "
                          f"{NOT_CHECKED_WORDS.get(c.get('reason'), NOT_CHECKED_WORDS['error'])}"
                          for c, result in zip(citations, results) if result is None]
    if not counts.checked:
        lines = [CLAIMS_NOT_CHECKED]
    elif counts.flagged:
        lines = [CLAIMS_FLAGGED.format(flagged=counts.flagged, checked=counts.checked), *flagged,
                 CLAIMS_LABELS]
    else:
        lines = [CLAIMS_NONE_FLAGGED.format(checked=counts.checked)]
    lines.append(CLAIMS_COUNTS.format(checked=counts.checked, total=counts.total,
                                      uncited=check["uncited"]))
    if unchecked:
        lines += [CLAIMS_UNCHECKED, *unchecked]
    return [*lines, CLAIMS_CAVEAT]


def render_run(run: Run, tz: ZoneInfo, label: str) -> list[str]:
    """One run's block, as the report prints it; ``label`` opens its first line."""
    row, record = run.row, run.record
    origin = json.loads(row["origin"])
    lines = [f"{label} {row['topic']}",
             f"   origin: {origin.get('kind')} (started by {origin.get('started_by')})",
             f"   started {_local(row['started_at'], tz):%H:%M}, status {row['status']}"]
    if run.item is not None:
        lines.extend(f"   {line}" for line in proposal_lines(run.item, tz))
        approved = _local(origin["approved_at"], tz)
        lines.append(f"   approved by {origin['approved_by']} on {_day(approved.date())} at "
                     f"{approved:%H:%M}")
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
        state = ("indexed" if run.chunks else
                 f"held for review; index: {INDEX_COMMAND.format(id=run.artifact['id'])}")
        lines.append(f"   stored: {run.artifact['id']}, workspace/research/"
                     f"{run.artifact['storage_path']} ({state})")
        lines.extend(f"   {line}" for line in claim_check_lines(run))
    lines.append(f"   bounds: {bounds_text(run)}")
    problems = refusals_and_failures(run)
    lines.append("   refusals and failures:" + ("" if problems else " none"))
    lines.extend(f"     {p}" for p in problems)
    return lines


def _totals(runs: list[Run]) -> list[str]:
    records = [r.record or {} for r in runs]
    stored = [r for r in runs if r.artifact is not None]
    model_seconds = sum(call.get("seconds") or 0 for rec in records
                        for call in rec.get("model_calls", []))
    model_seconds += sum((rec.get("claim_check") or {}).get("seconds") or 0 for rec in records)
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


def night_of(started_at: str, tz: ZoneInfo) -> date:
    """The night a run belongs to: the local date it began, counted from local noon."""
    began = _local(started_at, tz)
    return began.date() if began.time() >= NIGHT_STARTS_AT else began.date() - timedelta(1)


def held_notes(conn: sqlite3.Connection, before: datetime | None = None) -> list[sqlite3.Row]:
    """Stored research notes with no chunks (held for review), oldest first; only runs started
    before ``before`` when it is given."""
    cutoff = _utc(before) if before is not None else "9999"
    return conn.execute(
        "SELECT r.id AS run_id, r.started_at, r.artifact_id, r.topic, a.integrity_check, "
        "a.created_at FROM research_runs r JOIN artifacts a ON a.id = r.artifact_id "
        "WHERE r.status = 'stored' AND r.started_at < ? AND NOT EXISTS "
        "(SELECT 1 FROM chunks c WHERE c.artifact_id = r.artifact_id) "
        "ORDER BY r.started_at, r.rowid", (cutoff,)).fetchall()


def _held_from_earlier(conn: sqlite3.Connection, start: datetime, tz: ZoneInfo) -> list[str]:
    rows = held_notes(conn, before=start)
    if not rows:
        return []
    lines = ["Still held from earlier nights:"]
    for row in rows:
        lines.append(f"  {row['artifact_id']} (night of {_day(night_of(row['started_at'], tz))}; "
                     f"index: {INDEX_COMMAND.format(id=row['artifact_id'])})")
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
            lines.extend(render_run(run, tz, f"{number}."))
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
