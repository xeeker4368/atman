#!/usr/bin/env python3
"""Lyle's research command.

    python -m scripts.research run "TOPIC"            # search, read, write; store, do not index
    python -m scripts.research run "TOPIC" --dry-run  # the plan call only; nothing written
    python -m scripts.research show RUN_OR_ARTIFACT_ID  # one run and its note (read-only)
    python -m scripts.research list-unindexed           # notes held for review (read-only)
    python -m scripts.research report [DATE]            # the night that began on DATE (read-only)

Design of record: ``docs/RESEARCH_DESIGN.md`` R0, R1, R3, R5, R6, R13 b, R14; pieces 3 and 4.

**``run`` and ``--dry-run`` take the store lock** (``store_lock.hold_or_refuse``) and refuse while
a server holds the store: a research model call must never overlap a chat turn, and a script
cannot see a turn (R5). There is no force flag. They never create a store and never migrate one.
A human is driving, so no ``allow_*`` flag is consulted (decision #4) and the future
``[research]`` switch does not apply. ``run`` stores the note and indexes nothing (R3).

**``show``, ``list-unindexed`` and ``report`` are read-only**: ``working.db`` is opened with
``mode=ro`` and no lock is taken, so they run beside a server.

Everything printed here is for Lyle's terminal; none of it reaches the model. The run's model
calls are the executor's own, unchanged. ``index`` is piece 5.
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
from program.artifacts import kinds, research_note  # noqa: E402
from program.memory import db  # noqa: E402
from program.ops import store_lock  # noqa: E402
from program.research import executor, report  # noqa: E402
from program.research.executor import Bounds  # noqa: E402

SERVER_LINE = ("A research run makes model calls that would queue ahead of chat turns. "
               "Stop the server, run this, then start it again.")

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
    "unexpected": "An unexpected error: {error_type}.",
}

WHAT_YOU_CAN_DO = """\
What you can do with this note, from here:
  - Read it (above). The verdict is an aid to reading and is wrong in both directions;
    your reading is the control. It does not judge whether the web pages are right.
  - Check a claim against its page: each [Sn] is listed under the sources with its URL.
  - It is stored and is not in memory. The command to index it is not built yet.
  - Show it again:  python -m scripts.research show {run_id}
  - You cannot edit, delete or re-run it from this command."""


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
    working = db.working_path()
    if not working.exists():
        _err(f"no store at {working}; this command never creates one. "
             f"Start the server once to create it.")
        return 2
    try:
        store_lock.hold_or_refuse("run research")
    except store_lock.StoreInUse as exc:
        _err(str(exc))
        _err(SERVER_LINE)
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
    if refused is not None:
        return refused
    bounds = Bounds()
    run_id = uuid.uuid4().hex
    print(f"research run {run_id}")
    print(f"topic: {topic}")
    print(f"bounds: {_bounds_summary(bounds)}")
    print("The server must stay stopped until this finishes. Nothing is indexed by this command.")
    sys.stdout.flush()
    try:
        with _Progress():
            result = executor.run(topic, bounds, executor.OPERATOR, run_id=run_id)
    except KeyboardInterrupt:
        _err(f"interrupted: run {run_id} is recorded as failed (KeyboardInterrupt). "
             f"Nothing was stored.")
        return 130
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
    print(f"bounds: {report.bounds_text(run)}")
    problems = report.refusals_and_failures(run)
    print("refusals and failures:" + ("" if problems else " none"))
    for problem in problems:
        print(f"  {problem}")
    print(f"stored at: {stored.absolute_path}")
    print(f"artifact id: {stored.artifact_id}  (stored, NOT indexed)")
    print()
    print(WHAT_YOU_CAN_DO.format(run_id=run_id))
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
    run.add_argument("topic", help="the topic, one line, at most "
                                   f"{research_note.TOPIC_MAX_CHARS} characters")
    run.add_argument("--dry-run", action="store_true",
                     help="the plan call only: the queries a run would search; nothing written")
    show = commands.add_parser("show", help="one run and its note (read-only)")
    show.add_argument("id", help="a run id or a research note's artifact id")
    commands.add_parser("list-unindexed", help="research notes held for review (read-only)")
    rep = commands.add_parser("report", help="print the research report for one night")
    rep.add_argument("date", nargs="?", help="the local date the night began, YYYY-MM-DD "
                                             "(default: last night)")
    args = parser.parse_args(argv)
    if args.command == "run":
        return cmd_dry_run(args.topic) if args.dry_run else cmd_run(args.topic)
    if args.command == "show":
        return cmd_show(args.id)
    if args.command == "list-unindexed":
        return cmd_list_unindexed()
    if args.command == "report":
        return cmd_report(args.date)
    return 2   # unreachable: argparse requires a known command


if __name__ == "__main__":
    sys.exit(main())
