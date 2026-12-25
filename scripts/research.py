#!/usr/bin/env python3
"""Lyle's research command.

    python -m scripts.research run "TOPIC"            # search, read, write; store, do not index
    python -m scripts.research run "TOPIC" --dry-run  # the plan call only; nothing written
    python -m scripts.research show RUN_OR_ARTIFACT_ID  # one run and its note (read-only)
    python -m scripts.research list-unindexed           # notes held for review (read-only)
    python -m scripts.research report [DATE]            # the night that began on DATE (read-only)
    python -m scripts.research index ARTIFACT_ID        # a note Lyle has read, into memory
    python -m scripts.research index --night DATE       # that night's held notes, date retyped
    python -m scripts.research queue add "TOPIC"        # a topic for later; not approved yet
    python -m scripts.research queue list [--all]       # what waits (read-only)
    python -m scripts.research queue approve ID         # may be run once; ID may be a prefix
    python -m scripts.research queue reject ID [--reason TEXT]
    python -m scripts.research run --item ID            # run one approved item by hand

Design of record: ``docs/RESEARCH_DESIGN.md`` R0, R1, R3, R5, R6, R9, R12 s, R13 to R15; pieces 3
to 6.

**``run`` and ``--dry-run`` take the store lock** (``store_lock.hold_or_refuse``) and refuse while
a server holds the store: a research model call must never overlap a chat turn, and a script
cannot see a turn (R5). There is no force flag. They never create a store and never migrate one.
A human is driving, so no ``allow_*`` flag is consulted (decision #4) and the future
``[research]`` switch does not apply. ``run`` stores the note and indexes nothing (R3).

**"Check these sentences"** (R18, decision #65), in ``run``, ``show``, ``report`` and ``index``:
the cited sentences the claim check did not mark SUPPORTED, and the ones it never checked. It is
often wrong and is for Lyle to read. Nothing here acts on it: storing and indexing never look.

**The queue** (piece 6). Every item needs ``queue approve``, one Lyle added himself included, and
starting a run uses the approval up: an item whose run stores no note is ``failed`` until it is
approved again (R12 s). Each decision is written to ``approval_log`` with the change it records.
``queue add``, ``approve`` and ``reject`` are one short database write and work beside a server.
The exception is approving an item a killed run left ``running``: that takes the store lock, which
proves no run is alive.

**``show``, ``list-unindexed``, ``report`` and ``queue list`` are read-only**:
``working.db`` is opened with ``mode=ro`` and no lock is taken, so they run beside a server.

Everything printed here is for Lyle's terminal; none of it reaches the model. The run's model
calls are the executor's own, unchanged.

**``index`` takes the store lock** too: it writes vectors, and a second process writing vectors
breaks a running server's vector search (B23). It indexes a note only after Lyle has read it (R3),
through ``indexing.index_existing`` (every chunk embedded first, the rows in one transaction, the
vectors after). It refuses a note whose file or stored text no longer matches its record, so what
enters memory is what was read. ``--night DATE`` lists the night's held notes with their verdicts
and indexes them only after the date is typed again; it stops at the first failure.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from program import config  # noqa: E402
from program.artifacts import indexing, kinds, research_note  # noqa: E402
from program.memory import db, research_candidates  # noqa: E402
from program.memory.research_candidates import CandidateError  # noqa: E402
from program.ops import store_lock  # noqa: E402
from program.research import executor, report  # noqa: E402
from program.research.executor import Bounds  # noqa: E402

SERVER_LINE = ("A research run makes model calls that would queue ahead of chat turns. "
               "Stop the server, run this, then start it again.")
INDEX_SERVER_LINE = ("Indexing writes vectors, and a running server's vector search cannot see "
                     "vectors another process wrote. Stop the server, run this, then start it "
                     "again.")

#: One plain line per R5 stop code. ``{step}`` is the model call that stopped it.
STOP_WORDS = {
    "ollama_unavailable": "The model server did not answer; no web call was made.",
    "model_failed": "A model call failed at the {step} step.",
    "output_truncated": "A model reply hit the length cap at the {step} step.",
    "no_queries": "The plan gave no usable search query.",
    "no_search_ran": "Every search failed.",
    "nothing_found": "The searches ran and found nothing.",
    "nothing_selected": "The model picked no listed result.",
    "no_page_fetched": "No chosen page could be fetched with text.",
    "write_budget": "Not even one page fitted the write call.",
    "wall_clock": "The run reached its {wall_clock} s limit.",
    "empty_note": "The write call returned nothing.",
    "no_citations": "The note cited no source.",
    "conversation_active": "A conversation was active.",
    "unexpected": "An unexpected error: {error_type}.",
}

WHAT_YOU_CAN_DO = """\
What you can do with this note, from here:
  - Read it (above). The verdict is an aid to reading and is wrong in both directions;
    your reading is the control. It does not judge whether the web pages are right.
  - Check a claim against its page: each [Sn] is listed under the sources with its URL.
  - Index it once you have read it:  python -m scripts.research index {artifact_id}
    Until then it is stored and is not in memory.
  - Show it again:  python -m scripts.research show {run_id}
  - You cannot edit, delete or re-run it from this command."""


#: Added to a note's line in ``index --night``.
NIGHT_CLAIMS = "  flagged {flagged}, not checked {unchecked}"


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _bounds_summary(bounds: Bounds) -> str:
    return (f"searches {bounds.max_queries}, fetches {bounds.max_fetches}, "
            f"{bounds.page_chars:,} characters a page, {bounds.wall_clock_seconds:.0f} s, "
            f"model calls {bounds.max_model_calls}")


def _stop_words(code: str, *, step: str | None, bounds: Bounds,
                error_type: str | None = None) -> str:
    return STOP_WORDS.get(code, "").format(step=step or "unknown",
                                           wall_clock=f"{bounds.wall_clock_seconds:.0f}",
                                           error_type=error_type or "unknown")


def _failed_step(record: dict) -> str | None:
    calls = record.get("model_calls") or []
    return calls[-1].get("purpose") if calls else None


def _print_verdict(data: dict | None) -> None:
    """The gate's verdict as ``write_journal`` prints it, from its stored JSON."""
    if data is None:
        print("integrity verdict: none recorded")
        return
    print(f"integrity verdict: {data['status']}")
    if data["status"] == "unavailable":
        print("  The classifier could not run. This note is UNCHECKED, not clean:"
              f" {data.get('semantic_error')}")
    for finding in data.get("findings", []):
        print(f"  - cited: {finding.get('evidence')!r}")
        print(f"    reason: {finding.get('detail')}")
    if data.get("out_of_scope_discarded"):
        print(f"  ({data['out_of_scope_discarded']} tool or action objection(s) were "
              f"dropped as out of scope for this check.)")


class _Progress:
    """The executor's own INFO lines (counts and outcomes, never page text; R6) on stderr while
    a run goes on, so a ten-minute run is not silent. Removed when the command ends."""

    def __enter__(self):
        self.logger = logging.getLogger(executor.__name__)
        self.handler = logging.StreamHandler(sys.stderr)
        self.handler.setFormatter(logging.Formatter("  ... %(message)s"))
        self.level = self.logger.level
        self.logger.addHandler(self.handler)
        if self.logger.getEffectiveLevel() > logging.INFO:
            self.logger.setLevel(logging.INFO)
        return self

    def __exit__(self, *exc):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.level)
        return False


# --- run and --dry-run -----------------------------------------------------------------------

def _prepare(topic: str) -> int | None:
    """The checks before a run or a dry run, in the plan's order. An exit code, or ``None``."""
    try:
        executor.check_topic(topic)
    except ValueError as exc:
        _err(f"refused: {exc}")
        return 2
    return _take_store("run research", SERVER_LINE)


def _take_store(action: str, server_line: str) -> int | None:
    """A store that exists, held for this process, at the code's schema. Or an exit code."""
    working = db.working_path()
    if not working.exists():
        _err(f"no store at {working}; this command never creates one. "
             f"Start the server once to create it.")
        return 2
    try:
        store_lock.hold_or_refuse(action)
    except store_lock.StoreInUse as exc:
        _err(str(exc))
        _err(server_line)
        return 1
    try:
        db.require_store_not_migrating()   # migrations run only at server startup
    except db.StoreWouldMigrateError as exc:
        _err(f"refused: {exc}")
        return 2
    db.init_databases()
    return None


def cmd_dry_run(topic: str) -> int:
    refused = _prepare(topic)
    if refused is not None:
        return refused
    bounds = Bounds()
    print("dry run: one model call (the plan); no web call, nothing written")
    print(f"topic: {topic}")
    print(f"bounds: {_bounds_summary(bounds)}")
    print(f"search: SearXNG first; fallback {config.search_fallback()} "
          f"(the setting only; no key is read)")
    with _Progress():
        plan = executor.plan_only(topic, bounds)
    if plan.stop_reason:
        _err(f"dry run stopped: {plan.stop_reason}. "
             f"{_stop_words(plan.stop_reason, step=plan.failed_step, bounds=bounds)}")
        return 1
    print(f"the plan gave {plan.usable} usable queries; a run would search {len(plan.queries)}:")
    for n, query in enumerate(plan.queries, start=1):
        print(f"  {n}. {query}")
    return 0


def cmd_run(topic: str) -> int:
    refused = _prepare(topic)
    return refused if refused is not None else _run(topic, executor.OPERATOR)


def cmd_run_item(prefix: str) -> int:
    """Run one approved item. Started by a person, so no flag and no switch applies (#4, R16)."""
    refused = _take_store("run research", SERVER_LINE)
    if refused is not None:
        return refused
    try:
        topic, origin = executor.queue_item(prefix)
        code = _run(topic, origin)
    except CandidateError as exc:   # before any run: the item is as it was
        _err(f"refused: {exc}. Nothing was run.")
        return 1
    if code != 0:
        with db.connection() as conn:
            status = research_candidates.by_prefix(conn, origin.candidate_id)["status"]
        short = origin.candidate_id[:8]
        _err(f"queue item {short} is now {status}. To run it again, approve it again:  "
             f"python -m scripts.research queue approve {short}")
    return code


def _run(topic: str, origin: executor.Origin) -> int:
    bounds = Bounds()
    run_id = uuid.uuid4().hex
    print(f"research run {run_id}")
    if origin.candidate_id is not None:
        print(f"queue item: {origin.candidate_id}")
    print(f"topic: {topic}")
    print(f"bounds: {_bounds_summary(bounds)}")
    print("The server must stay stopped until this finishes. Nothing is indexed by this command.")
    sys.stdout.flush()
    try:
        with _Progress():
            result = executor.run(topic, bounds, origin, run_id=run_id)
    except KeyboardInterrupt:
        _err(f"interrupted: run {run_id} is recorded as failed (KeyboardInterrupt). "
             f"Nothing was stored.")
        return 130
    except CandidateError:
        raise
    except Exception as exc:  # noqa: BLE001 - recorded by the executor; its type only here (R6)
        words = _stop_words("unexpected", step=None, bounds=bounds,
                            error_type=type(exc).__name__)
        _err(f"nothing stored: run {run_id} stopped: unexpected. {words}")
        return 1
    if result.status != "written":
        code = result.stop_reason or "unexpected"
        words = _stop_words(code, step=_failed_step(result.record), bounds=bounds,
                            error_type=result.record.get("error_type"))
        _err(f"nothing stored: run {run_id} stopped: {code}. {words}")
        return 1
    try:
        stored = executor.store(result)
    except Exception as exc:  # noqa: BLE001 - the row stays `written`; the note must not be lost
        _err(f"not stored: run {run_id} was written but storing it failed: "
             f"{type(exc).__name__}: {exc}")
        _err("The note as the model wrote it, so it is not lost:")
        print(result.note_body)
        return 1
    print()
    print("--- the note, as stored ---")
    print(stored.absolute_path.read_text(encoding="utf-8").rstrip("\n"))
    print("---")
    _print_verdict(result.verdict.to_dict() if result.verdict is not None else None)
    with db.connection() as conn:
        run = report.find_run(conn, run_id)
    for line in report.claim_check_lines(run):
        print(line)
    print(f"bounds: {report.bounds_text(run)}")
    problems = report.refusals_and_failures(run)
    print("refusals and failures:" + ("" if problems else " none"))
    for problem in problems:
        print(f"  {problem}")
    print(f"stored at: {stored.absolute_path}")
    print(f"artifact id: {stored.artifact_id}  (stored, NOT indexed)")
    print()
    print(WHAT_YOU_CAN_DO.format(run_id=run_id, artifact_id=stored.artifact_id))
    return 0


# --- the queue ------------------------------------------------------------------------------

def _queue_store() -> int | None:
    """A store that exists, at the code's schema. No lock: these are one short write each."""
    working = db.working_path()
    if not working.exists():
        _err(f"no store at {working}; this command never creates one. "
             f"Start the server once to create it.")
        return 2
    try:
        db.require_store_not_migrating()
    except db.StoreWouldMigrateError as exc:
        _err(f"refused: {exc}")
        return 2
    return None


def cmd_queue_add(topic: str) -> int:
    try:
        executor.check_topic(topic)
    except ValueError as exc:
        _err(f"refused: {exc}")
        return 2
    refused = _queue_store()
    if refused is not None:
        return refused
    short = research_candidates.add(topic)[:8]
    print(f"queue item {short}: {topic}")
    print(f"It is proposed, not approved. Approve it:  "
          f"python -m scripts.research queue approve {short}")
    return 0


def cmd_queue_approve(prefix: str) -> int:
    refused = _queue_store()
    if refused is not None:
        return refused
    try:
        try:
            item = research_candidates.approve(prefix)
        except research_candidates.StillRunning as running:
            try:
                store_lock.hold_or_refuse("recover a research queue item")
            except store_lock.StoreInUse as exc:
                _err(str(exc))
                _err(f"refused: {running}. If its run was killed, stop the server and approve it "
                     f"again: only then is it certain that no run is in progress.")
                return 1
            item = research_candidates.approve(prefix, recovering=True)
            print("Its last run never finished. No run is in progress, so it was marked failed.")
    except CandidateError as exc:
        _err(f"refused: {exc}. Nothing changed.")
        return 1
    short = item["id"][:8]
    print(f"approved {short}: {report.one_line(item['topic'])}")
    print(f"Run it once:  python -m scripts.research run --item {short}")
    return 0


def cmd_queue_reject(prefix: str, reason: str | None) -> int:
    refused = _queue_store()
    if refused is not None:
        return refused
    try:
        item = research_candidates.reject(prefix, reason)
    except CandidateError as exc:
        _err(f"refused: {exc}. Nothing changed.")
        return 1
    print(f"rejected {item['id'][:8]}: {report.one_line(item['topic'])}. This is final.")
    return 0


def cmd_queue_list(include_closed: bool) -> int:
    conn, refused = _open()
    if refused is not None:
        return refused
    try:
        lines = report.queue_lines(conn, ZoneInfo(config.timezone()), include_closed)
    finally:
        conn.close()
    print("\n".join(lines) if lines else
          "No research items." if include_closed else "No open research items.")
    return 0


# --- show, list-unindexed, report: read-only ------------------------------------------------

def _open() -> tuple[object | None, int | None]:
    try:
        return report.open_read_only(), None
    except report.ReportError as exc:
        _err(f"refused: {exc}")
        return None, 2


def cmd_show(ident: str) -> int:
    conn, refused = _open()
    if refused is not None:
        return refused
    try:
        run = report.find_run(conn, ident)
        if run is None:
            _err(f"no research run or note with id {ident}")
            return 1
        tz = ZoneInfo(config.timezone())
        print(f"run {run.row['id']}")
        for line in report.render_run(run, tz, "topic:"):
            print(line)
        if run.artifact is None:
            return 0
        artifact = run.artifact
        path = kinds.root_for(research_note.ARTIFACT_TYPE) / artifact["storage_path"]
        print()
        try:
            data = path.read_bytes()
        except OSError as exc:
            _err(f"the note's file cannot be read: {path} ({type(exc).__name__})")
            return 1
        if hashlib.sha256(data).hexdigest() == artifact["sha256"]:
            print("--- the note, as stored ---")
        else:
            print("--- the note: this file DOES NOT MATCH the record (its sha256 differs) ---")
        print(data.decode("utf-8", errors="replace").rstrip("\n"))
        print("---")
        verdict = json.loads(artifact["integrity_check"]) if artifact["integrity_check"] else None
        _print_verdict(verdict)
        print(f"stored at: {path}")
        state = "indexed" if run.chunks else "stored, NOT indexed"
        print(f"artifact id: {artifact['id']}  ({state})")
        return 0
    finally:
        conn.close()


# --- index: one note, or a night's notes -----------------------------------------------------

def _note_refusal(conn, artifact_id: str) -> str | None:
    """Why this id cannot be indexed, or ``None``. Read-only."""
    row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    if row is None:
        return f"no research note has id {artifact_id}"
    if row["artifact_type"] != research_note.ARTIFACT_TYPE:
        return (f"{artifact_id} is a {row['artifact_type']!r}, not a research note; this "
                f"command indexes research notes only")
    run = conn.execute("SELECT status FROM research_runs WHERE artifact_id = ?",
                       (artifact_id,)).fetchone()
    if run is None or run["status"] != "stored":
        return (f"the run of {artifact_id} is "
                f"{run['status'] if run is not None else 'not recorded'}, not stored")
    text = row["extracted_text"] or ""
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != row["sha256"]:
        return (f"the stored text of {artifact_id} does not match its record (sha256 differs), "
                f"so it is not what was stored")
    path = kinds.root_for(research_note.ARTIFACT_TYPE) / row["storage_path"]
    try:
        on_disk = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        return f"the file of {artifact_id} cannot be read: {path} ({type(exc).__name__})"
    if on_disk != row["sha256"]:
        return (f"the file of {artifact_id} does not match its record (sha256 differs), so what "
                f"`show` printed is not what would be indexed")
    return None


def _index_one(artifact_id: str) -> int:
    """Index one note: 0 indexed or already indexed, 1 refused or failed, 130 interrupted."""
    with db.connection() as conn:
        refusal = _note_refusal(conn, artifact_id)
        row = conn.execute("SELECT integrity_check FROM artifacts WHERE id = ?",
                           (artifact_id,)).fetchone()
        run = report.find_run(conn, artifact_id)
    if refusal is not None:
        _err(f"refused: {refusal}. Nothing was indexed.")
        return 1
    if db.get_artifact_chunks(artifact_id):
        print(f"already indexed: {artifact_id}")
        return 0
    print(f"note {artifact_id}")
    _print_verdict(json.loads(row["integrity_check"]) if row["integrity_check"] else None)
    for line in report.claim_check_lines(run):
        print(line)
    counts = report.claim_counts(run)
    if counts is not None and counts.flagged:
        print(report.CLAIMS_INTO_MEMORY)
    try:
        count, _ = indexing.index_existing(artifact_id)
    except KeyboardInterrupt:
        state = ("its rows were committed; if vectors are missing, run "
                 "python -m scripts.reconcile_vectors" if db.get_artifact_chunks(artifact_id)
                 else "nothing was written for it")
        _err(f"interrupted while indexing {artifact_id}: {state}.")
        return 130
    except indexing.AlreadyIndexed:
        print(f"already indexed: {artifact_id}")
        return 0
    except indexing.IndexRefused as exc:
        _err(f"refused: {exc}. Nothing was indexed.")
        return 1
    except Exception as exc:  # noqa: BLE001 - which half failed decides what to say
        if db.get_artifact_chunks(artifact_id):
            _err(f"indexed {artifact_id} in the database, but its vectors were not all written "
                 f"({type(exc).__name__}). It can be found by keyword but not yet by meaning: "
                 f"run python -m scripts.reconcile_vectors")
        else:
            _err(f"not indexed (no chunks were written; a retry is safe): "
                 f"{type(exc).__name__}: {exc}")
        return 1
    print(f"indexed {artifact_id}: {count} chunk(s). It can now come up in memory, in anyone's "
          f"conversation, labelled as a research note from web pages, not checked as true.")
    return 0


def _night_claims(run: report.Run) -> str:
    """The claim check's counts for a note's line; a note with no check never shows zeros."""
    counts = report.claim_counts(run)
    if counts is None:
        return f"  {report.CLAIMS_NO_RECORD}"
    return NIGHT_CLAIMS.format(flagged=counts.flagged, unchecked=counts.total - counts.checked)


def cmd_index(artifact_id: str | None, night_text: str | None) -> int:
    night = None
    if night_text is not None:
        try:
            night = date.fromisoformat(night_text)
        except ValueError:
            _err(f"refused: {night_text!r} is not a date (YYYY-MM-DD)")
            return 2
    refused = _take_store("index a research note", INDEX_SERVER_LINE)
    if refused is not None:
        return refused
    if night is None:
        return _index_one(artifact_id)
    tz = ZoneInfo(config.timezone())
    with db.connection() as conn:
        rows = [r for r in report.held_notes(conn)
                if report.night_of(r["started_at"], tz) == night]
        claims = [_night_claims(report.find_run(conn, r["artifact_id"])) for r in rows]
    if not rows:
        print(f"No held research notes from the night of {night.isoformat()}.")
        return 0
    print(f"Held research notes from the night of {night.isoformat()} (not in memory yet):")
    for row, claim_line in zip(rows, claims):
        verdict = json.loads(row["integrity_check"]) if row["integrity_check"] else None
        print(f"  {row['artifact_id']}  verdict {verdict['status'] if verdict else 'none recorded'}"
              f"  {row['topic'][:60]}{claim_line}")
    print(f"Indexing puts them into memory, where they can come up in anyone's conversation. "
          f"Type the date again ({night.isoformat()}) to index these {len(rows)} note(s), or "
          f"anything else to stop:")
    try:
        typed = input().strip()
    except EOFError:
        typed = ""
    if typed != night.isoformat():
        print("Nothing was indexed.")
        return 1
    done: list[str] = []
    for position, row in enumerate(rows):
        code = _index_one(row["artifact_id"])
        if code != 0:
            untried = [r["artifact_id"] for r in rows[position + 1:]]
            _err(f"stopped at {row['artifact_id']}. Indexed before it: "
                 f"{', '.join(done) if done else 'none'}. Not tried: "
                 f"{', '.join(untried) if untried else 'none'}. A rerun skips what is indexed.")
            return code
        done.append(row["artifact_id"])
    print(f"indexed {len(done)} of {len(rows)} note(s) from the night of {night.isoformat()}.")
    return 0


def cmd_list_unindexed() -> int:
    conn, refused = _open()
    if refused is not None:
        return refused
    try:
        rows = report.held_notes(conn)
    finally:
        conn.close()
    if not rows:
        print("No unindexed research notes.")
        return 0
    tz = ZoneInfo(config.timezone())
    now = datetime.now(timezone.utc)
    print("Research notes with no chunks. 'Not yet read' and 'read and declined' look the same "
          "here.")
    for row in rows:
        verdict = json.loads(row["integrity_check"]) if row["integrity_check"] else None
        age = now - datetime.fromisoformat(row["created_at"])
        print(f"  {row['artifact_id']}  run {row['run_id']}  "
              f"night of {report.night_of(row['started_at'], tz).isoformat()}  "
              f"verdict {verdict['status'] if verdict else 'none recorded'}  "
              f"age {age.days}d {age.seconds // 3600}h  {row['topic'][:60]}")
    print("Index one you have read:  python -m scripts.research index ARTIFACT_ID  "
          "(a whole night: index --night DATE)")
    return 0


def cmd_report(date_text: str | None) -> int:
    try:
        night = date.fromisoformat(date_text) if date_text else report.default_night()
    except ValueError:
        _err(f"refused: {date_text!r} is not a date (YYYY-MM-DD)")
        return 2
    conn, refused = _open()
    if refused is not None:
        return refused
    try:
        print(report.render_report(night, conn), end="")
    finally:
        conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lyle's research command")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="research one topic; store the note, do not index it")
    what = run.add_mutually_exclusive_group(required=True)
    what.add_argument("topic", nargs="?", help="the topic, one line, at most "
                                               f"{research_note.TOPIC_MAX_CHARS} characters")
    what.add_argument("--item", metavar="ID", help="an approved queue item, by id or prefix")
    run.add_argument("--dry-run", action="store_true",
                     help="the plan call only: the queries a run would search; nothing written")
    show = commands.add_parser("show", help="one run and its note (read-only)")
    show.add_argument("id", help="a run id or a research note's artifact id")
    commands.add_parser("list-unindexed", help="research notes held for review (read-only)")
    idx = commands.add_parser("index", help="index research notes you have read into memory")
    which = idx.add_mutually_exclusive_group(required=True)
    which.add_argument("artifact_id", nargs="?", help="one research note's artifact id")
    which.add_argument("--night", metavar="DATE",
                       help="every held note from the night that began on DATE (YYYY-MM-DD)")
    rep = commands.add_parser("report", help="print the research report for one night")
    rep.add_argument("date", nargs="?", help="the local date the night began, YYYY-MM-DD "
                                             "(default: last night)")
    queue = commands.add_parser("queue", help="topics waiting to be researched")
    actions = queue.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="add a topic; it still needs approving")
    add.add_argument("topic")
    listed = actions.add_parser("list", help="open items (read-only)")
    listed.add_argument("--all", action="store_true", help="done and rejected items too")
    approve = actions.add_parser("approve", help="let an item be run once")
    approve.add_argument("id", help="an item's id or a unique prefix of it")
    reject = actions.add_parser("reject", help="refuse an item for good")
    reject.add_argument("id", help="an item's id or a unique prefix of it")
    reject.add_argument("--reason", help="kept in the approval log")
    args = parser.parse_args(argv)
    if args.command == "queue":
        if args.action == "add":
            return cmd_queue_add(args.topic)
        if args.action == "list":
            return cmd_queue_list(args.all)
        if args.action == "approve":
            return cmd_queue_approve(args.id)
        return cmd_queue_reject(args.id, args.reason)
    if args.command == "run" and args.item is not None:
        if args.dry_run:
            parser.error("--dry-run takes a typed topic, not --item")
        return cmd_run_item(args.item)
    if args.command == "run":
        return cmd_dry_run(args.topic) if args.dry_run else cmd_run(args.topic)
    if args.command == "show":
        return cmd_show(args.id)
    if args.command == "list-unindexed":
        return cmd_list_unindexed()
    if args.command == "index":
        return cmd_index(args.artifact_id, args.night)
    if args.command == "report":
        return cmd_report(args.date)
    return 2   # unreachable: argparse requires a known command


if __name__ == "__main__":
    sys.exit(main())
