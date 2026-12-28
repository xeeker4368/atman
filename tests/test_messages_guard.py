"""working.db's copy of the messages is append-only too (migration 18, B22's second half)."""

from __future__ import annotations

import sqlite3

import pytest

from program import config
from program.memory import db, migrations
from program.ops import backup

COLUMNS = ("id", "conversation_id", "user_id", "role", "content", "tool_trace", "timestamp")
INSERT = ("messages (id, conversation_id, user_id, role, content, timestamp) "
          "VALUES (?, '{c}', '{u}', 'user', 'replaced', 't')")


@pytest.fixture
def store(isolated_data_dir):
    config.reload()
    db.init_databases()
    uid = db.create_user("Lyle", role="admin")
    cid = db.start_conversation(uid)
    mid = db.save_message(cid, uid, "user", "the original words")
    other = db.save_message(cid, uid, "assistant", "a reply")
    return {"u": uid, "c": cid, "m": mid, "other": other}


def _rows(path=None):
    conn = sqlite3.connect(f"file:{path or db.working_path()}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT rowid, * FROM messages ORDER BY rowid").fetchall()
    finally:
        conn.close()


CHANGES = {
    **{f"update {c}": (f"UPDATE messages SET {c} = 'x' WHERE id = ?", "never changed")
       for c in COLUMNS},
    "update or replace the id": (
        "UPDATE OR REPLACE messages SET id = (SELECT id FROM messages WHERE rowid = 2) "
        "WHERE id = ?", "never changed"),
    "update or replace the rowid": (
        "UPDATE OR REPLACE messages SET rowid = 2 WHERE id = ?", "keeps its rowid"),
    "delete": ("DELETE FROM messages WHERE id = ?", "never deleted"),
    "insert or replace": (f"INSERT OR REPLACE INTO {INSERT}", "never replaced"),
    "replace into": (f"REPLACE INTO {INSERT}", "never replaced"),
    "replace by rowid": (
        "INSERT OR REPLACE INTO messages (rowid, id, conversation_id, user_id, role, content, "
        "timestamp) SELECT 1, 'fresh', '{c}', '{u}', 'user', 'x', 't' WHERE ? <> ''",
        "never replaced"),
    "negative rowid": (
        "INSERT INTO messages (rowid, id, conversation_id, user_id, role, content, timestamp) "
        "SELECT -1, 'fresh', '{c}', '{u}', 'user', 'x', 't' WHERE ? <> ''", "negative rowid"),
}


@pytest.mark.parametrize("name", list(CHANGES))
def test_every_change_to_what_was_said_is_refused(store, name):
    sql, refusal = CHANGES[name]
    before = _rows()
    with pytest.raises(sqlite3.IntegrityError, match=refusal):
        with db.transaction() as conn:
            conn.execute(sql.format(**store), (store["m"],))
    assert _rows() == before


def test_the_verdict_columns_stay_writable(store):
    db.set_message_integrity_check(store["other"], '{"v": 1}')
    db.set_message_integrity_check(store["other"], '{"v": 2}')
    db.set_message_integrity_advisory(store["other"], '{"a": 1}')
    with db.connection() as conn:
        row = conn.execute("SELECT integrity_check, integrity_advisory FROM messages "
                           "WHERE id = ?", (store["other"],)).fetchone()
    assert tuple(row) == ('{"v": 2}', '{"a": 1}')


def test_every_column_is_fixed_or_a_known_verdict(store):
    """A column added to ``messages`` later has to be placed on one side or the other."""
    with db.connection() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA main.table_info(messages)")}
        sql = conn.execute("SELECT sql FROM main.sqlite_master "
                           "WHERE name = 'messages_fixed_columns'").fetchone()[0]
    fixed = {c.strip() for c in sql.split("UPDATE OF")[1].split("ON messages")[0].split(",")}
    assert fixed == set(COLUMNS)
    assert columns - fixed == {"integrity_check", "integrity_advisory"}


def test_an_existing_store_gains_the_guard_with_every_row_unchanged(isolated_data_dir, monkeypatch):
    """The upgrade: a version 17 store with messages, edited freely, then guarded."""
    config.reload()
    with monkeypatch.context() as older:
        older.setattr(migrations, "MIGRATIONS",
                      [m for m in migrations.MIGRATIONS if m.version <= 17])
        db.init_databases()
        uid = db.create_user("Lyle", role="admin")
        cid = db.start_conversation(uid)
        mid = db.save_message(cid, uid, "user", "first words")
        with db.transaction() as conn:
            conn.execute("UPDATE messages SET content = 'edited' WHERE id = ?", (mid,))
    before = _rows()

    db.init_databases()

    assert migrations.current_version() == max(m.version for m in migrations.MIGRATIONS)
    assert _rows() == before
    with pytest.raises(sqlite3.IntegrityError, match="never changed"):
        with db.transaction() as conn:
            conn.execute("UPDATE messages SET content = 'again' WHERE id = ?", (mid,))
    db.save_message(cid, uid, "assistant", "a reply")
    assert db.count_messages() == (2, 2)


def test_a_failed_guard_migration_leaves_no_trigger_and_no_version(isolated_data_dir, monkeypatch):
    config.reload()
    real = migrations._execute_script

    def fails_at_the_end(conn, script):
        real(conn, script)
        if "messages_no_negative_rowid" in script:
            raise RuntimeError("injected")

    monkeypatch.setattr(migrations, "_execute_script", fails_at_the_end)
    with pytest.raises(RuntimeError, match="injected"):
        db.init_databases()
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM main.sqlite_master WHERE name LIKE "
                            "'messages_%' AND type = 'trigger'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0


def test_a_backup_carries_the_guard(store):
    result = backup.create_backup(include_vectors=False)
    copy = result.directory / "working.db"
    assert _rows(copy) == _rows()
    conn = sqlite3.connect(copy)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="never deleted"):
            conn.execute("DELETE FROM messages")
    finally:
        conn.close()
