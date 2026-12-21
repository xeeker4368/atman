"""The embedding or the vector write failing partway through chunking (test plan 2026-12-20,
section 2b; Job U2).

A conversation with three sealed groups, chunked against the real scratch vector store, with
one failure injected: the embedding of the second group, or the vector write of the second group
after its row is in. Then a healthy second pass. Every group must end with exactly one row and
one vector; for an embedding failure, each group's text is embedded once. The same two through
``idle.close_idle_conversations``, where the conversation must not be marked chunked until both
exist. And the upload path: an upload whose embedding fails, then the same bytes uploaded again
(review finding 5, fixed: the second upload indexes the stored row, and a healthy duplicate
indexes nothing new).
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from program import auth, config
from program.api.app import create_app
from program.artifacts import indexing, ingest
from program.engine import ollama
from program.memory import chunking, db, idle, retrieval, vectors
from tests.test_upload_images import _embedding, png_bytes

SECRET = "fault-checkpoint-signing-secret-0123456789"
PASSWORD = "fault horse battery staple"
NOW = datetime(2026, 9, 1, 12, 0, 0, tzinfo=timezone.utc)
_n = itertools.count()


class Embedder:
    """Embeds; fails the ``fail_on``-th call (1-based) once. Records every text it embedded."""

    def __init__(self):
        self.calls = 0
        self.fail_on: int | None = None
        self.embedded: list[str] = []

    def __call__(self, text, **kwargs):
        self.calls += 1
        if self.fail_on is not None and self.calls == self.fail_on:
            self.fail_on = None
            raise ollama.OllamaUnreachable("injected: the embedder is down")
        self.embedded.append(text)
        return _embedding(text)


@pytest.fixture
def embedder(isolated_data_dir, monkeypatch):
    fake = Embedder()
    monkeypatch.setattr(ollama, "embed", fake)
    db.init_databases()
    return fake


def _conversation(*, groups: int, minutes_ago: int = 0) -> str:
    """Complete turns big enough that each seals a group of its own, plus an open one."""
    existing = db.get_user_by_name("Lyle")
    user_id = existing["id"] if existing else db.create_user("Lyle", role="admin")
    conversation_id = db.start_conversation(user_id)
    stamp = NOW - timedelta(minutes=minutes_ago)
    turns = groups + 1  # the last group stays open for a checkpoint
    for i in range(turns):
        n = next(_n)
        at = stamp - timedelta(seconds=(turns - i) * 4)
        db.save_message(conversation_id, user_id, "user", f"marker{n} " + "alpha " * 230,
                        timestamp=at.isoformat())
        db.save_message(conversation_id, user_id, "assistant", f"reply{n} " + "beta " * 280,
                        timestamp=(at + timedelta(seconds=1)).isoformat())
    return conversation_id


def _chunks(conversation_id: str) -> list[tuple[str, str]]:
    with db.connection() as conn:
        return [(r["id"], r["text"]) for r in conn.execute(
            "SELECT id, text FROM chunks WHERE conversation_id = ? ORDER BY chunk_index",
            (conversation_id,))]


def _chunked(conversation_id: str) -> bool:
    return bool(db.get_conversation(conversation_id)["chunked"])


class FailingWrite:
    """Wraps the store's ``upsert`` so the ``fail_on``-th write raises, after its row is in."""

    def __init__(self, store, fail_on: int):
        self.store, self.real, self.fail_on, self.calls = store, store.upsert, fail_on, 0

    def __call__(self, chunk_id, vector, metadata):
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("injected: the vector store refused the write")
        return self.real(chunk_id, vector, metadata)


def _all_whole(conversation_id: str, groups: int) -> None:
    store = vectors.get_vector_store()
    rows = _chunks(conversation_id)
    assert len(rows) == groups, rows
    assert all(store.has(chunk_id) for chunk_id, _ in rows), "a row with no vector"


# --- through a checkpoint ----------------------------------------------------------------------


def test_an_embedding_failure_on_the_second_group_is_completed_by_the_next_checkpoint(embedder):
    conversation_id = _conversation(groups=3)
    embedder.fail_on = 2
    with pytest.raises(ollama.OllamaUnreachable):
        chunking.checkpoint_conversation(conversation_id)
    assert len(_chunks(conversation_id)) == 1, "the first group stands, nothing half-written"

    result = chunking.checkpoint_conversation(conversation_id)

    assert (result.chunks_written, result.vectors_repaired) == (2, 0)
    _all_whole(conversation_id, 3)
    texts = [text for _, text in _chunks(conversation_id)]
    assert sorted(embedder.embedded) == sorted(texts), "each group's text embedded once"


def test_a_vector_write_failing_after_its_row_is_repaired_by_the_next_checkpoint(
        embedder, monkeypatch):
    conversation_id = _conversation(groups=3)
    store = vectors.get_vector_store()
    monkeypatch.setattr(store, "upsert", FailingWrite(store, fail_on=2))
    with pytest.raises(RuntimeError, match="injected"):
        chunking.checkpoint_conversation(conversation_id)
    rows = _chunks(conversation_id)
    assert len(rows) == 2 and not store.has(rows[1][0]), "the row is in, its vector is not"

    result = chunking.checkpoint_conversation(conversation_id)

    assert (result.chunks_written, result.vectors_repaired) == (1, 1)
    _all_whole(conversation_id, 3)


# --- through the idle close --------------------------------------------------------------------


def test_an_embedding_failure_at_idle_close_leaves_it_unchunked_until_the_retry(embedder):
    conversation_id = _conversation(groups=3, minutes_ago=180)
    embedder.fail_on = 2
    with pytest.raises(Exception, match="injected"):
        idle.close_idle_conversations(now=NOW)
    assert db.get_conversation(conversation_id)["ended_at"] is not None
    assert not _chunked(conversation_id), "marked chunked with a group missing"
    assert len(_chunks(conversation_id)) == 1

    drained = idle.drain_recovery_queue(limit=5)

    assert drained.chunked == 1 and _chunked(conversation_id)
    _all_whole(conversation_id, 4)  # at close, the open tail is sealed too
    texts = [text for _, text in _chunks(conversation_id)]
    assert sorted(embedder.embedded) == sorted(texts), "each group's text embedded once"


def test_a_vector_write_failure_at_idle_close_leaves_it_unchunked_until_the_retry(
        embedder, monkeypatch):
    conversation_id = _conversation(groups=3, minutes_ago=180)
    store = vectors.get_vector_store()
    monkeypatch.setattr(store, "upsert", FailingWrite(store, fail_on=2))
    with pytest.raises(Exception, match="injected"):
        idle.close_idle_conversations(now=NOW)
    assert not _chunked(conversation_id), "marked chunked with a vector missing"

    drained = idle.drain_recovery_queue(limit=5)

    assert drained.chunked == 1 and _chunked(conversation_id)
    _all_whole(conversation_id, 4)


# --- the upload path (finding 5) ---------------------------------------------------------------


@pytest.fixture
def client(embedder, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    config.reload()
    auth.throttle.reset()
    monkeypatch.setattr(indexing.ollama, "embed", embedder)
    monkeypatch.setattr(retrieval.ollama, "embed", embedder)
    monkeypatch.setattr(ingest.ollama, "chat", lambda messages, **kw: {
        "model": "stub-model:1b",
        "message": {"role": "assistant", "content": "A plain red rectangle."}})
    db.set_password_hash(db.create_user("Lyle", role="admin"), auth.hash_password(PASSWORD))
    test_client = TestClient(create_app())
    token = test_client.post("/api/login", json={"name": "Lyle", "password": PASSWORD})
    test_client.headers["Authorization"] = f"Bearer {token.json()['token']}"
    yield test_client
    auth.throttle.reset()


UPLOADS = {
    "text": ("ferns.txt", b"Ferns unroll their fronds in spring. " * 20, "text/plain"),
    "image": ("red.png", png_bytes(), "image/png"),
}


@pytest.mark.parametrize("kind", list(UPLOADS))
def test_an_upload_whose_embedding_failed_is_indexed_when_uploaded_again(client, embedder,
                                                                         kind):
    embedder.fail_on = embedder.calls + 1
    first = client.post("/api/upload", files={"file": UPLOADS[kind]})
    assert first.status_code == 503, first.text
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0

    second = client.post("/api/upload", files={"file": UPLOADS[kind]})

    assert second.status_code == 200, second.text
    with db.connection() as conn:
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        artifacts = conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0]
    assert artifacts == 1, "the second upload is not a second row"
    assert chunks >= 1, f"still {chunks} chunks; the second upload said {second.json()}"
    assert second.json()["chunks_indexed"] == chunks
    assert vectors.get_vector_store().count() == chunks, "each chunk has its vector"


@pytest.mark.parametrize("kind", list(UPLOADS))
def test_a_healthy_duplicate_upload_indexes_nothing_new(client, embedder, kind):
    first = client.post("/api/upload", files={"file": UPLOADS[kind]})
    assert first.status_code == 200, first.text
    with db.connection() as conn:
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert chunks >= 1
    calls = embedder.calls

    second = client.post("/api/upload", files={"file": UPLOADS[kind]})

    assert second.status_code == 200, second.text
    assert second.json()["duplicate_of"] == first.json()["artifact_id"]
    assert second.json()["chunks_indexed"] == chunks, "reports the existing chunks"
    assert embedder.calls == calls, "nothing was embedded again"
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == chunks
        assert conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 1
    assert vectors.get_vector_store().count() == chunks
