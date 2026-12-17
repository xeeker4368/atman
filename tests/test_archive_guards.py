"""archive.db is append-only in its schema, not only by convention (decision #51, B22).

Every statement that would change or remove an archive row is refused by a trigger stored in
``archive.db`` itself, so it is refused through every route to the file: the production
connection (working.db with the archive attached), a plain connection to ``archive.db``, and any
other connection that attaches it. The two legitimate writes, ``save_message`` and
``create_user``, are plain INSERTs of new ids and still work. ``init_databases()`` gives an
existing archive the guards and refuses to start when they differ from ``archive.sql``.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager

import pytest

from program import config
from program.memory import db
from program.ops import backup


@pytest.fixture
def store(isolated_data_dir):
    config.reload()
    db.init_databases()
    uid = db.create_user("Lyle", role="admin")
    cid = db.start_conversation(uid)
    mid = db.save_message(cid, uid, "user", "the original words")
    return {"user": uid, "conversation": cid, "message": mid}


# --- the three routes to the file ---------------------------------------------------------


@contextmanager
def _production(_store):
    """``db.transaction()``: working.db with the archive attached, as every write uses."""
    with db.transaction() as conn:
        yield conn, "archive."


@contextmanager
def _direct(_store):
    """A plain connection to archive.db, as an operator with the sqlite3 shell would have."""
    conn = sqlite3.connect(str(db.archive_path()))
    try:
        yield conn, ""
        conn.commit()
    finally:
        conn.close()


@contextmanager
def _attached_elsewhere(_store):
    """Another database that attaches archive.db, as a script might."""
    other = db.archive_path().parent / "elsewhere.db"
    conn = sqlite3.connect(str(other))
    try:
        conn.execute("ATTACH DATABASE ? AS archive", (str(db.archive_path()),))
        yield conn, "archive."
        conn.commit()
    finally:
        conn.close()


ROUTES = {"production": _production, "direct": _direct, "attached": _attached_elsewhere}


def _statements(store):
    m, u = store["message"], store["user"]
    return {
        "update message": ("UPDATE {p}messages SET content = 'rewritten' WHERE id = ?", (m,)),
        "delete message": ("DELETE FROM {p}messages WHERE id = ?", (m,)),
        "insert or replace message": (
            "INSERT OR REPLACE INTO {p}messages (id, conversation_id, user_id, role, content, "
            "timestamp) VALUES (?, 'c', 'u', 'user', 'replaced', 't')", (m,)),
        "replace into message": (
            "REPLACE INTO {p}messages (id, conversation_id, user_id, role, content, timestamp) "
            "VALUES (?, 'c', 'u', 'user', 'replaced', 't')", (m,)),
        "replace message by rowid": (
            "INSERT OR REPLACE INTO {p}messages (rowid, id, conversation_id, user_id, role, "
            "content, timestamp) VALUES (1, 'fresh-id', 'c', 'u', 'user', 'replaced', 't')", ()),
        "negative rowid message": (
            "INSERT INTO {p}messages (rowid, id, conversation_id, user_id, role, content, "
            "timestamp) VALUES (-1, 'neg-id', 'c', 'u', 'user', 'x', 't')", ()),
        "update user": ("UPDATE {p}users SET name = 'Someone else' WHERE id = ?", (u,)),
        "delete user": ("DELETE FROM {p}users WHERE id = ?", (u,)),
        "replace into user": (
            "REPLACE INTO {p}users (id, name, created_at) VALUES (?, 'Someone else', 't')", (u,)),
        "replace user by rowid": (
            "INSERT OR REPLACE INTO {p}users (rowid, id, name, created_at) "
            "VALUES (1, 'fresh-user', 'Someone else', 't')", ()),
        "negative rowid user": (
            "INSERT INTO {p}users (rowid, id, name, created_at) VALUES (-1, 'neg', 'x', 't')", ()),
    }


def _snapshot():
    conn = sqlite3.connect(f"file:{db.archive_path()}?mode=ro", uri=True)
    try:
        return (conn.execute("SELECT * FROM messages ORDER BY rowid").fetchall(),
                conn.execute("SELECT * FROM users ORDER BY rowid").fetchall())
    finally:
        conn.close()


STATEMENT_NAMES = list(_statements({"message": "m", "user": "u"}))


@pytest.mark.parametrize("route", list(ROUTES))
@pytest.mark.parametrize("name", STATEMENT_NAMES)
def test_every_change_to_an_archive_row_is_refused_on_every_route(store, route, name):
    sql, params = _statements(store)[name]
    before = _snapshot()
    with pytest.raises(sqlite3.DatabaseError, match="archive.db is append-only"):
        with ROUTES[route](store) as (conn, prefix):
            conn.execute(sql.format(p=prefix), params)
    assert _snapshot() == before


def test_a_refused_statement_leaves_the_working_copy_untouched_too(store):
    """The dual write's other half: a refused archive change rolls back the whole transaction."""
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with db.transaction() as conn:
            conn.execute("UPDATE messages SET content = 'working edit' WHERE id = ?",
                         (store["message"],))
            conn.execute("DELETE FROM archive.messages WHERE id = ?", (store["message"],))
    with db.connection() as conn:
        assert conn.execute("SELECT content FROM messages WHERE id = ?",
                            (store["message"],)).fetchone()[0] == "the original words"


# --- the two legitimate writes -----------------------------------------------------------


def test_save_message_still_writes_both_stores(store):
    mid = db.save_message(store["conversation"], store["user"], "assistant", "a reply",
                          tool_trace='[{"tool": "x"}]')
    row = db.get_archive_message(mid)
    assert row["content"] == "a reply" and row["tool_trace"] == '[{"tool": "x"}]'
    assert db.count_messages() == (2, 2)


def test_create_user_still_writes_both_stores(store):
    uid = db.create_user("Jodie")
    with db.connection() as conn:
        assert conn.execute("SELECT name FROM archive.users WHERE id = ?",
                            (uid,)).fetchone()[0] == "Jodie"
        assert conn.execute("SELECT name FROM users WHERE id = ?", (uid,)).fetchone()[0] == "Jodie"


def test_a_new_id_already_in_working_is_not_mistaken_for_an_archive_row(store):
    """The guard's unqualified ``messages`` resolves to the archive's own table, not working's."""
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO messages (id, conversation_id, user_id, role, content, timestamp) "
            "VALUES ('only-working', ?, ?, 'user', 'w', 't')",
            (store["conversation"], store["user"]))
        conn.execute(
            "INSERT INTO archive.messages (id, conversation_id, user_id, role, content, "
            "timestamp) VALUES ('only-working', ?, ?, 'user', 'w', 't')",
            (store["conversation"], store["user"]))
    assert db.get_archive_message("only-working") is not None


def test_working_messages_still_take_the_gate_verdict(store):
    """The guards are on the archive only; working.db's verdict columns are written by UPDATE."""
    db.set_message_integrity_check(store["message"], '{"status": "clean"}')
    with db.connection() as conn:
        assert conn.execute("SELECT integrity_check FROM messages WHERE id = ?",
                            (store["message"],)).fetchone()[0] == '{"status": "clean"}'


# --- the startup check -------------------------------------------------------------------


def _archive_triggers():
    conn = sqlite3.connect(str(db.archive_path()))
    try:
        return {n for (n,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    finally:
        conn.close()


def test_the_file_defines_update_delete_and_replace_guards_on_both_tables():
    names = set(db.expected_archive_guards())
    for table in ("messages", "users"):
        for kind in ("no_update", "no_delete", "no_replace", "no_negative_rowid"):
            assert f"archive_{table}_{kind}" in names


def test_an_archive_made_before_the_guards_gets_them_at_startup(isolated_data_dir):
    """The archive.sql of before decision #51: the same two tables, no trigger."""
    config.reload()
    config.data_dir().mkdir(parents=True, exist_ok=True)
    tables_only = db._read_schema("archive.sql").split("-- Guards:")[0]
    assert "CREATE TRIGGER" not in tables_only
    conn = sqlite3.connect(str(db.archive_path()))
    conn.executescript(tables_only)
    conn.execute("INSERT INTO users (id, name, created_at) VALUES ('old', 'Old', 't')")
    conn.commit()
    conn.close()
    assert _archive_triggers() == set()

    db.init_databases()

    assert _archive_triggers() == set(db.expected_archive_guards())
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        with db.transaction() as c:
            c.execute("DELETE FROM archive.users WHERE id = 'old'")


def _replace_trigger(name: str, sql: str) -> None:
    conn = sqlite3.connect(str(db.archive_path()))
    try:
        conn.execute(f"DROP TRIGGER {name}")
        conn.execute(sql)
        conn.commit()
    finally:
        conn.close()


def test_startup_refuses_a_guard_that_differs_from_the_file(store):
    _replace_trigger(
        "archive_messages_no_delete",
        "CREATE TRIGGER archive_messages_no_delete BEFORE DELETE ON messages "
        "WHEN 0 BEGIN SELECT RAISE(ABORT, 'archive.db is append-only'); END")
    with pytest.raises(db.ArchiveGuardError, match="different from archive.sql: "
                                                   "archive_messages_no_delete"):
        db.init_databases()


def test_startup_refuses_a_trigger_the_file_does_not_define(store):
    conn = sqlite3.connect(str(db.archive_path()))
    conn.execute("CREATE TRIGGER someone_elses AFTER INSERT ON users BEGIN SELECT 1; END")
    conn.commit()
    conn.close()
    with pytest.raises(db.ArchiveGuardError, match="not defined by archive.sql: someone_elses"):
        db.init_databases()


def test_a_dropped_guard_is_put_back_at_startup(store):
    """A guard that is simply missing is reinstalled by IF NOT EXISTS, then verified."""
    conn = sqlite3.connect(str(db.archive_path()))
    conn.execute("DROP TRIGGER archive_users_no_update")
    conn.commit()
    conn.close()
    db.init_databases()
    assert "archive_users_no_update" in _archive_triggers()


def test_the_check_reports_a_missing_guard_by_name(store):
    """``init_databases`` never reaches this (it reinstalls first); the check itself must."""
    conn = sqlite3.connect(str(db.archive_path()))
    conn.execute("DROP TRIGGER archive_messages_no_replace")
    conn.commit()
    try:
        with pytest.raises(db.ArchiveGuardError, match="missing archive_messages_no_replace"):
            db.verify_archive_guards(conn)
    finally:
        conn.close()


def test_whitespace_in_a_guard_is_not_a_difference(store):
    expected = db.expected_archive_guards()["archive_users_no_delete"]
    _replace_trigger("archive_users_no_delete",
                     expected.replace(" BEGIN ", "\n  BEGIN\n      "))
    db.init_databases()


def test_a_backup_of_a_guarded_archive_is_guarded(store):
    result = backup.create_backup(include_vectors=False)
    conn = sqlite3.connect(str(result.directory / "archive.db"))
    try:
        db.verify_archive_guards(conn)
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            conn.execute("DELETE FROM messages")
    finally:
        conn.close()
