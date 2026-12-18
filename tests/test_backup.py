"""Backup: consistent across both stores, verified, and never destructive."""

from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from program.memory import db, migrations
from program.ops import backup


@pytest.fixture
def populated(isolated_data_dir):
    db.init_databases()
    uid = db.create_user("Lyle", role="admin")
    cid = db.start_conversation(uid)
    for i in range(6):
        db.save_message(cid, uid, "user", f"question {i}")
        db.save_message(cid, uid, "assistant", f"answer {i}")
    return isolated_data_dir


# --- What it captures -------------------------------------------------------


def test_it_captures_both_databases_and_a_manifest(populated):
    result = backup.create_backup(include_vectors=False)

    assert (result.directory / "working.db").exists()
    assert (result.directory / "archive.db").exists()
    assert (result.directory / backup.MANIFEST_NAME).exists()
    assert result.verified is True


def test_the_backup_is_a_real_readable_database_not_a_byte_blob(populated):
    """The point of the backup API over a file copy: it opens and queries."""
    result = backup.create_backup(include_vectors=False)

    conn = sqlite3.connect(str(result.directory / "working.db"))
    try:
        rows = conn.execute("SELECT content FROM messages ORDER BY timestamp, id").fetchall()
    finally:
        conn.close()

    assert len(rows) == 12
    assert rows[0][0] == "question 0"


def test_every_database_artifact_passes_integrity_check(populated):
    result = backup.create_backup(include_vectors=False)
    checked = [a for a in result.artifacts if a.integrity_check is not None]
    assert checked
    for artifact in checked:
        assert artifact.integrity_check == "ok"


def test_both_stores_hold_the_same_message_count_in_the_backup(populated):
    """The dual-write invariant has to survive into the copy, not just live."""
    result = backup.create_backup(include_vectors=False)

    counts = {}
    for name in ("working.db", "archive.db"):
        conn = sqlite3.connect(str(result.directory / name))
        try:
            counts[name] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            conn.close()

    assert counts["working.db"] == counts["archive.db"] == 12


def test_a_write_during_the_snapshot_cannot_land_in_one_store_only(populated):
    """The reason both databases are captured under one held lock.

    A writer racing the snapshot must be either wholly in the backup or wholly
    absent from it — never in archive but not working, or the reverse. Two
    independent backups would permit exactly that skew.
    """
    barrier = threading.Barrier(2, timeout=30)
    uid = db.list_users()[0]["id"]
    cid = db.get_open_conversations_with_activity()[0]["id"]
    errors: list[Exception] = []

    def writer():
        try:
            barrier.wait()
            for i in range(20):
                db.save_message(cid, uid, "user", f"racing {i}")
                # Paced deliberately. A zero-pause loop starves the snapshot's
                # own connection out of its lock — a real property of db.py's
                # 10-second busy timeout under sustained contention, flagged
                # separately rather than worked around here. What this test is
                # for is cross-store consistency, which does not need a
                # pathological writer to exercise.
                time.sleep(0.005)
        except Exception as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    thread = threading.Thread(target=writer)
    thread.start()
    barrier.wait()
    result = backup.create_backup(include_vectors=False)
    thread.join(timeout=30)

    assert not errors, f"writer failed: {errors}"

    counts = {}
    for name in ("working.db", "archive.db"):
        conn = sqlite3.connect(str(result.directory / name))
        try:
            counts[name] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            conn.close()

    assert counts["working.db"] == counts["archive.db"], (
        f"cross-store skew captured: {counts}. The snapshot did not hold a "
        f"consistent point-in-time across both databases."
    )


def test_it_captures_the_vector_store_when_one_exists(populated):
    from program.memory import vectors

    store = vectors.get_vector_store()
    store.upsert(
        chunk_id="c1", vector=[0.01] * 768, metadata={"conversation_id": "x"}
    )

    result = backup.create_backup(include_vectors=True)

    chroma = [a for a in result.artifacts if a.name == "chroma"]
    assert chroma, "vector store was not captured"
    assert (result.directory / "chroma").is_dir()


def test_the_vector_store_is_recorded_as_best_effort_not_transactional(populated):
    """The manifest must not overstate what a directory copy guarantees."""
    from program.memory import vectors

    store = vectors.get_vector_store()
    store.upsert(chunk_id="c1", vector=[0.02] * 768, metadata={})

    result = backup.create_backup(include_vectors=True)
    by_name = {a.name: a for a in result.artifacts}

    assert by_name["working.db"].consistency == backup.TRANSACTIONAL
    assert by_name["archive.db"].consistency == backup.TRANSACTIONAL
    assert by_name["chroma"].consistency == backup.BEST_EFFORT
    assert "reconcile_vectors" in by_name["chroma"].note


def test_missing_vector_store_is_a_warning_not_a_failure(populated):
    result = backup.create_backup(include_vectors=True)
    assert result.verified is True
    assert any("no vector store" in w for w in result.warnings)


# --- The manifest -----------------------------------------------------------


def test_the_manifest_records_counts_hashes_and_guarantees(populated):
    result = backup.create_backup(include_vectors=False)
    manifest = backup.read_manifest(result.directory)

    assert manifest["row_counts"]["working.messages"] == 12
    assert manifest["row_counts"]["archive.messages"] == 12
    # The current version, not a literal: a migration legitimately moves it,
    # and what matters is that the manifest records what was captured.
    assert manifest["schema_version"] == migrations.current_version()
    assert manifest["source"]["working_db"] == str(db.working_path())

    artifacts = {a["name"]: a for a in manifest["artifacts"]}
    assert len(artifacts["working.db"]["sha256"]) == 64
    assert backup.TRANSACTIONAL in manifest["consistency"]
    assert backup.BEST_EFFORT in manifest["consistency"]


def test_the_manifest_hash_matches_the_file_on_disk(populated):
    result = backup.create_backup(include_vectors=False)
    manifest = backup.read_manifest(result.directory)
    recorded = {a["name"]: a["sha256"] for a in manifest["artifacts"]}

    assert recorded["working.db"] == backup._sha256(result.directory / "working.db")
    assert recorded["archive.db"] == backup._sha256(result.directory / "archive.db")


def test_the_manifest_does_not_call_uploads_or_the_workspace_derived(populated):
    """Uploads and the workspace are best-effort copies but not rebuildable; only Chroma is."""
    manifest = backup.read_manifest(backup.create_backup(include_vectors=False).directory)
    text = manifest["consistency"][backup.BEST_EFFORT]
    assert "Derived data only" not in text
    assert "(chroma) is derived and rebuildable" in text
    assert "(artifacts)" in text and "(workspace) are NOT" in text


def test_the_manifest_names_the_restore_command_and_its_one_rule(populated):
    """Restore exists (decision #52); the manifest says how, and that it never writes in place."""
    manifest = backup.read_manifest(backup.create_backup(include_vectors=False).directory)
    assert "scripts.restore" in manifest["restore"]
    assert "new folder only" in manifest["restore"]


# --- Never destructive ------------------------------------------------------


def test_it_refuses_to_overwrite_an_existing_destination(populated, tmp_path):
    destination = tmp_path / "already-here"
    destination.mkdir()
    (destination / "precious.txt").write_text("do not lose me")

    with pytest.raises(backup.BackupError, match="already exists"):
        backup.create_backup(destination=destination)

    assert (destination / "precious.txt").read_text() == "do not lose me"


def test_two_backups_coexist_rather_than_replacing_each_other(populated, tmp_path):
    first = backup.create_backup(destination=tmp_path / "one", include_vectors=False)
    second = backup.create_backup(destination=tmp_path / "two", include_vectors=False)

    assert first.directory.exists() and second.directory.exists()
    assert first.directory != second.directory


def test_the_source_stores_are_untouched(populated):
    before = db.count_messages()
    before_users = len(db.list_users())

    backup.create_backup(include_vectors=False)

    assert db.count_messages() == before
    assert len(db.list_users()) == before_users


def test_there_is_no_prune_or_rotate_surface(populated):
    """Rotation is the one part of a backup tool that can destroy data.

    Deliberately absent. This pins that rather than leaving it to be noticed.
    """
    surface = {n for n in dir(backup) if not n.startswith("_")}
    for forbidden in ("prune", "rotate", "cleanup", "delete_backup", "restore"):
        assert forbidden not in surface


# --- Failure paths ----------------------------------------------------------


def test_backing_up_a_nonexistent_store_fails_clearly(isolated_data_dir):
    with pytest.raises(backup.BackupError, match="no databases to back up"):
        backup.create_backup()


def test_writers_are_only_blocked_for_the_snapshot_not_afterwards(populated):
    """The read lock must actually be released, or the app deadlocks after one backup."""
    backup.create_backup(include_vectors=False)

    uid = db.list_users()[0]["id"]
    cid = db.get_open_conversations_with_activity()[0]["id"]
    db.save_message(cid, uid, "user", "after the backup")

    assert db.count_messages() == (13, 13)


# --- Uploaded files (task 2.6, INGESTION_DESIGN O5) --------------------------


def test_the_artifact_directory_is_captured(populated):
    """Unlike the vector store, an uploaded file is not rebuildable.

    Without this, a restore produces artifacts rows whose storage_path points at
    nothing — rows claiming a file the restored system does not have.
    """
    from program import config

    artifact_dir = config.artifact_dir()
    (artifact_dir / "ab").mkdir(parents=True, exist_ok=True)
    (artifact_dir / "ab" / "abcdef").write_bytes(b"an uploaded file")

    result = backup.create_backup()

    captured = {a.name for a in result.artifacts}
    assert "artifacts" in captured, f"artifact directory not captured: {captured}"
    entry = next(a for a in result.artifacts if a.name == "artifacts")
    assert entry.consistency == backup.BEST_EFFORT
    assert "NOT rebuildable" in entry.note


def test_a_backup_without_an_artifact_directory_warns_rather_than_fails(populated):
    """Expected until the first upload; it must not fail the backup."""
    result = backup.create_backup()

    assert "artifacts" not in {a.name for a in result.artifacts}
    assert any("artifact directory" in w for w in result.warnings)


# --- workspace coverage (Phase 4 B0) -----------------------------------------


def test_the_backup_covers_the_workspace(populated, tmp_path):
    """The entity's own output — creative writing and generated images.

    **The least rebuildable thing in the system.** An uploaded file still exists on
    whoever's machine it came from and vectors regenerate from `chunks`; nothing the
    entity wrote exists anywhere else. It was uncovered until B0, and the gap was
    real: A2 began writing generated images into `workspace/` while `backup.py` knew
    nothing about the directory.
    """
    from program import config

    written = config.workspace_dir() / "generated" / "ab"
    written.mkdir(parents=True, exist_ok=True)
    (written / "abcdef").write_bytes(b"\x89PNG\r\n\x1a\n" + b"pretend image")

    result = backup.create_backup(tmp_path / "b")

    names = {a.name for a in result.artifacts}
    assert "workspace" in names, "the entity's own output was not captured"
    copied = result.directory / "workspace" / "generated" / "ab" / "abcdef"
    assert copied.is_file()
    assert copied.read_bytes().startswith(b"\x89PNG")


def test_the_workspace_artifact_says_it_is_the_least_rebuildable(populated, tmp_path):
    """The manifest must not overstate the guarantee, and must not understate what is
    at stake — the same honesty the chroma copy's `best-effort` note carries."""
    from program import config

    target = config.workspace_dir() / "writing" / "cd"
    target.mkdir(parents=True, exist_ok=True)
    (target / "story").write_text("a story nobody else has")

    result = backup.create_backup(tmp_path / "b")
    [entry] = [a for a in result.artifacts if a.name == "workspace"]

    assert entry.consistency == backup.BEST_EFFORT
    assert "nothing the entity wrote exists" in entry.note
    assert "NOT captured under the databases' read lock" in entry.note


def test_the_manifest_records_where_the_copied_directories_came_from(populated, tmp_path):
    """Both resolve from their own config keys, so a manifest naming only the
    databases would not tell a restore where to put these back."""
    import json

    result = backup.create_backup(tmp_path / "b")
    manifest = json.loads((result.directory / "manifest.json").read_text())

    assert "workspace_dir" in manifest["source"]
    assert "artifact_dir" in manifest["source"]


def test_manifest_counts_describe_the_captured_copy_not_an_earlier_instant(
    populated, monkeypatch
):
    """Merged-queue item 19. The counts used to be read from the live source
    before the snapshot's lock was taken, so a write landing in between made the
    manifest disagree with its own backup. The race is reproduced exactly: a
    message is written just before the snapshot runs."""
    uid = db.list_users()[0]["id"]
    cid = db.get_open_conversations_with_activity()[0]["id"]
    real_snapshot = backup._snapshot_databases

    def write_then_snapshot(destination):
        db.save_message(cid, uid, "user", "landed between count and snapshot")
        return real_snapshot(destination)

    monkeypatch.setattr(backup, "_snapshot_databases", write_then_snapshot)
    result = backup.create_backup(include_vectors=False)

    for store, filename in (("working", "working.db"), ("archive", "archive.db")):
        conn = sqlite3.connect(str(result.directory / filename))
        try:
            in_copy = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            conn.close()
        assert result.row_counts[f"{store}.messages"] == in_copy


def test_a_writer_committing_during_the_snapshot_neither_stalls_it_nor_fails(
    populated, monkeypatch
):
    """B14, forced rather than raced. The writer starts its COMMIT after the
    snapshot holds its read lock and before the first `backup()` call, so it waits
    on that lock with PENDING held — the state the race only reaches by luck.

    With the old two-connection shape the backup reader then needed a NEW shared
    lock, which PENDING refuses: the snapshot stalled 10.5 s and the writer's commit
    failed, deterministically. Reading on the holder's own connection needs no new
    lock, so the snapshot finishes and the writer commits as soon as it releases."""
    uid = db.list_users()[0]["id"]
    cid = db.get_open_conversations_with_activity()[0]["id"]

    with db.connection() as conn:
        before = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

    writer = sqlite3.connect(str(db.working_path()), timeout=10, check_same_thread=False)
    writer.execute("ATTACH DATABASE ? AS archive", (str(db.archive_path()),))
    writer.execute("BEGIN")
    mid = db.new_id()
    for table in ("archive.messages", "messages"):
        writer.execute(
            f"INSERT INTO {table} (id, conversation_id, user_id, role, content, timestamp) "
            "VALUES (?, ?, ?, 'user', 'committed mid-snapshot', ?)",
            (mid, cid, uid, db.now_iso()),
        )
    outcome: dict[str, object] = {}

    def commit():
        try:
            writer.execute("COMMIT")
            outcome["committed"] = True
        except sqlite3.OperationalError as exc:
            outcome["error"] = exc
            writer.execute("ROLLBACK")

    committer = threading.Thread(target=commit)
    real_connect = sqlite3.connect
    started: list[bool] = []

    def connect(path, *args, **kwargs):
        # The first connect to a backup destination happens after the holder's
        # reads and before the first backup() call: start the writer's COMMIT
        # there and give it time to be waiting.
        if not started and "anam-backup" in str(path):
            started.append(True)
            committer.start()
            time.sleep(0.3)
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    t0 = time.monotonic()
    result = backup.create_backup(include_vectors=False)
    snapshot_seconds = time.monotonic() - t0
    committer.join(timeout=30)
    monkeypatch.setattr(sqlite3, "connect", real_connect)
    writer.close()

    assert started, "the hook never fired, so the collision was never set up"
    assert snapshot_seconds < 2.0, f"the snapshot stalled for {snapshot_seconds:.1f}s"
    assert outcome.get("committed"), f"the writer failed: {outcome.get('error')}"

    counts = {}
    for name in ("working.db", "archive.db"):
        conn = real_connect(str(result.directory / name))
        try:
            counts[name] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            conn.close()
    # The in-flight write is wholly absent from the copy, in both stores.
    assert counts == {"working.db": before, "archive.db": before}
