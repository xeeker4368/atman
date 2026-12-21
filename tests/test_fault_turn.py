"""Ollama failing at each step of a turn (test plan 2026-12-20, section 2a; Job U2).

A turn through the chat route, with a stubbed model: one ``creative_write`` round, so it makes
the query embedding, a main call that asks for the tool, the tool's own embedding, a second main
call, the gate's classifier call and the correction calls (deferred to the worker, after the
response). A counter wraps ``ollama.chat`` and ``ollama.embed``; for N from 1 to the number of
calls a clean turn makes, the Nth call raises each of ``OllamaUnreachable``, ``OllamaTimeout``,
``OllamaOutputTruncated`` (main calls only), ``OllamaResponseError`` and a bare
``requests.RequestException``.

After each, by direct SQL on the scratch store: the archive's and the working store's copies of
``messages`` are equal; no assistant row stands without its user row; no turn lock is held; the
next turn in the same conversation works; the route answered 200 or 503; and a creative piece
that was saved is findable from the conversation (an assistant message's trace names it).
Review findings 3 and 25, once strict xfails here, are fixed: every cell passes.
"""

from __future__ import annotations

import sqlite3

import pytest
import requests
from fastapi.testclient import TestClient

from program import auth, config
from program.api.app import create_app
from program.engine import correction_jobs, ollama, turn_locks
from program.memory import db
from tests.test_upload_images import _embedding

SECRET = "fault-turn-signing-secret-0123456789abcdef"
PASSWORD = "fault horse battery staple"
PIECE = "Fronds unroll at dawn,\nspores drift where the light falls short,\nthe shed stays green."


class Script:
    """The stubbed model. ``fail_at`` is the 1-based call to fail and ``error`` what it raises."""

    def __init__(self):
        self.calls: list[str] = []
        self.fail_at: int | None = None
        self.error: BaseException | None = None
        self.main = 0

    def _count(self, kind: str) -> None:
        self.calls.append(kind)
        if self.fail_at is not None and len(self.calls) == self.fail_at:
            raise self.error

    def chat(self, messages, *, model=None, options=None, tools=None, timeout=None, **_):
        first = (messages[0].get("content") or "") if messages else ""
        if "You are talking with" in first:
            self.main += 1
            # The first main call of each turn asks for the tool; the next answers.
            asks = (tools is not None and "poem" in (messages[-1].get("content") or "")
                    and messages[-1].get("role") == "user")
            self._count("main (asks for creative_write)" if asks else "main (answers)")
            if asks:
                return {"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "creative_write",
                                  "arguments": {"text": PIECE, "title": "Ferns"}}}]}}
            return {"message": {"role": "assistant", "content": "I wrote a short poem."}}
        self._count("classifier")
        return {"message": {"role": "assistant", "content": "NONE"}}

    def embed(self, text, **kwargs):
        self._count("embed")
        return _embedding(text)


@pytest.fixture
def script(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    config.reload()
    auth.throttle.reset()
    db.init_databases()
    db.set_password_hash(db.create_user("Lyle", role="admin"), auth.hash_password(PASSWORD))
    stub = Script()
    monkeypatch.setattr(ollama, "chat", stub.chat)
    monkeypatch.setattr(ollama, "embed", stub.embed)
    yield stub
    auth.throttle.reset()


def _client() -> tuple[TestClient, dict]:
    client = TestClient(create_app(), raise_server_exceptions=False)
    token = client.post("/api/login", json={"name": "Lyle", "password": PASSWORD}).json()["token"]
    return client, {"Authorization": f"Bearer {token}"}


def _turn(client, header, message, conversation_id=None):
    body = {"message": message}
    if conversation_id:
        body["conversation_id"] = conversation_id
    response = client.post("/api/chat", json=body, headers=header)
    correction_jobs.drain()
    return response


#: The calls one clean turn makes, in order: fixed here so the parametrisation is known at
#: collection. ``test_a_clean_turn_makes_the_calls_the_parametrisation_assumes`` fails if the
#: turn changes shape.
CENSUS = [
    "embed",                              # the query embedding
    "main (asks for creative_write)",
    "embed",                              # creative_write indexes the piece
    "main (answers)",
    "classifier",                         # the gate
    "classifier",                         # corrections: the person's own
    "classifier",                         # corrections: the entity's own
]


FIRST = "My fern by the shed has started to unroll its fronds."
ASK = "Write me a short poem about ferns and keep it."


def _opened(script, client, header) -> str:
    """A first, tool-free turn, so the fault turn has history and correction candidates."""
    response = _turn(client, header, FIRST)
    assert response.status_code == 200, response.text
    script.calls.clear()
    return response.json()["conversation_id"]


def test_a_clean_turn_makes_the_calls_the_parametrisation_assumes(script):
    client, header = _client()
    conversation = _opened(script, client, header)
    response = _turn(client, header, ASK, conversation)
    assert response.status_code == 200, response.text
    assert script.calls == CENSUS


def _rows(path, sql):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


ERRORS = {
    "unreachable": lambda: ollama.OllamaUnreachable("injected: nothing is listening"),
    "timeout": lambda: ollama.OllamaTimeout("injected: no answer in time"),
    "truncated": lambda: ollama.OllamaOutputTruncated("injected: num_predict reached"),
    "response error": lambda: ollama.OllamaResponseError("injected: unusable payload"),
    "bare RequestException": lambda: requests.RequestException("injected: bare"),
}


def _cells():
    for n, kind in enumerate(CENSUS, start=1):
        for name in ERRORS:
            if name == "truncated" and not kind.startswith("main"):
                continue  # truncation is a main-call event only
            yield n, kind, name


# Review findings 3 and 25 were strict xfails here (the five failures after the tool round, and
# the bare RequestException on the first main call); fixed in Job V2, every cell must pass.
CELLS = [pytest.param(n, kind, error,
                      id=f"call{n}-{kind.split()[0]}-{error.replace(' ', '_')}")
         for n, kind, error in _cells()]


def _messages(path) -> list[tuple]:
    return _rows(path, "SELECT id, conversation_id, user_id, role, content, tool_trace, "
                       "timestamp FROM messages ORDER BY timestamp, id")


def _stores_agree_and_are_whole():
    """The stop conditions: one store only, an orphan reply, a corrupt file or a held lock."""
    for path in (db.working_path(), db.archive_path()):
        assert _rows(path, "PRAGMA integrity_check") == [("ok",)], path
    working, archive = _messages(db.working_path()), _messages(db.archive_path())
    assert working == archive, "a message in one store only"
    by_conversation: dict[str, list[str]] = {}
    for _, conversation, _, role, *_ in working:
        by_conversation.setdefault(conversation, []).append(role)
    for roles in by_conversation.values():
        for i, role in enumerate(roles):
            assert role == "user" or (i > 0 and roles[i - 1] == "user"), roles
    assert not turn_locks.any_held(), "a turn lock is still held"


@pytest.mark.parametrize("n, kind, error", CELLS)
def test_a_failure_at_each_call_leaves_the_turn_whole(script, n, kind, error):
    client, header = _client()
    conversation = _opened(script, client, header)
    script.fail_at, script.error = n, ERRORS[error]()
    response = _turn(client, header, ASK, conversation)
    assert len(script.calls) >= n and script.calls[n - 1] == kind, script.calls
    script.fail_at = None

    _stores_agree_and_are_whole()

    after = _turn(client, header, "Thank you.", conversation)
    assert after.status_code == 200, after.text
    assert after.json()["conversation_id"] == conversation
    _stores_agree_and_are_whole()

    assert response.status_code in (200, 503), response.text

    pieces = [row[0] for row in _rows(
        db.working_path(), "SELECT id FROM artifacts WHERE artifact_type = 'creative_writing'")]
    traces = " ".join(t for (t,) in _rows(
        db.archive_path(), "SELECT tool_trace FROM messages WHERE tool_trace IS NOT NULL"))
    for piece in pieces:
        assert piece in traces, f"creative piece {piece[:8]} saved; no reply's trace names it"



def _replies(conversation):
    return _rows(db.archive_path(), "SELECT content, tool_trace FROM messages WHERE role = "
                 f"'assistant' AND conversation_id = '{conversation}' ORDER BY timestamp, id")


def test_a_failure_after_the_tool_round_keeps_an_empty_reply_the_next_turn_is_told_of(script):
    """Finding 3: the kept reply has no words in it, and the next turn's earlier-tools list
    names the call that ran."""
    from program.engine import earlier_tools

    client, header = _client()
    conversation = _opened(script, client, header)
    script.fail_at, script.error = CENSUS.index("main (answers)") + 1, ERRORS["timeout"]()
    assert _turn(client, header, ASK, conversation).status_code == 503
    script.fail_at = None

    content, trace = _replies(conversation)[-1]
    assert content == "" and "creative_write" in trace
    listing = earlier_tools.system_list(db.get_conversation_messages(conversation))
    assert "creative_write" in listing


def test_a_failure_before_any_tool_ran_keeps_no_reply(script):
    client, header = _client()
    conversation = _opened(script, client, header)
    before = len(_replies(conversation))
    script.fail_at, script.error = CENSUS.index("main (asks for creative_write)") + 1, \
        ERRORS["timeout"]()
    assert _turn(client, header, ASK, conversation).status_code == 503

    assert len(_replies(conversation)) == before, "the question stays unanswered, as before"
