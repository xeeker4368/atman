"""The Moltbook posting tool (Phase 8). Moltbook build, pieces 3 and 4.

Design of record: ``docs/MOLTBOOK_POST_DESIGN.md`` P2, P4 and P11; decisions #12, #50, #57 to #61.

**A module of its own,** so ``program/tools/moltbook.py`` (reading) never touches the key and its
test ``test_the_module_never_reads_the_key`` keeps passing (P2).

* **Lyle's only** (#58): the tool declares ``moltbook.use``; it is not offered to anyone else, is
  refused at dispatch, and :func:`post` checks the actor again before any work.
* **With approval required** (the default, how it ships) it only writes a draft row: no network,
  no key. Lyle approves with ``python -m scripts.moltbook approve``.
* **With approval off** Lyle approves nothing (#57, #59): a post in a turn that already ran any
  untrusted-output tool is refused, not queued (#61); otherwise it is reserved under the daily
  ceiling, sent through :func:`send` (the only reader of the key) and recorded, with an audit
  line for every attempt.
* It is a **side-effect tool**: it takes attribution (whose record) and reports a
  ``Record(kind="moltbook_draft")``, so receipts show the draft's real status from its row.

Every string the model sees is in ``program/tools/moltbook_texts.py``.
"""

from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass, field
from typing import Any, Iterable

import requests

from program import config
from program.attribution import AttributionContext
from program.engine import ollama
from program.memory import moltbook_drafts as drafts
from program.settings.permissions import Actor
from program.tools import moltbook_solver as solver
from program.tools import moltbook_texts as texts
from program.tools.moltbook import CAPABILITY, _message, _retry_after
from program.tools.registry import (
    RESEARCH_MARKERS,
    UPLOAD_MARKERS,
    Record,
    Tool,
    ToolOutput,
    require_capability,
    untrusted_tools,
)

logger = logging.getLogger(__name__)

#: The record kind a draft or post is reported as (``registry.RECORD_KINDS``).
RECORD_KIND = "moltbook_draft"


# --- the send (P2): the ONLY reader of the key -------------------------------------------------
#
# The request's shape: POST {base_url}/posts with a JSON body of title, content and submolt_name,
# per Moltbook's skill.md (read 2026-12-18; Job L), which says submolt_name is REQUIRED (submolt is
# an alias) and the id comes back at payload["post"]["id"]. The first live approve, of a draft with
# no submolt, got HTTP 400, so a draft without one goes to ``moltbook.default_submolt``. A created
# post may come back with verification pending (hidden until a challenge is answered): that is
# ``submitted_hidden``, never ``sent``, and nothing here answers or stores the challenge. The read
# client's protections are kept: the pinned host (config.moltbook_base_url), no proxy from the
# environment, no redirect followed, nothing about the request logged.

#: The path a post is sent to, under ``moltbook.base_url``. UNMEASURED (P0).
POST_PATH = "/posts"


@dataclass(frozen=True)
class Challenge:
    """A verification challenge from a create answer (skill.md). ``text`` is untrusted external
    text: it goes only to the solver and is never stored, logged, traced or returned (Job M)."""

    code: str = field(repr=False)
    text: str = field(repr=False)


def _challenge(payload: Any) -> Challenge | None:
    """The challenge's code and text, from ``verification`` on the answer or on its ``post``."""
    if not isinstance(payload, dict):
        return None
    post = payload.get("post")
    for part in (post if isinstance(post, dict) else {}, payload):
        found = part.get("verification")
        if isinstance(found, dict):
            code, text = found.get("verification_code"), found.get("challenge_text")
            if isinstance(code, str) and code.strip() and isinstance(text, str) and text.strip():
                return Challenge(code.strip(), text)
    return None


@dataclass(frozen=True)
class SendResult:
    """``outcome`` is ``sent``, ``submitted_hidden`` (accepted, but held hidden until a
    verification challenge is answered), ``failed`` or ``unknown`` (a timeout, or a connection
    that broke off: entered, outcome unknown). ``error`` is the short reason the model is shown;
    ``explanation`` is every message field of Moltbook's answer, for Lyle. Both come from the
    response body, never the request."""

    outcome: str
    post_id: str | None = None
    error: str | None = None
    status: int | None = None
    explanation: str | None = None
    #: The verification challenge of a ``submitted_hidden`` answer, when it carried one. Held in
    #: memory only, for :func:`moltbook_solver.solve`; kept out of ``repr`` so a log or an
    #: assertion message can never print it (Job M).
    challenge: Challenge | None = field(default=None, repr=False, compare=False)

    @property
    def report(self) -> str | None:
        """What Lyle is shown and the row keeps: the status and Moltbook's own words."""
        if self.status is None:
            return self.error
        return f"HTTP {self.status}: {self.explanation or self.error}"


#: The response-body fields Moltbook explains an error in. Only these are ever shown: never the
#: request, its headers or any other part of the answer.
_EXPLAIN_FIELDS = ("message", "error", "hint", "details", "detail")
_EXPLAIN_MAX = 500


def _explain(payload: Any, status: int) -> str:
    """Every message field of an error answer, in order, each once, capped (Job L (3))."""
    if not isinstance(payload, dict):
        return f"HTTP {status}"
    parts: list[str] = []
    for key in _EXPLAIN_FIELDS:
        value = payload.get(key)
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, dict):
                item = item.get("message")
            if isinstance(item, str) and item.strip() and item.strip() not in parts:
                parts.append(item.strip())
    return "; ".join(parts)[:_EXPLAIN_MAX] or f"HTTP {status}"


#: Put in place of the key wherever Moltbook's answer repeats it (review finding 27).
KEY_REMOVED = "[key removed]"
#: Why a send or verify call was not made when the key cannot be a header value (a newline in it,
#: say). The ``requests`` error would quote the whole header, key included, so it is never used.
KEY_NOT_A_HEADER = "the key is not a valid header value"


def _scrub(value: Any, key: str) -> Any:
    """``value`` (a parsed answer) with ``key`` replaced in every string, keys of objects
    included. Run by ``send`` and ``verify`` on the answer before anything reads it, while they
    still hold the key, so no error text, row, log line or model text built from the answer can
    carry it: a server that echoes the ``Authorization`` header puts ``Bearer <key>`` in its
    words (review finding 27)."""
    if isinstance(value, str):
        return value.replace(key, KEY_REMOVED)
    if isinstance(value, list):
        return [_scrub(item, key) for item in value]
    if isinstance(value, dict):
        return {_scrub(k, key): _scrub(v, key) for k, v in value.items()}
    return value


def _verification_pending(payload: Any) -> bool:
    """Whether a created post is held hidden until a verification challenge is answered:
    ``verification_required`` true, a ``verification_status`` of "pending", or a ``verification``
    object, on the answer or on its ``post`` (skill.md). Reads nothing out of the challenge."""
    if not isinstance(payload, dict):
        return False
    post = payload.get("post")
    for part in (payload, post if isinstance(post, dict) else {}):
        if part.get("verification_required") is True:
            return True
        if str(part.get("verification_status") or "").strip().lower() == "pending":
            return True
        if isinstance(part.get("verification"), dict) and part["verification"]:
            return True
    return False


def _post_id(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    post = payload.get("post")
    for value in ((post or {}).get("id") if isinstance(post, dict) else None, payload.get("id")):
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value)
    return None


#: What a request that may have arrived can end in, beside a timeout: the connection reset or
#: closed with no answer, or an answer that broke off.
_BROKEN = (requests.exceptions.ConnectionError, requests.exceptions.ChunkedEncodingError,
           requests.exceptions.ContentDecodingError)
BROKE_OFF = "the connection broke before an answer came"


def _never_sent(exc: Exception) -> bool:
    """Whether ``exc`` shows that nothing left this machine: no connection was made (no address,
    refused, connect timeout) or the certificate was refused. **Anything else may have arrived**,
    and is told as no answer, never as "not posted"."""
    under = requests.packages.urllib3.exceptions  # what requests wraps
    reason = getattr(exc.args[0] if exc.args else None, "reason", None)
    if isinstance(reason, (under.NewConnectionError, under.ConnectTimeoutError)):
        return True
    cause = reason.args[0] if isinstance(reason, under.SSLError) else None
    return isinstance(cause, ssl.SSLCertVerificationError)


def send(title: str, content: str, submolt: str | None) -> SendResult:
    """Send one post. **The only function that reads the key** (an AST test enforces it).

    Never raises for a transport outcome, and never retries: a 429 is a failed send naming the
    wait (M4). Nothing about the request (its headers, the key) is logged or put in an error."""
    try:
        submolt_name = submolt or config.moltbook_default_submolt()
    except config.ConfigError:
        return SendResult("failed", error="moltbook.default_submolt is blank")
    try:
        key = config.moltbook_api_key()
    except config.ConfigError:
        return SendResult("failed", error="the Moltbook key is not set")
    body = {"title": title, "content": content, "submolt_name": submolt_name}
    wait = config.moltbook_timeout_seconds()
    session = requests.Session()
    session.trust_env = False
    try:
        response = session.post(
            config.moltbook_base_url() + POST_PATH, json=body, timeout=wait,
            allow_redirects=False,
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"})
    except requests.exceptions.Timeout:
        return SendResult("unknown", error=f"no answer within {wait:g}s")
    except _BROKEN as exc:
        if _never_sent(exc):
            return SendResult("failed", error=f"could not reach {config.MOLTBOOK_HOST}")
        return SendResult("unknown", error=BROKE_OFF)
    except requests.exceptions.InvalidHeader:
        # Raised before anything is sent; its text quotes the header, so it is not kept.
        return SendResult("failed", error=KEY_NOT_A_HEADER)
    finally:
        session.close()
    try:
        payload = _scrub(response.json(), key)
    except ValueError:
        payload = None
    finally:
        del key
    status = response.status_code
    if 300 <= status < 400:
        return SendResult("failed", status=status,
                          error=f"a redirect (HTTP {status}), which is not followed")
    if status == 429:
        wait_note = _retry_after(response, payload or {})
        return SendResult("failed", status=status,
                          error=f"the rate limit is reached.{wait_note} Nothing was retried")
    if 200 <= status < 300:
        if _verification_pending(payload):
            return SendResult("submitted_hidden", post_id=_post_id(payload), status=status,
                              challenge=_challenge(payload))
        return SendResult("sent", post_id=_post_id(payload), status=status)
    return SendResult("failed", status=status, error=_message(payload, status),
                      explanation=_explain(payload, status))


# --- the verify call (Job M): the key's SECOND and last reader --------------------------------
#
# POST {base_url}/verify with {verification_code, answer}, per skill.md (fetched 2026-12-18;
# UNMEASURED: no live challenge has happened). Same protections as send(): the pinned host, no
# proxy from the environment, no redirect followed, nothing about the request logged. ONE attempt
# per challenge: never retried, whatever the answer (the account is suspended after ten failed
# challenges in a row).

#: The path an answer is sent to, under ``moltbook.base_url``. UNMEASURED.
VERIFY_PATH = "/verify"

#: Every way a verify call can end. Only ``published`` is a success; every other one counts as a
#: failed challenge (P12), since nothing will answer that challenge again and it will expire.
VERIFY_RESULTS = ("published", "wrong", "expired", "invalid_code", "already_used",
                  "rate_limited", "rejected", "no_answer", "not_sent")


@dataclass(frozen=True)
class VerifyResult:
    """``explanation`` is Moltbook's message fields with the status, for Lyle only."""

    result: str
    post_id: str | None = None
    status: int | None = None
    explanation: str | None = None


def verify(code: str, answer: str) -> VerifyResult:
    """Submit one answer. **The key's second reader** (the AST test names exactly ``send`` and
    ``verify``). Never raises for a transport outcome and never retries."""
    try:
        key = config.moltbook_api_key()
    except config.ConfigError:
        return VerifyResult("not_sent", explanation="the Moltbook key is not set")
    wait = config.moltbook_timeout_seconds()
    session = requests.Session()
    session.trust_env = False
    try:
        response = session.post(
            config.moltbook_base_url() + VERIFY_PATH,
            json={"verification_code": code, "answer": answer}, timeout=wait,
            allow_redirects=False,
            headers={"Accept": "application/json", "Authorization": f"Bearer {key}"})
    except requests.exceptions.Timeout:
        return VerifyResult("no_answer", explanation=f"no answer within {wait:g}s")
    except _BROKEN as exc:
        if _never_sent(exc):
            return VerifyResult("not_sent", explanation=f"could not reach {config.MOLTBOOK_HOST}")
        return VerifyResult("no_answer", explanation=BROKE_OFF)
    except requests.exceptions.InvalidHeader:
        # Raised before anything is sent; its text quotes the header, so it is not kept.
        return VerifyResult("not_sent", explanation=KEY_NOT_A_HEADER)
    finally:
        session.close()
    status = response.status_code
    try:
        payload = _scrub(response.json(), key)
    except ValueError:
        payload = None
    finally:
        del key
    said = f"HTTP {status}: {_explain(payload, status)}"
    if 300 <= status < 400:
        return VerifyResult("rejected", status=status,
                            explanation=f"HTTP {status}: a redirect, which is not followed")
    if 200 <= status < 300 and isinstance(payload, dict) and payload.get("success") is True:
        content = payload.get("content_id")
        post_id = str(content) if isinstance(content, (str, int)) and str(content).strip() \
            else _post_id(payload)
        return VerifyResult("published", post_id=post_id, status=status)
    by_status = {410: "expired", 404: "invalid_code", 409: "already_used", 429: "rate_limited"}
    if status in by_status:
        return VerifyResult(by_status[status], status=status, explanation=said)
    if status < 300 or status in (400, 422) or (isinstance(payload, dict)
                                                and payload.get("success") is False):
        return VerifyResult("wrong", status=status, explanation=said)
    return VerifyResult("rejected", status=status, explanation=said)


def _sent_text(result: SendResult) -> str:
    if result.post_id:
        return texts.SENT.format(post_id=result.post_id)
    return texts.SENT_NO_ID


def _hidden_text(post_id: str | None, why: str) -> str:
    if post_id:
        return texts.SUBMITTED_HIDDEN.format(post_id=post_id, why=why)
    return texts.SUBMITTED_HIDDEN_NO_ID.format(why=why)


def _result_text(result: SendResult) -> str:
    if result.outcome == "sent":
        return _sent_text(result)
    if result.outcome == "unknown":
        return texts.NO_ANSWER
    if result.outcome == "submitted_hidden":
        return _hidden_text(result.post_id, texts.WHY_NO_CHALLENGE)
    if result.status is not None:
        return texts.MOLTBOOK_REFUSED.format(status=result.status, message=result.error)
    return texts.NOT_SENT.format(reason=result.error)


# --- answering a challenge (Job M (3) to (5); P12) --------------------------------------------

#: Each verify result's clause in the model's text, in this build's own words.
_WHY = {"wrong": texts.WHY_WRONG, "expired": texts.WHY_EXPIRED,
        "invalid_code": texts.WHY_REJECTED, "already_used": texts.WHY_REJECTED,
        "rate_limited": texts.WHY_REJECTED, "rejected": texts.WHY_REJECTED,
        "not_sent": texts.WHY_NOT_SENT}


@dataclass(frozen=True)
class Settled:
    """A send's final state after any challenge: what the row records, what the model is told
    and what Lyle is told. Never holds the challenge text."""

    outcome: str
    post_id: str | None
    error: str | None
    verification: drafts.Verification | None
    model_text: str
    lyle_note: str = ""


def _without(text: str | None, challenge: Challenge) -> str | None:
    """Moltbook's words with the challenge text taken out, should an error ever quote it."""
    if text and challenge.text.strip() and challenge.text.strip() in text:
        return text.replace(challenge.text.strip(), "[challenge text removed]")
    return text


def _hidden(result: SendResult, verification: drafts.Verification, why: str,
            note: str) -> Settled:
    error = f"verification {verification.result}: {verification.detail or '-'}"
    return Settled("submitted_hidden", result.post_id, error, verification,
                   _hidden_text(result.post_id, why), note)


def settle(result: SendResult) -> Settled:
    """Answer a ``submitted_hidden`` send's challenge, **once**, unless answering is stopped.

    * no challenge in the answer: ``no_challenge``; stopped (:data:`drafts.VERIFY_STOP_AFTER`
      failures in a row): ``stopped``, nothing attempted;
    * otherwise the solver reads it; when its readings do not agree: ``unsolved``, nothing
      submitted; else one :func:`verify` call, never retried.

    Every end but ``published`` counts as a failure: nothing here will answer that challenge again,
    so Moltbook will count it as failed when it expires (P12)."""
    if result.outcome != "submitted_hidden":
        return Settled(result.outcome, result.post_id, result.report, None, _result_text(result))
    challenge = result.challenge
    if challenge is None:
        return _hidden(result, drafts.Verification(
            "no_challenge", detail="the create answer carried no challenge"),
            texts.WHY_NO_CHALLENGE, "Moltbook's answer carried no challenge to answer")
    failures = drafts.consecutive_verification_failures()
    if failures >= drafts.VERIFY_STOP_AFTER:
        return _hidden(result, drafts.Verification(
            "stopped", detail=f"not answered: {failures} failed challenges in a row"),
            texts.WHY_STOPPED, f"answering is stopped after {failures} failed challenges in a "
                               f"row; this challenge will expire unanswered and counts too. "
                               f"`reset-verify` resumes answering")
    solution = solver.solve(challenge.text)
    if solution.answer is None:
        return _hidden(result, drafts.Verification("unsolved", detail=solution.reason),
                       texts.WHY_UNSOLVED, f"the challenge was not answered ({solution.reason}); "
                                           f"it will expire, which counts as a failure")
    answered = verify(challenge.code, solution.answer)
    said = _without(answered.explanation, challenge)
    if answered.result == "published":
        post_id = answered.post_id or result.post_id
        return Settled("sent", post_id, None,
                       drafts.Verification("published", status=answered.status),
                       _sent_text(SendResult("sent", post_id=post_id)),
                       "its verification challenge was answered and accepted")
    verification = drafts.Verification(answered.result, status=answered.status, detail=said)
    if answered.result == "no_answer":
        error = f"verification no_answer: {said or '-'}"
        return Settled("submitted_hidden", result.post_id, error, verification,
                       texts.VERIFY_NO_ANSWER.format(post_id=result.post_id or "(id not given)"),
                       "the answer was sent but Moltbook did not reply in time; whether it is "
                       "visible is not known")
    return _hidden(result, verification, _WHY[answered.result],
                   f"the answer was not accepted (verification {answered.result}: {said or '-'})")


def _record(draft_id: str, settled: Settled) -> None:
    drafts.record_outcome(draft_id, settled.outcome, post_id=settled.post_id,
                          error=settled.error, verification=settled.verification)
    logger.info("moltbook post %s: %s%s", draft_id[:8], settled.outcome,
                f" (verification {settled.verification.result})" if settled.verification else "")


# --- the tool ----------------------------------------------------------------------------------


def _post_now(title: str, content: str, submolt: str | None, user_id: str,
              tools_this_turn: Iterable[str] | None) -> ToolOutput | str:
    """Approval off (P11): refuse after untrusted text, reserve under the ceiling, send, record."""
    untrusted = set(untrusted_tools())
    read = None if tools_this_turn is None else sorted(
        set(tools_this_turn) & (untrusted | UPLOAD_MARKERS | RESEARCH_MARKERS))
    if read is None or read:
        # Step 0 (#59, #61; an uploaded file's text too, review finding 4; a retrieved research
        # note too, research piece 5). Fails closed when the loop did not say what ran this turn.
        drafts.record_refused_after_untrusted(read if read is not None else ["(not known)"],
                                              user_id)
        if read and not (untrusted | RESEARCH_MARKERS).intersection(read):
            # Only an upload: "(Moltbook or the web)" would be a false account of the turn. A
            # research note is what web pages said, so it takes the untrusted text.
            return texts.REFUSED_AFTER_UPLOAD
        return texts.REFUSED_AFTER_UNTRUSTED
    failures = drafts.consecutive_verification_failures()
    if failures >= drafts.VERIFY_STOP_AFTER:
        # Job N: while answering is stopped nothing is sent, so no unanswerable challenge burns
        # toward Moltbook's ten. Checked before the reservation: the ceiling is not used.
        drafts.record_refused_verify_stopped(failures, user_id)
        return texts.REFUSED_VERIFY_STOPPED.format(failures=failures)
    draft_id = drafts.reserve_immediate(title=title, content=content, submolt=submolt,
                                        user_id=user_id)
    if draft_id is None:
        return texts.CEILING_REACHED.format(limit=config.moltbook_posts_per_day())
    settled = settle(send(title, content, submolt))
    _record(draft_id, settled)
    return ToolOutput(settled.model_text, records=(Record(RECORD_KIND, draft_id),))


def approve(draft_prefix: str) -> str:
    """Lyle's ``scripts.moltbook approve``: approve and reserve in one act, then send and record.
    Lyle is directly driving, so no ``allow_*`` flag is involved (#4). Returns what to print.

    **The local model must be reachable** (Job M): Moltbook may set a challenge that has to be
    answered within five minutes, and the solver runs on Ollama. When Ollama does not answer,
    nothing is approved or sent and the draft stays pending. (Should it stop answering between this
    check and the challenge, the challenge is ``unsolved`` and the post stays hidden.)"""
    failures = drafts.consecutive_verification_failures()
    if failures >= drafts.VERIFY_STOP_AFTER:
        # Job N: checked before anything is reserved, so the draft stays pending and the ceiling
        # is not used.
        return (f"not approved: answering Moltbook's verification challenges is stopped after "
                f"{failures} failed challenges in a row, and a post now would be held hidden "
                f"with a challenge that expires unanswered, counting toward Moltbook's suspension "
                f"at 10. Nothing was sent; the draft stays pending. Run `reset-verify` first.")
    if not ollama.is_available():
        return ("not approved: the local model (Ollama) is not reachable, and Moltbook may set a "
                "verification challenge that must be answered within 5 minutes. Nothing was sent; "
                "the draft stays pending.")
    reserved = drafts.approve_and_reserve(draft_prefix)
    if not reserved.ok:
        return f"not approved: {reserved.reason}. Nothing was sent."
    row = drafts.get(reserved.draft_id)
    result = send(row["title"], row["content"], row["submolt"])
    settled = settle(result)
    _record(reserved.draft_id, settled)
    short = reserved.draft_id[:8]
    if settled.outcome == "sent":
        after = f" after {settled.lyle_note}" if settled.verification else ""
        return (f"approved draft {short}: posted (post id {settled.post_id or 'not given'})"
                f"{after}.")
    if settled.outcome == "submitted_hidden":
        head = "NOT confirmed" if settled.verification and (
            settled.verification.result == "no_answer") else "NOT visible"
        return (f"approved draft {short}: sent, but {head}: Moltbook is holding post "
                f"{settled.post_id or '(no id given)'} hidden for a verification challenge, and "
                f"{settled.lyle_note}. It counts toward today's limit. "
                f"Failed challenges in a row: {drafts.consecutive_verification_failures()}.")
    if result.outcome == "unknown":
        return (f"approved draft {short}: sent, but Moltbook did not answer in time; whether it "
                f"was posted is not known. Check the account.")
    return f"approved draft {short}: NOT posted ({result.report}). It counts toward today's limit."


def post(*, title: str, content: str, submolt: str | None = None,
         attribution: AttributionContext, actor: Actor | None = None,
         tools_this_turn: Iterable[str] | None = None) -> ToolOutput | str:
    """The tool's handler. Refuses, before any work, unless ``actor`` may use Moltbook."""
    require_capability(actor, CAPABILITY)
    title, content = (title or "").strip(), (content or "").strip()
    submolt = (submolt or "").strip() or None
    if not title or not content:
        return texts.EMPTY
    if config.moltbook_approval_required():
        queued = drafts.queue_draft(title=title, content=content, submolt=submolt,
                                    user_id=attribution.user_id)
        if queued.draft_id is None:
            return texts.PENDING_FULL.format(pending=queued.pending)
        return ToolOutput(texts.QUEUED.format(draft_id=queued.draft_id),
                          records=(Record(RECORD_KIND, queued.draft_id),))
    return _post_now(title, content, submolt, attribution.user_id, tools_this_turn)


MOLTBOOK_POST = Tool(
    name="moltbook_post",
    description=texts.POST_DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": texts.TITLE_DESCRIPTION},
            "content": {"type": "string", "description": texts.CONTENT_DESCRIPTION},
            "submolt": {"type": "string", "description": texts.SUBMOLT_DESCRIPTION},
        },
        "required": ["title", "content"],
    },
    handler=post,
    takes_attribution=True,
    capability=CAPABILITY,
    refused_after_untrusted=True,
    # Only "Posted to Moltbook…" means a post exists; every other result did not take effect (P6).
    completed_result=texts.POSTED_OPENING,
    # A queued draft kept something here, so it clears "I saved a draft" (not "I posted it").
    stored_result=texts.QUEUED_OPENING,
    enabled=config.moltbook_posting_enabled,
    # Job M: a send (moltbook.timeout_seconds, 10 s), two solver readings
    # (moltbook.solver_timeout_seconds, 25 s each) and one verify call (10 s) is 70 s at worst, so
    # 75 s; under agent.tool_budget_seconds (120 s; tested). Was 15 s before verification.
    timeout_seconds=75.0,
)
