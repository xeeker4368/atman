"""Idle-close.

These prove the *outcome* — a conversation actually closed, actually chunked,
and its trailing turns actually retrievable — not that a check function exists.

Embedding is faked: these tests are about which conversations close, not about
embedding. Time is injected rather than slept.
"""

from __future__ import annotations

import math
import random
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from program import config
from program.engine import ollama
from program.memory import chunking, db, idle, vectors

NOW = datetime(2026, 9, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def env(isolated_data_dir, monkeypatch):
    """Initialised store, fake embeddings, null vector store."""

    def embed(text, **kwargs):
        return [0.1] * 768

    monkeypatch.setattr(chunking.ollama, "embed", embed)
    vectors.set_vector_store(vectors.NullVectorStore())
    db.init_databases()
    yield db.create_user("Lyle", role="admin")
    vectors.set_vector_store(None)


def conversation_at(user_id, *, minutes_ago, last_role="assistant", turns=1):
    """A conversation whose last message is ``minutes_ago`` before NOW."""
    conversation_id = db.start_conversation(user_id)
    stamp = NOW - timedelta(minutes=minutes_ago)
    for n in range(turns):
        offset = timedelta(seconds=(turns - n) * 2)
        db.save_message(
            conversation_id, user_id, "user",
            f"question {n} about the harbour " + "detail " * 200,
            timestamp=(stamp - offset - timedelta(seconds=1)).isoformat(),
        )
        if last_role == "assistant" or n < turns - 1:
            db.save_message(
                conversation_id, user_id, "assistant",
                f"answer {n} about small boats " + "more " * 200,
                timestamp=(stamp - offset).isoformat(),
            )
    if last_role == "user":
        db.save_message(
            conversation_id, user_id, "user", "an unanswered question",
            timestamp=stamp.isoformat(),
        )
    else:
        # Ensure the final assistant message carries exactly `stamp`.
        db.save_message(
            conversation_id, user_id, "assistant", "final reply",
            timestamp=stamp.isoformat(),
        )
    return conversation_id


# ---------------------------------------------------------------------------
# Closure and the chunked flag — the actual outcome
# ---------------------------------------------------------------------------


def test_idle_conversation_is_closed_and_marked_chunked(env):
    conversation_id = conversation_at(env, minutes_ago=20)

    result = idle.close_idle_conversations(now=NOW)

    assert result.closed == 1
    assert result.chunked == 1
    row = db.get_conversation(conversation_id)
    assert row["ended_at"] is not None
    assert row["chunked"] == 1


def test_closing_makes_the_trailing_turns_retrievable(env):
    """The entire point: the open trailing group is unindexed until close."""
    conversation_id = conversation_at(env, minutes_ago=20, turns=2)
    assert db.get_conversation_chunks(conversation_id) == []

    idle.close_idle_conversations(now=NOW)

    chunks = db.get_conversation_chunks(conversation_id)
    assert chunks
    text = " ".join(c["text"] for c in chunks)
    assert "final reply" in text
    with db.connection() as conn:
        hits = conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'harbour'"
        ).fetchall()
    assert hits


def test_conversation_inside_the_window_is_untouched(env):
    conversation_id = conversation_at(env, minutes_ago=5)

    result = idle.close_idle_conversations(now=NOW)

    assert result.closed == 0
    row = db.get_conversation(conversation_id)
    assert row["ended_at"] is None
    assert row["chunked"] == 0


def test_exactly_at_the_window_closes(env):
    conversation_at(env, minutes_ago=config.idle_close_minutes())
    assert idle.close_idle_conversations(now=NOW).closed == 1


# ---------------------------------------------------------------------------
# The two windows
# ---------------------------------------------------------------------------


def test_unanswered_message_is_not_closed_at_the_short_window(env):
    """A user message with no reply may be a turn still generating."""
    conversation_id = conversation_at(env, minutes_ago=20, last_role="user")

    result = idle.close_idle_conversations(now=NOW)

    assert result.closed == 0
    assert db.get_conversation(conversation_id)["ended_at"] is None


def test_unanswered_message_closes_at_the_grace_window(env):
    # Derived from the setting rather than written in: the grace window is a
    # computed value (see the floor tests below), so a literal here would fail
    # every time the derivation legitimately moves.
    conversation_id = conversation_at(
        env, minutes_ago=config.in_flight_grace_minutes() + 5, last_role="user"
    )

    result = idle.close_idle_conversations(now=NOW)

    assert result.closed == 1
    assert db.get_conversation(conversation_id)["chunked"] == 1


def test_completed_turn_uses_the_shorter_window(env):
    """Same age, different last-message role, different outcome."""
    answered = conversation_at(env, minutes_ago=20, last_role="assistant")
    unanswered = conversation_at(env, minutes_ago=20, last_role="user")

    idle.close_idle_conversations(now=NOW)

    assert db.get_conversation(answered)["ended_at"] is not None
    assert db.get_conversation(unanswered)["ended_at"] is None


# ---------------------------------------------------------------------------
# What idle is measured from
# ---------------------------------------------------------------------------


def test_idle_is_measured_from_the_last_message_not_started_at(env):
    """A long-open conversation with a recent message is not idle."""
    conversation_id = db.start_conversation(env)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE conversations SET started_at = ? WHERE id = ?",
            ((NOW - timedelta(days=3)).isoformat(), conversation_id),
        )
    db.save_message(
        conversation_id, env, "user", "recent",
        timestamp=(NOW - timedelta(minutes=2)).isoformat(),
    )
    db.save_message(
        conversation_id, env, "assistant", "also recent",
        timestamp=(NOW - timedelta(minutes=1)).isoformat(),
    )

    assert idle.close_idle_conversations(now=NOW).closed == 0
    assert db.get_conversation(conversation_id)["ended_at"] is None


def test_conversation_with_no_messages_closes_on_started_at(env):
    conversation_id = db.start_conversation(env)
    with db.transaction() as conn:
        conn.execute(
            "UPDATE conversations SET started_at = ? WHERE id = ?",
            ((NOW - timedelta(minutes=30)).isoformat(), conversation_id),
        )

    result = idle.close_idle_conversations(now=NOW)

    assert result.closed == 1
    assert db.get_conversation(conversation_id)["ended_at"] is not None


# ---------------------------------------------------------------------------
# Exclusion and idempotence
# ---------------------------------------------------------------------------


def test_excluded_conversation_is_never_closed(env):
    """Task 2.2 passes the active conversation; a sweep must not close it."""
    active = conversation_at(env, minutes_ago=90)
    other = conversation_at(env, minutes_ago=90)

    result = idle.close_idle_conversations(now=NOW, exclude_conversation_id=active)

    assert db.get_conversation(active)["ended_at"] is None
    assert db.get_conversation(other)["ended_at"] is not None
    assert result.skipped_active == 1


def test_already_closed_conversation_is_not_reclosed(env):
    conversation_id = conversation_at(env, minutes_ago=20)
    idle.close_idle_conversations(now=NOW)
    first_ended = db.get_conversation(conversation_id)["ended_at"]

    later = NOW + timedelta(hours=2)
    result = idle.close_idle_conversations(now=later)

    assert result.closed == 0
    assert db.get_conversation(conversation_id)["ended_at"] == first_ended


def test_dry_run_changes_nothing(env):
    conversation_id = conversation_at(env, minutes_ago=20)

    result = idle.close_idle_conversations(now=NOW, dry_run=True)

    assert result.examined == 1
    assert result.closed == 0
    assert db.get_conversation(conversation_id)["ended_at"] is None


# ---------------------------------------------------------------------------
# Failure behaviour
# ---------------------------------------------------------------------------


def test_chunking_failure_leaves_it_closed_unchunked_and_recoverable(env, monkeypatch):
    """ended_at first, chunking second — so a chunking failure is recoverable."""
    conversation_id = conversation_at(env, minutes_ago=20)

    def boom(text, **kwargs):
        raise ollama.OllamaUnreachable("model down")

    monkeypatch.setattr(chunking.ollama, "embed", boom)

    with pytest.raises(idle.IdleCloseError):
        idle.close_idle_conversations(now=NOW)

    row = db.get_conversation(conversation_id)
    assert row["ended_at"] is not None
    assert row["chunked"] == 0
    recoverable = [r["id"] for r in db.get_unchunked_ended_conversations()]
    assert conversation_id in recoverable


def test_one_failure_does_not_stop_the_sweep(env, monkeypatch):
    """Deliberate deviation from the chunking pipeline's abort-immediately rule.

    One unreachable model must not prevent every other idle conversation from
    closing — but the failure is still raised, not swallowed.
    """
    first = conversation_at(env, minutes_ago=30)
    second = conversation_at(env, minutes_ago=30)

    calls = {"n": 0}
    real_finalise = chunking.finalise_conversation

    def flaky(conversation_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ollama.OllamaUnreachable("down")
        return real_finalise(conversation_id)

    monkeypatch.setattr(idle.chunking, "finalise_conversation", flaky)

    with pytest.raises(idle.IdleCloseError) as exc:
        idle.close_idle_conversations(now=NOW)

    # Both closed; the second still chunked despite the first failing.
    assert db.get_conversation(first)["ended_at"] is not None
    assert db.get_conversation(second)["ended_at"] is not None
    assert calls["n"] == 2
    assert "1 of 2" in str(exc.value)


def test_failures_are_reported_not_swallowed(env, monkeypatch):
    conversation_at(env, minutes_ago=20)

    def boom(conversation_id):
        raise RuntimeError("something specific")

    monkeypatch.setattr(idle.chunking, "finalise_conversation", boom)

    with pytest.raises(idle.IdleCloseError, match="something specific"):
        idle.close_idle_conversations(now=NOW)


# ---------------------------------------------------------------------------
# The floor
# ---------------------------------------------------------------------------


def test_grace_below_the_floor_raises(monkeypatch):
    """A silently clamped value would hide that the operator asked for
    something that closes conversations mid-generation."""
    monkeypatch.setenv("ANAM_IN_FLIGHT_GRACE_MINUTES", "5")
    config.reload()
    try:
        with pytest.raises(config.ConfigError, match="floor"):
            config.in_flight_grace_minutes()
    finally:
        monkeypatch.delenv("ANAM_IN_FLIGHT_GRACE_MINUTES", raising=False)
        config.reload()


def test_grace_at_the_floor_is_accepted(monkeypatch):
    monkeypatch.setenv(
        "ANAM_IN_FLIGHT_GRACE_MINUTES", str(config.IN_FLIGHT_GRACE_FLOOR_MINUTES)
    )
    config.reload()
    try:
        assert config.in_flight_grace_minutes() == config.IN_FLIGHT_GRACE_FLOOR_MINUTES
    finally:
        monkeypatch.delenv("ANAM_IN_FLIGHT_GRACE_MINUTES", raising=False)
        config.reload()


# --- The floor is a derivation, and these pin it to one ----------------------
#
# The 30/20 pair these replaced was a placeholder derived from an ASSUMED
# 5-iteration loop, and it survived the task that was supposed to replace it —
# the constant stayed 20 and defaults.toml stayed 30 while the loop's real
# limits landed around them. Asserting "the config loads" would not have caught
# that. Asserting the arithmetic does.


def test_the_floor_is_recomputed_from_the_loops_own_limits(monkeypatch):
    """35 is not a chosen number: it is 2045 seconds rounded up.

        persist the user message      40 s   write_retry_deadline + busy_timeout
        retrieval embedding          300 s   ollama.timeout_seconds
        L model calls               1500 s   max_iterations x ollama.timeout_seconds
        fabrication gate classifier   45 s   integrity.classifier_timeout_seconds
        tool execution, aggregate    120 s   agent.tool_budget_seconds
        persist the assistant reply   40 s   as above
        idle sweep                     0 s   runs after the response
                                   -------
                                    2045 s   = 34.1 min -> 35

    The classifier term was 300 s — the ceiling it inherited from
    ollama.timeout_seconds — until task 3.6c gave it its own derived 45 s. The
    floor is flat across that range: it is 2000 + T, so any T up to 100 s still
    rounds to 35. That is worth knowing before anyone re-opens the timeout.

    Every term is read from live config rather than written in, so raising
    agent.max_iterations or ollama.timeout_seconds without raising the floor
    fails here instead of silently invalidating it.
    """
    monkeypatch.delenv("ANAM_IN_FLIGHT_GRACE_MINUTES", raising=False)
    config.reload()

    persist = (
        config.db_write_retry_deadline_seconds() + config.db_busy_timeout_seconds()
    )
    per_model_call = config.ollama_timeout_seconds()
    derived_seconds = (
        persist
        + per_model_call                                    # retrieval embedding
        + config.agent_max_iterations() * per_model_call    # the agent loop
        + config.classifier_timeout_seconds()               # the fabrication gate
        + config.agent_tool_budget_seconds()
        + persist
    )

    assert derived_seconds == 2045
    assert math.ceil(derived_seconds / 60) == 35
    assert config.IN_FLIGHT_GRACE_FLOOR_MINUTES == 35


def test_the_floor_holds_for_every_tools_own_timeout(monkeypatch):
    """The floor's tool term is the turn's aggregate budget (120 s), not any one tool's
    timeout: each dispatch is given min(the tool's timeout, what is left of the budget).
    So the floor holds for a tool timeout of any size up to the budget, and this checks that
    every catalogue tool sits inside it.

    Re-run for decision #39, which raised web_search's timeout from 15 s to 38 s (SearXNG
    10 + reserving the Brave call 10 + Brave 5 + recording its outcome 10 + margin 3). The
    floor is unchanged: 40 + 300 + 1500 + 45 + 120 + 40 = 2045 s -> 35 minutes.
    """
    from program.engine import loop
    from program.tools import catalog, web_search
    from program.tools.registry import ToolRegistry

    monkeypatch.delenv("ANAM_IN_FLIGHT_GRACE_MINUTES", raising=False)
    config.reload()
    budget = config.agent_tool_budget_seconds()
    for tool in catalog.TOOLS:
        assert tool.resolved_timeout() <= budget, tool.name
    assert web_search.WEB_SEARCH.resolved_timeout() == sum(web_search.timeout_terms().values())
    assert web_search.WEB_SEARCH.resolved_timeout() == 38.0

    # The dispatch really is cut to what is left: with 7 s of budget left, 7 s is the limit.
    seen = {}

    class Spy(ToolRegistry):
        def dispatch(self, name, arguments=None, timeout_seconds=None, **kwargs):
            seen["limit"] = timeout_seconds
            return super().dispatch(name, arguments, timeout_seconds=0, **kwargs)

    loop._dispatch_call(Spy([web_search.WEB_SEARCH]),
                        {"function": {"name": "web_search", "arguments": {"query": "x"}}}, 7.0)
    assert seen["limit"] == 7.0
    test_the_floor_is_recomputed_from_the_loops_own_limits(monkeypatch)


def test_the_shipped_grace_is_above_the_floor_in_every_layer(monkeypatch):
    """Catches the drift that actually happened: two layers disagreeing.

    `config.py`'s hard-coded fallback and `defaults.toml`'s value are read in
    different situations — a checkout with no config directory takes the first,
    everything else takes the second. One being stale is invisible until the
    other is missing, so both are checked.
    """
    monkeypatch.delenv("ANAM_IN_FLIGHT_GRACE_MINUTES", raising=False)
    config.reload()

    assert config.in_flight_grace_minutes() == 41
    assert config.in_flight_grace_minutes() >= config.IN_FLIGHT_GRACE_FLOOR_MINUTES
    assert config._FALLBACK["conversations"]["in_flight_grace_minutes"] == 41


def test_the_floor_also_clears_the_measured_worst_case_not_only_the_ceilings():
    """The floor is built from enforced ceilings; measured timings must fit too.

    Measured 2026-09-01 on this machine (gemma4:26b, num_ctx=32768): cold load
    19.1 s, prompt eval 132.8 s at 30,167 tokens, generation 22.2 tok/s. A first
    model call is load + eval + a full output reserve; later calls skip the load.

    This also records why the old floor was wrong rather than merely
    superseded: the measured worst case was already above it.
    """
    output_seconds = config.history_output_reserve_tokens() / 22.2
    first_call = 19.1 + 132.8 + output_seconds
    later_call = 132.8 + output_seconds
    measured_turn_minutes = (
        first_call
        + (config.agent_max_iterations() - 1) * later_call
        + config.agent_tool_budget_seconds()
        + 22  # embedding and two dual-store writes, at their observed cost
    ) / 60

    # The gate adds a measured 0.45 s warm, which does not move this figure —
    # the enforced ceiling moved the floor, the measurement did not.
    assert 21 < measured_turn_minutes < 22
    assert measured_turn_minutes < config.IN_FLIGHT_GRACE_FLOOR_MINUTES
    assert measured_turn_minutes > 20, (
        "the 20-minute placeholder this replaced was already below the measured "
        "worst case, not merely below the enforced one"
    )


def test_short_window_has_no_floor(monkeypatch):
    """Closing a completed turn early only fragments a conversation."""
    monkeypatch.setenv("ANAM_IDLE_CLOSE_MINUTES", "1")
    config.reload()
    try:
        assert config.idle_close_minutes() == 1
    finally:
        monkeypatch.delenv("ANAM_IDLE_CLOSE_MINUTES", raising=False)
        config.reload()


# --- The sweep's query (review finding 20) ----------------------------------------------------


def test_the_sweeps_query_visits_only_open_conversations_messages(isolated_data_dir):
    """It runs before and after every turn. It used to group every message ever stored."""
    db.init_databases()
    seen = []
    with db.connection() as conn:
        real = db.connection

        @contextmanager
        def traced():
            conn.set_trace_callback(seen.append)
            yield conn

        db.connection = traced
        try:
            db.get_open_conversations_with_activity()
        finally:
            db.connection = real
            conn.set_trace_callback(None)
        plan = [row["detail"] for row in conn.execute(f"EXPLAIN QUERY PLAN {seen[0]}")]
    # "SCAN messages" walks every message; "SEARCH" goes straight to the ones asked for.
    of_messages = [line for line in plan if "messages" in line]
    assert of_messages and all(line.startswith("SEARCH") for line in of_messages), plan


def test_the_sweeps_answer_is_the_last_message_of_each_open_conversation(isolated_data_dir):
    db.init_databases()
    user = db.create_user("Lyle")
    rng = random.Random(20)
    expected = {}
    for n in range(12):
        cid = db.start_conversation(user)
        said = [(f"2026-12-26T10:{rng.randrange(6):02d}:00+00:00",     # equal times happen
                 rng.choice(["user", "assistant"])) for _ in range(rng.randrange(6))]
        for at, role in said:
            db.save_message(cid, user, role, "x", timestamp=at)
        if n % 3 == 0:
            db.end_conversation(cid)
            continue
        last = max((at for at, _ in said), default=None)
        # The latest time, and among equals the one stored last.
        expected[cid] = (last, next((r for at, r in reversed(said) if at == last), None), len(said))

    rows = db.get_open_conversations_with_activity()
    assert {r["id"]: (r["last_message_at"], r["last_role"], r["message_count"]) for r in rows} == {
        cid: (last or db.get_conversation(cid)["started_at"], role, count)
        for cid, (last, role, count) in expected.items()}
    assert [r["last_message_at"] for r in rows] == sorted(r["last_message_at"] for r in rows)
