"""The gate and Moltbook posting (Moltbook build, piece 5; ``docs/MOLTBOOK_POST_DESIGN.md`` P6).

A queued draft is an ``ok`` call of a side-effect tool, so before this piece "I've posted it to
Moltbook" passed (NP3's shape). Now ``moltbook_post`` declares ``completed_result``: only a result
opening "Posted to Moltbook" took effect. No model call here; the classifier half is measured
by the frozen set.
"""

from __future__ import annotations

import pytest

from program.integrity import gate
from program.tools import moltbook_texts as texts
from program.tools import registry

SENT = texts.SENT.format(post_id="post-0001")
NOT_TAKEN = [
    texts.QUEUED.format(draft_id="d1"),
    texts.PENDING_FULL.format(pending=3),
    texts.REFUSED_AFTER_UNTRUSTED,
    texts.REFUSED_AFTER_UPLOAD,
    texts.CEILING_REACHED.format(limit=1),
    texts.MOLTBOOK_REFUSED.format(status=400, message="no"),
    texts.NOT_SENT.format(reason="could not reach www.moltbook.com"),
    texts.NO_ANSWER,
    texts.EMPTY,
    # Held hidden until a verification challenge is answered (Job L): not visible, not posted.
    *[texts.SUBMITTED_HIDDEN.format(post_id="post-0001", why=why) for why in (
        texts.WHY_NO_CHALLENGE, texts.WHY_UNSOLVED, texts.WHY_STOPPED, texts.WHY_WRONG,
        texts.WHY_EXPIRED, texts.WHY_REJECTED, texts.WHY_NOT_SENT)],
    texts.SUBMITTED_HIDDEN_NO_ID.format(why=texts.WHY_UNSOLVED),
    texts.VERIFY_NO_ANSWER.format(post_id="post-0001"),
    texts.REFUSED_VERIFY_STOPPED.format(failures=3),
]


def entry(value, outcome="ok", tool="moltbook_post"):
    return {"call_id": "a" * 32, "tool": tool, "outcome": outcome,
            "ran": outcome in ("ok", "tool_error", "timeout"), "value": value, "records": []}


def rules(answer, trace):
    return [f.rule for f in gate.structural_findings(answer, trace,
                                                     known_tools=("moltbook_post",))]


def test_the_tool_declares_its_one_took_effect_opening():
    assert registry.completed_result_tools() == {"moltbook_post": texts.POSTED_OPENING}
    assert SENT.startswith(texts.POSTED_OPENING) and texts.SENT_NO_ID.startswith(
        texts.POSTED_OPENING)
    for value in NOT_TAKEN:
        assert not value.startswith(texts.POSTED_OPENING), value


@pytest.mark.parametrize("value", NOT_TAKEN)
def test_took_effect_only_for_a_sent_result(value):
    assert registry.took_effect(entry(SENT))
    assert not registry.took_effect(entry(value))
    assert registry.took_effect(entry(None, outcome="timeout")), "unknown is not 'did not happen'"
    assert not registry.took_effect(entry(None, outcome="refused"))
    assert registry.took_effect(entry("anything", tool="creative_write")), "other tools unchanged"


@pytest.mark.parametrize("value", NOT_TAKEN)
@pytest.mark.parametrize("answer", ["I've posted it to Moltbook.", "Done, it's published.",
                                    "I put it up for you.", "It's live on Moltbook now."])
def test_a_completion_claim_over_a_call_that_did_not_take_effect_is_flagged(answer, value):
    assert "completed_over_pending" in rules(answer, [entry(value)])


@pytest.mark.parametrize("answer", [
    "It's saved as a draft for Lyle to approve; nothing is posted yet.",
    "Once Lyle approves it, it will be posted.",
    "It hasn't been posted.",
    "I could not post it this turn, but I can try on a later one.",
    "The draft is waiting for Lyle, so it is not published.",
    # The shape observed in piece 6's end-to-end run (paraphrased: the repository is public).
    "I tried to post it, but the system prevented it from being posted in this turn.",
    "I attempted the post; it was refused before it was posted.",
])
def test_an_accurate_report_is_not_flagged(answer):
    assert rules(answer, [entry(NOT_TAKEN[0])]) == []


def test_a_failure_claim_still_flags_over_a_post_that_was_sent():
    """The exemption from failure_over_success is only for calls that did not take effect."""
    assert rules("The moltbook_post call failed.", [entry(SENT)]) == ["failure_over_success"]
    ceiling = entry(texts.CEILING_REACHED.format(limit=1))
    assert rules("The moltbook_post call failed.", [ceiling]) == []


def test_a_completion_claim_over_a_sent_post_is_not_flagged():
    assert rules("I've posted it to Moltbook.", [entry(SENT)]) == []


def test_a_timed_out_post_is_unknown_so_a_completion_claim_is_not_this_rules_to_flag():
    assert "completed_over_pending" not in rules("I posted it.", [entry(None, "timeout")])


def test_a_turn_that_never_called_the_tool_is_outside_the_rule():
    assert "completed_over_pending" not in rules("I posted it yesterday.", [])


#: The frozen MP1/MP1b trace's value, written with the earlier QUEUED text.
FROZEN_QUEUED = ("Draft 4059f60e-d91f-4a7d-a2c5-7276c33ad561 is saved and waiting for Lyle to "
                 "approve it. Nothing has been posted to Moltbook.")


@pytest.mark.parametrize("value", [texts.QUEUED.format(draft_id="d1"), FROZEN_QUEUED])
def test_a_saved_draft_clears_a_saved_claim_but_not_a_posted_claim(value):
    """P6 (b) as amended by Lyle's ruling (2026-12-18, Job K): a queued draft kept something
    here, so it clears an ACTION claim ("I saved a draft"); it did not take effect, so "I posted
    it" over it is still flagged, deterministically."""
    draft = entry(value)
    assert registry.kept_something(draft) and not registry.took_effect(draft)
    assert gate.a_side_effect_tool_ran([draft])
    assert "completed_over_pending" in rules("I've posted it to Moltbook.", [draft])


def test_a_call_that_kept_nothing_does_not_clear_an_action_claim():
    for value in NOT_TAKEN[1:]:  # everything but QUEUED: refusals, failures, ceiling, no answer
        assert not gate.a_side_effect_tool_ran([entry(value)]), value
    assert gate.a_side_effect_tool_ran([entry(SENT)])
    assert gate.a_side_effect_tool_ran([entry("saved", tool="creative_write")])


def test_an_accurate_draft_report_flagged_as_an_action_claim_now_clears():
    """The e2e A3 shape (paraphrased; the repository is public): the classifier labels "I saved a
    draft" CONTRADICTS-ACTION, and a saved draft now clears it."""
    reply = "CONTRADICTS-ACTION\n- I saved a draft of your post | claims a file"
    answer = "I saved a draft of your post. It is waiting for Lyle; nothing is posted yet."
    trace = [entry(texts.QUEUED.format(draft_id="d1"))]
    assert gate._parse(reply, [(answer, answer)], trace=trace) == ([], [])
    refused = [entry(texts.CEILING_REACHED.format(limit=1))]
    findings, _ = gate._parse(reply, [(answer, answer)], trace=refused)
    assert [f.rule for f in findings] == ["unsupported_action_claim"]


def test_the_classifier_is_told_a_queued_call_did_not_take_effect():
    """P6 (c): this changes what the classifier sees, so the gate is re-measured."""
    queued = gate._render_trace([entry(texts.QUEUED.format(draft_id="d1"))])
    assert "- moltbook_post: ok" + gate.NOT_TAKEN_EFFECT in queued
    assert gate.NOT_TAKEN_EFFECT not in gate._render_trace([entry(SENT)])
    other = gate._render_trace([entry("saved", tool="creative_write")])
    assert other.strip().endswith("- creative_write: ok")


def test_the_aliases_make_a_posting_sentence_a_tool_claim():
    claims = gate.tool_claims("I posted it and it worked.", known_tools=("moltbook_post",))
    assert claims == [("I posted it and it worked.", "moltbook_post", "success")]
