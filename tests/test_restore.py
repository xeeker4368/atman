"""Restore: the pair from one backup, into a new folder only (decisions #52 and #54).

The round trip: make data in a scratch store, back it up, restore it into a new folder, point the
configuration at that folder, open it, and compare row counts and rows with the source.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from program import config
from program.artifacts import kinds
from program.memory import db
from program.ops import backup, restore


def _tables(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = [n for (n,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT LIKE '%_fts%'")]
        return {n: conn.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        conn.close()


def _rows(path, sql):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _artifact(user_id, artifact_type, payload: bytes, filename):
    artifact_id = hashlib.sha256(payload + filename.encode()).hexdigest()[:32]
    relative, absolute = kinds.storage_path(artifact_type, artifact_id)
    absolute.write_bytes(payload)
    db.insert_artifact(
        artifact_id=artifact_id, user_id=user_id, filename=filename,
        content_type="text/plain", size_bytes=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(), storage_path=relative,
        artifact_type=artifact_type, extraction_status="extracted",
        extracted_text=payload.decode())
    return artifact_id, absolute


@pytest.fixture
def source(isolated_data_dir):
    """A scratch store with users, two conversations, an upload and a piece of the entity's own
    writing, then backed up. Returns the backup's directory and the source paths."""
    db.init_databases()
    lyle = db.create_user("Lyle", role="admin")
    jodie = db.create_user("Jodie")
    for uid in (lyle, jodie):
        cid = db.start_conversation(uid)
        for i in range(3):
            db.save_message(cid, uid, "user", f"question {i} from {uid[:4]}")
            db.save_message(cid, uid, "assistant", f"answer {i}", tool_trace='[{"t": 1}]')
    upload_id, _ = _artifact(lyle, "upload", b"an uploaded note", "note.txt")
    writing_id, _ = _artifact(lyle, "creative_writing", b"a short poem", "poem.txt")
    (config.data_dir() / "chromadb").mkdir()
    (config.data_dir() / "chromadb" / "chroma.sqlite3").write_bytes(b"best-effort copy")
    result = backup.create_backup()
    return {"backup": result.directory, "data": config.data_dir(), "upload": upload_id,
            "writing": writing_id, "tmp": isolated_data_dir}


def test_a_backup_restores_into_a_new_folder_and_reads_back_the_same(source, monkeypatch):
    target = source["tmp"] / "restored"
    result = restore.restore_backup(source["backup"], target)

    for name in ("working.db", "archive.db"):
        assert _tables(target / "data" / name) == _tables(source["data"] / name)
    message_sql = "SELECT id, conversation_id, user_id, role, content, tool_trace, timestamp " \
                  "FROM messages ORDER BY id"
    for name in ("working.db", "archive.db"):
        assert _rows(target / "data" / name, message_sql) == \
            _rows(source["data"] / name, message_sql)
    assert _rows(target / "data" / "working.db", "SELECT id, name, role FROM users ORDER BY id") \
        == _rows(source["data"] / "working.db", "SELECT id, name, role FROM users ORDER BY id")
    artifact_sql = "SELECT id, storage_path, sha256, extracted_text FROM artifacts ORDER BY id"
    assert _rows(target / "data" / "working.db", artifact_sql) == \
        _rows(source["data"] / "working.db", artifact_sql)
    assert (target / "data" / "chromadb" / "chroma.sqlite3").read_bytes() == b"best-effort copy"
    assert result.warnings == []
    assert result.row_counts["archive.messages"] == 12

    # Point the configuration at the restored folder, open it as a server would, and use it.
    for key, value in result.environment().items():
        monkeypatch.setenv(key, value)
    config.reload()
    assert db.working_path() == target / "data" / "working.db"
    db.init_databases()
    assert db.count_messages() == (12, 12)
    assert kinds.root_for("upload").joinpath(
        _rows(db.working_path(), f"SELECT storage_path FROM artifacts "
                                 f"WHERE id = '{source['upload']}'")[0][0]
    ).read_bytes() == b"an uploaded note"
    uid = _rows(db.working_path(), "SELECT id FROM users WHERE name = 'Lyle'")[0][0]
    db.save_message(db.start_conversation(uid), uid, "user", "after the restore")
    assert db.count_messages() == (13, 13)


def test_the_source_store_and_the_backup_are_untouched(source):
    """Every file that existed before the restore is byte-for-byte and mtime unchanged."""
    def snapshot():
        return {p: (p.read_bytes(), p.stat().st_mtime_ns)
                for p in source["tmp"].rglob("*") if p.is_file()}
    before = snapshot()
    restore.restore_backup(source["backup"], source["tmp"] / "restored")
    after = {p: v for p, v in snapshot().items()
             if not p.is_relative_to(source["tmp"] / "restored")}
    assert after == before


@pytest.mark.parametrize("make", ["empty_dir", "full_dir", "file"])
def test_an_existing_target_is_refused_and_left_as_it_was(source, make):
    target = source["tmp"] / "taken"
    if make == "file":
        target.write_text("keep me")
    else:
        target.mkdir()
        if make == "full_dir":
            (target / "keep.txt").write_text("keep me")
    with pytest.raises(restore.RestoreError, match="already exists"):
        restore.restore_backup(source["backup"], target)
    if make == "file":
        assert target.read_text() == "keep me"
    else:
        assert [p.name for p in target.iterdir()] == ([] if make == "empty_dir" else ["keep.txt"])


def test_a_target_whose_parent_is_missing_is_refused(source):
    with pytest.raises(restore.RestoreError, match="does not exist"):
        restore.restore_backup(source["backup"], source["tmp"] / "no" / "such" / "place")


def _nothing_left(source, name="restored"):
    leftovers = [p.name for p in source["tmp"].iterdir() if p.name.startswith(f".{name}")]
    return not (source["tmp"] / name).exists() and leftovers == []


def test_a_changed_database_is_refused_by_its_sha256(source):
    path = source["backup"] / "archive.db"
    data = bytearray(path.read_bytes())
    data[-1] ^= 0xFF
    path.write_bytes(bytes(data))
    with pytest.raises(restore.RestoreError, match="sha256"):
        restore.restore_backup(source["backup"], source["tmp"] / "restored")
    assert _nothing_left(source)


def test_a_database_failing_integrity_check_is_refused(source):
    """A corrupt file whose manifest was rewritten to match: integrity_check still catches it."""
    path = source["backup"] / "working.db"
    data = bytearray(path.read_bytes())
    page = 4096
    data[page:page * 2] = b"\xff" * page
    path.write_bytes(bytes(data))
    manifest_path = source["backup"] / backup.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    for entry in manifest["artifacts"]:
        if entry["name"] == "working.db":
            entry["sha256"] = hashlib.sha256(bytes(data)).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(restore.RestoreError, match="integrity_check|row counts|malformed"):
        restore.restore_backup(source["backup"], source["tmp"] / "restored")
    assert _nothing_left(source)


def test_row_counts_that_differ_from_the_manifest_are_refused(source):
    manifest_path = source["backup"] / backup.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text())
    manifest["row_counts"]["archive.messages"] += 1
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(restore.RestoreError, match="row counts"):
        restore.restore_backup(source["backup"], source["tmp"] / "restored")


def test_a_backup_without_a_manifest_is_refused(source):
    (source["backup"] / backup.MANIFEST_NAME).unlink()
    with pytest.raises(restore.RestoreError, match="manifest"):
        restore.restore_backup(source["backup"], source["tmp"] / "restored")


def test_a_newer_schema_than_this_code_is_refused(source, monkeypatch):
    monkeypatch.setattr(restore, "_latest_schema_version", lambda: 1)
    with pytest.raises(restore.RestoreError, match="newer than this code"):
        restore.restore_backup(source["backup"], source["tmp"] / "restored")


def test_a_missing_or_changed_file_is_reported_not_refused(source):
    files = sorted(p for p in (source["backup"] / "workspace").rglob("*") if p.is_file())
    files[0].unlink()
    uploads = sorted(p for p in (source["backup"] / "artifacts").rglob("*") if p.is_file())
    uploads[0].write_bytes(b"something else")
    result = restore.restore_backup(source["backup"], source["tmp"] / "restored")
    assert any("creative_writing): file missing" in w for w in result.warnings)
    assert any("upload): sha256 differs" in w for w in result.warnings)


def test_a_failure_while_copying_leaves_no_target_and_no_staging(source, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(restore.shutil, "copytree", broken)
    with pytest.raises(OSError, match="disk full"):
        restore.restore_backup(source["backup"], source["tmp"] / "restored")
    assert _nothing_left(source)


def test_the_vector_store_is_reported_on_not_rebuilt(source):
    result = restore.restore_backup(source["backup"], source["tmp"] / "restored")
    assert "copied as backed up (best-effort)" in result.vectors
    assert "scripts.reconcile_vectors" in result.vectors
    text = restore.describe(result)
    assert "ANAM_DATA_DIR=" in text and "nothing has been changed for you" in text


def test_a_backup_with_no_vector_store_says_how_to_rebuild(isolated_data_dir):
    db.init_databases()
    result = backup.create_backup(include_vectors=False)
    restored = restore.restore_backup(result.directory, isolated_data_dir / "restored")
    assert restored.vectors.startswith("none in the backup")


def test_restore_never_resolves_the_configured_store(source, monkeypatch):
    """It uses only the two paths it is given: the configured data directory is never read."""
    monkeypatch.setattr(db, "working_path", lambda: pytest.fail("working_path was resolved"))
    monkeypatch.setattr(db, "archive_path", lambda: pytest.fail("archive_path was resolved"))
    restore.restore_backup(source["backup"], source["tmp"] / "restored")


def test_the_cli_calls_scratch_env_before_importing_program():
    text = (config.PROJECT_ROOT / "scripts" / "restore.py").read_text(encoding="utf-8")
    assert text.index('scratch_env("restore")') < text.index("from program")
