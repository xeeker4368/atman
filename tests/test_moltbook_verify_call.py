"""The verify call (Job M (2); ``docs/MOLTBOOK_POST_DESIGN.md`` P12): POST /verify through the same
module and protections as ``send``. **Stub transport only; no real key.** The answers are INVENTED
from Moltbook's ``skill.md`` (fetched 2026-12-18); the real format is unmeasured.
"""

from __future__ import annotations

import json
import logging

import pytest
import requests

from program.tools import moltbook_post
from tests import test_moltbook_posting as posting
from tests.test_moltbook_posting import SENTINEL, StubResponse

stub = posting.stub  # the stub-transport fixture, shared

CHALLENGE = "A] lO^bSt-Er S[wImS aT/ tW]eNn-Tyy mE^tE[rS aNd] SlO/wS bY^ fI[vE"
CREATED_HIDDEN = {"success": True, "verification_required": True,
                  "post": {"id": "post-0002", "verification_status": "pending",
                           "verification": {"verification_code": "vc-0001",
                                            "challenge_text": CHALLENGE,
                                            "expires_at": "2026-12-18T12:05:00Z",
                                            "instructions": "Answer with two decimals."}}}
PUBLISHED = {"success": True, "message": "Verification successful! Your post is now published.",
             "content_type": "post", "content_id": "post-0002"}


def test_verify_sends_the_code_and_answer_to_the_pinned_host_with_the_same_protections(stub):
    stub.answers = [StubResponse(200, PUBLISHED)]
    result = moltbook_post.verify("vc-0001", "15.00")
    assert result == moltbook_post.VerifyResult("published", post_id="post-0002", status=200)
    [request] = stub.requests
    assert request["url"] == "https://www.moltbook.com/api/v1/verify"
    assert request["json"] == {"verification_code": "vc-0001", "answer": "15.00"}
    assert request["headers"]["Authorization"] == f"Bearer {SENTINEL}"
    assert request["allow_redirects"] is False and request["trust_env"] is False


@pytest.mark.parametrize("answer, result", [
    (StubResponse(200, {"success": False, "error": "Incorrect answer", "hint": "Try again"}),
     "wrong"),
    (StubResponse(400, {"success": False, "error": "Incorrect answer"}), "wrong"),
    (StubResponse(410, {"success": False, "error": "Verification expired"}), "expired"),
    (StubResponse(404, {"success": False, "error": "Invalid verification code"}), "invalid_code"),
    (StubResponse(409, {"success": False, "error": "Already answered"}), "already_used"),
    (StubResponse(429, {"success": False, "error": "Too many"}), "rate_limited"),
    (StubResponse(500, None, text=True), "rejected"),
    (StubResponse(302, {}, headers={"Location": "https://elsewhere.example/"}), "rejected"),
    (requests.exceptions.ReadTimeout("slow"), "no_answer"),
    (requests.exceptions.ConnectionError("down"), "not_sent"),
])
def test_every_failure_is_one_attempt_named_as_itself(stub, answer, result):
    stub.answers = [answer]
    got = moltbook_post.verify("vc-0001", "15.00")
    assert got.result == result and got.result in moltbook_post.VERIFY_RESULTS
    assert len(stub.requests) == 1, "a verify is never retried"


def test_a_failure_explains_itself_with_moltbooks_own_words(stub):
    stub.answers = [StubResponse(410, {"success": False, "error": "Verification expired",
                                       "hint": "Create a new post"})]
    got = moltbook_post.verify("vc-0001", "15.00")
    assert got.explanation == "HTTP 410: Verification expired; Create a new post"


def test_no_key_sends_nothing(stub, monkeypatch):
    from program import config
    monkeypatch.setenv("ANAM_MOLTBOOK_API_KEY", "")
    config.reload()
    assert moltbook_post.verify("vc-0001", "15.00").result == "not_sent"
    assert stub.requests == []


def test_the_create_answer_carries_the_challenge_in_memory_only(stub, caplog):
    caplog.set_level(logging.DEBUG)
    stub.answers = [StubResponse(201, CREATED_HIDDEN)]
    result = moltbook_post.send("T", "C", None)
    assert result.outcome == "submitted_hidden" and result.post_id == "post-0002"
    assert (result.challenge.code, result.challenge.text) == ("vc-0001", CHALLENGE)
    assert CHALLENGE not in repr(result) and "vc-0001" not in repr(result)
    assert CHALLENGE not in caplog.text


def test_verification_required_alone_marks_the_post_hidden(stub):
    stub.answers = [StubResponse(201, {"success": True, "verification_required": True,
                                       "post": {"id": "p3"}})]
    result = moltbook_post.send("T", "C", None)
    assert result.outcome == "submitted_hidden" and result.challenge is None


def test_the_sentinel_key_is_in_no_verify_result_or_log(stub, caplog):
    caplog.set_level(logging.DEBUG)
    seen = []
    for answer in (StubResponse(200, PUBLISHED), StubResponse(410, {"error": "gone"}),
                   requests.exceptions.ReadTimeout("slow")):
        stub.answers = [answer]
        seen.append(repr(moltbook_post.verify("vc-0001", "15.00")))
    assert SENTINEL not in " ".join(seen) + caplog.text
    assert json.dumps(stub.requests[0]["json"]).count(SENTINEL) == 0
