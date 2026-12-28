"""The quiet-time runner (decision #72): note passes while the server runs.

Every test runs on a temporary store with a scripted model. Quiet is made by moving the time the
last turn ended, never by sleeping for it; every wait has a timeout.
"""

from __future__ import annotations

import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient

from program import config
from program.api.app import create_app
from program.engine import ollama, quiet_notes, turn_locks
from program.integrity import classifier
from program.memory import chunking, db, idle, note_pass
from program.ops import store_lock

ADD = ("ADD\nkind: person\nsubject: Jodie\nline: Takes her coffee with oat milk.\n"
       "note: Jodie takes her coffee with oat milk.\n"
       "quote: Jodie takes her coffee with oat milk")
SAID = "Jodie takes her coffee with oat milk, never dairy."


def quiet_for(monkeypatch, minutes):
    monkeypatch.setattr(turn_locks, "_last_ended", time.monotonic() - minutes * 60)


@pytest.fixture
def world(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_NOTES_ENABLED", "true")
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", "x" * 64)
    config.reload()
    db.init_databases()
    monkeypatch.setattr(classifier, "classify", lambda prompt: "CONSISTENT")
    monkeypatch.setattr(ollama, "is_available", lambda: True)
    monkeypatch.setattr(turn_locks, "_locks", {})
    quiet_for(monkeypatch, 21)
    return db.create_user("Lyle", role="admin")


def conversation(user_id, *said, closed=True, minute=0):
    cid = db.start_conversation(user_id)
    for n, text in enumerate(said or (SAID,)):
        for who, words in (("user", text), ("assistant", "Got it.")):
            db.save_message(cid, user_id, who, words, timestamp=(
                f"2026-10-20T10:{minute:02d}:{n:02d}.{1 if who == 'user' else 2}+00:00"))
    if closed:
        db.end_conversation(cid)
        db.mark_conversation_chunked(cid)
    return cid


def script(monkeypatch, reply=ADD):
    """The pass's model call. ``reply`` is text, an exception, or a function of the messages."""
    calls = []

    def fake(messages, **kwargs):
        calls.append({"text": messages[-1]["content"], "background": ollama._background.get()})
        if isinstance(reply, Exception):
            raise reply
        text = reply(messages) if callable(reply) else reply
        return {"message": {"content": text}, "done_reason": "stop"}

    monkeypatch.setattr(note_pass.ollama, "chat", fake)
    return calls


def status(cid):
    return note_pass.status(cid)["status"]


def attempts(cid):
    with db.connection() as conn:
        return conn.execute("SELECT COUNT(*) FROM note_passes WHERE conversation_id = ?",
                            (cid,)).fetchone()[0]


def pending():
    with db.connection() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM note_proposals")]


# --- when it works -------------------------------------------------------------------------


def test_the_checked_in_numbers():
    assert (config.notes_quiet_minutes(), config.notes_quiet_check_seconds(),
            config.notes_quiet_retry_minutes()) == (20, 60, 60)


def test_after_a_quiet_spell_it_closes_chunks_and_proposes_one_conversation(world, monkeypatch):
    calls = script(monkeypatch)
    embedded = []
    monkeypatch.setattr(chunking, "finalise_conversation",
                        lambda cid: embedded.append(cid) or db.mark_conversation_chunked(cid))
    first = conversation(world, closed=False)
    second = conversation(world, "Tobias plays the cello.", closed=False, minute=5)

    quiet_notes.Runner().look()

    assert set(embedded) == {first, second}, "both were idle and are closed"
    assert [status(first), status(second)] == ["proposals", "not_run"], "one pass a look"
    assert len(calls) == 1 and calls[0]["background"], "a person's turn goes before it"
    assert [p["status"] for p in pending()] == ["pending"], "it waits for Lyle"


@pytest.mark.parametrize("minutes", [0, 19])
def test_before_the_spell_is_over_it_does_nothing(world, monkeypatch, minutes):
    calls = script(monkeypatch)
    left_open, due = conversation(world, closed=False), conversation(world)
    quiet_for(monkeypatch, minutes)
    quiet_notes.Runner().look()
    assert calls == [] and status(due) == "not_run"
    assert db.get_conversation(left_open)["ended_at"] is None


def test_a_running_turn_is_not_quiet_and_its_end_starts_the_spell_again(world, monkeypatch):
    calls = script(monkeypatch)
    conversation(world)
    runner = quiet_notes.Runner()
    with turn_locks.turn("some conversation"):
        assert turn_locks.quiet_seconds() == 0.0
        runner.look()
    assert turn_locks.quiet_seconds() < 5
    runner.look()
    assert calls == []


def test_it_finishes_a_conversation_that_was_closed_but_not_chunked(world, monkeypatch):
    script(monkeypatch, "NONE")
    cid = conversation(world, closed=False)
    db.end_conversation(cid)
    assert status(cid) == "waiting"
    monkeypatch.setattr(chunking, "finalise_conversation", db.mark_conversation_chunked)
    quiet_notes.Runner().look()
    assert status(cid) == "none"


# --- a person's turn comes first -----------------------------------------------------------


def test_a_turn_between_two_calls_stops_the_next_until_it_is_quiet_again(world, monkeypatch):
    """A conversation of two pieces: somebody chats during the first call."""
    monkeypatch.setattr(config, "notes_pass_piece_max_chars", lambda: 60)
    cid = conversation(world, SAID, "Tobias plays the cello on Thursdays.")
    first_done, calls = threading.Event(), []

    def reply(messages):
        calls.append(messages)
        if len(calls) == 1:
            with turn_locks.turn("theirs"):
                pass
            first_done.set()
        return "NONE"

    script(monkeypatch, reply)
    runner = quiet_notes.Runner()
    runner.check_seconds = 0.01
    worker = threading.Thread(target=runner.look, daemon=True)
    worker.start()
    assert first_done.wait(5)
    time.sleep(0.2)
    assert len(calls) == 1 and worker.is_alive(), "no second call while somebody may be chatting"
    quiet_for(monkeypatch, 21)
    worker.join(5)
    assert not worker.is_alive() and len(calls) == 2 and status(cid) == "none"


def test_a_waiting_turn_goes_before_the_passes_next_call(world, monkeypatch):
    """The slot itself: the pass holds it, a turn and another background call wait, the turn's
    call is next."""
    order, holding, release = [], threading.Event(), threading.Event()
    slot = ollama._ChatSlot()

    def call(name, background, hold=False):
        with slot.held(background):
            order.append(name)
            if hold:
                holding.set()
                release.wait(5)

    threads = [threading.Thread(target=call, args=a, daemon=True)
               for a in (("pass", True, True), ("next", True), ("turn", False))]
    threads[0].start()
    assert holding.wait(5)
    threads[1].start()
    threads[2].start()
    deadline = time.monotonic() + 5
    while slot.state()["main_waiting"] + slot.state()["background_waiting"] < 2:
        assert time.monotonic() < deadline
        time.sleep(0.005)
    release.set()
    for thread in threads:
        thread.join(5)
    assert order == ["pass", "turn", "next"]


# --- a conversation that fails -------------------------------------------------------------


def later(monkeypatch, runner, minutes):
    runner._rest_until = {k: v - minutes * 60 for k, v in runner._rest_until.items()}


def test_a_failing_conversation_rests_lets_others_go_and_is_given_up(world, monkeypatch):
    bad = conversation(world, "Bad one about Tobias.")
    good = conversation(world, minute=5)

    def reply(messages):
        if "Bad one" in messages[-1]["content"]:
            raise ollama.OllamaTimeout("too slow")
        return "NONE"

    script(monkeypatch, reply)
    runner = quiet_notes.Runner()
    for _ in range(10):
        runner.look()
    assert attempts(bad) == 1 and status(good) == "none", "no tight loop, and nobody waits for it"
    later(monkeypatch, runner, 59)
    runner.look()
    assert attempts(bad) == 1
    for _ in range(5):
        later(monkeypatch, runner, 61)
        runner.look()
    assert attempts(bad) == config.notes_pass_max_attempts() == 3
    assert quiet_notes.Runner()._next() is None, "nor after a restart"


def test_a_pass_that_raises_is_counted_too(world, monkeypatch):
    """It leaves no row, so ``note_pass.due`` alone would offer it for ever."""
    bad, good = conversation(world), conversation(world, minute=5)
    tried = []

    def run_pass(cid, **kwargs):
        tried.append(cid)
        if cid == bad:
            raise RuntimeError("disk")
        return note_pass.PassResult(cid, 1, "none", 1)

    monkeypatch.setattr(note_pass, "run_pass", run_pass)
    runner = quiet_notes.Runner()
    for _ in range(8):
        runner.look()
        later(monkeypatch, runner, 61)
    assert tried.count(bad) == 3 and tried.count(good) == 5


def test_with_ollama_down_no_attempt_is_used_up(world, monkeypatch):
    calls = script(monkeypatch)
    cid = conversation(world)
    monkeypatch.setattr(ollama, "is_available", lambda: False)
    quiet_notes.Runner().look()
    assert calls == [] and status(cid) == "not_run"


def test_a_step_that_fails_is_logged_and_rests_and_the_others_still_run(world, monkeypatch, caplog):
    script(monkeypatch, "NONE")
    cid = conversation(world)
    closes = []
    monkeypatch.setattr(idle, "close_idle_conversations",
                        lambda **k: closes.append(k) or 1 / 0)
    runner = quiet_notes.Runner()
    with caplog.at_level(logging.WARNING):
        runner.look()
        runner.look()
    assert len(closes) == 1 and status(cid) == "none"
    assert "closing idle conversations failed; next try in 60 minutes" in caplog.text


# --- starting and stopping -----------------------------------------------------------------


@pytest.mark.parametrize("answered", [ADD, "NONE"])
def test_a_stop_during_a_call_writes_nothing_and_the_pass_is_due_again(
        world, monkeypatch, answered):
    calling, answer = threading.Event(), threading.Event()

    def reply(messages):
        calling.set()
        assert answer.wait(5)
        return answered

    script(monkeypatch, reply)
    cid = conversation(world)
    runner = quiet_notes.Runner()
    runner.check_seconds = 0.01
    runner.start()
    assert calling.wait(5)
    threading.Timer(0.1, answer.set).start()
    runner.stop()
    assert not runner._thread.is_alive()
    assert attempts(cid) == 0 and pending() == [] and status(cid) == "not_run"


def test_a_call_that_does_not_end_is_abandoned_and_still_writes_nothing(world, monkeypatch, caplog):
    calling, answer = threading.Event(), threading.Event()
    script(monkeypatch, lambda m: calling.set() or answer.wait(5) and ADD)
    cid = conversation(world)
    monkeypatch.setattr(quiet_notes, "STOP_WAIT_SECONDS", 0.05)
    runner = quiet_notes.Runner()
    runner.check_seconds = 0.01
    runner.start()
    assert calling.wait(5)
    started = time.monotonic()
    runner.stop()
    assert time.monotonic() - started < 2 and "abandoned" in caplog.text
    answer.set()
    runner._thread.join(5)
    assert attempts(cid) == 0 and pending() == []


def test_a_stop_while_paused_for_a_turn_ends_at_once(world, monkeypatch):
    monkeypatch.setattr(config, "notes_pass_piece_max_chars", lambda: 60)
    cid = conversation(world, SAID, "Tobias plays the cello on Thursdays.")
    chatted = threading.Event()

    def reply(messages):
        with turn_locks.turn("theirs"):
            pass
        chatted.set()
        return "NONE"

    script(monkeypatch, reply)
    runner = quiet_notes.Runner()
    runner.check_seconds = 0.01
    runner.start()
    assert chatted.wait(5)
    runner.stop()
    assert not runner._thread.is_alive() and attempts(cid) == 0


def test_the_server_starts_it_only_with_notes_on_and_stops_it_before_the_lock_goes(
        world, monkeypatch):
    held = []
    real = quiet_notes.Runner.stop

    def stop(self):
        real(self)
        try:
            store_lock.hold_or_refuse("test")
        except store_lock.StoreInUse:
            held.append("still held")

    monkeypatch.setattr(quiet_notes.Runner, "stop", stop)

    def running():
        return [t for t in threading.enumerate() if t.name == "quiet-notes"]

    with TestClient(create_app()):
        assert len(running()) == 1
    assert running() == [] and held == ["still held"]
    monkeypatch.setenv("ANAM_NOTES_ENABLED", "false")
    config.reload()
    with TestClient(create_app()):
        assert running() == []


@pytest.mark.parametrize("name", ["notes_quiet_minutes", "notes_quiet_check_seconds",
                                  "notes_quiet_retry_minutes"])
def test_a_number_below_one_stops_startup(world, monkeypatch, name):
    key = name.removeprefix("notes_")
    real = config.get
    monkeypatch.setattr(config, "get", lambda section, k, default=None: 0 if (
        section, k) == ("notes", key) else real(section, k, default))
    with pytest.raises(config.ConfigError, match=key):
        with TestClient(create_app()):
            pass


def test_the_command_still_runs_a_pass_with_the_server_stopped(world, monkeypatch, capsys):
    """And still refuses beside one: tests/test_note_pass.py."""
    from scripts import close_idle_conversations as script_module

    calls = script(monkeypatch, "NONE")
    cid = conversation(world)
    quiet_for(monkeypatch, 0)
    monkeypatch.setattr(script_module.store_lock, "hold_or_refuse", lambda action: None)
    monkeypatch.setattr("sys.argv", ["close_idle_conversations", "--passes", "1"])
    assert script_module.main() == 0 and len(calls) == 1 and status(cid) == "none"
