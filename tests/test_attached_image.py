"""An attached image's bytes in the Ollama payload (decision #47, U2, item 5).

**These tests read the payload, never the reply.** The U2 scoping check found that a turn
whose image is missing gets a confident, false description of it, so a reply that mentions
the image proves nothing.
"""

from __future__ import annotations

import base64
import io

import pytest
from PIL import Image

from program import config
from program.artifacts import images, ingest
from program.engine import loop, prompt, turn
from program.settings.permissions import Actor, Role
from tests.test_upload_images import ChatStub, _embedding, png_bytes


@pytest.fixture
def store(isolated_data_dir, monkeypatch):
    from program.artifacts import indexing
    from program.memory import db, retrieval

    config.reload()
    monkeypatch.setattr(indexing.ollama, "embed", _embedding)
    monkeypatch.setattr(retrieval.ollama, "embed", _embedding)
    db.init_databases()
    lyle = db.create_user("Lyle", role="admin")
    monkeypatch.setattr(turn.retrieval, "search", lambda query: None)
    return Actor(user_id=lyle, name="Lyle", role=Role.ADMIN)


def upload(monkeypatch, actor, data, name="square.png"):
    monkeypatch.setattr(ingest.ollama, "chat", ChatStub())
    return ingest.ingest(data, name, actor.user_id).artifact_id


class Model:
    """Records every main-loop call's messages. Tool calls first, if any, then an answer."""

    def __init__(self, monkeypatch, *replies):
        self.calls: list[list[dict]] = []
        self.replies = replies or ({"role": "assistant", "content": "Answered."},)

        def fake(messages, *, model=None, options=None, tools=None, timeout=None):
            if messages and messages[0]["role"] == "system" and "You are talking with" in (
                    messages[0]["content"]):
                self.calls.append([dict(m) for m in messages])
                reply = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
            else:  # the gate's classifier
                reply = {"role": "assistant", "content": '{"findings": []}'}
            return {"message": reply}

        monkeypatch.setattr(loop.ollama, "chat", fake)

    def carrying(self, call: int) -> list[int]:
        return [i for i, m in enumerate(self.calls[call]) if "images" in m]


def _expected_copy(data: bytes) -> str:
    return base64.b64encode(images.prepare_for_model(data, "image/png").data).decode("ascii")


def test_the_image_is_on_exactly_this_turns_user_message(store, monkeypatch):
    data = png_bytes(size=(320, 160))
    artifact = upload(monkeypatch, store, data)
    model = Model(monkeypatch)

    turn.handle_user_message(store, "what is in this?", attachment_ids=[artifact])

    [call] = model.calls
    [index] = model.carrying(0)
    assert call[index]["role"] == "user" and call[index]["content"] == "what is in this?"
    assert index == len(call) - 1
    assert call[index]["images"] == [_expected_copy(data)]
    assert "images" not in call[0], "the image went on the system message"


def test_the_image_rides_every_call_of_the_turns_tool_loop(store, monkeypatch):
    artifact = upload(monkeypatch, store, png_bytes())
    calls = {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "memory_search", "arguments": {"query": "square"}}}]}
    monkeypatch.setattr(turn.retrieval, "search", lambda query: None)
    model = Model(monkeypatch, calls, {"role": "assistant", "content": "Answered."})

    turn.handle_user_message(store, "look", attachment_ids=[artifact])

    assert len(model.calls) == 2
    for number, call in enumerate(model.calls):
        [index] = model.carrying(number)
        assert call[index]["role"] == "user" and call[index]["content"] == "look"
    assert [m["role"] for m in model.calls[1][-2:]] == ["assistant", "tool"]


def test_a_later_turn_carries_no_image(store, monkeypatch):
    artifact = upload(monkeypatch, store, png_bytes())
    model = Model(monkeypatch)
    first = turn.handle_user_message(store, "look", attachment_ids=[artifact])

    turn.handle_user_message(store, "and now?", first.conversation_id)

    assert model.carrying(0) and not model.carrying(1)
    assert all("images" not in m for m in model.calls[1])
    assert "attached an image" not in model.calls[1][0]["content"]


def test_no_attachment_sends_no_image(store, monkeypatch):
    model = Model(monkeypatch)
    turn.handle_user_message(store, "hello")
    assert model.carrying(0) == []


def test_an_image_that_was_not_described_sends_no_image(store, monkeypatch):
    """Over the pixel cap at upload: stored metadata_only, never described, so not shown."""
    monkeypatch.setattr(config, "ingestion_max_image_pixels", lambda: 100)
    artifact = upload(monkeypatch, store, png_bytes(size=(40, 20)))
    model = Model(monkeypatch)

    turn.handle_user_message(store, "look", attachment_ids=[artifact])

    assert model.carrying(0) == []
    system = model.calls[0][0]["content"]
    assert "It could not be read:" in system and "You can see it" not in system


def test_an_image_whose_original_is_gone_sends_no_image_and_says_so(store, monkeypatch):
    from program.artifacts import kinds
    from program.memory import db

    artifact = upload(monkeypatch, store, png_bytes())
    row = db.get_artifact(artifact)
    (kinds.root_for(row["artifact_type"]) / row["storage_path"]).unlink()
    model = Model(monkeypatch)

    turn.handle_user_message(store, "look", attachment_ids=[artifact])

    assert model.carrying(0) == []
    assert f"It could not be read: {turn.IMAGE_UNOPENED_NOTE}." in model.calls[0][0]["content"]


def test_the_copy_is_rederived_downscaled_from_the_original(store, monkeypatch):
    monkeypatch.setattr(config, "ingestion_image_max_edge", lambda: 64)
    artifact = upload(monkeypatch, store, png_bytes(size=(640, 320)))
    model = Model(monkeypatch)

    turn.handle_user_message(store, "look", attachment_ids=[artifact])

    [index] = model.carrying(0)
    sent = Image.open(io.BytesIO(base64.b64decode(model.calls[0][index]["images"][0])))
    assert sent.size == (64, 32)


def test_one_image_is_priced_at_the_constant():
    assert prompt.IMAGE_TOKENS == 338
    with_image = prompt.assemble_turn([{"role": "user", "content": "x"}], "",
                                      current_turn_start=0, with_image=True)
    without = prompt.assemble_turn([{"role": "user", "content": "x"}], "",
                                   current_turn_start=0)
    assert with_image.budget.image_tokens == 338 and without.budget.image_tokens == 0
    assert without.budget.history_tokens - with_image.budget.history_tokens == 338
    assert with_image.current_message_index == 0
