"""An attached file's records in the prompt (decision #47, U2, item 3).

Rendered by ``prompt.render_attached`` under ``ingestion.attached_chars``, priced as their own
budget term, shrunk after the retrieved records and before the tool rounds, and never part of
the ``RetrievalResult`` or the rendered retrieval records the capture reads.
"""

from __future__ import annotations

import pytest

from program import config
from program.engine import history, prompt
from program.memory.retrieval import RetrievalResult, RetrievedChunk

SITUATION = ""


@pytest.fixture(autouse=True)
def _fresh_config(isolated_data_dir):
    config.reload()


def doc_chunks(n: int, size: int = 2000) -> list[RetrievedChunk]:
    return [RetrievedChunk(chunk_id=f"d{i}", text=f"D{i} " + "w" * (size - 3),
                           created_at="2026-12-16T10:00:00", artifact_id="doc",
                           chunk_index=i, source_type="file", uploader_name="Lyle",
                           filename="plan.txt")
            for i in range(n)]


def retrieval(n: int = 3, size: int = 2000) -> RetrievalResult:
    return RetrievalResult(query="q", results=[
        RetrievedChunk(chunk_id=f"r{i}", text=f"R{i}: " + "x" * size,
                       created_at="2026-12-15T10:00:00", source_type="conversation",
                       rrf_score=1.0 / (61 + i))
        for i in range(n)])


def events(assembled) -> dict[str, dict]:
    return {e["window_event"]: e for e in assembled.window_events}


# --- the rendering and its cap ---------------------------------------------------------


def test_each_chunk_gets_the_normal_header_and_its_own_marker():
    rendered = prompt.render_attached(doc_chunks(2))
    assert rendered.sent == rendered.total == 2 and not rendered.truncated
    assert rendered.text.startswith(
        '[attached record 1 · a file uploaded by Lyle as "plan.txt", ')
    assert "[end of attached record 2]" in rendered.text
    assert "[record 1" not in rendered.text, "an attached record reads as a retrieval rank"


def test_the_cap_keeps_whole_chunks_in_order_and_marks_the_cut(monkeypatch):
    monkeypatch.setattr(config, "ingestion_attached_chars", lambda: 5000)
    rendered = prompt.render_attached(doc_chunks(4))
    assert rendered.sent == 2 and rendered.total == 4 and rendered.truncated
    assert len(rendered.text) <= 5000
    assert "D0 " in rendered.text and "D1 " in rendered.text and "D2 " not in rendered.text


def test_the_first_chunk_is_sent_even_over_the_cap(monkeypatch):
    """So a cut file always has some text where the uploaded-this-turn line says it is."""
    monkeypatch.setattr(config, "ingestion_attached_chars", lambda: 100)
    rendered = prompt.render_attached(doc_chunks(3))
    assert rendered.sent == 1 and rendered.truncated


def test_the_default_cap_is_the_placeholder():
    assert config.ingestion_attached_chars() == 12_000


# --- the budget --------------------------------------------------------------------------


def test_the_attached_records_are_their_own_term_and_the_parts_still_sum():
    assembled = prompt.assemble_turn(
        [{"role": "user", "content": "read this"}], SITUATION, retrieval=retrieval(),
        speaker="Lyle", attached_records=doc_chunks(2), current_turn_start=0)

    assert assembled.attached_chars == len(assembled.attached.text) > 0
    assert assembled.budget.attached_tokens == history.estimate_tokens_from_chars(
        assembled.attached_chars)
    assert assembled.budget.retrieved_tokens == history.estimate_tokens_from_chars(
        assembled.retrieved_chars)
    assert (assembled.soul_chars + assembled.operational_chars + assembled.situation_chars
            + assembled.speaker_chars + assembled.attached_chars + assembled.retrieved_chars
            + assembled.scaffolding_chars) == len(assembled.system)
    assert assembled.budget.reserved_tokens + assembled.budget.history_tokens == (
        assembled.budget.context_tokens)
    # Before the retrieved records, and not inside them.
    assert assembled.system.index("[attached record 1") < assembled.system.index("[record 1")


def test_the_attached_records_never_enter_the_retrieval_side():
    found = retrieval()
    assembled = prompt.assemble_turn(
        [{"role": "user", "content": "read this"}], SITUATION, retrieval=found,
        attached_records=doc_chunks(2), current_turn_start=0)
    assert [c.chunk_id for c in assembled.retrieval.results] == ["r0", "r1", "r2"]
    assert {r.chunk_id for r in assembled.records.records} == {"r0", "r1", "r2"}
    assert "attached record" not in assembled.records.text
    assert assembled.retrieval is found


def test_no_attachment_changes_nothing():
    plain = prompt.assemble_turn([{"role": "user", "content": "hi"}], SITUATION,
                                 retrieval=retrieval(), current_turn_start=0)
    empty = prompt.assemble_turn([{"role": "user", "content": "hi"}], SITUATION,
                                 retrieval=retrieval(), current_turn_start=0,
                                 attached_records=())
    assert plain.system == empty.system
    assert empty.attached_chars == 0 and empty.budget.attached_tokens == 0


# --- the order of giving up --------------------------------------------------------------


def _round(size: int) -> list[dict]:
    return [{"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "memory_search", "arguments": {"query": "q"}}}]},
            {"role": "tool", "tool_name": "memory_search", "content": "t" * size}]


def _assemble(context_tokens: int, rounds: int = 1):
    messages = [{"role": "user", "content": "earlier " * 200},
                {"role": "assistant", "content": "older reply " * 200},
                {"role": "user", "content": "read this"}]
    for _ in range(rounds):
        messages.extend(_round(4000))
    return prompt.assemble_turn(
        messages, SITUATION, retrieval=retrieval(3), context_tokens=context_tokens,
        attached_records=doc_chunks(5), current_turn_start=2)


def _need(**shrink) -> int:
    """The context, in tokens, at which this load just fits after the given shrink."""
    base = _assemble(10**6)
    soul_side = base.budget.system_prompt_tokens + base.budget.output_tokens \
        + base.budget.safety_tokens
    attached = shrink.get("attached", base.budget.attached_tokens)
    records = shrink.get("records", base.budget.retrieved_tokens)
    turn = sum(history.estimate_message_tokens(m) for m in base.messages[2:])
    return soul_side + attached + records + turn


def test_older_history_goes_first_and_is_not_an_event():
    assembled = _assemble(_need())
    assert assembled.window.omitted == 2
    assert assembled.window_events == []
    assert assembled.attached.sent == 5


def test_retrieved_records_go_before_any_attached_chunk():
    assembled = _assemble(_need() - 200)
    found = events(assembled)
    assert "records_shrunk" in found and "attached_shrunk" not in found
    assert assembled.attached.sent == 5


def test_attached_chunks_go_from_the_last_once_the_records_are_gone_never_the_first():
    assembled = _assemble(_need(records=0) - 1000)
    found = events(assembled)
    assert found["records_shrunk"]["hits_kept"] == 0
    shrunk = found["attached_shrunk"]
    assert 1 <= shrunk["chunks_kept"] < shrunk["chunks"] == 5
    assert assembled.attached.truncated
    assert "rounds_dropped" not in found
    assert "D0 " in assembled.system


def test_tool_rounds_go_only_once_the_attached_file_is_down_to_its_first_chunk():
    one_chunk = history.estimate_tokens_from_chars(len(prompt.render_attached(
        doc_chunks(5), keep=1).text))
    assembled = _assemble(_need(records=0, attached=one_chunk) - 500, rounds=2)
    found = events(assembled)
    assert found["attached_shrunk"]["chunks_kept"] == 1
    assert "rounds_dropped" in found
    assert assembled.attached.sent == 1
