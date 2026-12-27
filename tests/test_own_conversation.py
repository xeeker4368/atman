"""A turn's records leave out its own conversation while that is still sent (review finding 19)."""

from __future__ import annotations

import json

import pytest

from program import config
from program.engine import loop, turn
from program.integrity import classifier
from program.memory import chunking, db, retrieval
from program.settings.permissions import Actor, Role
from tests.test_retrieval_eval import bag_of_words
from tests.test_turn import _full_catalogue_schema_tokens, _reserved_beside_a_maximal_message


@pytest.fixture
def world(isolated_data_dir, monkeypatch):
    config.reload()
    monkeypatch.setattr(loop.ollama, "embed", lambda text, *a, **k: bag_of_words(text))
    monkeypatch.setattr(classifier, "classify", lambda prompt: "CONSISTENT")
    db.init_databases()
    lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
    old = _talk(lyle, "kettle", 3)
    db.end_conversation(old)
    chunking.finalise_conversation(old)
    now = _talk(lyle, "kettle and its lid", 20)
    chunking.checkpoint_conversation(now)
    return {"lyle": lyle, "old": old, "now": now}


def _talk(actor, about, exchanges, size=0):
    conversation = db.start_conversation(actor.user_id)
    for n in range(exchanges):
        text = f"the {about}, part {n}. " + "filler " * (size // 7)
        db.save_message(conversation, actor.user_id, "user", text,
                        timestamp=f"2026-12-27T10:{n:02d}:00+00:00")
        db.save_message(conversation, actor.user_id, "assistant", f"About the {about}: yes, {n}.",
                        timestamp=f"2026-12-27T10:{n:02d}:30+00:00")
    return conversation


def _whose(result):
    return {hit.conversation_id for hit in result.results}


def test_a_turn_does_not_get_its_own_conversation_back_as_records(world, monkeypatch):
    assert len(db.get_conversation_chunks(world["now"])) >= 2
    assert world["now"] in _whose(retrieval.search("the kettle")), "it would come back"
    seen = {}

    def answer(messages, **kwargs):
        seen["messages"] = messages
        return {"message": {"role": "assistant", "content": "Yes."}}

    monkeypatch.setattr(loop.ollama, "chat", answer)
    out = turn.handle_user_message(world["lyle"], "What about the kettle?", world["now"])
    assert out.conversation_id == world["now"]
    system = seen["messages"][0]["content"]
    records, sent = system[system.index("[record 1"):], str(seen["messages"][1:])
    assert "the kettle, part 0" in records, "another conversation is still offered"
    assert "its lid" not in records
    assert all(f"the kettle and its lid, part {n}." in sent for n in range(20)), "all still sent"


def test_a_conversation_too_long_to_send_gets_its_older_part_back(world):
    long = _talk(world["lyle"], "allotment", 40, size=2000)
    chunking.checkpoint_conversation(long)
    chunks = db.get_conversation_chunks(long)
    left_out = turn.still_sent_chunks(long)
    assert 0 < len(left_out) < len(chunks)
    # The oldest are offered again and the newest are not, with no gap between.
    assert [c["id"] in left_out for c in chunks] == sorted(c["id"] in left_out for c in chunks)

    room = turn._history_room()
    rows = db.get_conversation_messages(long)
    ids = [r["id"] for r in rows]
    for chunk in chunks:
        if chunk["id"] in left_out:
            newer = rows[ids.index(chunk["first_message_id"]):]
            assert sum(turn.history_window.estimate_message_tokens(m) for m in newer) <= room


def test_the_room_is_what_the_longest_message_was_sized_for(world):
    """The worst case ``chat.max_message_chars`` is derived from, recomputed by test_turn.py. That
    one prices every tool's schema, and this the tools a turn can offer."""
    reserved = _reserved_beside_a_maximal_message() - _full_catalogue_schema_tokens()
    schemas = turn.history_window.estimate_tokens_from_chars(
        len(json.dumps(turn.default_registry().ollama_schema())))
    exact = int(config.model_options()["num_ctx"]) - reserved - schemas
    assert exact - 150 <= turn._history_room() <= exact


def test_left_out_chunks_take_no_place_from_the_rest(world):
    everything = retrieval.search("the kettle", top_k=50)
    mine = {c["id"] for c in db.get_conversation_chunks(world["now"])}
    without = retrieval.search("the kettle", top_k=50, leave_out=mine)
    assert without.chunk_ids == [i for i in everything.chunk_ids if i not in mine]
    assert [h.bm25_rank for h in without.results if h.bm25_rank] == sorted(
        h.bm25_rank for h in without.results if h.bm25_rank)
    assert min(h.vector_rank for h in without.results) == 1


def test_a_leg_is_asked_for_as_many_more_as_are_left_out(world, monkeypatch):
    """With few candidates per leg, one's own chunks could otherwise fill them all."""
    monkeypatch.setenv("ANAM_RETRIEVAL_CANDIDATES_PER_LEG", "1")
    config.reload()
    mine = {c["id"] for c in db.get_conversation_chunks(world["now"])}
    assert _whose(retrieval.search("kettle and its lid", leave_out=mine)) == {world["old"]}
    # And no more than that come back: an id that is nowhere changes nothing.
    assert (retrieval.search("the kettle", leave_out={"nowhere"}).chunk_ids
            == retrieval.search("the kettle").chunk_ids)


def test_a_failure_to_work_it_out_leaves_nothing_out(world, monkeypatch, caplog):
    monkeypatch.setattr(db, "get_conversation_chunks", lambda cid: 1 / 0)
    assert world["now"] in _whose(turn._retrieve("the kettle", world["now"]))
    assert "none were left out" in caplog.text
