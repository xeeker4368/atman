"""The check after each reply: did the person ask for a lasting change in how the system replies?

Design of record: ``docs/NOTES_V2_DESIGN.md`` section 8 (decision #71). A request about replies
("no lists", "Pounds, not dollars") used to be picked up only by the note pass, which softened it,
and a later question does not bring it back from memory. This check keeps it in the person's own
words. **It writes a proposal, never a note**: nothing is shown until Lyle approves it
(``scripts.note``).

**When it runs.** After the reply is saved, on ``correction_jobs``' worker, behind the turn's
correction job (:func:`submit`). The chat route only, and only with Notes on. Nothing waits for it.
Every call is a background call, so a person's turn waits for at most the one in flight.

**What it sends.** One question, a second when that finds something, a third when it seems to change
an earlier request (``note_texts.REPLY_FIRST``, ``REPLY_SECOND``, ``REPLY_THIRD``). It sees the
message, the reply before it and this person's own standing requests: never a tool result, never
another person's messages.

**What code checks.** The copied words must be in this message, as the person typed it, by the rule
that finds a note's quotes (``note_quotes``). So text from a page or a file cannot become a request.
A quote's minimum length does not apply: "One paragraph does me." is a whole request.

**When it fails** (the model unreachable, an answer of the wrong form, words that are not in the
message, a request longer than ``notes.REPLY_REQUEST_MAX_CHARS``) one WARNING says so, without the
text, nothing is written, and the person can ask again. A forced stop loses a waiting check.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial

from program import config
from program.engine import call_timing, correction_jobs, ollama
from program.memory import db, note_pass
from program.memory import notes as notes_db
from program.tools import note_quotes
from program.tools import note_texts as texts

logger = logging.getLogger(__name__)

#: How much of the reply before and of the message is sent, and the longest answer. As measured
#: (2026-12-28).
BEFORE_MAX_CHARS = 1500
MESSAGE_MAX_CHARS = 4000
NUM_PREDICT = 200

_VERDICT = re.compile(r"(NONE|NEW|(REPLACES|ENDS)(?: (\d+))?)\.?")
_REACH = ("WORK", "NOW", "LATER")
_RELATION = ("SAME", "CHANGES", "ENDS", "OTHER")


class UnusableAnswer(Exception):
    """An answer the check cannot use. The message names the reason, never the answer's text."""


@dataclass(frozen=True)
class Found:
    """A lasting request. ``number`` is the standing request it replaces or ends, from 1."""

    action: str                 # new | replaces | ends
    words: str
    means: str = ""
    number: int | None = None


@dataclass(frozen=True)
class Job:
    """What the check needs from the turn, frozen when the turn ends."""

    user_id: str
    speaker: str
    conversation_id: str        # the message's, which a reply saved elsewhere may not share
    user_message_id: str
    message: str
    before: str                 # the reply before the message, or ""
    model: str


def _ask(prompt: str, model: str) -> str:
    with ollama.background():
        data = ollama.chat(
            [{"role": "user", "content": prompt}], model=model,
            options={"num_predict": NUM_PREDICT, "temperature": config.classifier_temperature()},
            timeout=config.classifier_timeout_seconds())
    if data.get("done_reason") == "length":
        raise UnusableAnswer("the answer was cut off")
    return data.get("message", {}).get("content", "") or ""


def _one_word(raw: str, options: tuple[str, ...]) -> str:
    words = re.sub(r"\W", " ", raw).split()
    if not words or words[0].upper() not in options:
        raise UnusableAnswer(f"not one of {', '.join(options)} ({len(raw)} characters)")
    return words[0].upper()


def _read_first(raw: str, message: str, listed: int) -> tuple[str, int | None, str, str]:
    """(verdict, number, words, means) from the first answer, its words checked.

    ``number`` is ``None`` unless it is one of the ``listed`` requests: a change to a request that
    is not in the list is a new one. With an empty list the model often writes REPLACES with no
    number (6 of the first 109 invented cases run, 2026-12-28). With requests listed, that does
    not say which one, so it is not usable."""
    lines = [line.strip() for line in raw.strip().split("\n") if line.strip()]
    match = _VERDICT.fullmatch(lines[0]) if lines else None
    if match is None:
        raise UnusableAnswer(f"no verdict on the first line ({len(raw)} characters)")
    if match[2] and not match[3] and listed:
        raise UnusableAnswer(f"{match[2]} without saying which of {listed}")
    if match[1] == "NONE":
        return "NONE", None, "", ""
    fields = dict(line.split(":", 1) for line in lines[1:] if ":" in line)
    words = " ".join(fields.get("words", "").strip().strip('"').split())
    means = " ".join(fields.get("means", "").split())
    parts = note_quotes.fragments(words)
    if not parts:
        raise UnusableAnswer("no words were copied")
    said = note_quotes.normalise(message)
    if any(note_quotes.normalise(part) not in said for part in parts):
        raise UnusableAnswer("the copied words are not in the person's message")
    number = int(match[3]) if match[3] else 0
    if 1 <= number <= listed:
        return match[2], number, words, means
    return "NEW", None, words, means


def _same(one: str, other: str) -> bool:
    """The same words, whatever their capitals, spacing and end punctuation."""
    return ([note_quotes.normalise(f) for f in note_quotes.fragments(one)]
            == [note_quotes.normalise(f) for f in note_quotes.fragments(other)])


def judge(speaker: str, message: str, before: str, standing: Sequence[str],
          model: str) -> Found | None:
    """The questions, for one message. ``None`` when it asks for nothing lasting. Writes nothing.

    Raises :class:`UnusableAnswer`, or whatever ``ollama`` raises."""
    shown = before[:BEFORE_MAX_CHARS]
    said = message[:MESSAGE_MAX_CHARS]
    verdict, number, words, means = _read_first(_ask(texts.REPLY_FIRST.format(
        speaker=speaker, before=shown, say=said,
        have="\n".join(f"{i}. {have}" for i, have in enumerate(standing, 1))), model),
        message, len(standing))
    if verdict == "NONE":
        return None
    reach = _one_word(_ask(texts.REPLY_SECOND.format(
        speaker=speaker, before=shown, say=said, words=words), model), _REACH)
    if reach != "LATER":
        return None
    if number is None:
        return Found("new", words, means)
    relation = _one_word(_ask(texts.REPLY_THIRD.format(
        speaker=speaker, old=standing[number - 1], words=words), model), _RELATION)
    if relation == "SAME":
        return None
    if relation == "OTHER":
        return Found("new", words, means)
    return Found("ends" if relation == "ENDS" else "replaces", words, means, number)


@db.retry_on_locked
def _propose(job: Job, found: Found, earlier: notes_db.Standing | None,
             untrusted: list[str]) -> str:
    """The pending proposal, in one transaction. Returns its id."""
    target = earlier.note_id if earlier else None
    if earlier and earlier.proposal_id:
        with db.connection() as conn:
            waiting = conn.execute("SELECT * FROM note_proposals WHERE id = ?",
                                   (earlier.proposal_id,)).fetchone()
            note = notes_db.reply_target(conn, waiting)
            target = note["id"] if note else None
    # The words are ``line``, which is what is shown. ``text`` also keeps what "that" or "it"
    # meant, for Lyle to read: it is never sent to the model.
    text = f"{found.words} (about: {found.means})" if found.means else found.words
    # Ending a request that is still waiting has no note to retire, and the schema lets only
    # ``add`` go without one: ``reply_request`` says what it is.
    action = "add" if target is None else "retire" if found.action == "ends" else "revise"
    proposal_id = db.new_id()
    with db.transaction() as conn:
        conn.execute(
            """INSERT INTO note_proposals
                   (id, action, target_note_id, subject_kind, subject, subject_user_id, text, line,
                    evidence, conversation_id, user_message_id, call_id, user_id, status,
                    untrusted_context, integrity_check, created_at, reply_request,
                    replaces_proposal_id)
               VALUES (?, ?, ?, 'person', ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'pending', ?, NULL, ?, ?,
                       ?)""",
            (proposal_id, action, target, job.speaker[:config.notes_max_subject_chars()],
             job.user_id, text[:config.notes_max_text_chars()], found.words,
             json.dumps([{"quote": found.words, "fragment": found.words,
                          "message_id": job.user_message_id, "tier": "context",
                          "identical_count": 1}]),
             job.conversation_id, job.user_message_id, job.user_id, json.dumps(untrusted),
             db.now_iso(), "ends" if found.action == "ends" else "asks",
             earlier.proposal_id if earlier else None))
    return proposal_id


def run(job: Job) -> str | None:
    """One message's check: the new proposal's id, or ``None``. Raises what :func:`judge` does."""
    standing = notes_db.standing_reply_requests(job.user_id)
    found = judge(job.speaker, job.message, job.before, [s.words for s in standing], job.model)
    if found is None:
        return None
    limit = notes_db.REPLY_REQUEST_MAX_CHARS
    if len(found.words) > limit:
        raise UnusableAnswer(f"the request is {len(found.words)} characters; the limit is {limit}")
    if found.action != "ends" and any(_same(s.words, found.words) for s in standing):
        return None
    earlier = standing[found.number - 1] if found.number else None
    untrusted = note_pass._untrusted_tools_in(db.get_conversation_messages(job.conversation_id))
    proposal_id = _propose(job, found, earlier, untrusted)
    logger.info("reply request proposed from conversation %s (message %s): %s, proposal %s",
                job.conversation_id[:8], job.user_message_id, found.action, proposal_id[:8])
    return proposal_id


def job_body(job: Job) -> None:
    """The worker's whole body for this check. Never raises, and never logs what was said."""
    try:
        with call_timing.turn(job.conversation_id):
            call_timing.set_message(job.conversation_id, job.user_message_id)
            with call_timing.step("reply_request"):
                run(job)
    except Exception as exc:  # noqa: BLE001 - a missed request, never a failed turn
        # Only this module's own reasons are known to hold none of the text.
        why = str(exc) if isinstance(exc, UnusableAnswer) else "details not logged"
        logger.warning(
            "reply request check did not finish for conversation %s (message %s); nothing "
            "proposed: %s: %s",
            job.conversation_id[:8], job.user_message_id, type(exc).__name__, why)


def submit(job: Job) -> Future:
    """Queue the check behind the turn's correction job."""
    return correction_jobs.submit_after(partial(job_body, job))
