"""The research report (piece 3): rendered from the rows, read-only, never a model call.

Design of record: ``docs/RESEARCH_DESIGN.md`` R9 piece 3, R14, R15. Rows are written into a
scratch store (the autouse ``isolated_data_dir``) by the real ``research_runs`` and
``research_note.store_bytes``, and once end to end by the executor on stubs.
"""

from __future__ import annotations

import ast
import hashlib
import pathlib
import sqlite3
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from program.artifacts import research_note
from program.memory import db, research_runs
from program.research import executor, report
from scripts import research as research_cli
from tests.test_research_executor import TOPIC, Model, Web, world  # noqa: F401 (fixture)

REPO = pathlib.Path(__file__).resolve().parents[1]
TZ = ZoneInfo("America/New_York")
NIGHT = date(2026, 12, 21)
ORIGIN = {"kind": "operator", "started_by": "operator"}


@pytest.fixture
def store(isolated_data_dir):
    db.init_databases()
    return isolated_data_dir


def at(day, hour, minute=0):
    """A local New York time, as the UTC ISO string the rows hold."""
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ).astimezone(timezone.utc).isoformat()


def record(**over):
    rec = {
        "searches": [{"query": "q1", "source": "searxng", "results": 5, "outcome": "ok"},
                     {"query": "q2", "source": "brave", "results": 3, "outcome": "ok"}],
        "fetches": [{"url": "https://a.example/1", "outcome": "ok", "chars": 900},
                    {"url": "https://b.example/2", "outcome": "ok", "chars": 700},
                    {"url": "https://c.example/3", "outcome": "no_text", "chars": 0}],
        "sources_used": [{"n": 1, "url": "https://a.example/1", "title": "Page A"},
                         {"n": 2, "url": "https://b.example/2", "title": None}],
        "check": {"status": "clean", "error_type": None, "seconds": 3.0},
        "model_calls": [{"purpose": p, "seconds": s} for p, s in
                        (("plan", 10.0), ("select", 12.5), ("write", 300.0), ("check", 3.0))],
        "bounds": {"values": {"max_queries": 3, "max_fetches": 4, "max_model_calls": 4,
                              "wall_clock_seconds": 900.0, "max_brave_calls": 3},
                   "used": {"queries": 2, "fetches": 3, "model_calls": 4},
                   "stopped_by": None, "pages_dropped_to_fit": 0},
    }
    rec.update(over)
    return rec


NOTE_BODY = ("Summary: finer grinds extract faster [S1], though channeling matters too [S2].\n\n"
             "More detail [S1].")


def add_run(run_id, started, finished=None, status="stored", topic="espresso grind",
            stop_reason=None, rec=None):
    research_runs.begin(run_id, topic, ORIGIN, started)
    if status == "running":
        return None
    rec = rec or record()
    final = "written" if status == "stored" else status
    research_runs.finish(run_id, final, rec, stop_reason=stop_reason,
                         finished_at=finished or started)
    if status != "stored":
        return None
    header = research_note.header(ORIGIN, NIGHT, topic)
    text = research_note.compose(header, NOTE_BODY, [research_note.Source(1, "https://a.example/1",
                                                                          "Page A")])
    return research_note.store_bytes(text, run_id, NIGHT, rec, None).artifact_id


def index(artifact_id):
    text = "chunk text"
    db.insert_chunk(chunk_id=f"c-{artifact_id}", conversation_id=None, user_id=None, text=text,
                    source_type="research_note", source_trust="secondhand",
                    text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                    artifact_id=artifact_id)


def render(night=NIGHT):
    with db.connection() as conn:
        return report.render_report(night, conn, TZ)


# --- What a night shows ----------------------------------------------------------------------

def test_a_night_with_no_runs_says_so_under_the_r15_line(store):
    text = render()
    assert text.splitlines()[:3] == [
        "Research report: the night of Monday 21 December 2026",
        "(runs started from 12:00 Monday 21 December 2026 to 12:00 Tuesday 22 December 2026, "
        "America/New_York)",
        report.REASON_CAVEAT]
    assert "No research runs." in text and "Totals:" not in text


def test_a_stored_run_shows_r14s_items(store):
    artifact = add_run("r1", at(21, 22, 0), at(21, 22, 6))
    text = render()
    assert "1. espresso grind\n   origin: operator (started by operator)\n" in text
    assert "   started 22:00, status stored\n" in text
    assert ("   sources used:\n     [S1] Page A — https://a.example/1\n"
            "     [S2] https://b.example/2 — https://b.example/2\n") in text
    assert ("   the entity's summary: Summary: finer grinds extract faster [S1], though "
            "channeling matters too [S2].\n") in text
    assert "More detail" not in text
    assert f"   stored: {artifact}, workspace/research/" in text
    assert f"(held for review; index: python -m scripts.research index {artifact})\n" in text
    assert ("   bounds: searches 2 of 3, fetches 3 of 4, 360 s of 900 s, model calls 4 of 4; "
            "stopped by: none\n") in text
    assert "   refusals and failures:\n     fetch no_text: https://c.example/3\n" in text


def test_an_indexed_note_says_indexed(store):
    artifact = add_run("r1", at(21, 22), at(21, 22, 5))
    index(artifact)
    text = render()
    assert "(indexed)" in text and "held for review;" not in text and "index:" not in text


def test_totals_are_r14s_list(store):
    add_run("r1", at(21, 22), at(21, 22, 5))
    add_run("r2", at(22, 3), at(22, 3, 2), status="stopped", stop_reason="nothing_found",
            rec=record(sources_used=[], fetches=[], model_calls=[{"purpose": "plan",
                                                                  "seconds": 9.4}]))
    text = render()
    assert text.split("Totals:\n", 1)[1].splitlines()[:8] == [
        "  runs attempted 2", "  notes stored 1", "  held for review 1", "  sources used 2",
        "  searches 4", "  fetches 3", "  Brave calls 0", "  model seconds 335"]


def test_stops_failures_and_an_unavailable_gate_are_listed(store):
    add_run("r1", at(21, 20), at(21, 20, 1), status="stopped", stop_reason="no_page_fetched",
            rec=record(sources_used=[], searches=[{"query": "q1", "outcome": "failed"}],
                       fetches=[{"url": "ftp://x", "outcome": "refused", "chars": 0},
                                {"url": "https://t.example", "outcome": "timeout", "chars": 0}]))
    add_run("r2", at(21, 21), at(21, 21, 1), status="failed", stop_reason="unexpected",
            rec=record(error_type="KeyError"))
    add_run("r3", at(21, 23), at(21, 23, 5),
            rec=record(check={"status": "unavailable", "error_type": "TimeoutError"}))
    text = render()
    for line in ("     stopped: no_page_fetched\n", "     search failed: q1\n",
                 "     fetch refused: ftp://x\n", "     fetch timeout: https://t.example\n",
                 "     failed: unexpected (KeyError)\n",
                 "     gate verdict: unavailable (TimeoutError)\n"):
        assert line in text
    assert "   sources used: none\n" in text


def test_dropped_search_results_are_listed_with_the_engine_that_sent_them(store):
    add_run("r1", at(21, 22), at(21, 22, 6), rec=record(searches=[
        {"query": "q1", "source": "searxng", "results": 6, "outcome": "ok", "unusable": 2,
         "unusable_from": ["startpage", "bing"]},
        {"query": "q2", "source": "searxng", "results": 6, "outcome": "ok"}]))
    text = render()
    assert ("     2 search result(s) dropped, no usable address (from startpage, bing): q1\n"
            in text)
    assert text.count("no usable address") == 1


def test_an_unread_pdf_is_listed_with_its_reason(store):
    add_run("r1", at(21, 22), at(21, 22, 6), rec=record(fetches=[
        {"url": "https://a.example/x.pdf", "outcome": "no_text", "chars": 0, "kind": "pdf",
         "reason": "too_large"}]))
    assert "     fetch no_text (PDF: too_large): https://a.example/x.pdf\n" in render()


def test_a_run_still_running_is_shown_with_its_status_only(store):
    add_run("r1", at(21, 22), status="running")
    text = render()
    assert "1. espresso grind\n" in text and "status running" in text
    assert "bounds:" not in text and "runs attempted 1" in text


def test_the_bound_that_stopped_a_run_is_named(store):
    rec = record()
    rec["bounds"]["stopped_by"] = "max_fetches"
    add_run("r1", at(21, 22), at(21, 22, 1), rec=rec)
    assert "stopped by: max_fetches" in render()


# --- The night's window ----------------------------------------------------------------------

def test_a_night_runs_from_local_noon_to_local_noon(store):
    add_run("before", at(21, 11, 59), topic="belongs to the night before")
    add_run("evening", at(21, 12, 0), topic="evening run")
    add_run("small hours", at(22, 3, 30), topic="small hours run")
    add_run("after", at(22, 12, 0), topic="belongs to the next night")
    text = render()
    assert "1. evening run" in text and "2. small hours run" in text
    assert "night before" not in text and "next night" not in text


def test_last_night_is_the_night_that_began_yesterday():
    morning = datetime(2026, 12, 22, 9, 0, tzinfo=TZ)
    evening = datetime(2026, 12, 21, 22, 0, tzinfo=TZ)
    assert report.default_night(morning, TZ) == date(2026, 12, 21)
    assert report.default_night(evening, TZ) == date(2026, 12, 20)


def test_brave_calls_count_only_while_a_run_ran(store):
    add_run("r1", at(21, 22), at(21, 22, 10))
    with db.transaction() as conn:
        for i, when in enumerate((at(21, 22, 1), at(21, 22, 9), at(21, 23))):
            conn.execute("INSERT INTO brave_calls (id, month, called_at, outcome) "
                         "VALUES (?, '2026-12', ?, 'ok')", (f"b{i}", when))
    assert "  Brave calls 2" in render()


def test_held_notes_from_earlier_nights_are_listed(store):
    old = add_run("old", at(19, 23))
    done = add_run("done", at(18, 23))
    index(done)
    tonight = add_run("tonight", at(21, 23))
    text = render()
    assert (f"Still held from earlier nights:\n  {old} (night of Saturday 19 December 2026; "
            f"index: python -m scripts.research index {old})") in text
    assert done not in text
    earlier = text.split("Still held from earlier nights:\n", 1)[1]
    assert f"stored: {tonight}," in text and tonight not in earlier   # in its run, not the list


# --- Read-only, and never a prompt -----------------------------------------------------------

def test_the_report_opens_the_store_read_only_and_changes_nothing(store, capsys):
    add_run("r1", at(21, 22), at(21, 22, 5))
    working = db.working_path()
    before = (working.stat().st_size, working.stat().st_mtime_ns,
              hashlib.sha256(working.read_bytes()).hexdigest())
    assert research_cli.main(["report", "2026-12-21"]) == 0
    assert "1. espresso grind" in capsys.readouterr().out
    after = (working.stat().st_size, working.stat().st_mtime_ns,
             hashlib.sha256(working.read_bytes()).hexdigest())
    assert before == after
    conn = report.open_read_only()
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM schema_version")
    conn.close()


def test_a_missing_store_is_refused_and_not_created(isolated_data_dir, capsys):
    assert research_cli.main(["report"]) == 2
    assert "never creates one" in capsys.readouterr().err
    assert not db.working_path().exists()


def test_a_store_below_migration_16_is_refused(isolated_data_dir, capsys):
    working = db.working_path()
    working.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(working) as conn:
        conn.execute("CREATE TABLE schema_version (version INTEGER, name TEXT, applied_at TEXT)")
        conn.execute("INSERT INTO schema_version VALUES (15, 'x', 'y')")
    assert research_cli.main(["report", "2026-12-21"]) == 2
    assert "schema version 15" in capsys.readouterr().err


def test_a_bad_date_is_refused(store, capsys):
    assert research_cli.main(["report", "21/12/2026"]) == 2
    assert "not a date" in capsys.readouterr().err


def test_nothing_in_program_reads_the_report():
    """Never read into a prompt and never indexed (R12 l): only the operator script imports it."""
    importers = []
    for path in list((REPO / "program").rglob("*.py")) + list((REPO / "scripts").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [f"{node.module}.{a.name}" for a in node.names] + [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.startswith("program.research.report") or n == "program.research.report"
                   for n in names):
                importers.append(path.relative_to(REPO).as_posix())
    assert importers == ["scripts/research.py"]


def test_the_report_module_imports_no_model_network_or_tool_code():
    tree = ast.parse((REPO / "program" / "research" / "report.py").read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported |= {node.module, *(f"{node.module}.{a.name}" for a in node.names)}
        elif isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
    for forbidden in ("program.engine", "program.tools", "program.integrity", "requests",
                      "program.research.executor"):
        assert not any(name == forbidden or name.startswith(forbidden + ".")
                       for name in imported), forbidden


# --- End to end: an executor run, on stubs, then the report ----------------------------------

def test_an_executor_run_appears_in_its_nights_report(world, monkeypatch):  # noqa: F811
    result = executor.run(TOPIC)
    executor.store(result)
    started = datetime.fromisoformat(result.record["started_at"]).astimezone(TZ)
    night = started.date() if started.hour >= 12 else started.date() - timedelta(days=1)
    with db.connection() as conn:
        text = report.render_report(night, conn, TZ)
    assert f"1. {TOPIC}" in text and "status stored" in text
    assert "[S1] Result 1 — https://site1.example/page" in text
    assert "the entity's summary: Summary: the sources agree" in text
    assert "model calls 4 of 4" in text and "(held for review; index: " in text
