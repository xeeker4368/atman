"""The research queue (piece 6): migration 17, the items' life, and running one by hand.

Design of record: ``docs/RESEARCH_DESIGN.md`` R9 row 6, R12 s, R13 to R16; the plan approved
2026-12-24. **Stubs only**, through ``tests/test_research_executor.py``'s ``world``, on the scratch
store of the autouse ``isolated_data_dir``.
"""

from __future__ import annotations

import json
import pathlib
import re
import sqlite3
from datetime import date

import pytest

from program.artifacts import research_note
from program.memory import db, migrations, research_candidates, research_runs
from program.memory.research_candidates import CandidateError
from program.ops import store_lock
from program.research import executor, report
from scripts import research as cli
from tests.test_research_cli import run_cli, working_digest
from tests.test_research_executor import (  # noqa: F401 (fixtures)
    NOTE,
    TOPIC,
    Model,
    Web,
    artifacts,
    runs,
    world,
)

REPO = pathlib.Path(__file__).resolve().parents[1]
STATUSES = ("proposed", "approved", "rejected", "running", "done", "failed")
MOVES = {("proposed", "approved"), ("proposed", "rejected"), ("approved", "running"),
         ("approved", "rejected"), ("running", "done"), ("running", "failed"),
         ("failed", "approved"), ("failed", "rejected")}
#: The moves that reach each status from ``proposed``.
PATHS = {"proposed": (), "approved": ("approved",), "rejected": ("rejected",),
         "running": ("approved", "running"), "done": ("approved", "running", "done"),
         "failed": ("approved", "running", "failed")}


@pytest.fixture
def store(isolated_data_dir):
    db.init_databases()
    return isolated_data_dir


def raw(sql, params=()):
    with db.transaction() as conn:
        return conn.execute(sql, params)


def item(candidate_id):
    with db.connection() as conn:
        return dict(conn.execute("SELECT * FROM research_candidates WHERE id = ?",
                                 (candidate_id,)).fetchone())


def log():
    with db.connection() as conn:
        return [(r["subject_id"], r["decision"], r["decided_by"], json.loads(r["detail"]))
                for r in conn.execute("SELECT * FROM approval_log WHERE capability = "
                                      "'research.queue' ORDER BY rowid")]


def in_status(status, topic=TOPIC):
    """An item brought to a status through the schema's own moves (no log rows)."""
    candidate_id = research_candidates.add(topic)
    for move in PATHS[status]:
        raw("UPDATE research_candidates SET status = ? WHERE id = ?", (move, candidate_id))
    return candidate_id


def approved(topic=TOPIC):
    candidate_id = research_candidates.add(topic)
    research_candidates.approve(candidate_id)
    return candidate_id


def proposed_by_entity(how="self_flag", reason="it came up twice", outside=0, topic=TOPIC):
    """An entity's proposal, inserted as pieces 7 and 8 will: nothing in the code does yet."""
    with db.connection() as conn:
        known = conn.execute("SELECT id FROM users WHERE name = 'Jodie'").fetchone()
    user = known["id"] if known else db.create_user("Jodie")
    conversation = db.start_conversation(user)
    message = db.save_message(conversation, user, "user", "PRIVATE-MESSAGE-TEXT")
    candidate_id = db.new_id()
    raw("INSERT INTO research_candidates VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'proposed', "
        "'2026-12-24T02:00:00+00:00')",
        (candidate_id, topic, how, reason, conversation, message, user, outside))
    return candidate_id


# --- Migration 17 on a store that has runs --------------------------------------------------

RUN_COLUMNS = ("rowid, id, topic, origin_kind, origin, status, stop_reason, bound_hit, record, "
               "artifact_id, started_at, finished_at")


def _schema(conn):
    return {r["name"]: (r["type"], r["tbl_name"], r["sql"]) for r in
            conn.execute("SELECT * FROM sqlite_master")}


@pytest.fixture
def store_16(isolated_data_dir, monkeypatch):
    """A version 16 store with a run in every status, one per stop reason, and rowid gaps."""
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 16])
    db.init_databases()
    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    from program.attribution import AttributionContext
    entity = AttributionContext.for_entity().user_id
    rows = [("running", None, None, None, None), ("written", None, "max_fetches", "{}", "f"),
            ("failed", "unexpected", None, '{"error_type": "X"}', "f")]
    rows += [("stopped", reason, None, '{"b": 1, "a": "é"}', "f")
             for reason in research_runs.STOP_REASONS
             if reason not in ("unexpected", "conversation_active")]
    with db.transaction() as conn:
        conn.execute("INSERT INTO artifacts (id, user_id, filename, content_type, size_bytes, "
                     "sha256, storage_path, artifact_type, extraction_status, created_at) VALUES "
                     "('a1', ?, 'f.md', 'text/markdown', 1, 'x', 'p', 'research_note', "
                     "'extracted', 't')", (entity,))
        insert = ("INSERT INTO research_runs (rowid, id, topic, origin_kind, origin, status, "
                  "stop_reason, bound_hit, record, finished_at, artifact_id, started_at) VALUES "
                  "(?, ?, 'topic é', 'operator', '{}', ?, ?, ?, ?, ?, ?, 's')")
        for n, row in enumerate(rows, start=1):
            conn.execute(insert, (n * 7, f"r{n}", *row, None))
        conn.execute(insert, (3, "r-stored", "stored", None, None, "{}", "f", "a1"))
    return isolated_data_dir


def _everything():
    """Every table's rows but the two that must change, and the schema."""
    with db.connection() as conn:
        schema = _schema(conn)
        tables = [n for n, (kind, _, _) in schema.items() if kind == "table"
                  and n not in ("schema_version", "research_runs", "research_candidates")]
        data = {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}"')] for t in tables}
        found = [tuple(r) for r in conn.execute(
            f"SELECT {RUN_COLUMNS} FROM research_runs ORDER BY rowid")]
    return schema, data, found


def test_the_rebuild_loses_no_row_index_or_trigger(store_16, monkeypatch):
    schema, data, before = _everything()
    assert len(before) == 16
    monkeypatch.setattr(migrations, "MIGRATIONS",       # migration 17 alone, whatever follows it
                        [m for m in migrations.MIGRATIONS if m.version <= 17])
    db.init_databases()
    new_schema, new_data, after = _everything()
    assert after == before and new_data == data
    for name, entry in schema.items():
        if name != "research_runs":
            assert new_schema[name] == entry, name
    assert set(new_schema) - set(schema) == {
        "research_candidates", "idx_research_candidates_status",
        "research_candidates_start_proposed", "research_candidates_no_replace",
        "research_candidates_fixed_columns", "research_candidates_one_way",
        "research_candidates_no_delete", "idx_research_runs_candidate",
        "research_runs_candidate_fixed", "research_runs_no_replace",
        "research_runs_no_replace_by_update", "research_runs_no_negative_rowid"}
    # The table itself changed in three places and nowhere else.
    old, new = (" ".join(s["research_runs"][2].split()) for s in (schema, new_schema))
    new = new.replace('CREATE TABLE "research_runs"', "CREATE TABLE research_runs")
    new = new.replace("'conversation_active', ", "")
    new = new.replace("candidate_id TEXT REFERENCES research_candidates(id), ", "")
    new = new.replace(", CHECK ((origin_kind = 'operator') = (candidate_id IS NULL))", "")
    assert new == old
    with db.connection() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT COUNT(*) FROM research_runs WHERE candidate_id IS NOT NULL"
                            ).fetchone()[0] == 0
    assert migrations.current_version() == 17


@pytest.mark.parametrize("fail_at", ["the copy differs", "the end"])
def test_a_failed_migration_17_changes_nothing(store_16, monkeypatch, fail_at):
    before = _everything()
    real_script = migrations._execute_script

    def spoiled(conn, script):
        real_script(conn, script.replace("SELECT rowid, id,", "SELECT rowid + 1, id,")
                    if fail_at == "the copy differs" else script)

    def explode_after(conn):
        migrations._v17_research_queue(conn)
        raise RuntimeError("forced")

    if fail_at == "the end":
        monkeypatch.setattr(migrations, "MIGRATIONS", [
            m if m.version != 17 else migrations.Migration(17, m.name, explode_after)
            for m in migrations.MIGRATIONS])
    monkeypatch.setattr(migrations, "_execute_script", spoiled)
    with pytest.raises(RuntimeError, match="forced|did not copy"):
        db.init_databases()
    assert _everything() == before and migrations.current_version() == 16


def test_no_statement_replaces_a_run(store_16):
    """OR REPLACE fires no DELETE trigger, so these overwrote a run before migration 17."""
    db.init_databases()
    _, _, before = _everything()
    columns = "id, topic, origin_kind, origin, status, started_at"
    stored = ("INSERT OR REPLACE INTO research_runs (id, topic, origin_kind, origin, status, "
              "record, finished_at, artifact_id, started_at) VALUES "
              "('new', 't', 'operator', '{}', 'stored', '{}', 'f', 'a1', 's')")
    for sql in (
        f"INSERT OR REPLACE INTO research_runs ({columns}) "
        "VALUES ('r1', 't', 'operator', '{}', 'running', 's')",
        f"INSERT OR REPLACE INTO research_runs (rowid, {columns}) "
        "VALUES (7, 'new', 't', 'operator', '{}', 'running', 's')",
        f"INSERT OR REPLACE INTO research_runs (rowid, {columns}) "
        "VALUES (-1, 'new', 't', 'operator', '{}', 'running', 's')",
        stored,
        "UPDATE OR REPLACE research_runs SET status = 'stored', artifact_id = 'a1' "
        "WHERE id = 'r2'",
        "UPDATE OR REPLACE research_runs SET rowid = 3, status = 'written', record = '{}', "
        "finished_at = 'f' WHERE id = 'r1'",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="replaced|keeps its rowid|negative"):
            raw(sql)
    assert _everything()[2] == before


# --- The items' own rules, written to directly ------------------------------------------------

@pytest.mark.parametrize("old", STATUSES)
@pytest.mark.parametrize("new", STATUSES)
def test_an_item_moves_only_as_designed(store, old, new):
    candidate_id = in_status(old)
    sql = "UPDATE research_candidates SET status = ? WHERE id = ?"
    if (old, new) in MOVES:
        raw(sql, (new, candidate_id))
        assert item(candidate_id)["status"] == new
    else:
        with pytest.raises(sqlite3.IntegrityError, match="not a move"):
            raw(sql, (new, candidate_id))


@pytest.mark.parametrize("column", ["id", "topic", "proposed_by", "reason", "after_outside_text",
                                    "source_conversation_id", "source_message_id",
                                    "speaker_user_id", "created_at"])
def test_what_was_proposed_never_changes(store, column):
    """Changed beside a legal move, so only the fixed-columns trigger can refuse it."""
    candidate_id = proposed_by_entity()
    with pytest.raises(sqlite3.IntegrityError, match="is fixed"):
        raw(f"UPDATE research_candidates SET status = 'approved', {column} = {column} "
            f"WHERE id = ?", (candidate_id,))


def test_an_item_is_never_deleted_or_replaced_and_starts_proposed(store):
    candidate_id = research_candidates.add("tides")
    with pytest.raises(sqlite3.IntegrityError, match="keeps every item"):
        raw("DELETE FROM research_candidates")
    insert = "INTO research_candidates (id, topic, proposed_by, status, created_at) VALUES "
    with pytest.raises(sqlite3.IntegrityError, match="never replaced"):
        raw(f"INSERT OR REPLACE {insert} (?, 'x', 'operator', 'proposed', 't')", (candidate_id,))
    for status in STATUSES[1:]:
        with pytest.raises(sqlite3.IntegrityError, match="starts as proposed"):
            raw(f"INSERT {insert} ('n', 'x', 'operator', ?, 't')", (status,))
    assert item(candidate_id)["topic"] == "tides"


@pytest.mark.parametrize("overrides", [
    {"topic": ""}, {"topic": "   "}, {"topic": "x" * 301}, {"topic": "a\nb"}, {"topic": "a\rb"},
    {"proposed_by": "jodie"}, {"reason": "  "}, {"after_outside_text": 2},
    # an entity's proposal without one of its facts
    {"source_conversation_id": None}, {"source_message_id": None}, {"speaker_user_id": None},
    {"after_outside_text": None},
    {"source_conversation_id": "missing"}, {"source_message_id": "missing"},
    {"speaker_user_id": "missing"},
    # an item of Lyle's with a reason or a source
    {"proposed_by": "operator"},
])
def test_every_check_refuses_its_bad_value(store, overrides):
    row = {**item(proposed_by_entity()), "id": "new", **overrides}
    with pytest.raises(sqlite3.IntegrityError):
        raw(f"INSERT INTO research_candidates ({', '.join(row)}) "
            f"VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


@pytest.mark.parametrize("fact", ["reason", "source_conversation_id", "source_message_id",
                                  "speaker_user_id", "after_outside_text"])
def test_an_item_of_lyles_carries_none_of_the_entitys_facts(store, fact):
    value = item(proposed_by_entity())[fact]
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        raw(f"INSERT INTO research_candidates (id, topic, proposed_by, status, created_at, {fact})"
            f" VALUES ('n', 'x', 'operator', 'proposed', 't', ?)", (value,))


def test_a_runs_item_is_fixed(store):
    research_runs.begin("r1", TOPIC, {"kind": "operator", "started_by": "operator"}, "s")
    with pytest.raises(sqlite3.IntegrityError, match="queue item is fixed"):
        raw("UPDATE research_runs SET candidate_id = NULL WHERE id = 'r1'")


# --- Lyle's decisions -------------------------------------------------------------------------

def test_an_item_of_lyles_waits_for_approval(world, capsys):  # noqa: F811
    code, out, _ = run_cli(capsys, "queue", "add", "tide pools")
    short = re.match(r"queue item (\w{8}): tide pools\n", out)[1]
    assert code == 0 and "It is proposed, not approved." in out and log() == []
    code, _, err = run_cli(capsys, "run", "--item", short)
    assert code == 1 and "is proposed; only an approved item is run. Nothing was run." in err
    code, out, _ = run_cli(capsys, "queue", "approve", short)
    assert code == 0 and out.startswith(f"approved {short}: tide pools\n")
    [(subject, decision, by, detail)] = log()
    assert subject.startswith(short) and (decision, by) == ("approved", "operator")
    assert detail == {"from": "proposed"}
    assert world.model.calls == [] and runs() == []


def test_a_bad_topic_is_not_added(store, capsys):
    for topic in ("two\nlines", "  ", "x" * 301):
        assert run_cli(capsys, "queue", "add", topic)[0] == 2
    assert run_cli(capsys, "queue", "list", "--all")[1] == "No research items.\n"


def test_a_rejection_is_logged_and_final(store, capsys):
    candidate_id = approved("tides")
    code, out, _ = run_cli(capsys, "queue", "reject", candidate_id, "--reason", "not now")
    assert code == 0 and "This is final." in out and item(candidate_id)["status"] == "rejected"
    assert log()[-1] == (candidate_id, "rejected", "operator",
                         {"from": "approved", "reason": "not now"})
    for action in ("approve", "reject"):
        code, _, err = run_cli(capsys, "queue", action, candidate_id)
        assert code == 1 and "is already rejected. Nothing changed." in err
    assert len(log()) == 2


@pytest.mark.parametrize("decide", ["approve", "reject"])
def test_a_decision_that_cannot_be_logged_does_not_happen(store, monkeypatch, decide):
    candidate_id = research_candidates.add("tides")

    def broken(*_a, **_k):
        raise RuntimeError("no log")
    monkeypatch.setattr(db, "record_approval", broken)
    with pytest.raises(RuntimeError):
        getattr(research_candidates, decide)(candidate_id)
    assert item(candidate_id)["status"] == "proposed" and log() == []


def test_an_approval_missing_from_the_log_is_not_run(world, capsys):  # noqa: F811
    candidate_id = in_status("approved")
    code, _, err = run_cli(capsys, "run", "--item", candidate_id)
    assert code == 1 and "no approval is in the log" in err
    assert item(candidate_id)["status"] == "approved" and runs() == []


def test_an_id_must_name_one_item(store):
    first, second = research_candidates.add("a"), research_candidates.add("b")
    with db.connection() as conn:
        for prefix in ("", "zz", "%", "_"):
            with pytest.raises(CandidateError):
                research_candidates.by_prefix(conn, prefix)
        assert research_candidates.by_prefix(conn, second)["id"] == second
    raw("INSERT INTO research_candidates (id, topic, proposed_by, status, created_at) "
        "VALUES (?, 'c', 'operator', 'proposed', 't')", (first[:8] + "x",))
    with pytest.raises(CandidateError, match="matches 2 items"):
        research_candidates.approve(first[:8])


def test_decisions_work_beside_a_server_and_a_run_does_not(world, capsys):  # noqa: F811
    with store_lock.hold_for_server():
        candidate_id = approved()
        assert run_cli(capsys, "queue", "add", "another")[0] == 0
        assert run_cli(capsys, "queue", "list")[0] == 0
        code, _, err = run_cli(capsys, "run", "--item", candidate_id)
        assert code == 1 and cli.SERVER_LINE in err
    assert item(candidate_id)["status"] == "approved" and runs() == []


@pytest.mark.parametrize("argv", [("queue", "add", "x"), ("queue", "approve", "x"),
                                  ("queue", "reject", "x"), ("queue", "list"),
                                  ("run", "--item", "x")])
def test_a_missing_or_older_store_is_refused_and_left_alone(isolated_data_dir, capsys,
                                                            monkeypatch, argv):
    assert run_cli(capsys, *argv)[0] == 2 and not db.working_path().exists()
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 16])
    db.init_databases()
    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    code, _, err = run_cli(capsys, *argv)
    assert code == 2 and "never migrates" in err and migrations.current_version() == 16


# --- Running an item --------------------------------------------------------------------------

def test_an_approved_item_is_run_once_and_is_done_with_its_note(world, capsys):  # noqa: F811
    candidate_id = approved()
    code, out, err = run_cli(capsys, "run", "--item", candidate_id[:8])
    assert code == 0, err
    assert f"queue item: {candidate_id}\ntopic: {TOPIC}\n" in out
    [row], [note] = runs(), artifacts()
    assert (row["status"], row["candidate_id"], row["origin_kind"]) == ("stored", candidate_id,
                                                                       "queue_item")
    with db.connection() as conn:
        approved_at = research_candidates.approval(conn, candidate_id)["created_at"]
    origin = {"kind": "queue_item", "started_by": "operator", "candidate_id": candidate_id,
              "approved_by": "operator", "approved_at": approved_at}
    assert json.loads(row["origin"]) == json.loads(row["record"])["origin"] == origin
    assert json.loads(note["extraction_note"])["origin"] == origin
    assert item(candidate_id)["status"] == "done"
    code, _, err = run_cli(capsys, "run", "--item", candidate_id)
    assert code == 1 and "is done; only an approved item is run" in err and len(runs()) == 1


def _calls(world):  # noqa: F811
    return [(purpose, [dict(m) for m in messages]) for purpose, messages, _ in world.model.calls]


def test_the_model_sees_exactly_what_a_typed_topic_gives_it(world, capsys):  # noqa: F811
    assert run_cli(capsys, "run", TOPIC)[0] == 0
    typed = _calls(world)
    world.model.calls.clear()
    candidate_id = proposed_by_entity(reason="REASON-WORDS")
    research_candidates.approve(candidate_id)
    assert run_cli(capsys, "run", "--item", candidate_id)[0] == 0
    assert _calls(world) == typed and typed
    for text in ("REASON-WORDS", "Jodie", "PRIVATE-MESSAGE-TEXT"):
        assert text not in json.dumps(typed)


def test_a_second_start_gets_nothing(world):  # noqa: F811
    candidate_id = approved()
    topic, origin = executor.queue_item(candidate_id)
    executor.run(topic, origin=origin)
    calls = len(world.model.calls)
    with pytest.raises(CandidateError, match="no run was started"):
        executor.run(topic, origin=origin)
    assert len(runs()) == 1 and len(world.model.calls) == calls


def test_an_approval_withdrawn_at_the_last_moment_is_a_plain_refusal(world, capsys,  # noqa: F811
                                                                     monkeypatch):
    candidate_id = approved()
    real = executor.queue_item

    def then_rejected(prefix):
        found = real(prefix)
        research_candidates.reject(prefix)
        return found
    monkeypatch.setattr(executor, "queue_item", then_rejected)
    code, _, err = run_cli(capsys, "run", "--item", candidate_id)
    assert code == 1 and "no run was started. Nothing was run." in err
    assert "stopped" not in err and runs() == [] and world.model.calls == []


def test_an_item_is_not_run_under_another_topic(world):  # noqa: F811
    candidate_id = approved()
    _, origin = executor.queue_item(candidate_id)
    with pytest.raises(CandidateError):
        executor.run("something else", origin=origin)
    assert runs() == [] and item(candidate_id)["status"] == "approved"


def test_a_run_row_that_cannot_be_written_leaves_the_item_approved(store):
    candidate_id = approved()
    _, origin = executor.queue_item(candidate_id)
    research_runs.begin("r1", TOPIC, {"kind": "operator", "started_by": "operator"}, "s")
    with pytest.raises(sqlite3.IntegrityError):
        research_runs.begin("r1", TOPIC, origin.to_json(), "s")
    assert item(candidate_id)["status"] == "approved"


@pytest.mark.parametrize("reason", research_runs.STOP_REASONS)
def test_any_run_with_no_note_fails_its_item(store, reason):
    candidate_id = approved()
    _, origin = executor.queue_item(candidate_id)
    research_runs.begin("r1", TOPIC, origin.to_json(), "s")
    assert item(candidate_id)["status"] == "running"
    research_runs.finish("r1", "failed" if reason == "unexpected" else "stopped", {},
                         stop_reason=reason)
    assert item(candidate_id)["status"] == "failed"


def test_a_stopped_run_uses_up_the_approval_and_a_new_one_runs_it_again(world, capsys):  # noqa: F811
    candidate_id = approved()
    world.web.payload = {"results": [], "unresponsive_engines": []}
    code, _, err = run_cli(capsys, "run", "--item", candidate_id)
    short = candidate_id[:8]
    assert code == 1 and "stopped: nothing_found" in err
    assert f"queue item {short} is now failed. To run it again, approve it again:" in err
    code, _, err = run_cli(capsys, "run", "--item", candidate_id)
    assert code == 1 and "is failed; only an approved item is run" in err and len(runs()) == 1
    world.web.payload = Web().payload
    assert run_cli(capsys, "queue", "approve", short)[0] == 0
    assert log()[-1][3] == {"from": "failed"}
    assert run_cli(capsys, "run", "--item", short)[0] == 0
    assert [r["status"] for r in runs()] == ["stopped", "stored"]
    assert {r["candidate_id"] for r in runs()} == {candidate_id}


@pytest.mark.parametrize("error, code", [(KeyboardInterrupt, 130), (RuntimeError, 1)])
def test_an_interrupt_or_an_error_fails_the_item(world, capsys, error, code):  # noqa: F811
    candidate_id = approved()

    def boom():
        raise error
    world.model.on_write = boom
    assert run_cli(capsys, "run", "--item", candidate_id)[0] == code
    assert item(candidate_id)["status"] == "failed" and runs()[0]["status"] == "failed"


def test_a_note_that_cannot_be_stored_fails_the_item_and_is_printed(world, capsys,  # noqa: F811
                                                                    monkeypatch):
    candidate_id = approved()

    def full(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(research_note, "store_bytes", full)
    code, out, err = run_cli(capsys, "run", "--item", candidate_id)
    assert code == 1 and NOTE in out and "OSError: disk full" in err
    assert item(candidate_id)["status"] == "failed" and not artifacts()


def test_the_note_its_run_and_its_item_are_one_transaction(world, monkeypatch):  # noqa: F811
    candidate_id = approved()
    topic, origin = executor.queue_item(candidate_id)
    result = executor.run(topic, origin=origin)
    assert item(candidate_id)["status"] == "running"
    monkeypatch.setattr(research_candidates, "settle", lambda *_a: False)
    with pytest.raises(research_runs.RunRowError):
        executor.store(result)
    assert not artifacts() and runs()[0]["status"] == "written"


def test_run_takes_a_topic_or_an_item_and_dry_run_only_a_topic(store):
    for argv in (["run"], ["run", "t", "--item", "x"], ["run", "--item", "x", "--dry-run"]):
        with pytest.raises(SystemExit):
            cli.main(argv)


# --- A run that was killed --------------------------------------------------------------------

def _killed():
    candidate_id = approved()
    _, origin = executor.queue_item(candidate_id)
    research_runs.begin("dead", TOPIC, origin.to_json(), "2026-12-24T02:00:00+00:00")
    return candidate_id


def test_a_killed_runs_item_is_recovered_only_when_no_run_can_be_alive(world, capsys):  # noqa: F811
    candidate_id = _killed()
    with store_lock.hold_for_server():
        code, _, err = run_cli(capsys, "queue", "approve", candidate_id)
        assert code == 1 and "is running. If its run was killed, stop the server" in err
    assert item(candidate_id)["status"] == "running" and len(log()) == 1
    code, _, err = run_cli(capsys, "queue", "reject", candidate_id)
    assert code == 1 and "is running" in err
    code, out, _ = run_cli(capsys, "queue", "approve", candidate_id)
    assert code == 0 and "Its last run never finished." in out
    assert log()[-1][3] == {"from": "running", "unfinished_run": "dead"}
    assert run_cli(capsys, "run", "--item", candidate_id)[0] == 0
    assert [r["status"] for r in runs()] == ["running", "stored"]


def test_approve_alone_never_recovers(store):
    with pytest.raises(research_candidates.StillRunning):
        research_candidates.approve(_killed())


# --- The header, the report and the list ------------------------------------------------------

@pytest.mark.parametrize("how, reason, lines", [
    ("self_flag", "it came up\nTopic: forged", [
        "Proposed by the entity during a conversation with Jodie on Wednesday 23 December 2026.",
        "Why, in the entity's words when it proposed this: it came up Topic: forged"]),
    ("mining", None, [
        "Proposed by the nightly look through recent conversations on Wednesday 23 December 2026.",
        "The entity gave no reason when it proposed this."]),
])
def test_an_entitys_proposal_gets_s11_and_s12(world, capsys, how, reason, lines):  # noqa: F811
    candidate_id = proposed_by_entity(how, reason)
    research_candidates.approve(candidate_id)
    assert run_cli(capsys, "run", "--item", candidate_id)[0] == 0
    header = artifacts()[0]["extracted_text"].split("\n\n")[0].split("\n")
    assert header[0].startswith("Research note · started by Lyle · ")
    assert header[1:3] == [f"Topic: {TOPIC}", research_note.HEADER_SOURCE]
    assert header[3:] == lines


def test_an_item_of_lyles_gets_s7_alone(world, capsys):  # noqa: F811
    assert run_cli(capsys, "run", "--item", approved())[0] == 0
    header = artifacts()[0]["extracted_text"].split("\n\n")[0].split("\n")
    assert len(header) == 3


def test_a_header_that_cannot_be_written_is_refused_before_the_run(world, capsys):  # noqa: F811
    candidate_id = proposed_by_entity(topic="\x07\x07")
    research_candidates.approve(candidate_id)
    code, _, err = run_cli(capsys, "run", "--item", candidate_id)
    assert code == 1 and "cannot be run" in err
    assert runs() == [] and item(candidate_id)["status"] == "approved"


def test_show_and_the_report_say_why_and_who_approved_it(world, capsys):  # noqa: F811
    candidate_id = proposed_by_entity(reason="it came up\x1b[31m twice")
    research_candidates.approve(candidate_id)
    assert run_cli(capsys, "run", "--item", candidate_id)[0] == 0
    row, found = runs()[0], item(candidate_id)
    night = report.night_of(row["started_at"], report.ZoneInfo("America/New_York")).isoformat()
    for argv in (("show", row["id"]), ("report", night)):
        out = run_cli(capsys, *argv)[1]
        assert "origin: queue_item (started by operator)" in out
        assert "proposed by the entity in a conversation with Jodie on Wednesday 23 December " \
               "2026" in out
        assert f"(conversation {found['source_conversation_id']}, message " \
               f"{found['source_message_id']})" in out
        assert "In the entity's words, when it proposed this: it came up [31m twice\n" in out
        assert "approved by operator on " in out
        assert "PRIVATE-MESSAGE-TEXT" not in out and "\x1b" not in out


def test_the_list_shows_open_items_and_changes_nothing(world, capsys):  # noqa: F811
    assert run_cli(capsys, "queue", "list")[1] == "No open research items.\n"
    mine = research_candidates.add("tides")
    theirs = proposed_by_entity("mining", None, outside=1, topic="estuaries")
    rejected = in_status("rejected", "closed topic")
    cut_off = _killed()
    before = working_digest()
    code, out, _ = run_cli(capsys, "queue", "list")
    assert code == 0 and working_digest() == before
    assert f"{mine[:8]}  proposed  tides\n    proposed by Lyle (queue add) on " in out
    assert f"{theirs[:8]}  proposed  estuaries\n    proposed by the look through recent " \
           "conversations on Wednesday 23 December 2026, from a conversation with Jodie\n" in out
    assert "    The entity gave no reason.\n    outside text was read first: yes\n" in out
    assert f"{cut_off[:8]}  running  " in out and "    last run: dead, running\n" in out
    assert f"queue approve {cut_off[:8]} recovers it" in out
    assert "closed topic" not in out and "PRIVATE-MESSAGE-TEXT" not in out
    assert f"{rejected[:8]}  rejected  closed topic" in run_cli(capsys, "queue", "list",
                                                               "--all")[1]


def test_conversation_active_has_its_words_and_nothing_writes_it_yet(store):
    research_runs.begin("r1", TOPIC, {"kind": "operator", "started_by": "operator"},
                        "2026-12-24T02:00:00+00:00")
    record = {"bounds": {"values": {"max_queries": 3, "max_fetches": 4, "max_model_calls": 4,
                                    "wall_clock_seconds": 900.0}, "used": {}, "stopped_by": None}}
    research_runs.finish("r1", "stopped", record, stop_reason="conversation_active",
                         finished_at="2026-12-24T02:01:00+00:00")
    assert "stopped: conversation_active (a conversation was active)" in report.render_report(
        date(2026, 12, 23))
    users = [p.name for folder in ("program", "scripts") for p in (REPO / folder).rglob("*.py")
             if "conversation_active" in p.read_text(encoding="utf-8")]
    assert sorted(users) == ["migrations.py", "report.py", "research.py", "research_runs.py"]


def test_only_the_queue_and_the_run_rows_reach_the_table():
    """No chat tool, route or turn code touches the queue (pieces 7 and 8 will change this)."""
    users = {str(p.relative_to(REPO)) for folder in ("program", "scripts")
             for p in (REPO / folder).rglob("*.py")
             if "research_candidates" in p.read_text(encoding="utf-8")}
    assert users == {"program/memory/migrations.py", "program/memory/research_candidates.py",
                     "program/memory/research_runs.py", "program/research/executor.py",
                     "program/research/report.py", "scripts/research.py"}
