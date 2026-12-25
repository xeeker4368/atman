"""Migration 16, ``research_runs``, and its row module. Research piece 2.

The SQL was approved as written (2026-12-21). These tests hold each CHECK, index and trigger to
what it says: a row from the start, one outcome, stored at most once, never deleted.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from program.memory import db, migrations, research_candidates, research_runs

ORIGIN = {"kind": "operator", "started_by": "operator"}
RECORD = {"run_id": "r", "searches": []}


@pytest.fixture
def store(isolated_data_dir):
    db.init_databases()
    return isolated_data_dir


@pytest.fixture
def entity_artifact(store):
    """An artifacts row to link to (the entity's row is created by for_entity)."""
    from program.attribution import AttributionContext

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO artifacts (id, user_id, filename, content_type, size_bytes, sha256, "
            "storage_path, artifact_type, extraction_status, created_at) "
            "VALUES ('a1', ?, 'f.md', 'text/markdown', 1, 'x', 'p', 'research_note', "
            "'extracted', '2026-12-21T00:00:00+00:00')",
            (AttributionContext.for_entity().user_id,),
        )
    return "a1"


def _begin(run_id="r1", topic="espresso"):
    research_runs.begin(run_id, topic, ORIGIN, "2026-12-21T10:00:00+00:00")


def _row(run_id="r1"):
    return research_runs.get(run_id)


def _raw(sql, params=()):
    with db.transaction() as conn:
        return conn.execute(sql, params)


def test_migration_16_is_recorded_and_the_table_exists(store):
    assert migrations.current_version() >= 16
    with db.connection() as conn:
        names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {"research_runs", "idx_research_runs_started", "idx_research_runs_artifact",
            "research_runs_fixed_columns", "research_runs_one_way",
            "research_runs_no_delete"} <= names


def test_a_run_begins_running_with_no_outcome(store):
    _begin()
    row = _row()
    assert (row["status"], row["record"], row["finished_at"], row["stop_reason"],
            row["artifact_id"]) == ("running", None, None, None, None)
    assert json.loads(row["origin"]) == ORIGIN and row["origin_kind"] == "operator"


@pytest.mark.parametrize("status,reason", [("written", None), ("stopped", "nothing_found"),
                                           ("failed", "unexpected")])
def test_a_run_finishes_once(store, status, reason):
    _begin()
    research_runs.finish("r1", status, RECORD, stop_reason=reason)
    row = _row()
    assert row["status"] == status and row["stop_reason"] == reason
    assert json.loads(row["record"]) == RECORD and row["finished_at"]
    with pytest.raises(research_runs.RunRowError):
        research_runs.finish("r1", "stopped", RECORD, stop_reason="wall_clock")


def test_a_written_run_is_stored_once_and_only_a_written_one(store, entity_artifact):
    _begin()
    research_runs.finish("r1", "written", RECORD)
    with db.transaction() as conn:
        research_runs.link_artifact(conn, "r1", entity_artifact)
    assert (_row()["status"], _row()["artifact_id"]) == ("stored", entity_artifact)
    with pytest.raises(research_runs.RunRowError), db.transaction() as conn:
        research_runs.link_artifact(conn, "r1", entity_artifact)
    _begin("r2")
    research_runs.finish("r2", "stopped", RECORD, stop_reason="nothing_found")
    with pytest.raises(research_runs.RunRowError), db.transaction() as conn:
        research_runs.link_artifact(conn, "r2", entity_artifact)


# --- The triggers, written to directly (not through the module) ------------------------------

@pytest.mark.parametrize("column,value", [("id", "other"), ("topic", "changed"),
                                          ("origin_kind", "scheduler"),
                                          ("origin", '{"kind": "scheduler"}'),
                                          ("started_at", "2027-01-01T00:00:00+00:00")])
def test_topic_origin_and_start_are_fixed(store, column, value):
    """Changed alongside a legal outcome, so only the fixed-columns trigger can refuse it."""
    _begin()
    with pytest.raises(sqlite3.IntegrityError, match="are fixed"):
        _raw(f"UPDATE research_runs SET status = 'written', record = '{{}}', finished_at = 'f', "
             f"{column} = ? WHERE id = 'r1'", (value,))
    research_runs.finish("r1", "written", RECORD)   # the legal outcome alone still works


@pytest.mark.parametrize("sql", [
    # back to running
    "UPDATE research_runs SET status = 'running', record = NULL, finished_at = NULL",
    # a second outcome
    "UPDATE research_runs SET status = 'failed', stop_reason = 'unexpected'",
    # the record rewritten
    "UPDATE research_runs SET record = '{}'",
])
def test_a_finished_run_cannot_change_its_outcome(store, sql):
    _begin()
    research_runs.finish("r1", "stopped", RECORD, stop_reason="nothing_found")
    with pytest.raises(sqlite3.IntegrityError):
        _raw(sql + " WHERE id = 'r1'")


@pytest.mark.parametrize("sql", [
    "UPDATE research_runs SET status = 'stored', artifact_id = 'a1', record = '{}'",
    "UPDATE research_runs SET status = 'stored', artifact_id = 'a1', bound_hit = 'max_queries'",
    "UPDATE research_runs SET status = 'stored', artifact_id = 'a1', "
    "finished_at = '2027-01-01T00:00:00+00:00'",
])
def test_storing_changes_nothing_but_the_status_and_the_artifact(store, entity_artifact, sql):
    _begin()
    research_runs.finish("r1", "written", RECORD)
    with pytest.raises(sqlite3.IntegrityError, match="stored at most once"):
        _raw(sql + " WHERE id = 'r1'")


def test_a_stored_run_cannot_move_again(store, entity_artifact):
    _begin()
    research_runs.finish("r1", "written", RECORD)
    with db.transaction() as conn:
        research_runs.link_artifact(conn, "r1", entity_artifact)
    for sql in ("UPDATE research_runs SET status = 'written', artifact_id = NULL",
                "UPDATE research_runs SET artifact_id = NULL"):
        with pytest.raises(sqlite3.IntegrityError):
            _raw(sql + " WHERE id = 'r1'")


def test_running_cannot_jump_to_stored(store, entity_artifact):
    _begin()
    with pytest.raises(sqlite3.IntegrityError):
        _raw("UPDATE research_runs SET status = 'stored', artifact_id = 'a1', record = '{}', "
             "finished_at = 'x' WHERE id = 'r1'")


@pytest.mark.parametrize("status", ["running", "stopped"])
def test_no_run_is_ever_deleted(store, status):
    _begin()
    if status == "stopped":
        research_runs.finish("r1", "stopped", RECORD, stop_reason="nothing_found")
    with pytest.raises(sqlite3.IntegrityError, match="keeps every run"):
        _raw("DELETE FROM research_runs WHERE id = 'r1'")


# --- The CHECKs ------------------------------------------------------------------------------

def _insert(**overrides):
    row = {"id": "c1", "topic": "t", "origin_kind": "operator", "origin": json.dumps(ORIGIN),
           "status": "running", "stop_reason": None, "bound_hit": None, "record": None,
           "artifact_id": None, "started_at": "s", "finished_at": None}
    row.update(overrides)
    cols = ", ".join(row)
    _raw(f"INSERT INTO research_runs ({cols}) VALUES ({', '.join('?' * len(row))})",
         tuple(row.values()))


@pytest.mark.parametrize("overrides", [
    {"topic": ""},
    {"topic": "x" * 301},
    {"origin_kind": "jodie"},
    {"origin": "not json"},
    {"status": "done"},
    {"status": "stopped", "stop_reason": "bored", "record": "{}", "finished_at": "f"},
    {"bound_hit": "max_patience"},
    {"record": "not json"},
    # running with an outcome's fields
    {"finished_at": "f"},
    {"record": "{}"},
    # a finished run without them
    {"status": "written", "record": "{}"},
    {"status": "written", "finished_at": "f"},
    # stopped or failed without a reason; written with one
    {"status": "stopped", "record": "{}", "finished_at": "f"},
    {"status": "failed", "record": "{}", "finished_at": "f"},
    {"status": "written", "record": "{}", "finished_at": "f", "stop_reason": "nothing_found"},
    # stored without an artifact; an artifact without stored
    {"status": "stored", "record": "{}", "finished_at": "f"},
    {"status": "written", "record": "{}", "finished_at": "f", "artifact_id": "a1"},
    # an item without its origin kind; an origin kind without its item; no such item
    {"candidate_id": "missing"},
    {"origin_kind": "queue_item"},
    {"origin_kind": "scheduler"},
    {"origin_kind": "queue_item", "candidate_id": "missing"},
])
def test_every_check_refuses_its_bad_value(store, entity_artifact, overrides):
    with pytest.raises(sqlite3.IntegrityError):
        _insert(**overrides)


def test_the_check_lists_match_the_module(store):
    for reason in research_runs.STOP_REASONS:
        _insert(id=f"s-{reason}", status="stopped", stop_reason=reason, record="{}",
                finished_at="f")
    for bound in research_runs.BOUNDS_HIT:
        _insert(id=f"b-{bound}", bound_hit=bound)
    item = research_candidates.add("t")
    for kind in ("operator", "queue_item", "scheduler"):
        _insert(id=f"k-{kind}", origin_kind=kind,
                candidate_id=None if kind == "operator" else item)


def test_one_artifact_belongs_to_one_run(store, entity_artifact):
    for rid in ("r1", "r2"):
        _begin(rid)
        research_runs.finish(rid, "written", RECORD)
    with db.transaction() as conn:
        research_runs.link_artifact(conn, "r1", entity_artifact)
    with pytest.raises(sqlite3.IntegrityError), db.transaction() as conn:
        research_runs.link_artifact(conn, "r2", entity_artifact)


def test_a_failed_migration_16_leaves_no_table_and_no_version(isolated_data_dir, monkeypatch):
    """The migration runs inside the runner's transaction (``_execute_script``)."""
    real = migrations._v16_research_runs

    def explode_after(conn):
        real(conn)
        raise RuntimeError("forced failure after the table was created")

    patched = [m if m.version != 16 else migrations.Migration(16, m.name, explode_after)
               for m in migrations.MIGRATIONS]
    monkeypatch.setattr(migrations, "MIGRATIONS", patched)
    with pytest.raises(RuntimeError, match="forced failure"):
        db.init_databases()
    with db.connection() as conn:
        names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master")}
        versions = {r["version"] for r in conn.execute("SELECT version FROM schema_version")}
    assert "research_runs" not in names and 16 not in versions
