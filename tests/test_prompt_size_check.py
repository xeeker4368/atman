"""(B) The post-call check: a WARNING, counts only, when Ollama may have cut the prompt.

Evidence (probe of 2026-12-20, "Context overflow", outside the repository): over the window,
Ollama drops the oldest messages, or keeps the first 5 tokens and the last half of the window,
and still answers 200. The only trace the client gets is ``prompt_eval_count``. Nothing here
changes a call: no truncation, ceiling, retry or resend. All responses are stubs.
"""

from __future__ import annotations

import json
import logging

import pytest

from program import config
from program.engine import history, ollama

SECRET = "a sentence from a conversation that must never reach a log line"


def _messages(chars: int) -> list[dict[str, str]]:
    return [{"role": "system", "content": "s" * 40},
            {"role": "user", "content": SECRET + "x" * max(0, chars - len(SECRET))}]


def _estimate(messages, tools=None) -> int:
    total = sum(history.estimate_message_tokens(m) for m in messages)
    return total + (history.estimate_tokens(json.dumps(tools)) if tools else 0)


def _call(monkeypatch, messages, prompt_eval_count, *, options=None, tools=None):
    reply = {"message": {"role": "assistant", "content": "ok"}, "done": True}
    if prompt_eval_count is not None:
        reply["prompt_eval_count"] = prompt_eval_count

    class Response:
        status_code, text = 200, ""

        def json(self):
            return dict(reply)

    monkeypatch.setattr(ollama, "_post", lambda *a, **k: Response())
    return ollama.chat(messages, options=options, tools=tools), reply


def _warnings(caplog):
    return [r for r in caplog.records
            if r.name == "program.engine.ollama" and r.levelno == logging.WARNING]


@pytest.fixture(autouse=True)
def capture(caplog):
    caplog.set_level(logging.DEBUG, logger="program.engine.ollama")


def test_a_prompt_that_matches_its_estimate_logs_nothing(monkeypatch, caplog):
    messages = _messages(4_000)
    _call(monkeypatch, messages, _estimate(messages))
    assert _warnings(caplog) == []


def test_a_count_at_95_percent_of_num_ctx_is_one_warning_with_counts_only(monkeypatch, caplog):
    num_ctx = config.model_options()["num_ctx"]
    counted = int(num_ctx * 0.95) + 1
    messages = _messages(counted * 4)

    _call(monkeypatch, messages, counted)

    [record] = _warnings(caplog)
    text = record.getMessage()
    assert "95% of num_ctx" in text and "below the estimate" not in text
    assert f"prompt_eval_count={counted}" in text and f"num_ctx={num_ctx}" in text
    assert SECRET not in caplog.text and "xxxx" not in caplog.text


def test_just_under_95_percent_logs_nothing(monkeypatch, caplog):
    num_ctx = config.model_options()["num_ctx"]
    messages = _messages(int(num_ctx * 0.94) * 4)
    _call(monkeypatch, messages, int(num_ctx * 0.94))
    assert _warnings(caplog) == []


def test_dropped_old_messages_show_as_a_count_well_below_the_estimate(monkeypatch, caplog):
    """Shape 1: whole old messages dropped, nothing near the window, no error."""
    messages = _messages(80_000)
    estimated = _estimate(messages)

    _call(monkeypatch, messages, int(estimated * 0.85))

    [record] = _warnings(caplog)
    assert "more than 10% below the estimate" in record.getMessage()
    assert f"estimated={estimated}" in record.getMessage()
    assert SECRET not in caplog.text


def test_ten_percent_below_is_the_edge_and_logs_nothing(monkeypatch, caplog):
    messages = _messages(40_000)
    estimated = _estimate(messages)
    _call(monkeypatch, messages, int(estimated * 0.9) + 1)
    assert _warnings(caplog) == []


def test_the_truncation_signature_is_caught(monkeypatch, caplog):
    """Shape 2: a 41,000-token prompt reported as half the window plus 3 (16,387)."""
    messages = _messages(41_000 * 4)
    _call(monkeypatch, messages, 16_387)
    assert len(_warnings(caplog)) == 1


def test_both_conditions_still_make_one_warning(monkeypatch, caplog):
    num_ctx = 1_000
    messages = _messages(4_000 * 4)
    _call(monkeypatch, messages, 990, options={"num_ctx": num_ctx})

    [record] = _warnings(caplog)
    assert "95% of num_ctx and more than 10% below" in record.getMessage()
    assert "num_ctx=1000" in record.getMessage(), "the value actually sent, not the default"


def test_the_tools_schema_counts_toward_the_estimate(monkeypatch, caplog):
    tools = [{"type": "function", "function": {"name": "t", "description": "d" * 8_000}}]
    messages = _messages(400)
    _call(monkeypatch, messages, _estimate(messages, tools), tools=tools)
    assert _warnings(caplog) == []

    # A count that covers the messages but not the tools is a cut prompt.
    _call(monkeypatch, messages, _estimate(messages), tools=tools)
    [record] = _warnings(caplog)
    assert f"estimated={_estimate(messages, tools)}" in record.getMessage()


@pytest.mark.parametrize("counted", [None, 0, "12"])
def test_no_usable_count_means_no_check(monkeypatch, caplog, counted):
    _call(monkeypatch, _messages(40_000), counted)
    assert _warnings(caplog) == []


def test_the_check_never_changes_or_fails_the_call(monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("the estimator broke")

    monkeypatch.setattr(ollama, "_estimated_prompt_tokens", broken)
    data, reply = _call(monkeypatch, _messages(40_000), 5)

    assert data == reply
    assert _warnings(caplog) == []


def test_a_stream_is_checked_once_on_its_final_chunk(monkeypatch, caplog):
    lines = [json.dumps({"message": {"content": "a"}, "done": False}).encode(),
             json.dumps({"message": {"content": ""}, "done": True,
                         "prompt_eval_count": 5}).encode()]

    class Stream:
        def iter_lines(self):
            yield from lines

        def close(self):
            pass

    monkeypatch.setattr(ollama, "_post", lambda *a, **k: Stream())
    chunks = list(ollama.chat_stream(_messages(40_000)))

    assert [c["done"] for c in chunks] == [False, True]
    assert len(_warnings(caplog)) == 1
    assert SECRET not in caplog.text


def test_dense_text_cut_to_the_truncation_signature_is_caught(monkeypatch, caplog):
    """The probe's numbers shape: about 39,000 real tokens of digits, estimated at about 10,000,
    reported as 16,387. Above the estimate and under 95%, so only the signature catches it."""
    messages = _messages(40_000)
    assert _estimate(messages) < 16_387 < 0.95 * 32_768

    _call(monkeypatch, messages, 16_387, options={"num_ctx": 32_768})

    [record] = _warnings(caplog)
    assert "truncation signature" in record.getMessage()
    assert "below the estimate" not in record.getMessage()
    assert SECRET not in caplog.text


@pytest.mark.parametrize("counted", [16_386, 16_388])
def test_one_token_either_side_of_the_signature_is_not_it(monkeypatch, caplog, counted):
    messages = _messages(40_000)
    _call(monkeypatch, messages, counted, options={"num_ctx": 32_768})
    assert _warnings(caplog) == []


def test_the_signature_follows_the_num_ctx_actually_sent(monkeypatch, caplog):
    messages = _messages(4_000)
    _call(monkeypatch, messages, 8_192 + 3, options={"num_ctx": 16_384})
    [record] = _warnings(caplog)
    assert "truncation signature" in record.getMessage() and "num_ctx=16384" in record.getMessage()
