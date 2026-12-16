"""Migration 12: which uploaded file was attached to which message (decision #47, U2).

The table lives in ``working.db`` because ``artifacts`` exists only there and SQLite checks a
foreign key only inside one database file.
"""

from __future__ import annotations

import sqlite3

import pytest

from program import config
from program.memory import db, migrations


@pytest.fixture
def store(isolated_data_dir):
    config.reload()
    db.init_databases()
    lyle = db.create_user("Lyle", role="admin")
    conversation = db.start_conversation(lyle)
    message = db.save_message(conversation, lyle, "user", "here is the file")
    db.insert_artifact(
        artifact_id="a1", user_id=lyle, filename="notes.txt", content_type="text/plain",
        size_bytes=5, sha256="0" * 64, storage_path="a1/a1", artifact_type="upload",
        extraction_status="extracted", extracted_text="hello")
    return {"user": lyle, "message": message}


def _columns(table):
    with db.connection() as conn:
        return {r["name"]: r for r in conn.execute(f"PRAGMA main.table_info({table})")}


def _link(message_id, artifact_id):
    with db.transaction() as conn:
        conn.execute("INSERT INTO message_attachments (message_id, artifact_id) VALUES (?, ?)",
                     (message_id, artifact_id))


def test_migration_twelve_creates_the_table_in_working_only(store):
    assert migrations.current_version() >= 12
    columns = _columns("message_attachments")
    assert set(columns) == {"message_id", "artifact_id"}
    assert all(columns[name]["notnull"] for name in columns)
    assert [columns["message_id"]["pk"], columns["artifact_id"]["pk"]] == [1, 2]
    with db.connection() as conn:
        archive = {r["name"] for r in conn.execute(
            "SELECT name FROM archive.sqlite_master WHERE type = 'table'")}
    assert "message_attachments" not in archive


def test_the_table_is_not_in_working_sql():
    working = (db.SCHEMA_DIR / "working.sql").read_text(encoding="utf-8")
    assert "message_attachments" not in working


def test_a_link_must_name_a_real_message_and_a_real_artifact(store):
    _link(store["message"], "a1")
    with pytest.raises(sqlite3.IntegrityError):
        _link("no-such-message", "a1")
    with pytest.raises(sqlite3.IntegrityError):
        _link(store["message"], "no-such-artifact")


def test_one_file_is_linked_to_one_message_once(store):
    _link(store["message"], "a1")
    with pytest.raises(sqlite3.IntegrityError):
        _link(store["message"], "a1")


def test_migration_twelve_failing_rolls_back_completely(isolated_data_dir, monkeypatch):
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 11])
    config.reload()
    db.init_databases()
    twelfth = next(m for m in full if m.version == 12)

    def apply_then_fail(conn):
        twelfth.apply(conn)
        conn.execute("INSERT INTO injected_mid_migration_failure VALUES (1)")

    monkeypatch.setattr(migrations, "MIGRATIONS", [
        m if m.version != 12 else migrations.Migration(12, twelfth.name, apply_then_fail)
        for m in full])
    with pytest.raises(sqlite3.OperationalError, match="injected_mid_migration_failure"):
        migrations.run_working_migrations()
    assert migrations.current_version() == 11
    assert not _columns("message_attachments"), "the CREATE survived a rollback"

    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    migrations.run_working_migrations()
    assert migrations.current_version() == max(m.version for m in full)
    assert _columns("message_attachments")
