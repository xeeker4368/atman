"""A damaged vector store stops startup with a message, and one command rebuilds it (finding 22).

The damage is real: a store large enough to have an index on disk, with that index's header cut
short, makes Chroma's native code crash the process that reads it. So nothing here opens it in
the test process; that is the point of the check. The crash is real, but the child turns it into an
exit code (``vectors.CRASH_QUIETLY``), so macOS shows no crash dialog.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from program import config
from program.api.app import create_app
from program.engine import ollama
from program.memory import chunking, db, reconcile, retrieval, vectors
from scripts import reconcile_vectors as command
from tests.test_retrieval_eval import bag_of_words

#: Chroma writes its index to disk every 1,000 vectors.
ENOUGH = 1100
_MAKE = """
import random, sys, chromadb
store = chromadb.PersistentClient(path=sys.argv[1]).get_or_create_collection(
    "chunks", embedding_function=None, metadata={"hnsw:space": "cosine"})
rng = random.Random(1)
for start in range(0, %d, 100):
    ids = [f"c{n}" for n in range(start, start + 100)]
    store.upsert(ids=ids, embeddings=[[rng.random() for _ in range(768)] for _ in ids])
""" % ENOUGH


@pytest.fixture(scope="module")
def healthy(tmp_path_factory):
    folder = tmp_path_factory.mktemp("vectors") / "chromadb"
    subprocess.run([sys.executable, "-c", _MAKE, str(folder)], check=True, timeout=120)
    return folder


@pytest.fixture
def store(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", "test-signing-secret-that-is-long-enough")
    config.reload()
    vectors.reset_vector_store()
    db.init_databases()
    yield Path(vectors.chroma_path())
    vectors.reset_vector_store()


def _damage(healthy, store, name="header.bin", keep=33):
    shutil.copytree(healthy, store)
    [index] = store.glob(f"*/{name}")
    index.write_bytes(index.read_bytes()[:keep])


def _bytes(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


# --- the check --------------------------------------------------------------------------------


@pytest.fixture
def exits(monkeypatch):
    """The exit code of every process the check starts."""
    codes, run = [], subprocess.run

    def spy(*args, **kwargs):
        done = run(*args, **kwargs)
        codes.append(done.returncode)
        return done

    monkeypatch.setattr(vectors, "subprocess", SimpleNamespace(
        run=spy, TimeoutExpired=subprocess.TimeoutExpired))
    return codes


def test_a_store_that_crashes_whoever_opens_it_is_refused_by_name(healthy, store, exits):
    _damage(healthy, store)
    with pytest.raises(vectors.VectorStoreDamaged) as refused:
        vectors.check_opens()
    said = str(refused.value)
    assert "killed by signal" in said and str(store) in said
    assert vectors.REBUILD_COMMAND in said and "No memory is lost" in said
    assert len(exits) == 1 and exits[0] in vectors.CRASH_SIGNALS, "it exited: no crash dialog"


@pytest.mark.parametrize("number", vectors.CRASH_SIGNALS)
def test_each_crash_signal_becomes_an_exit_code_and_the_same_refusal(
        store, monkeypatch, exits, number):
    store.mkdir()
    (store / "something").touch()
    monkeypatch.setattr(vectors, "_OPEN_AND_COUNT",
                        f"import os; os.kill(os.getpid(), {int(number)})")
    with pytest.raises(vectors.VectorStoreDamaged, match=f"killed by signal {int(number)}\\)"):
        vectors.check_opens()
    assert exits == [number]


def test_a_process_that_a_signal_really_kills_is_still_refused(store, monkeypatch, exits):
    """What the check read before, and still reads if the crash cannot be turned into an exit."""
    store.mkdir()
    (store / "something").touch()
    monkeypatch.setattr(vectors, "_OPEN_AND_COUNT", "import os; os.kill(os.getpid(), 9)")
    with pytest.raises(vectors.VectorStoreDamaged, match=r"killed by signal 9\)"):
        vectors.check_opens()
    assert exits == [-9]


def test_the_server_refuses_to_start_on_it_instead_of_crashing(healthy, store):
    _damage(healthy, store)
    with pytest.raises(vectors.VectorStoreDamaged):
        with TestClient(create_app()):
            pytest.fail("it started")


def test_a_store_that_fails_without_crashing_is_refused_with_its_reason(healthy, store):
    _damage(healthy, store, "index_metadata.pickle")
    with pytest.raises(vectors.VectorStoreDamaged, match="cannot be opened .*Error"):
        vectors.check_opens()


def test_a_healthy_store_passes_and_the_server_starts(healthy, store):
    shutil.copytree(healthy, store)
    with TestClient(create_app()) as client:
        assert client.get("/api/health").status_code == 200


def test_a_store_not_made_yet_starts_no_process(store, monkeypatch):
    monkeypatch.setattr(vectors.subprocess, "run", lambda *a, **k: 1 / 0)
    vectors.check_opens()
    store.mkdir()
    vectors.check_opens()


def test_a_check_that_takes_too_long_is_logged_and_not_a_refusal(
        healthy, store, monkeypatch, caplog):
    shutil.copytree(healthy, store)
    monkeypatch.setattr(vectors, "_CHECK_TIMEOUT_SECONDS", 0.01)
    vectors.check_opens()
    assert "was not checked" in caplog.text


# --- the command ------------------------------------------------------------------------------


def _run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["reconcile_vectors", *args])
    return command.main()


@pytest.fixture
def remembered(store, monkeypatch):
    """Three conversations, chunked, whose vectors are then lost with the store."""
    monkeypatch.setattr(ollama, "embed", lambda text, *a, **k: bag_of_words(text))
    user = db.create_user("Lyle")
    for word in ("kettle", "harbour", "bicycle"):
        cid = db.start_conversation(user)
        db.save_message(cid, user, "user", f"Tell me about the {word}.")
        db.save_message(cid, user, "assistant", f"The {word} is blue.")
        db.end_conversation(cid)
        chunking.finalise_conversation(cid)
    vectors.reset_vector_store()
    shutil.rmtree(store)
    return store


def test_rebuild_moves_the_damaged_store_aside_and_makes_every_vector_again(
        healthy, remembered, monkeypatch, capsys):
    _damage(healthy, remembered)

    assert _run(monkeypatch) == 1, "without the flag it refuses, and does not crash"
    assert "refused:" in capsys.readouterr().err
    assert list(remembered.parent.glob("chromadb.damaged-*")) == []
    before = _bytes(remembered)     # after the check: Chroma may write a little as it opens

    assert _run(monkeypatch, "--rebuild") == 0
    out = capsys.readouterr().out
    [aside] = remembered.parent.glob("chromadb.damaged-*")
    assert _bytes(aside) == before, "moved, not opened, changed or deleted"
    assert str(aside) in out and "repaired       : 3" in out
    found = retrieval.search("harbour")
    assert found.vector.ran and "harbour" in found.results[0].text
    assert reconcile.reconcile_vectors(dry_run=True).missing == 0
    vectors.reset_vector_store()
    vectors.check_opens()


def test_rebuild_moves_nothing_when_there_is_nothing_to_rebuild_with(
        healthy, remembered, monkeypatch, capsys):
    _damage(healthy, remembered)
    before = _bytes(remembered)

    def down(*a, **k):
        raise ollama.OllamaUnreachable("Ollama is not running")

    monkeypatch.setattr(ollama, "embed", down)
    assert _run(monkeypatch, "--rebuild") == 1
    assert "Nothing was changed" in capsys.readouterr().err
    assert _bytes(remembered) == before
    assert list(remembered.parent.glob("chromadb.damaged-*")) == []


def test_a_dry_run_changes_nothing_and_a_limit_is_refused(healthy, remembered, monkeypatch):
    _damage(healthy, remembered)
    before = _bytes(remembered)
    assert _run(monkeypatch, "--rebuild", "--dry-run") == 0
    assert _bytes(remembered) == before
    with pytest.raises(SystemExit):
        _run(monkeypatch, "--rebuild", "--limit", "1")


def test_an_earlier_damaged_store_is_never_overwritten(store, monkeypatch):
    class Clock:
        @staticmethod
        def now():
            return datetime(2026, 12, 27, 1, 2, 3)

    monkeypatch.setattr(reconcile, "datetime", Clock)
    store.mkdir()
    assert reconcile.set_store_aside().name == "chromadb.damaged-20261227-010203"
    store.mkdir()
    with pytest.raises(FileExistsError):
        reconcile.set_store_aside()
    assert store.exists()
