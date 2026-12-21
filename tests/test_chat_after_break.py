"""The first message after a break can retrieve the previous conversation (review finding 1).

Through the real route (``POST /api/chat``), the real turn, real chunking and real retrieval on
a scratch store; only the model and the embedder are stubbed. Before the fix the idle sweep ran
only after the response, so the first turn of a new conversation retrieved while the previous
one was still open, its only group unsealed and in no chunk: the fact was not in the prompt.
``idle_close_minutes`` is set to 0 so "after a break" needs no clock.
"""

from __future__ import annotations

import hashlib

import pytest
from fastapi.testclient import TestClient

from program import auth, config
from program.api.app import create_app
from program.engine import loop
from program.memory import chunking, db, idle, retrieval

SECRET = "after-break-signing-secret-0123456789"
PASSWORD = "after break battery staple"
FACT = "The spare shed key hangs behind the heron calendar."


def _embedding(text, **kwargs):
    digest = hashlib.sha256(text.encode()).digest()
    return [(digest[i % len(digest)] / 255.0) for i in range(768)]


class Model:
    """Answers every call; keeps each call's messages."""

    def __init__(self):
        self.calls: list[list[dict]] = []

    def __call__(self, messages, *, model=None, options=None, tools=None, timeout=None):
        self.calls.append(messages)
        return {"message": {"role": "assistant", "content": "Noted."}}

    def saw(self, text: str, since: int = 0) -> bool:
        return any(text in (m.get("content") or "")
                   for call in self.calls[since:] for m in call)


@pytest.fixture
def setup(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    config.reload()
    auth.throttle.reset()
    monkeypatch.setattr(config, "idle_close_minutes", lambda: 0)
    monkeypatch.setattr(chunking.ollama, "embed", _embedding)
    monkeypatch.setattr(retrieval.ollama, "embed", _embedding)
    model = Model()
    monkeypatch.setattr(loop.ollama, "chat", model)
    db.init_databases()
    users = {}
    for name, role in (("Lyle", "admin"), ("Jodie", "user")):
        users[name] = db.create_user(name, role=role)
        db.set_password_hash(users[name], auth.hash_password(PASSWORD))
    client = TestClient(create_app())
    headers = {}
    for name in users:
        token = client.post("/api/login", json={"name": name, "password": PASSWORD})
        headers[name] = {"Authorization": f"Bearer {token.json()['token']}"}
    yield client, headers, users, model
    auth.throttle.reset()


def _say(client, headers, message, conversation_id=None):
    response = client.post("/api/chat", headers=headers,
                           json={"message": message, "conversation_id": conversation_id})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_first_message_after_a_break_retrieves_the_previous_conversation(setup):
    client, headers, _, model = setup
    earlier = _say(client, headers["Lyle"], FACT)["conversation_id"]
    assert db.get_conversation(earlier)["ended_at"] is None, "open after its own turn"
    assert db.get_conversation_chunks(earlier) == [], "its only group is unsealed"

    before = len(model.calls)
    later = _say(client, headers["Lyle"], "Where does the spare shed key hang?")

    assert later["conversation_id"] != earlier
    assert db.get_conversation(earlier)["ended_at"] is not None
    assert db.get_conversation_chunks(earlier), "closed and chunked before the turn"
    assert model.saw(FACT, since=before), (
        "the earlier conversation's text did not reach the first turn after the break")


def test_the_conversation_being_continued_is_not_closed_by_the_pre_turn_sweep(setup):
    client, headers, _, _ = setup
    first = _say(client, headers["Lyle"], FACT)["conversation_id"]

    again = _say(client, headers["Lyle"], "And the bike lock?", conversation_id=first)

    assert again["conversation_id"] == first and again["new_conversation"] is False
    assert db.get_conversation(first)["ended_at"] is None


def test_the_pre_turn_sweep_closes_only_the_speakers_conversations(setup, monkeypatch):
    client, headers, users, _ = setup
    seen = []
    real = idle.close_idle_conversations

    def spy(*args, **kwargs):
        seen.append(kwargs.get("user_id"))
        return real(*args, **kwargs)

    monkeypatch.setattr(idle, "close_idle_conversations", spy)
    _say(client, headers["Jodie"], "Hello there.")

    assert seen[0] == users["Jodie"], "the first sweep is the pre-turn one, the speaker's own"
    assert seen[1] is None, "the after-response sweep still covers everyone"


def test_a_failed_pre_turn_sweep_does_not_fail_the_turn(setup, monkeypatch):
    client, headers, _, _ = setup
    earlier = _say(client, headers["Lyle"], FACT)["conversation_id"]

    def unreachable(text, **kwargs):
        raise chunking.ollama.OllamaUnreachable("nothing is listening")

    monkeypatch.setattr(chunking.ollama, "embed", unreachable)
    monkeypatch.setattr(retrieval.ollama, "embed", unreachable)
    response = client.post("/api/chat", headers=headers["Lyle"],
                           json={"message": "Where does the key hang?"})

    assert response.status_code == 200, response.text
    assert db.get_conversation(earlier)["ended_at"] is not None
    assert db.get_conversation(earlier)["chunked"] == 0, "waits in the recovery queue"


def test_a_sweep_given_a_user_leaves_other_peoples_idle_conversations_open(setup):
    _, _, users, _ = setup
    lyles = db.start_conversation(users["Lyle"])
    jodies = db.start_conversation(users["Jodie"])

    result = idle.close_idle_conversations(user_id=users["Lyle"])

    assert result.closed_ids == [lyles]
    assert db.get_conversation(jodies)["ended_at"] is None
