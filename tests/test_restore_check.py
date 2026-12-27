"""``python -m scripts.restore_check``: does a restored copy boot (Job O).

Every store here is synthetic and in a temp dir: a scratch store with real chunks and vectors
(embedded by a deterministic stand-in, never Ollama), backed up with ``backup.create_backup``,
restored with ``restore.restore_backup``. The command runs in a subprocess, as the operator runs
it, with Ollama pointed at a port nothing listens on, so no test reaches the real model. The
checks themselves are also run in process, on a copy, with one failure per check.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from program import config
from program.engine import ollama
from program.memory import chunking, db, retrieval, vectors
from program.ops import backup, restore
from program.ops import restore_check as checks

ROOT = Path(__file__).resolve().parents[1]
#: Text the store holds and the command must never print.
SECRET_WORDS = ("espresso", "basket", "portafilter")
TURNS = [
    ("user", "My espresso runs too fast through the basket. What should I change first?"),
    ("assistant", "Grind finer first, then look at the portafilter dose."),
]
UNREACHABLE = "http://127.0.0.1:9"


def _embed(text: str, **kwargs) -> list[float]:
    digest = hashlib.sha256(text.encode()).digest()
    return [(digest[i % len(digest)] / 255.0) for i in range(768)]


@pytest.fixture
def restored(isolated_data_dir, monkeypatch, tmp_path_factory):
    """A synthetic store with two chunked conversations, backed up and restored into a folder
    outside the source store. Returns the restored folder."""
    monkeypatch.setattr(chunking.ollama, "embed", _embed)
    db.init_databases()
    user = db.create_user("Lyle", role="admin")
    for _ in range(2):
        cid = db.start_conversation(user)
        for role, content in TURNS:
            db.save_message(cid, user, role, content)
        db.end_conversation(cid)
        chunking.finalise_conversation(cid)
    assert vectors.get_vector_store().count() > 0
    result = backup.create_backup()
    target = tmp_path_factory.mktemp("restore-target") / "restored"
    restore.restore_backup(result.directory, target)
    vectors.reset_vector_store()
    return target


def _run(restored_dir: Path, **env_overrides) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "ANAM_OLLAMA_HOST": UNREACHABLE})
    env.update(env_overrides)
    return subprocess.run([sys.executable, "-m", "scripts.restore_check", str(restored_dir)],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)


def _statuses(stdout: str) -> dict[str, str]:
    out = {}
    for line in stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0] in (checks.PASS, checks.FAIL, checks.SKIP):
            out[parts[1] if parts[1] != "archive" else "archive guards"] = parts[0]
    return out


# --- the command, end to end -----------------------------------------------------------------

def test_the_command_passes_on_a_good_restore_and_changes_nothing(restored):
    before = checks.fingerprint(restored)
    siblings = set(restored.parent.iterdir())
    out = _run(restored)
    assert out.returncode == 0, out.stdout + out.stderr
    statuses = _statuses(out.stdout)
    assert statuses == {"integrity": "PASS", "schema": "PASS", "archive guards": "PASS",
                        "messages": "PASS", "startup": "PASS", "vectors": "PASS",
                        "retrieval": "SKIP", "unchanged": "PASS"}, out.stdout
    assert "Ollama is not reachable" in out.stdout
    assert "says nothing about the restore" in out.stdout
    assert "Moltbook tools off" in out.stdout
    # Retrieval was skipped, so the result is not PASS, and it says what was not checked
    # (review finding 13). The exit status stays 0: a skip is not a failure.
    result = [line for line in out.stdout.splitlines() if line.startswith("result")]
    assert result == ["result        : INCOMPLETE (7 passed, 0 failed, 1 skipped); "
                      "NOT checked: retrieval"], out.stdout
    assert "PASS" not in result[0]
    # The folder is untouched and the working copy is gone.
    assert checks.fingerprint(restored) == before
    assert set(restored.parent.iterdir()) == siblings


def test_the_command_prints_no_user_content(restored):
    out = _run(restored)
    text = (out.stdout + out.stderr).lower()
    for word in SECRET_WORDS:
        assert word not in text
    assert "lyle" not in text


def test_the_command_fails_on_missing_vectors_and_names_the_repair(restored):
    vectors.reset_vector_store()
    shutil.rmtree(restored / "data" / "chromadb")
    out = _run(restored)
    assert out.returncode == 1, out.stdout + out.stderr
    assert _statuses(out.stdout)["vectors"] == "FAIL"
    assert "python -m scripts.reconcile_vectors" in out.stdout
    assert "result        : FAIL" in out.stdout


def test_the_command_refuses_a_folder_that_is_not_a_restore(tmp_path_factory):
    plain = tmp_path_factory.mktemp("plain")
    (plain / "notes.txt").write_text("x")
    out = _run(plain)
    assert out.returncode == 2
    assert "not a folder made by scripts.restore" in out.stderr


def test_the_command_refuses_the_configured_live_data_dir(isolated_data_dir, tmp_path_factory):
    """Pointed at a restore output that is also where ANAM_DATA_DIR points, it refuses. The live
    store here is the test's own scratch store."""
    db.init_databases()
    out = _run(isolated_data_dir.parent, ANAM_DATA_DIR=str(isolated_data_dir.parent / "data"))
    assert out.returncode == 2
    assert "configured live store" in out.stderr
    out = _run(isolated_data_dir)
    assert out.returncode == 2
    assert "configured live store" in out.stderr


# --- each check, in process, on a copy -------------------------------------------------------

@pytest.fixture
def copy(restored, tmp_path, monkeypatch):
    """A copy of the restored folder with the configuration pointed at it, as the command does."""
    target = tmp_path / "copy"
    shutil.copytree(restored, target)
    monkeypatch.setenv("ANAM_DATA_DIR", str(target / "data"))
    monkeypatch.setenv("ANAM_ARTIFACT_DIR", str(target / "artifacts"))
    monkeypatch.setenv("ANAM_WORKSPACE_DIR", str(target / "workspace"))
    config.reload()
    vectors.reset_vector_store()
    monkeypatch.setattr(ollama, "is_available", lambda: True)
    monkeypatch.setattr(retrieval.ollama, "embed", _embed)
    yield target
    vectors.reset_vector_store()


def _by_name(lines) -> dict[str, checks.Line]:
    return {line.check: line for line in lines}


def test_every_check_passes_on_a_good_copy_and_the_probe_returns_hits(copy):
    lines = _by_name(checks.check_copy(copy))
    assert {n: line.status for n, line in lines.items()} == {
        "integrity": "PASS", "schema": "PASS", "archive guards": "PASS", "messages": "PASS",
        "startup": "PASS", "vectors": "PASS", "retrieval": "PASS"}
    assert "probe query ran" in lines["retrieval"].detail
    assert " 0 chunk(s) with no vector" in lines["vectors"].detail


def test_a_corrupt_database_fails_integrity(copy):
    path = copy / "data" / "working.db"
    data = bytearray(path.read_bytes())
    page = 4096
    for i in range(page * 2, min(len(data), page * 6)):
        data[i] = 0xAB
    path.write_bytes(bytes(data))
    assert checks.check_integrity(copy / "data").status == checks.FAIL


def test_a_wrong_schema_version_fails_the_schema_check(copy):
    conn = sqlite3.connect(copy / "data" / "working.db")
    conn.execute("INSERT INTO schema_version (version, name, applied_at) "
                 "VALUES (999, 'from the future', '2026-12-18')")
    conn.commit()
    conn.close()
    line = checks.check_schema(copy / "data")
    assert line.status == checks.FAIL
    assert "999" in line.detail


def test_a_missing_archive_guard_fails_the_guard_check(copy):
    conn = sqlite3.connect(copy / "data" / "archive.db")
    name = conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' LIMIT 1").fetchone()
    conn.execute(f'DROP TRIGGER "{name[0]}"')
    conn.commit()
    conn.close()
    line = checks.check_guards(copy / "data")
    assert line.status == checks.FAIL
    assert name[0] in line.detail


def test_message_counts_that_disagree_fail(copy):
    conn = sqlite3.connect(copy / "data" / "working.db")
    conn.execute("DROP TRIGGER messages_no_delete")     # a damaged copy, not a route production has
    conn.execute("DELETE FROM messages WHERE rowid = (SELECT MAX(rowid) FROM messages)")
    conn.commit()
    conn.close()
    line = checks.check_messages(copy / "data")
    assert line.status == checks.FAIL
    assert "must be equal" in line.detail


def test_a_failing_startup_fails_the_startup_check(copy, monkeypatch):
    from program.memory import capability

    def broken():
        raise RuntimeError("no FTS5 in this build")

    monkeypatch.setattr(capability, "probe", broken)
    line = checks.check_startup()
    assert line.status == checks.FAIL
    assert "no FTS5" in line.detail


def test_moltbook_tools_on_fail_the_startup_check(copy, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", "true")
    line = checks.check_startup()
    assert line.status == checks.FAIL
    assert "Moltbook tools are on" in line.detail


def test_a_missing_vector_fails_and_is_counted(copy):
    store = vectors.get_vector_store()
    with db.connection() as conn:
        chunk_id = conn.execute("SELECT id FROM chunks LIMIT 1").fetchone()[0]
    store.delete(chunk_id)
    line = checks.check_vectors()
    assert line.status == checks.FAIL
    assert " 1 chunk(s) with no vector" in line.detail
    assert "scripts.reconcile_vectors" in line.detail


def test_an_unreachable_ollama_skips_the_probe_and_is_not_a_failure(copy, monkeypatch):
    monkeypatch.setattr(ollama, "is_available", lambda: False)
    line = checks.check_retrieval()
    assert line.status == checks.SKIP
    assert "says nothing about the restore" in line.detail


def test_a_probe_whose_vector_leg_fails_fails(copy, monkeypatch):
    def down(text, **kwargs):
        raise ollama.OllamaError("embedding model missing")

    monkeypatch.setattr(retrieval.ollama, "embed", down)
    line = checks.check_retrieval()
    assert line.status == checks.FAIL
    assert "vector leg did not run" in line.detail


def test_the_result_line_says_pass_only_when_every_check_passed():
    """Review finding 13: PASS only when every check passed; a skip makes it INCOMPLETE and is
    named; a failure is FAIL whatever else was skipped."""
    good = checks.Line(checks.PASS, "integrity", "ok")
    skip = checks.Line(checks.SKIP, "retrieval", "Ollama is not reachable")
    skip2 = checks.Line(checks.SKIP, "vectors", "not compared")
    bad = checks.Line(checks.FAIL, "schema", "wrong version")

    assert checks.summary([good, good]) == "PASS (2 passed, 0 failed, 0 skipped)"
    assert checks.summary([good, skip]) == (
        "INCOMPLETE (1 passed, 0 failed, 1 skipped); NOT checked: retrieval")
    assert checks.summary([skip, good, skip2]) == (
        "INCOMPLETE (1 passed, 0 failed, 2 skipped); NOT checked: retrieval, vectors")
    assert checks.summary([good, skip, bad]) == (
        "FAIL (1 passed, 1 failed, 1 skipped); NOT checked: retrieval")
    assert checks.summary([bad]) == "FAIL (0 passed, 1 failed, 0 skipped)"
    for lines in ([good, skip], [skip], [good, skip, bad]):
        assert not checks.summary(lines).startswith("PASS")


def test_validate_refuses_and_accepts(restored, tmp_path):
    assert checks.validate(restored, [tmp_path / "elsewhere"]) == restored.resolve()
    with pytest.raises(checks.RestoreCheckError, match="live store"):
        checks.validate(restored, [restored / "data"])
    with pytest.raises(checks.RestoreCheckError, match="not a folder made by scripts.restore"):
        checks.validate(restored / "data", [tmp_path / "elsewhere"])
