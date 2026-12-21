"""Finding 9: one chat call in flight per process, a main call before a background one.

Evidence (probe of 2026-12-20, Probe 1, outside the repository): with the server running one
sequence per model, a gate call sent 5 s into another conversation's main call waited about 39 s
and 26 s, and a third timed out at 45 s and was recorded ``unavailable``. The queue now lives in
``ollama._ChatSlot``, in front of the request, so the timeout starts at the send.

No test here reaches Ollama: the slot is driven directly, ``_post`` is stubbed, or a local
single-threaded HTTP server stands in for a server that serves one request at a time.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

from program import config
from program.engine import ollama
from program.integrity import classifier, gate
from program.integrity.gate import GateStatus

WAIT = 5.0  # a ceiling for a test thread that should finish at once; never reached when green


@pytest.fixture(autouse=True)
def slot_is_free_after_each_test():
    yield
    assert ollama._slot.state() == {"held": False, "main_waiting": 0, "background_waiting": 0}


def _wait_for(predicate, what):
    deadline = time.monotonic() + WAIT
    while not predicate():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.005)


def _queue(slot, order, name, is_background):
    """Start a thread that takes ``slot`` and records ``name`` in ``order`` when it has it."""
    def run():
        with slot.held(is_background):
            order.append(name)

    before = slot.state()
    key = "background_waiting" if is_background else "main_waiting"
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    _wait_for(lambda: slot.state()[key] == before[key] + 1, f"{name} to queue")
    return thread


# --- ordering and starvation ---------------------------------------------------------------------


def test_main_calls_go_first_and_each_class_keeps_its_order():
    slot, order = ollama._ChatSlot(), []
    release = threading.Event()

    def holder():
        with slot.held(True):
            order.append("in flight")
            release.wait(WAIT)

    first = threading.Thread(target=holder, daemon=True)
    first.start()
    _wait_for(lambda: slot.state()["held"], "the holder")
    threads = [_queue(slot, order, "bg1", True), _queue(slot, order, "main1", False),
               _queue(slot, order, "bg2", True), _queue(slot, order, "main2", False)]
    release.set()
    for thread in [first, *threads]:
        thread.join(WAIT)

    assert order == ["in flight", "main1", "main2", "bg1", "bg2"]
    assert slot.state() == {"held": False, "main_waiting": 0, "background_waiting": 0}


def test_a_main_call_waits_only_for_the_call_in_flight_not_for_queued_background_work():
    slot, order = ollama._ChatSlot(), []
    release = threading.Event()

    def holder():
        with slot.held(True):
            release.wait(WAIT)

    first = threading.Thread(target=holder, daemon=True)
    first.start()
    _wait_for(lambda: slot.state()["held"], "the holder")
    background = [_queue(slot, order, f"bg{i}", True) for i in range(5)]
    main = _queue(slot, order, "main", False)
    release.set()
    for thread in [first, *background, main]:
        thread.join(WAIT)

    assert order[0] == "main", order
    assert order[1:] == [f"bg{i}" for i in range(5)]


def test_a_thread_already_holding_the_slot_is_not_made_to_wait_on_itself():
    slot = ollama._ChatSlot()
    done = threading.Event()

    def nested():
        with slot.held(False), slot.held(True), slot.held(False):
            done.set()

    thread = threading.Thread(target=nested, daemon=True)
    thread.start()
    thread.join(WAIT)
    assert done.is_set()
    assert slot.state()["held"] is False


# --- released on every path ----------------------------------------------------------------------


def _reply(prompt_eval_count=10):
    class Response:
        status_code = 200
        text = ""

        def json(self):
            return {"message": {"role": "assistant", "content": "ok"},
                    "prompt_eval_count": prompt_eval_count}
    return Response()


@pytest.mark.parametrize("failure", [
    ollama.OllamaTimeout("did not respond"),
    ollama.OllamaUnreachable("nothing listening"),
    ollama.OllamaResponseError("HTTP 500"),
    ollama.OllamaError("the call failed"),
    KeyboardInterrupt(),  # an interruption while holding the slot
])
def test_the_slot_is_released_when_the_call_raises(monkeypatch, failure):
    def post(*args, **kwargs):
        assert ollama._slot.state()["held"], "the request is sent from inside the slot"
        raise failure

    monkeypatch.setattr(ollama, "_post", post)
    with pytest.raises(type(failure)):
        ollama.chat([{"role": "user", "content": "x"}])
    assert ollama._slot.state()["held"] is False

    monkeypatch.setattr(ollama, "_post", lambda *a, **k: _reply())
    assert ollama.chat([{"role": "user", "content": "x"}])["message"]["content"] == "ok"


def test_the_slot_is_released_when_the_body_is_not_json(monkeypatch):
    class Bad:
        status_code, text = 200, "not json"

        def json(self):
            raise ValueError("no")

    monkeypatch.setattr(ollama, "_post", lambda *a, **k: Bad())
    with pytest.raises(ollama.OllamaResponseError):
        ollama.chat([{"role": "user", "content": "x"}])


class _Stream:
    def __init__(self, lines, fail_after=None):
        self.lines, self.fail_after, self.closed = lines, fail_after, False

    def iter_lines(self):
        for i, line in enumerate(self.lines):
            if self.fail_after is not None and i == self.fail_after:
                raise requests.exceptions.ReadTimeout("stalled")
            yield line

    def close(self):
        self.closed = True


def test_the_slot_is_held_through_a_stream_and_released_when_it_is_closed_early(monkeypatch):
    stream = _Stream([json.dumps({"message": {"content": "a"}}).encode()] * 3)
    monkeypatch.setattr(ollama, "_post", lambda *a, **k: stream)

    chunks = ollama.chat_stream([{"role": "user", "content": "x"}])
    next(chunks)
    assert ollama._slot.state()["held"], "the model is busy until the stream ends"
    chunks.close()  # the consumer stops reading: a cancelled stream

    assert stream.closed and ollama._slot.state()["held"] is False


def test_the_slot_is_released_when_a_stream_times_out_midway(monkeypatch):
    stream = _Stream([json.dumps({"message": {"content": "a"}}).encode()] * 3, fail_after=1)
    monkeypatch.setattr(ollama, "_post", lambda *a, **k: stream)

    with pytest.raises(ollama.OllamaTimeout):
        list(ollama.chat_stream([{"role": "user", "content": "x"}]))
    assert stream.closed


def test_a_waiter_that_gives_up_leaves_the_queue_and_wakes_the_next(monkeypatch):
    slot, order = ollama._ChatSlot(), []
    release = threading.Event()
    real_wait = slot._cond.wait
    interrupted = threading.Event()

    def holder():
        with slot.held(False):
            release.wait(WAIT)

    def give_up():
        def wait_then_fail(*args, **kwargs):
            real_wait(0.01)
            raise KeyboardInterrupt  # stands in for any interruption while waiting
        slot._cond.wait = wait_then_fail
        try:
            with slot.held(False):
                order.append("never")
        except KeyboardInterrupt:
            interrupted.set()
        finally:
            slot._cond.wait = real_wait

    first = threading.Thread(target=holder, daemon=True)
    first.start()
    _wait_for(lambda: slot.state()["held"], "the holder")
    quitter = threading.Thread(target=give_up, daemon=True)
    quitter.start()
    quitter.join(WAIT)
    assert interrupted.is_set()
    assert slot.state() == {"held": True, "main_waiting": 0, "background_waiting": 0}

    after = _queue(slot, order, "next", True)
    release.set()
    for thread in (first, after):
        thread.join(WAIT)
    assert order == ["next"]


# --- which calls are background ------------------------------------------------------------------


def test_background_marks_only_the_calls_inside_it():
    assert ollama._background.get() is False
    with ollama.background():
        assert ollama._background.get() is True
    assert ollama._background.get() is False


def test_the_gate_and_correction_classifier_call_is_a_background_call(monkeypatch):
    seen = []
    monkeypatch.setattr(ollama, "chat_text",
                        lambda *a, **k: (seen.append(ollama._background.get()), "CONSISTENT")[1])

    classifier.classify("a prompt")

    assert seen == [True]
    assert ollama._background.get() is False


def test_the_slot_does_not_change_what_a_call_sends_or_returns(monkeypatch):
    sent = {}

    def post(path, payload, *, timeout, stream=False):
        sent.update(path=path, payload=payload, timeout=timeout)
        return _reply()

    monkeypatch.setattr(ollama, "_post", post)
    with ollama.background():
        data = ollama.chat([{"role": "user", "content": "x"}], timeout=7)

    assert sent["timeout"] == 7 and sent["path"] == "/api/chat"
    assert set(sent["payload"]) == {"model", "messages", "stream", "think", "options"}
    assert data == _reply().json()


# --- Probe 1's shape, against a server that serves one request at a time ------------------------


MAIN_SECONDS = 1.2
GATE_TIMEOUT = 0.8


@pytest.fixture
def one_at_a_time_server(monkeypatch):
    """Like the probed Ollama: one sequence, so a second request waits until the first ends."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - the http.server name
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body["messages"][-1]["content"] == "the long main call":
                time.sleep(MAIN_SECONDS)
            reply = json.dumps({"message": {"role": "assistant", "content": "CONSISTENT"},
                                "done": True, "done_reason": "stop",
                                "prompt_eval_count": 5}).encode()
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)
            except OSError:
                pass  # the client gave up on this request

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)  # not Threading: one request at a time
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("ANAM_OLLAMA_HOST", f"http://127.0.0.1:{server.server_address[1]}")
    config.reload()
    monkeypatch.setattr(config, "classifier_timeout_seconds", lambda: GATE_TIMEOUT)
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        config.reload()


def _probe_1():
    """A slow main call, and a gate check sent while it runs. Returns the gate's verdict."""
    main = threading.Thread(
        target=ollama.chat, args=([{"role": "user", "content": "the long main call"}],),
        kwargs={"timeout": 10}, daemon=True)
    main.start()
    time.sleep(0.3)  # Probe 1 sent the gate 5 s into the main call
    verdict = gate.check("Dublin is the capital of Ireland.", [])
    main.join(WAIT)
    return verdict


def test_probe_1_a_gate_call_behind_a_long_main_call_is_not_unavailable(one_at_a_time_server):
    verdict = _probe_1()

    assert verdict.status is GateStatus.CLEAN, verdict
    assert verdict.semantic_checked is True


def test_probe_1_without_the_slot_the_stub_reproduces_the_failure(one_at_a_time_server,
                                                                   monkeypatch):
    """The control: the stub is faithful to the probe, so the test above means something."""
    class NoSlot:
        def held(self, is_background):
            from contextlib import nullcontext
            return nullcontext()

    monkeypatch.setattr(ollama, "_slot", NoSlot())
    verdict = _probe_1()
    monkeypatch.undo()

    assert verdict.status is GateStatus.UNAVAILABLE
