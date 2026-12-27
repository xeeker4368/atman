"""Answering a verification challenge on both paths (Job M (3) to (5); P12, decision #62).

Stub transport and stub model only: no network, no Ollama, no real key. Every answer and challenge
here is INVENTED from Moltbook's ``skill.md`` (fetched 2026-12-18): **the real format is
unmeasured** until the first live challenge.
"""

from __future__ import annotations

import json

import pytest
import requests

from program import config
from program.memory import db
from program.memory import moltbook_drafts as drafts
from program.tools import moltbook_post, registry
from program.tools import moltbook_texts as texts
from scripts import moltbook as command
from tests import test_moltbook_posting as posting
from tests.test_moltbook_posting import StubResponse, _call

stub, lyle, approval_off = posting.stub, posting.lyle, posting.approval_off  # shared fixtures

CHALLENGE = "A] lO^bSt-Er S[wImS aT/ tW]eNn-Tyy mE^tE[rS aNd] SlO/wS bY^ fI[vE"
AGREE = ['{"a": 20, "op": "-", "b": 5}'] * 2
DISAGREE = ['{"a": 20, "op": "-", "b": 5}', '{"a": 20, "op": "+", "b": 5}']
PUBLISHED = {"success": True, "message": "Verification successful! Your post is now published.",
             "content_type": "post", "content_id": "post-0002"}


def created(post_id="post-0002", code="vc-0001", text=CHALLENGE):
    return StubResponse(201, {"success": True, "verification_required": True,
                              "post": {"id": post_id, "verification_status": "pending",
                                       "verification": {"verification_code": code,
                                                        "challenge_text": text,
                                                        "expires_at": "2026-12-18T12:05:00Z"}}})


def _rows(table):
    with db.connection() as conn:
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def _approve(lyle, answers, model, capsys):
    draft_id = _call(lyle).records[0].id
    posting.StubSession.answers = list(answers)
    posting.StubSession.model_replies = list(model)
    code = command.main(["approve", draft_id])
    return draft_id, code, capsys.readouterr().out


@pytest.fixture
def roomy(stub, monkeypatch):
    """Room for several sends in one day, so the stop is what is tested, not the ceiling."""
    monkeypatch.setenv("ANAM_MOLTBOOK_POSTS_PER_DAY", "10")
    monkeypatch.setenv("ANAM_MOLTBOOK_MAX_PENDING", "10")
    config.reload()


# --- the approve command ------------------------------------------------------------------------


def test_approve_answers_the_challenge_once_and_the_post_is_posted(stub, lyle, capsys):
    draft_id, code, out = _approve(lyle, [created(), StubResponse(200, PUBLISHED)], AGREE, capsys)
    assert code == 0
    assert "posted (post id post-0002) after its verification challenge was answered" in out
    row = drafts.get(draft_id)
    assert (row["send_state"], row["post_id"], row["send_error"]) == ("sent", "post-0002", None)
    send, answer = stub.requests
    assert answer["url"].endswith("/verify")
    assert answer["json"] == {"verification_code": "vc-0001", "answer": "15.00"}
    [entry] = _rows("moltbook_verifications")
    assert (entry["result"], entry["failure"], entry["draft_id"]) == ("published", 0, draft_id)
    assert drafts.consecutive_verification_failures() == 0
    assert len(stub.model_calls) == 2


def test_approve_refuses_and_sends_nothing_when_the_local_model_is_unreachable(stub, lyle,
                                                                             capsys):
    draft_id = _call(lyle).records[0].id
    stub.ollama_up = False
    assert command.main(["approve", draft_id]) == 1
    assert "the local model (Ollama) is not reachable" in capsys.readouterr().out
    assert drafts.get(draft_id)["status"] == "pending" and stub.requests == []
    assert drafts.count_today() == 0


@pytest.mark.parametrize("answer, result, why", [
    (StubResponse(200, {"success": False, "error": "Incorrect answer", "hint": "Try again"}),
     "wrong", texts.WHY_WRONG),
    (StubResponse(410, {"success": False, "error": "Verification expired"}), "expired",
     texts.WHY_EXPIRED),
    (StubResponse(404, {"success": False, "error": "Invalid verification code"}), "invalid_code",
     texts.WHY_REJECTED),
    (StubResponse(409, {"success": False, "error": "Already answered"}), "already_used",
     texts.WHY_REJECTED),
    (posting.never_connected(), "not_sent", texts.WHY_NOT_SENT),
])
def test_a_failed_answer_leaves_the_post_hidden_and_counts_once(stub, lyle, capsys, answer,
                                                                result, why):
    draft_id, code, out = _approve(lyle, [created(), answer], AGREE, capsys)
    assert code == 1 and "NOT visible" in out and "posted (" not in out
    assert "Failed challenges in a row: 1" in out
    row = drafts.get(draft_id)
    assert row["send_state"] == "submitted_hidden"
    assert row["send_error"].startswith(f"verification {result}:")
    assert len(stub.requests) == 2, "one send and one answer: never a retry"
    [entry] = _rows("moltbook_verifications")
    assert (entry["result"], entry["failure"]) == (result, 1)
    assert drafts.count_today() == 1, "it counts toward the daily limit"


def test_moltbooks_words_reach_lyle_not_the_model(stub, lyle, approval_off):
    stub.answers = [created(), StubResponse(200, {"success": False, "error": "Incorrect answer",
                                                  "hint": "Read it again"})]
    stub.model_replies = list(AGREE)
    value = _call(lyle).value
    assert value == texts.SUBMITTED_HIDDEN.format(post_id="post-0002", why=texts.WHY_WRONG)
    assert "Incorrect" not in value and "Read it again" not in value
    row = drafts.get(_rows("moltbook_drafts")[0]["id"])
    assert row["send_error"] == "verification wrong: HTTP 200: Incorrect answer; Read it again"


def test_unsolved_submits_nothing_and_counts_as_a_failure(stub, lyle, capsys):
    draft_id, code, out = _approve(lyle, [created()], DISAGREE, capsys)
    assert code == 1 and "the readings disagreed" in out and "will expire" in out
    assert [r["url"].rsplit("/", 1)[1] for r in stub.requests] == ["posts"], "no answer was sent"
    assert _rows("moltbook_verifications")[0]["result"] == "unsolved"
    assert drafts.consecutive_verification_failures() == 1


@pytest.mark.parametrize("error", [requests.exceptions.ReadTimeout("slow"),
                                   requests.exceptions.ConnectionError("reset")])
def test_no_answer_to_the_verify_call_is_not_confirmed_and_counts(stub, lyle, capsys, error):
    draft_id, code, out = _approve(lyle, [created(), error], AGREE, capsys)
    assert code == 1 and "NOT confirmed" in out
    assert _rows("moltbook_verifications")[0]["result"] == "no_answer"
    assert drafts.consecutive_verification_failures() == 1


def test_a_create_answer_with_no_challenge_is_recorded_and_counts(stub, lyle, capsys):
    hidden = StubResponse(201, {"success": True, "verification_required": True,
                                "post": {"id": "p5"}})
    draft_id, code, out = _approve(lyle, [hidden], [], capsys)
    assert code == 1 and stub.model_calls == []
    assert _rows("moltbook_verifications")[0]["result"] == "no_challenge"


def test_a_plain_create_answer_needs_no_model_and_writes_no_verification(stub, lyle, capsys):
    draft_id, code, out = _approve(lyle, [StubResponse(201)], [], capsys)
    assert code == 0 and stub.model_calls == [] and _rows("moltbook_verifications") == []


# --- the stop, the reset, and a success -------------------------------------------------------


def test_three_failures_stop_answering_until_reset_verify(roomy, lyle, capsys):
    for answers, model in (([created()], DISAGREE),
                           ([created(), StubResponse(410, {"error": "expired"})], AGREE),
                           ([created(), StubResponse(200, {"success": False})], AGREE)):
        _approve(lyle, answers, model, capsys)
    assert drafts.consecutive_verification_failures() == 3
    requests_before, calls_before = len(posting.StubSession.requests), len(
        posting.StubSession.model_calls)
    used_before = drafts.count_today()
    # Job N: while answering is stopped, approve refuses and sends nothing.
    draft_id, code, out = _approve(lyle, [created()], [], capsys)
    assert code == 1 and out.startswith("not approved: answering Moltbook's verification")
    assert "Nothing was sent; the draft stays pending. Run `reset-verify` first." in out
    assert len(posting.StubSession.requests) == requests_before, "nothing was sent"
    assert len(posting.StubSession.model_calls) == calls_before, "the model was not asked"
    assert drafts.get(draft_id)["status"] == "pending"
    assert drafts.get(draft_id)["send_state"] is None
    assert drafts.count_today() == used_before, "the ceiling was not used"
    assert drafts.consecutive_verification_failures() == 3, "a refused send adds no failure"

    assert command.main(["reset-verify"]) == 0
    capsys.readouterr()
    # The refused draft is still pending, and after the reset it is approved and posted.
    posting.StubSession.answers = [created(), StubResponse(200, PUBLISHED)]
    posting.StubSession.model_replies = list(AGREE)
    assert command.main(["approve", draft_id]) == 0
    assert drafts.get(draft_id)["send_state"] == "sent"
    assert drafts.consecutive_verification_failures() == 0


def test_a_success_resets_the_count_without_lyle(roomy, lyle, capsys):
    _approve(lyle, [created()], DISAGREE, capsys)
    _approve(lyle, [created(), StubResponse(200, {"success": False})], AGREE, capsys)
    assert drafts.consecutive_verification_failures() == 2
    _approve(lyle, [created(), StubResponse(200, PUBLISHED)], AGREE, capsys)
    assert drafts.consecutive_verification_failures() == 0


# --- the immediate path (approval off) ---------------------------------------------------------


def test_with_approval_off_an_answered_challenge_is_posted_and_took_effect(stub, lyle,
                                                                         approval_off):
    stub.answers = [created(), StubResponse(200, PUBLISHED)]
    stub.model_replies = list(AGREE)
    result = _call(lyle)
    assert result.value == texts.SENT.format(post_id="post-0002")
    entry = json.loads(json.dumps(result.to_trace_entry(), default=str))
    assert registry.took_effect(entry)
    assert drafts.get(result.records[0].id)["send_state"] == "sent"


@pytest.mark.parametrize("answers, model, text", [
    ([created()], DISAGREE,
     texts.SUBMITTED_HIDDEN.format(post_id="post-0002", why=texts.WHY_UNSOLVED)),
    ([created(), requests.exceptions.ReadTimeout("slow")], AGREE,
     texts.VERIFY_NO_ANSWER.format(post_id="post-0002")),
    ([created(), StubResponse(410, {"error": "gone"})], AGREE,
     texts.SUBMITTED_HIDDEN.format(post_id="post-0002", why=texts.WHY_EXPIRED)),
])
def test_with_approval_off_an_unpublished_challenge_says_so(stub, lyle, approval_off, answers,
                                                            model, text):
    stub.answers, stub.model_replies = list(answers), list(model)
    result = _call(lyle)
    assert result.value == text
    entry = json.loads(json.dumps(result.to_trace_entry(), default=str))
    assert not registry.took_effect(entry)


def _fail_three_times(lyle):
    for answers, model in (([created()], DISAGREE),
                           ([created(), StubResponse(410, {"error": "expired"})], AGREE),
                           ([created(), StubResponse(200, {"success": False})], AGREE)):
        posting.StubSession.answers, posting.StubSession.model_replies = list(answers), list(model)
        _call(lyle)


def test_with_approval_off_a_post_is_refused_while_answering_is_stopped(roomy, lyle,
                                                                        approval_off):
    _fail_three_times(lyle)
    sent, used = len(posting.StubSession.requests), drafts.count_today()
    result = _call(lyle)
    assert result.value == texts.REFUSED_VERIFY_STOPPED.format(failures=3)
    assert result.records == ()
    assert len(posting.StubSession.requests) == sent, "nothing was sent"
    assert drafts.count_today() == used, "the ceiling was not used"
    assert len(_rows("moltbook_drafts")) == 3, "no row was reserved"
    log = [r for r in _rows("approval_log") if r["decision"] == "refused_verify_stopped"]
    assert len(log) == 1 and json.loads(log[0]["detail"])["failures_in_a_row"] == 3
    entry = json.loads(json.dumps(result.to_trace_entry(), default=str))
    assert not registry.took_effect(entry)


def test_reset_verify_lifts_the_stop_on_the_immediate_path(roomy, lyle, approval_off, capsys):
    _fail_three_times(lyle)
    assert _call(lyle).value.startswith("Not posted: Moltbook's verification challenges")
    assert command.main(["reset-verify"]) == 0
    posting.StubSession.answers = [created(), StubResponse(200, PUBLISHED)]
    posting.StubSession.model_replies = list(AGREE)
    assert _call(lyle).value == texts.SENT.format(post_id="post-0002")


def test_the_untrusted_refusal_still_comes_first(roomy, lyle, approval_off):
    _fail_three_times(lyle)
    result = _call(lyle, tools_this_turn=frozenset({"web_fetch", "moltbook_post"}))
    assert result.value == texts.REFUSED_AFTER_UNTRUSTED


def test_settle_still_refuses_to_answer_when_stopped_between_the_check_and_the_send(
        stub, monkeypatch):
    """The send-time check and the answer are not one transaction; if failures land in between,
    settle() still attempts nothing (the fallback kept from Job M)."""
    monkeypatch.setattr(drafts, "consecutive_verification_failures", lambda: 3)
    result = moltbook_post.SendResult(
        "submitted_hidden", post_id="p9",
        challenge=moltbook_post.Challenge("vc-0001", CHALLENGE))
    settled = moltbook_post.settle(result)
    assert settled.verification.result == "stopped"
    assert settled.model_text == texts.SUBMITTED_HIDDEN.format(post_id="p9",
                                                               why=texts.WHY_STOPPED)
    assert stub.model_calls == [] and stub.requests == []


def test_the_worst_case_fits_the_tool_timeout_and_the_tool_timeout_fits_the_turn():
    worst = (2 * config.moltbook_timeout_seconds()
             + moltbook_post.solver.READINGS * config.moltbook_solver_timeout_seconds())
    assert worst <= moltbook_post.MOLTBOOK_POST.timeout_seconds
    assert moltbook_post.MOLTBOOK_POST.timeout_seconds < config.agent_tool_budget_seconds()
