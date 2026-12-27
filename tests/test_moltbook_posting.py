"""Posting: the send, approve, and posting without approval (Moltbook build, piece 4).

Design: ``docs/MOLTBOOK_POST_DESIGN.md`` P2 and P11; decisions #57, #59, #61. **Every request goes
to a stub transport; nothing here reaches the network, and no real key is read**: the key is a
sentinel set in the environment of the isolated store, and the suite's own isolation blanks the
real one (M5).
"""

from __future__ import annotations

import ast
import inspect
import json
import logging
from pathlib import Path

import pytest
import requests

from program import config
from program.engine import ollama
from program.memory import db
from program.memory import moltbook_drafts as drafts
from program.settings.permissions import Actor, Role
from program.tools import catalog, moltbook, moltbook_post, registry
from program.tools import moltbook_texts as texts
from program.tools.registry import AttributionContext, ToolOutcome
from scripts import moltbook as command

SENTINEL = "SENTINEL-MOLTBOOK-KEY-7f3a"
POST = {"title": "On fern spores", "content": "They are smaller than they look."}
REPO = Path(__file__).resolve().parents[1]


class StubResponse:
    def __init__(self, status=201, payload=None, headers=None, text=False):
        self.status_code = status
        self._payload = {"success": True, "post": {"id": "post-0001"}} if payload is None \
            else payload
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._text = text

    def json(self):
        if self._text:
            raise ValueError("not json")
        return self._payload


class StubSession:
    """Records every request; answers from a queue. Replaces ``requests.Session``."""

    requests: list[dict] = []
    answers: list = []
    #: Job M: the local model, stubbed. ``model_replies`` answers solver calls in order; a call
    #: with nothing queued fails the test. ``model_calls`` records every request.
    model_replies: list = []
    model_calls: list = []
    ollama_up = True

    def __init__(self):
        self.trust_env = True

    def post(self, url, json=None, timeout=None, allow_redirects=True, headers=None):
        StubSession.requests.append({"url": url, "json": json, "timeout": timeout,
                                     "allow_redirects": allow_redirects,
                                     "headers": dict(headers or {}), "trust_env": self.trust_env})
        answer = StubSession.answers.pop(0) if StubSession.answers else StubResponse()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get(self, *a, **k):
        raise AssertionError("posting never GETs")

    def close(self):
        pass


def never_connected():
    """What ``requests`` raises when the connection is refused (seen against a closed port)."""
    under = requests.packages.urllib3.exceptions
    return requests.exceptions.ConnectionError(
        under.MaxRetryError(None, "/x", under.NewConnectionError(None, "refused")))


def _stub_model(messages, *, model=None, options=None, tools=None, timeout=None):
    StubSession.model_calls.append({"messages": messages, "tools": tools, "options": options})
    if not StubSession.model_replies:
        raise AssertionError("an unexpected model call")
    reply = StubSession.model_replies.pop(0)
    if isinstance(reply, Exception):
        raise reply
    return {"message": {"role": "assistant", "content": reply}}


@pytest.fixture
def stub(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", "true")
    monkeypatch.setenv("ANAM_MOLTBOOK_POSTING_ENABLED", "true")
    monkeypatch.setenv("ANAM_MOLTBOOK_API_KEY", SENTINEL)
    config.reload()
    registry.reset_default_registry()
    db.init_databases()
    StubSession.requests, StubSession.answers = [], []
    StubSession.model_replies, StubSession.model_calls, StubSession.ollama_up = [], [], True
    monkeypatch.setattr(moltbook_post.requests, "Session", StubSession)
    monkeypatch.setattr(ollama, "is_available", lambda: StubSession.ollama_up)
    monkeypatch.setattr(ollama, "chat", _stub_model)
    monkeypatch.setattr(moltbook.requests, "Session", StubSession)
    yield StubSession
    registry.reset_default_registry()


@pytest.fixture
def lyle(stub):
    return Actor(db.create_user("Lyle", role="admin"), "Lyle", Role.ADMIN)


@pytest.fixture
def approval_off(stub, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_APPROVAL_REQUIRED", "false")
    config.reload()


def _call(actor, tools_this_turn=frozenset({"moltbook_post"}), arguments=POST):
    return registry.dispatch("moltbook_post", dict(arguments), actor=actor,
                             attribution=AttributionContext(actor.user_id),
                             tools_this_turn=tools_this_turn)


def _log():
    with db.connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM approval_log WHERE capability = 'moltbook.post' ORDER BY created_at")]


# --- the key: one reader -----------------------------------------------------------------------


def _calls_to(name: str, source: str) -> list[str]:
    hits = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called == name:
                hits.append(ast.unparse(node))
    return hits


def test_only_send_and_verify_read_the_key_across_program_and_scripts():
    """Exactly two readers, both in this module: ``send`` (a post) and, since Job M, ``verify``
    (the answer to a verification challenge, which needs the same Bearer key). Widened
    deliberately, by name: a third reader anywhere, or a read outside these two, fails here."""
    found = {}
    for folder in ("program", "scripts"):
        for path in sorted((REPO / folder).rglob("*.py")):
            hits = _calls_to("moltbook_api_key", path.read_text(encoding="utf-8"))
            if hits:
                found[str(path.relative_to(REPO))] = hits
    assert found == {"program/tools/moltbook_post.py": ["config.moltbook_api_key()"] * 2}
    for reader in (moltbook_post.send, moltbook_post.verify):
        inside = _calls_to("moltbook_api_key", inspect.getsource(reader))
        assert inside == ["config.moltbook_api_key()"], f"the call is not inside {reader.__name__}"


def test_the_read_module_still_never_reads_the_key():
    assert not _calls_to("moltbook_api_key", inspect.getsource(moltbook))


def test_the_queue_path_never_reads_the_key(stub, lyle, monkeypatch):
    def never():
        raise AssertionError("the key was read on the queue path")

    monkeypatch.setattr(config, "moltbook_api_key", never)
    result = _call(lyle)
    draft_id = result.records[0].id
    assert command.main(["review"]) == 0 and command.main(["review", draft_id]) == 0
    assert command.main(["reject", draft_id]) == 0
    assert stub.requests == []


# --- the send, through the stub ----------------------------------------------------------------


def test_a_send_carries_the_key_only_in_its_header_to_the_pinned_host(stub):
    result = moltbook_post.send("T", "C", "general")
    assert (result.outcome, result.post_id) == ("sent", "post-0001")
    [request] = stub.requests
    assert request["url"] == "https://www.moltbook.com/api/v1/posts"
    assert request["headers"]["Authorization"] == f"Bearer {SENTINEL}"
    # skill.md names the field submolt_name (Job L).
    assert request["json"] == {"title": "T", "content": "C", "submolt_name": "general"}
    assert request["allow_redirects"] is False and request["trust_env"] is False
    assert SENTINEL not in json.dumps(request["json"])


@pytest.mark.parametrize("answer, outcome", [
    (StubResponse(400, {"message": "title too long"}), "failed"),
    (StubResponse(401, {"error": "bad key"}), "failed"),
    (StubResponse(500, None, text=True), "failed"),
    (StubResponse(302, {}, headers={"Location": "https://elsewhere.example/x"}), "failed"),
    (never_connected(), "failed"),
    (requests.exceptions.ReadTimeout("slow"), "unknown"),
])
def test_each_failure_is_recorded_as_itself(stub, answer, outcome):
    stub.answers = [answer]
    assert moltbook_post.send("T", "C", None).outcome == outcome
    assert len(stub.requests) == 1, "a send is never retried"


def test_a_429_is_a_failed_send_naming_the_wait_and_never_retried(stub):
    stub.answers = [StubResponse(429, {"retry_after_seconds": 30})]
    result = moltbook_post.send("T", "C", None)
    assert result.outcome == "failed" and "about 30 seconds" in result.error
    assert "Nothing was retried" in result.error
    assert len(stub.requests) == 1


def test_no_key_is_a_failed_send_with_no_request(stub, monkeypatch):
    monkeypatch.setenv("ANAM_MOLTBOOK_API_KEY", "")
    config.reload()
    result = moltbook_post.send("T", "C", None)
    assert result.outcome == "failed" and stub.requests == []


def test_the_sentinel_key_appears_in_no_log_error_row_or_result(stub, lyle, approval_off,
                                                                  caplog):
    caplog.set_level(logging.DEBUG)
    answers = [StubResponse(201), StubResponse(400, {"message": "no"}),
               requests.exceptions.ReadTimeout("slow"), StubResponse(429, {})]
    seen = []
    for answer in answers:
        with db.transaction() as conn:  # a fresh day's slot for each attempt
            conn.execute("DELETE FROM moltbook_drafts")
        stub.answers = [answer]
        seen.append(json.dumps(_call(lyle).to_trace_entry(), default=str))
    with db.connection() as conn:
        rows = json.dumps([dict(r) for r in conn.execute("SELECT * FROM approval_log")])
    assert SENTINEL not in " ".join(seen) + rows + caplog.text


# --- approval required: Lyle approves -----------------------------------------------------------


def test_approve_sends_once_and_records_the_post(stub, lyle, capsys):
    draft_id = _call(lyle).records[0].id
    assert stub.requests == [], "queueing sent something"
    assert command.main(["approve", draft_id[:8]]) == 0
    assert "posted (post id post-0001)" in capsys.readouterr().out
    row = drafts.get(draft_id)
    assert (row["status"], row["send_state"], row["post_id"]) == ("approved", "sent", "post-0001")
    assert len(stub.requests) == 1


def test_approve_at_the_ceiling_sends_nothing_and_leaves_the_draft_pending(stub, lyle, capsys):
    first, second = _call(lyle).records[0].id, _call(lyle).records[0].id
    command.main(["approve", first])
    assert command.main(["approve", second]) == 1
    assert "today's limit of 1" in capsys.readouterr().out
    assert drafts.get(second)["status"] == "pending"
    assert len(stub.requests) == 1


def test_a_failed_approved_send_is_recorded_and_counts(stub, lyle, capsys):
    draft_id = _call(lyle).records[0].id
    stub.answers = [StubResponse(400, {"message": "nope"})]
    assert command.main(["approve", draft_id]) == 1
    assert "NOT posted" in capsys.readouterr().out
    assert drafts.get(draft_id)["send_state"] == "failed"
    assert drafts.count_today() == 1


def test_an_approved_send_with_no_answer_is_not_reported_as_done(stub, lyle, capsys):
    """Review finding 13: it exited 0, as a confirmed post does."""
    draft_id = _call(lyle).records[0].id
    stub.answers = [requests.exceptions.ReadTimeout("slow")]
    assert command.main(["approve", draft_id[:8]]) == 1
    assert "whether it was posted is not known" in capsys.readouterr().out
    assert drafts.get(draft_id)["send_state"] == "unknown"
    assert len(stub.requests) == 1, "it is never sent again"


@pytest.mark.parametrize("state", ["unknown", "failed", "submitted_hidden", "sending"])
def test_approve_reports_success_only_for_a_post_recorded_as_sent(stub, lyle, monkeypatch, state):
    draft_id = _call(lyle).records[0].id
    monkeypatch.setattr(command.moltbook_post, "approve", lambda prefix: "approved draft: posted")
    monkeypatch.setattr(command.drafts, "by_prefix", lambda conn, prefix: {"send_state": state})
    assert command.main(["approve", draft_id]) == 1


# --- approval off: Lyle approves nothing --------------------------------------------------------


def test_with_approval_off_one_call_posts_once_and_says_so(stub, lyle, approval_off):
    result = _call(lyle)
    assert result.outcome is ToolOutcome.OK
    row = drafts.get(result.records[0].id)
    assert (row["status"], row["send_state"], row["post_id"]) == ("immediate", "sent", "post-0001")
    assert result.value == texts.SENT.format(post_id="post-0001")
    assert len(stub.requests) == 1
    assert [r["decision"] for r in _log()] == ["posted_without_approval"]
    assert drafts.listing() == [], "the draft queue is not used with approval off"


def test_with_approval_off_the_ceiling_blocks_the_second_post(stub, lyle, approval_off):
    _call(lyle)
    second = _call(lyle)
    assert second.value == texts.CEILING_REACHED.format(limit=1) and second.records == ()
    assert len(stub.requests) == 1
    assert [r["decision"] for r in _log()] == ["posted_without_approval", "refused_ceiling"]


@pytest.mark.parametrize("answer, state, text", [
    (StubResponse(400, {"message": "no"}), "failed",
     texts.MOLTBOOK_REFUSED.format(status=400, message="no")),
    (requests.exceptions.ReadTimeout("slow"), "unknown", texts.NO_ANSWER),
    (requests.exceptions.ConnectionError("reset"), "unknown", texts.NO_ANSWER),
    (never_connected(), "failed",
     texts.NOT_SENT.format(reason="could not reach www.moltbook.com")),
])
def test_a_failed_or_unanswered_immediate_post_says_so(stub, lyle, approval_off, answer, state,
                                                        text):
    stub.answers = [answer]
    result = _call(lyle)
    assert result.value == text
    assert drafts.get(result.records[0].id)["send_state"] == state
    assert drafts.count_today() == 1, "a failed or unknown send still counts"


@pytest.mark.parametrize("read", ["moltbook_browse", "moltbook_search", "moltbook_read_post",
                                  "moltbook_read_agent", "web_search", "web_fetch"])
def test_a_post_after_untrusted_text_this_turn_is_refused_not_queued(stub, lyle, approval_off,
                                                                     read):
    result = _call(lyle, tools_this_turn=frozenset({read, "moltbook_post"}))
    assert result.outcome is ToolOutcome.OK
    assert result.value == texts.REFUSED_AFTER_UNTRUSTED and result.records == ()
    assert stub.requests == [], "something was sent"
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM moltbook_drafts").fetchone()[0] == 0
    [entry] = _log()
    assert entry["decision"] == "refused_after_untrusted_read"
    assert json.loads(entry["detail"])["tools_read"] == [read]


@pytest.mark.parametrize("marker", [registry.ATTACHED_UPLOAD, registry.RETRIEVED_UPLOAD])
def test_a_post_with_an_upload_in_the_turn_is_refused_in_its_own_words(stub, lyle, approval_off,
                                                                        marker):
    """Review finding 4: an upload's text counts as untrusted text; the reply names the upload,
    not "Moltbook or the web", which would be a false account of the turn."""
    result = _call(lyle, tools_this_turn=frozenset({marker, "moltbook_post"}))
    assert result.value == texts.REFUSED_AFTER_UPLOAD and result.records == ()
    assert stub.requests == [], "something was sent"
    [entry] = _log()
    assert entry["decision"] == "refused_after_untrusted_read"
    assert json.loads(entry["detail"])["tools_read"] == [marker]


def test_an_upload_and_a_web_read_in_one_turn_get_the_untrusted_text(stub, lyle, approval_off):
    result = _call(lyle, tools_this_turn=frozenset(
        {registry.RETRIEVED_UPLOAD, "web_fetch", "moltbook_post"}))
    assert result.value == texts.REFUSED_AFTER_UNTRUSTED and stub.requests == []
    assert json.loads(_log()[0]["detail"])["tools_read"] == [registry.RETRIEVED_UPLOAD,
                                                            "web_fetch"]


def test_a_post_after_a_retrieved_research_note_is_refused_as_outside_text(stub, lyle,
                                                                            approval_off):
    """Decision #61 widened (research piece 5): a note is what web pages said, so the refusal is
    the untrusted one, with no new text; alone or beside an upload."""
    for read in ({registry.RETRIEVED_RESEARCH_NOTE},
                 {registry.RETRIEVED_RESEARCH_NOTE, registry.RETRIEVED_UPLOAD}):
        result = _call(lyle, tools_this_turn=frozenset(read | {"moltbook_post"}))
        assert result.value == texts.REFUSED_AFTER_UNTRUSTED and result.records == ()
    assert stub.requests == [], "something was sent"
    details = [json.loads(e["detail"])["tools_read"] for e in _log()]
    assert details == [[registry.RETRIEVED_RESEARCH_NOTE],
                       [registry.RETRIEVED_RESEARCH_NOTE, registry.RETRIEVED_UPLOAD]]


def test_a_retrieved_research_note_with_approval_on_is_queued_as_before(stub, lyle):
    result = _call(lyle, tools_this_turn=frozenset({registry.RETRIEVED_RESEARCH_NOTE,
                                                    "moltbook_post"}))
    assert result.value != texts.REFUSED_AFTER_UNTRUSTED and result.records
    assert stub.requests == []


def test_the_upload_markers_cannot_be_tool_names():
    for marker in registry.UPLOAD_MARKERS | registry.RESEARCH_MARKERS:
        assert " " in marker
        assert marker not in {tool.name for tool in catalog.TOOLS}


def test_a_post_with_no_record_of_this_turns_tools_is_refused(stub, lyle, approval_off):
    result = _call(lyle, tools_this_turn=None)
    assert result.value == texts.REFUSED_AFTER_UNTRUSTED and stub.requests == []
    assert json.loads(_log()[0]["detail"])["tools_read"] == ["(not known)"]


def test_the_untrusted_set_is_derived_from_the_catalogue():
    assert set(registry.untrusted_tools()) == {
        "moltbook_browse", "moltbook_search", "moltbook_read_post", "moltbook_read_agent",
        "web_search", "web_fetch"}


def test_with_approval_on_the_refusal_does_not_apply_and_nothing_is_sent(stub, lyle):
    result = _call(lyle, tools_this_turn=frozenset({"web_fetch", "moltbook_post"}))
    assert result.value.startswith("Draft ") and stub.requests == []


# --- through the loop: a read and a post in one turn ------------------------------------------


def _model(monkeypatch, steps):
    from program.engine import loop
    state = {"n": 0}

    def chat(*a, **k):
        state["n"] += 1
        if state["n"] <= len(steps):
            return {"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": n, "arguments": args}} for n, args in steps[state["n"] - 1]]}}
        return {"message": {"role": "assistant", "content": "Done."}}

    monkeypatch.setattr(loop.ollama, "chat", chat)
    return loop


@pytest.mark.parametrize("steps", [
    [[("moltbook_browse", {})], [("moltbook_post", POST)]],          # read, then post
    [[("moltbook_post", POST), ("moltbook_browse", {})]],            # one message, post first
])
def test_through_the_loop_a_post_after_a_read_is_refused(stub, lyle, approval_off, monkeypatch,
                                                         steps):
    stub.answers = []
    monkeypatch.setattr(moltbook, "fetch", lambda *a, **k: (200, {"posts": []}))
    loop = _model(monkeypatch, steps)
    result = loop.run_turn([{"role": "user", "content": "go"}], soul_text="TEST SOUL",
                           attribution=AttributionContext(lyle.user_id), actor=lyle)
    post = next(e for e in result.trace if e.get("tool") == "moltbook_post")
    assert post["value"] == texts.REFUSED_AFTER_UNTRUSTED
    assert stub.requests == []


def test_through_the_loop_a_turn_with_no_read_posts(stub, lyle, approval_off, monkeypatch):
    loop = _model(monkeypatch, [[("moltbook_post", POST)]])
    result = loop.run_turn([{"role": "user", "content": "go"}], soul_text="TEST SOUL",
                           attribution=AttributionContext(lyle.user_id), actor=lyle)
    post = next(e for e in result.trace if e.get("tool") == "moltbook_post")
    assert post["value"] == texts.SENT.format(post_id="post-0001")
    assert len(stub.requests) == 1


# --- Job L: the first live approve (no submolt; verification pending; Moltbook's own message) ---

#: What skill.md says a created-but-hidden post may come back with (2026-12-18). The challenge
#: text must never reach a row, a log line, a result or the printed output.
CHALLENGE = "CHALLENGE-TEXT-what-is-17-times-3"
HIDDEN_ANSWERS = [
    {"success": True, "post": {"id": "post-0002", "verification_status": "pending",
                               "verification": {"verification_code": "vc-1",
                                                "challenge_text": CHALLENGE,
                                                "expires_at": "2026-12-18T12:05:00Z"}}},
    {"success": True, "post": {"id": "post-0002"}, "verification_status": "pending"},
    {"success": True, "post": {"id": "post-0002",
                               "verification": {"challenge_text": CHALLENGE}}},
]


def test_a_draft_with_no_submolt_is_sent_to_the_default(stub, lyle):
    draft_id = _call(lyle).records[0].id
    assert drafts.get(draft_id)["submolt"] is None
    assert command.main(["approve", draft_id]) == 0
    [request] = stub.requests
    assert request["json"]["submolt_name"] == "general"
    assert "submolt" not in request["json"]
    assert drafts.get(draft_id)["submolt"] is None, "the row keeps the entity's own words"


def test_a_named_submolt_wins_and_the_default_is_configurable(stub, monkeypatch):
    moltbook_post.send("T", "C", "ferns")
    monkeypatch.setenv("ANAM_MOLTBOOK_DEFAULT_SUBMOLT", "garden")
    config.reload()
    moltbook_post.send("T", "C", None)
    assert [r["json"]["submolt_name"] for r in stub.requests] == ["ferns", "garden"]


def test_the_default_submolt_ships_as_general_and_a_blank_one_sends_nothing(stub, monkeypatch):
    assert config.moltbook_default_submolt() == "general"
    monkeypatch.setenv("ANAM_MOLTBOOK_DEFAULT_SUBMOLT", "  ")
    config.reload()
    with pytest.raises(config.ConfigError, match="default_submolt is blank"):
        config.moltbook_default_submolt()
    result = moltbook_post.send("T", "C", None)
    assert result.outcome == "failed" and stub.requests == []


def test_the_review_names_where_a_post_with_no_submolt_goes(stub, lyle, capsys):
    draft_id = _call(lyle).records[0].id
    assert command.main(["review", draft_id]) == 0
    assert "submolt: (none given; it is sent to 'general')" in capsys.readouterr().out


@pytest.mark.parametrize("payload", HIDDEN_ANSWERS)
def test_a_pending_verification_is_not_reported_as_posted(stub, payload):
    stub.answers = [StubResponse(201, payload)]
    result = moltbook_post.send("T", "C", None)
    assert (result.outcome, result.post_id) == ("submitted_hidden", "post-0002")
    assert CHALLENGE not in repr(result)


def test_a_verified_or_plain_answer_is_still_sent(stub):
    stub.answers = [StubResponse(201, {"post": {"id": "p9", "verification_status": "verified"}}),
                    StubResponse(201)]
    assert [moltbook_post.send("T", "C", None).outcome for _ in range(2)] == ["sent", "sent"]


@pytest.mark.parametrize("payload", HIDDEN_ANSWERS)
def test_an_approved_hidden_post_is_recorded_counted_and_logged(stub, lyle, capsys, caplog,
                                                                 payload):
    caplog.set_level(logging.DEBUG)
    first, second = _call(lyle).records[0].id, _call(lyle).records[0].id
    stub.answers = [StubResponse(201, payload)]
    # Since Job M the solver reads a challenge; disagreeing readings leave it unanswered.
    stub.model_replies = ['{"a": 20, "op": "-", "b": 5}', '{"a": 20, "op": "+", "b": 5}']
    expected = "unsolved" if payload is HIDDEN_ANSWERS[0] else "no_challenge"
    assert command.main(["approve", first]) == 1
    out = capsys.readouterr().out
    assert "NOT visible" in out and "posted (" not in out and "post-0002" in out
    row = drafts.get(first)
    assert (row["status"], row["send_state"], row["post_id"]) == ("approved", "submitted_hidden",
                                                                  "post-0002")
    # Decision #12's ceiling: it counts like every reserved send, so the next approve is refused.
    assert drafts.count_today() == 1
    assert command.main(["approve", second]) == 1
    assert "today's limit of 1" in capsys.readouterr().out
    assert drafts.get(second)["status"] == "pending" and len(stub.requests) == 1
    # The audit: the approval row as for every send, then one row for the hidden outcome.
    log = _log()
    assert [r["decision"] for r in log] == ["approved", "submitted_hidden"]
    assert json.loads(log[1]["detail"]) == {"post_id": "post-0002", "verification": expected}
    assert log[1]["subject_id"] == first
    with db.connection() as conn:
        everything = json.dumps([dict(r) for r in conn.execute("SELECT * FROM moltbook_drafts")]
                                + [dict(r) for r in conn.execute("SELECT * FROM approval_log")])
    assert CHALLENGE not in everything + out + caplog.text
    assert command.main(["review", first]) == 0
    assert "NOT VISIBLE" in capsys.readouterr().out


def test_with_approval_off_a_hidden_post_says_so_and_did_not_take_effect(stub, lyle,
                                                                          approval_off):
    from program.integrity import gate
    stub.answers = [StubResponse(201, HIDDEN_ANSWERS[0])]
    stub.model_replies = ['{"a": 20, "op": "-", "b": 5}', '{"a": 20, "op": "+", "b": 5}']
    result = _call(lyle)
    assert result.value == texts.SUBMITTED_HIDDEN.format(post_id="post-0002",
                                                         why=texts.WHY_UNSOLVED)
    assert CHALLENGE not in result.value
    entry = json.loads(json.dumps(result.to_trace_entry(), default=str))
    assert not registry.took_effect(entry) and not registry.kept_something(entry)
    assert "completed_over_pending" in [
        f.rule for f in gate.structural_findings("I've posted it to Moltbook.", [entry],
                                                 known_tools=("moltbook_post",))]
    assert drafts.get(result.records[0].id)["send_state"] == "submitted_hidden"
    assert [r["decision"] for r in _log()] == ["posted_without_approval", "submitted_hidden"]
    second = _call(lyle)
    assert second.value == texts.CEILING_REACHED.format(limit=1) and len(stub.requests) == 1


WHYS = [texts.WHY_NO_CHALLENGE, texts.WHY_UNSOLVED, texts.WHY_STOPPED, texts.WHY_WRONG,
        texts.WHY_EXPIRED, texts.WHY_REJECTED, texts.WHY_NOT_SENT]


def test_the_hidden_texts_never_say_posted_and_name_no_challenge():
    for why in WHYS:
        for text in (texts.SUBMITTED_HIDDEN.format(post_id="p1", why=why),
                     texts.SUBMITTED_HIDDEN_NO_ID.format(why=why)):
            assert not text.startswith(texts.POSTED_OPENING)
            assert "posted" not in text.lower() and "not visible" in text.lower()
    unknown = texts.VERIFY_NO_ANSWER.format(post_id="p1")
    assert not unknown.startswith(texts.POSTED_OPENING) and "posted" not in unknown.lower()
    assert "not known" in unknown


BAD_REQUEST = {"success": False, "error": "Bad Request",
               "hint": "submolt_name is required"}


def test_a_failed_approve_prints_moltbooks_own_message_with_the_status(stub, lyle, capsys):
    draft_id = _call(lyle).records[0].id
    stub.answers = [StubResponse(400, BAD_REQUEST)]
    assert command.main(["approve", draft_id]) == 1
    out = capsys.readouterr().out
    assert "NOT posted (HTTP 400: Bad Request; submolt_name is required)" in out
    assert SENTINEL not in out and "Authorization" not in out
    assert drafts.get(draft_id)["send_error"] == "HTTP 400: Bad Request; submolt_name is required"
    assert command.main(["review", draft_id]) == 0
    assert "Moltbook said: HTTP 400: Bad Request; submolt_name is required" in (
        capsys.readouterr().out)


def test_the_model_is_shown_the_same_short_reason_as_before(stub, lyle, approval_off):
    stub.answers = [StubResponse(400, BAD_REQUEST)]
    assert _call(lyle).value == texts.MOLTBOOK_REFUSED.format(status=400, message="Bad Request")


@pytest.mark.parametrize("payload, shown", [
    ({"message": "title too long", "error": "Bad Request"}, "title too long; Bad Request"),
    ({"error": "Bad Request", "details": [{"message": "a"}, "b", 3]}, "Bad Request; a; b"),
    ({"error": "same", "message": "same"}, "same"),
    ({"other": "x"}, "HTTP 400"),
    (None, "HTTP 400"),
])
def test_the_explanation_reads_only_the_message_fields(payload, shown):
    assert moltbook_post._explain(payload, 400) == shown


def test_the_explanation_is_capped():
    assert len(moltbook_post._explain({"message": "x" * 2000}, 400)) == 500
