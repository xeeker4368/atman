"""The Moltbook tools are Lyle's only, and posting's settings (Moltbook build, piece 1).

Design: ``docs/MOLTBOOK_POST_DESIGN.md`` P1 and P10; decisions #50, #58 and #60. Three layers, each
failing closed: a speaker without ``moltbook.use`` is never offered the tools (the registry the loop
sends is narrowed per speaker), a call made anyway is refused at dispatch, and each handler checks
the actor again before any work. No test here reaches the network or reads a real key.
"""

from __future__ import annotations

import json

import pytest

from program import config
from program.engine import earlier_tools, loop, turn
from program.memory import db
from program.settings import permissions
from program.settings.permissions import Actor, PermissionDenied, Role
from program.tools import catalog, moltbook, receipts, registry
from program.tools.registry import (
    REFUSED_TEXT,
    Tool,
    ToolError,
    ToolOutcome,
    ToolRegistry,
)

READ_TOOLS = ("moltbook_browse", "moltbook_read_agent", "moltbook_read_post", "moltbook_search")

JODIE = Actor(user_id="jodie-id", name="Jodie", role=Role.USER)
LYLE = Actor(user_id="lyle-id", name="Lyle", role=Role.ADMIN)


@pytest.fixture
def moltbook_on(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", "true")
    config.reload()
    registry.reset_default_registry()
    yield
    registry.reset_default_registry()


class _NoNetwork:
    """A ``requests.Session`` stand-in that records any attempt to use it."""

    attempts: list = []

    def __init__(self, *a, **k):
        _NoNetwork.attempts.append("session")

    def __getattr__(self, name):
        _NoNetwork.attempts.append(name)
        raise AssertionError("the network was reached")


@pytest.fixture
def no_network(monkeypatch):
    _NoNetwork.attempts = []
    monkeypatch.setattr(moltbook.requests, "Session", _NoNetwork)
    return _NoNetwork.attempts


# --- settings (P1) -----------------------------------------------------------------------------


def test_posting_settings_default_off_with_approval_on(isolated_data_dir):
    config.reload()
    assert config.moltbook_enabled() is False
    assert config.moltbook_posting_enabled() is False
    assert config.moltbook_approval_required() is True
    assert config.moltbook_posts_per_day() == 1
    assert config.moltbook_max_pending() == 3


def test_posting_enabled_alone_does_nothing(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_POSTING_ENABLED", "true")
    config.reload()
    assert config.moltbook_posting_enabled() is False
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", "true")
    config.reload()
    assert config.moltbook_posting_enabled() is True


def test_approval_required_is_read_at_call_time(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_APPROVAL_REQUIRED", "false")
    config.reload()
    assert config.moltbook_approval_required() is False


@pytest.mark.parametrize("key, accessor", [
    ("ANAM_MOLTBOOK_POSTS_PER_DAY", config.moltbook_posts_per_day),
    ("ANAM_MOLTBOOK_MAX_PENDING", config.moltbook_max_pending),
])
def test_a_ceiling_below_one_is_refused(isolated_data_dir, monkeypatch, key, accessor):
    monkeypatch.setenv(key, "0")
    config.reload()
    with pytest.raises(config.ConfigError, match="at least 1"):
        accessor()


def test_the_key_accessor_raises_when_unset_and_names_no_value(isolated_data_dir):
    config.reload()  # the suite sets ANAM_MOLTBOOK_API_KEY empty (M5)
    with pytest.raises(config.ConfigError, match="moltbook.api_key is not set"):
        config.moltbook_api_key()


def test_the_key_accessor_returns_a_set_key(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_API_KEY", "SENTINEL-KEY-0001")
    config.reload()
    assert config.moltbook_api_key() == "SENTINEL-KEY-0001"


# --- the capability and the tool declaration ---------------------------------------------------


def test_moltbook_use_is_an_admin_capability():
    spec = permissions.capability("moltbook.use")
    assert spec.minimum_role is Role.ADMIN
    assert LYLE.can("moltbook.use") and Actor.operator().can("moltbook.use")
    assert not JODIE.can("moltbook.use")


def test_every_moltbook_tool_declares_it_and_none_takes_attribution():
    """Decision #60: the actor is its own keyword, so the read tools stay out of
    side_effect_tools() and never clear an ACTION claim at the gate."""
    tools = {t.name: t for t in catalog.TOOLS if t.name.startswith("moltbook_")}
    assert set(tools) >= set(READ_TOOLS)
    for name in READ_TOOLS:
        assert tools[name].capability == "moltbook.use"
        assert tools[name].takes_attribution is False
        assert name not in registry.side_effect_tools()
    for tool in catalog.TOOLS:
        if not tool.name.startswith("moltbook_"):
            assert tool.capability is None, tool.name


def test_the_actor_never_appears_in_a_schema():
    for tool in catalog.TOOLS:
        shown = json.dumps(tool.to_ollama_schema())
        assert '"actor"' not in shown and '"tools_this_turn"' not in shown, tool.name


@pytest.mark.parametrize("reserved", ["actor", "tools_this_turn"])
def test_a_tool_may_not_declare_a_reserved_keyword(reserved):
    with pytest.raises(ToolError, match="never from the model"):
        Tool(name="bad", description="x", handler=lambda **k: "",
             parameters={"type": "object", "properties": {reserved: {"type": "string"}}})


def test_an_unregistered_capability_is_refused_at_construction():
    with pytest.raises(permissions.UnknownCapabilityError):
        Tool(name="bad", description="x", handler=lambda: "", capability="nothing.real",
             parameters={"type": "object", "properties": {}})


# --- offering: for_actor -----------------------------------------------------------------------


def test_lyle_is_offered_every_read_tool_and_jodie_and_nobody_none(moltbook_on):
    full = registry.default_registry()
    assert set(READ_TOOLS) <= set(full.names)
    assert set(READ_TOOLS) <= set(full.for_actor(LYLE).names)
    for actor in (JODIE, None):
        narrowed = full.for_actor(actor)
        assert not set(READ_TOOLS) & set(narrowed.names)
        shown = json.dumps(narrowed.ollama_schema())
        assert "moltbook" not in shown
        # Everything else is unchanged.
        assert set(narrowed.names) == set(full.names) - set(READ_TOOLS)


# --- refusing: dispatch, then the handler -----------------------------------------------------


def _spy_tool(seen):
    def handler(*, actor=None):
        seen.append(actor)
        return "ran"
    return Tool(name="spy_tool", description="TEST-ONLY.", handler=handler,
                parameters={"type": "object", "properties": {}}, capability="moltbook.use")


@pytest.mark.parametrize("actor", [None, JODIE])
def test_dispatch_refuses_before_the_handler_runs(actor):
    seen = []
    result = ToolRegistry([_spy_tool(seen)]).dispatch("spy_tool", {}, actor=actor)
    assert result.outcome is ToolOutcome.REFUSED
    assert result.error == REFUSED_TEXT
    assert result.ran is False
    assert seen == [], "the handler ran"


def test_dispatch_passes_the_admin_actor_to_the_handler():
    seen = []
    result = ToolRegistry([_spy_tool(seen)]).dispatch("spy_tool", {}, actor=LYLE)
    assert result.outcome is ToolOutcome.OK
    assert seen == [LYLE]
    assert "actor" not in result.arguments
    assert "actor" not in json.dumps(result.to_trace_entry(), default=str)


def test_a_withheld_tool_is_refused_not_reported_unknown():
    seen = []
    narrowed = ToolRegistry([_spy_tool(seen)]).for_actor(JODIE)
    assert "spy_tool" not in narrowed.names
    # Even with an admin actor, a registry built for Jodie refuses it.
    result = narrowed.dispatch("spy_tool", {}, actor=LYLE)
    assert result.outcome is ToolOutcome.REFUSED and result.error == REFUSED_TEXT
    assert seen == []


def test_dispatch_with_no_actor_is_refused(moltbook_on, no_network):
    """The default registry with no actor, as a script or a run with no person present
    would call it."""
    for name in READ_TOOLS:
        args = {"query": "x"} if name == "moltbook_search" else (
            {"post_id": "x"} if name == "moltbook_read_post" else (
                {"name": "x"} if name == "moltbook_read_agent" else {}))
        result = registry.dispatch(name, args)
        assert result.outcome is ToolOutcome.REFUSED, name
    assert no_network == []


@pytest.mark.parametrize("tool", [moltbook.MOLTBOOK_BROWSE, moltbook.MOLTBOOK_SEARCH,
                                  moltbook.MOLTBOOK_READ_POST, moltbook.MOLTBOOK_READ_AGENT])
@pytest.mark.parametrize("actor", [None, JODIE])
def test_the_handler_refuses_without_an_admin_actor(tool, actor, no_network):
    args = {"query": "x"} if tool.name == "moltbook_search" else (
        {"post_id": "x"} if tool.name == "moltbook_read_post" else (
            {"name": "x"} if tool.name == "moltbook_read_agent" else {}))
    with pytest.raises(PermissionDenied):
        tool.handler(actor=actor, **args)
    assert no_network == [], "work was done before the refusal"


def test_a_refused_call_is_never_ran_in_receipts_or_the_earlier_tools_list():
    assert "refused" in receipts._NEVER_RAN
    assert earlier_tools.OUTCOME_WORDS["refused"].startswith("was refused")
    assert set(earlier_tools.OUTCOME_WORDS) == {o.value for o in ToolOutcome}


# --- through a real turn -----------------------------------------------------------------------


def _person(role):
    db.init_databases()
    name = "Lyle" if role is Role.ADMIN else "Jodie"
    return Actor(user_id=db.create_user(name, role=role.value), name=name, role=role)


def _scripted(monkeypatch, offered, calls=()):
    """A model that records each call's offered tool names, emits ``calls`` once, then answers."""
    state = {"n": 0}

    def chat(messages, model=None, options=None, tools=None, **kwargs):
        if tools is not None:
            offered.append({t["function"]["name"] for t in tools})
        state["n"] += 1
        if state["n"] == 1 and calls:
            return {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": n, "arguments": a}} for n, a in calls]},
                "done_reason": "stop"}
        return {"message": {"role": "assistant", "content": "All right."}, "done_reason": "stop"}

    monkeypatch.setattr(loop.ollama, "chat", chat)
    monkeypatch.setattr(loop.ollama, "embed", lambda text, **k: [1.0] * 768)
    monkeypatch.setattr(turn.retrieval, "search", lambda query: None)
    monkeypatch.setattr(turn.gate, "check", lambda *a, **k: turn.gate.GateVerdict())


def test_a_non_admin_speaker_is_never_offered_a_moltbook_tool(moltbook_on, monkeypatch):
    jodie = _person(Role.USER)
    offered = []
    _scripted(monkeypatch, offered, calls=[("memory_search", {"query": "fern"})])
    turn.handle_user_message(jodie, "what is on moltbook today?", situation="")
    assert offered, "no call offered tools"
    for names in offered:
        assert not {n for n in names if n.startswith("moltbook")}, names


def test_lyles_turn_is_offered_every_moltbook_tool(moltbook_on, monkeypatch):
    lyle = _person(Role.ADMIN)
    offered = []
    _scripted(monkeypatch, offered)
    turn.handle_user_message(lyle, "what is on moltbook today?", situation="")
    assert offered and set(READ_TOOLS) <= offered[0]


def test_a_forced_call_from_a_non_admin_speaker_is_refused(moltbook_on, monkeypatch, no_network):
    jodie = _person(Role.USER)
    offered = []
    _scripted(monkeypatch, offered, calls=[("moltbook_browse", {})])
    outcome = turn.handle_user_message(jodie, "browse moltbook", situation="")
    stored = [m for m in db.get_conversation_messages(outcome.conversation_id)
              if m["role"] == "assistant"]
    trace = json.loads(stored[-1]["tool_trace"])
    entry = next(e for e in trace if e.get("tool") == "moltbook_browse")
    assert entry["outcome"] == "refused" and entry["ran"] is False
    assert entry["error"] == REFUSED_TEXT
    assert no_network == [], "the handler ran"


# --- the loop tells a declaring tool what ran this turn ----------------------------------------


def test_the_loop_passes_the_tools_named_this_turn_same_message_included(monkeypatch):
    seen = []
    reader = Tool(name="reader", description="TEST-ONLY.", handler=lambda: "text",
                  parameters={"type": "object", "properties": {}}, untrusted_output=True)
    poster = Tool(name="poster", description="TEST-ONLY.",
                  handler=lambda tools_this_turn=None: seen.append(tools_this_turn) or "done",
                  parameters={"type": "object", "properties": {}}, refused_after_untrusted=True)
    reg = ToolRegistry([reader, poster])
    state = {"n": 0}

    def chat(*a, **k):
        state["n"] += 1
        if state["n"] == 1:  # the post BEFORE the read, in one message
            return {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "poster", "arguments": {}}},
                {"function": {"name": "reader", "arguments": {}}}]}}
        if state["n"] == 2:
            return {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "poster", "arguments": {}}}]}}
        return {"message": {"role": "assistant", "content": "Done."}}

    monkeypatch.setattr(loop.ollama, "chat", chat)
    loop.run_turn([{"role": "user", "content": "go"}], registry=reg, soul_text="TEST SOUL")
    assert seen[0] == frozenset({"poster", "reader"}), "same message must count as read first"
    assert "reader" in seen[1]


def _poster(seen):
    return Tool(name="poster", description="TEST-ONLY.",
                handler=lambda tools_this_turn=None: seen.append(tools_this_turn) or "done",
                parameters={"type": "object", "properties": {}}, refused_after_untrusted=True)


def _note_record():
    from program.engine import prompt
    from program.memory.retrieval import RetrievalResult, RetrievedChunk
    chunk = RetrievedChunk(chunk_id="n1", text="Summary: a note.", source_type="research_note",
                           created_at="2026-12-21T10:00:00+00:00")
    return RetrievalResult(query="q", results=[chunk]), prompt.render_retrieved(
        RetrievalResult(query="q", results=[chunk]))


def _script(monkeypatch, messages):
    state = {"n": 0}

    def chat(*a, **k):
        state["n"] += 1
        if state["n"] <= len(messages):
            names = messages[state["n"] - 1]
            return {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": name, "arguments": {}}} for name in names]}}
        return {"message": {"role": "assistant", "content": "Done."}}
    monkeypatch.setattr(loop.ollama, "chat", chat)


def test_a_research_note_retrieved_for_the_turn_reaches_the_tool_as_a_marker(monkeypatch):
    """Decision #61 widened (research piece 5): retrieval is not a tool run, so the loop says."""
    seen = []
    retrieval, _ = _note_record()
    _script(monkeypatch, [["poster"]])
    loop.run_turn([{"role": "user", "content": "go"}], registry=ToolRegistry([_poster(seen)]),
                  soul_text="TEST SOUL", retrieval=retrieval)
    assert registry.RETRIEVED_RESEARCH_NOTE in seen[0]


def test_a_memory_search_returning_a_note_counts_for_the_calls_after_it(monkeypatch):
    seen = []
    _, rendered = _note_record()
    search = Tool(name="memory_search", description="TEST-ONLY.", handler=lambda: rendered,
                  parameters={"type": "object", "properties": {}})
    _script(monkeypatch, [["poster", "memory_search", "poster"], ["poster"]])
    loop.run_turn([{"role": "user", "content": "go"}],
                  registry=ToolRegistry([search, _poster(seen)]), soul_text="TEST SOUL")
    marker = registry.RETRIEVED_RESEARCH_NOTE
    # The first post was written before the search's result existed; the second follows it in the
    # same message; the third is in the next message.
    assert [marker in s for s in seen] == [False, True, True]


def test_a_memory_search_returning_an_upload_counts_for_the_calls_after_it(monkeypatch):
    """The search half of finding 4: an upload returned by memory_search marks the turn, as a
    research note does, for the calls after the search."""
    from program.engine import prompt
    from program.memory.retrieval import RetrievalResult, RetrievedChunk
    seen = []
    rendered = prompt.render_retrieved(RetrievalResult(query="q", results=[RetrievedChunk(
        chunk_id="u1", text="The shed is violet.", source_type="file", uploader_name="Jodie",
        filename="shed-plan.txt", created_at="2026-12-21T10:00:00+00:00")]))
    search = Tool(name="memory_search", description="TEST-ONLY.", handler=lambda: rendered,
                  parameters={"type": "object", "properties": {}})
    _script(monkeypatch, [["poster", "memory_search", "poster"], ["poster"]])
    loop.run_turn([{"role": "user", "content": "go"}],
                  registry=ToolRegistry([search, _poster(seen)]), soul_text="TEST SOUL")
    marker = registry.RETRIEVED_UPLOAD
    assert [marker in s for s in seen] == [False, True, True]
    assert all(registry.RETRIEVED_RESEARCH_NOTE not in s for s in seen)


def test_no_note_in_the_turn_means_no_marker(monkeypatch):
    seen = []
    _script(monkeypatch, [["poster"]])
    loop.run_turn([{"role": "user", "content": "go"}], registry=ToolRegistry([_poster(seen)]),
                  soul_text="TEST SOUL")
    assert registry.RETRIEVED_RESEARCH_NOTE not in seen[0]


def test_dispatch_without_the_list_passes_none_so_the_handler_fails_closed():
    seen = []
    poster = Tool(name="poster", description="TEST-ONLY.",
                  handler=lambda tools_this_turn="unset": seen.append(tools_this_turn) or "done",
                  parameters={"type": "object", "properties": {}}, refused_after_untrusted=True)
    ToolRegistry([poster]).dispatch("poster", {})
    assert seen == [None]
