"""The Moltbook posting tool, on the queue path (Moltbook build, piece 3).

Design: ``docs/MOLTBOOK_POST_DESIGN.md`` P4 and P7. With approval required the tool writes one
draft row and nothing else: no network, no key. The key accessor is patched to raise and the
network is replaced by a recorder throughout.
"""

from __future__ import annotations

import json
import re

import pytest

from program import config
from program.engine import earlier_tools
from program.memory import db
from program.memory import moltbook_drafts as drafts
from program.settings.permissions import Actor, Role
from program.tools import moltbook, moltbook_post, receipts, registry
from program.tools import moltbook_texts as texts
from program.tools.registry import ToolOutcome

POST = {"title": "On fern spores", "content": "They are smaller than they look."}


@pytest.fixture
def store(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", "true")
    monkeypatch.setenv("ANAM_MOLTBOOK_POSTING_ENABLED", "true")
    config.reload()
    registry.reset_default_registry()
    db.init_databases()

    def never(*a, **k):
        raise AssertionError("the Moltbook key was read")

    monkeypatch.setattr(config, "moltbook_api_key", never)
    monkeypatch.setattr(moltbook.requests, "Session", never)
    lyle = Actor(db.create_user("Lyle", role="admin"), "Lyle", Role.ADMIN)
    yield lyle
    registry.reset_default_registry()


def _dispatch(actor, arguments=POST):
    return registry.dispatch("moltbook_post", dict(arguments), actor=actor,
                             attribution=registry.AttributionContext(actor.user_id),
                             tools_this_turn=frozenset({"moltbook_post"}))


# --- the declaration ---------------------------------------------------------------------------


def test_what_the_tool_declares():
    tool = moltbook_post.MOLTBOOK_POST
    assert tool.capability == "moltbook.use"
    assert tool.takes_attribution and tool.refused_after_untrusted
    assert not tool.untrusted_output and tool.empty_result is None
    assert set(tool.properties) == {"title", "content", "submolt"}
    assert tool.required == ("title", "content")
    assert "moltbook_post" in registry.side_effect_tools()
    assert tool.description == texts.POST_DESCRIPTION


@pytest.mark.parametrize("enabled, posting, offered", [
    ("false", "false", False), ("false", "true", False), ("true", "false", False),
    ("true", "true", True)])
def test_offered_only_with_both_flags_on(isolated_data_dir, monkeypatch, enabled, posting,
                                         offered):
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", enabled)
    monkeypatch.setenv("ANAM_MOLTBOOK_POSTING_ENABLED", posting)
    config.reload()
    registry.reset_default_registry()
    try:
        assert ("moltbook_post" in registry.default_registry().names) is offered
    finally:
        registry.reset_default_registry()


# --- the queue path ----------------------------------------------------------------------------


def test_a_call_writes_one_pending_draft_and_says_nothing_is_posted(store):
    result = _dispatch(store)
    assert result.outcome is ToolOutcome.OK
    [record] = result.records
    assert record.kind == "moltbook_draft"
    row = drafts.get(record.id)
    assert (row["status"], row["send_state"], row["title"], row["user_id"]) == (
        "pending", None, POST["title"], store.user_id)
    assert result.value == texts.QUEUED.format(draft_id=record.id)
    assert "not on Moltbook" in result.value and "nothing has been posted" in result.value


def test_the_pending_cap_refuses_with_no_record(store, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_MAX_PENDING", "1")
    config.reload()
    _dispatch(store)
    refused = _dispatch(store)
    assert refused.outcome is ToolOutcome.OK and refused.records == ()
    assert refused.value == texts.PENDING_FULL.format(pending=1)
    assert len(drafts.listing()) == 1


def test_a_blank_post_is_not_saved(store):
    result = _dispatch(store, {"title": "  ", "content": "x"})
    assert result.value == texts.EMPTY and result.records == ()
    assert drafts.listing() == []


def test_jodie_cannot_draft_even_with_every_flag_on(store):
    jodie = Actor(db.create_user("Jodie", role="user"), "Jodie", Role.USER)
    result = _dispatch(jodie)
    assert result.outcome is ToolOutcome.REFUSED
    assert drafts.listing() == []


def test_the_handler_refuses_without_an_admin_actor(store):
    with pytest.raises(PermissionError):
        moltbook_post.post(**POST, attribution=registry.AttributionContext(store.user_id),
                           actor=None, tools_this_turn=frozenset())
    assert drafts.listing() == []


# --- receipts: what the person and the earlier-tools list are told ----------------------------


def _entry(result):
    return json.loads(json.dumps(result.to_trace_entry(), default=str))


def test_the_receipt_follows_the_row(store):
    entry = _entry(_dispatch(store))
    draft_id = entry["records"][0]["id"]
    [receipt] = receipts.for_trace([entry])
    assert (receipt.kind, receipt.outcome) == ("moltbook_draft", texts.DRAFT_AWAITING_APPROVAL)
    assert "Nothing is posted" in receipt.text
    drafts.reject(draft_id)
    assert receipts.for_trace([entry])[0].outcome == texts.DRAFT_REJECTED


@pytest.mark.parametrize("send, word", [("sent", texts.POSTED), ("failed", texts.NOT_POSTED),
                                        ("unknown", texts.POST_UNKNOWN),
                                        ("submitted_hidden", texts.POST_HIDDEN)])
def test_the_receipt_reads_the_send_state(store, send, word):
    entry = _entry(_dispatch(store))
    draft_id = entry["records"][0]["id"]
    drafts.approve_and_reserve(draft_id, posts_per_day=5)
    assert receipts.for_trace([entry])[0].outcome == texts.POSTING_UNCONFIRMED
    drafts.record_outcome(draft_id, send, post_id="p1" if send == "sent" else None)
    assert receipts.for_trace([entry])[0].outcome == word


@pytest.mark.parametrize("outcome, word", [("ok", texts.NOT_POSTED), ("refused", texts.NOT_POSTED),
                                           ("tool_error", texts.NOT_POSTED),
                                           ("timeout", receipts.UNKNOWN)])
def test_a_call_with_no_record_reads_not_posted_unless_it_timed_out(store, outcome, word):
    entry = {"tool": "moltbook_post", "outcome": outcome, "records": []}
    assert receipts.for_trace([entry])[0].outcome == word


def test_the_earlier_tools_list_shows_the_drafts_state(store):
    entry = _entry(_dispatch(store))
    [piece] = earlier_tools.call_pieces([entry])
    assert piece == "moltbook_post succeeded, recorded as draft_awaiting_approval"


# --- the texts ---------------------------------------------------------------------------------


def test_only_the_sent_text_says_posted_unnegated():
    results = {name: value for name, value in vars(texts).items()
               if name.isupper() and isinstance(value, str) and " " in value
               and not name.endswith("DESCRIPTION")}
    for name, value in results.items():
        if name in ("SENT", "SENT_NO_ID", "POSTED_OPENING"):  # used only when the row says sent
            assert value.startswith("Posted to Moltbook")
            continue
        if name == "QUEUED_OPENING":  # a fragment: QUEUED's opening, which the gate keys on
            assert texts.QUEUED.startswith(value)
            continue
        if name.startswith("WHY_"):  # a fragment: the {why} of SUBMITTED_HIDDEN (Job M)
            assert "{why}" in texts.SUBMITTED_HIDDEN
            continue
        if name == "SOLVER_INSTRUCTIONS":  # the solver's prompt, not a result (Job M)
            continue
        # "not visible": a hidden post IS on Moltbook, held until its challenge is answered, so
        # "nothing is on Moltbook" would be false for it (Job L/M).
        assert re.search(r"nothing|not known|not visible", value, re.IGNORECASE), (name, value)
        for match in re.finditer(r"\bposted\b", value, re.IGNORECASE):
            before = value[:match.start()].lower()
            assert re.search(r"(nothing (has been|was)|not|whether it was) $", before), (
                name, value)
