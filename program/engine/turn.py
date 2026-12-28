"""One conversational turn, end to end: persist, retrieve, run the loop,
persist. Task 2.2.

``loop.py`` is the model-and-tools half and touches no store. This module is
the half that touches everything else — conversations, messages, retrieval, the
tool trace — and it is where task 2.2's obligations about ordering live. The
HTTP shape is ``program/api/routes/chat.py``; nothing here imports FastAPI, for
the reason ``program/auth.py`` does not either: the substance should be testable
without a request.

The order is the correctness constraint
---------------------------------------
1. Resolve the conversation and check it belongs to this actor.
2. **Persist the user's message.**
3. Build the current-situation block.
4. Retrieve.
5. Run the loop.
6. **Run the fabrication gate** over the answer.
7. Persist the assistant's message, with the turn's tool trace and the gate's
   verdict on it.

Step 2 happens **before** step 4, and that ordering is obligation (b) of this
task rather than a preference. ``idle.py`` decides which of its two windows
applies by reading whether a conversation's last message came from the user or
the assistant: a user message with no reply means a turn may be in flight, and
gets the long grace window. Buffering both messages and writing them together
at the end would make a turn that is still generating look like a turn that
finished, and the short window would then apply to a conversation the model was
still answering. It is crash-safety too, but the correctness argument is the
one that decides it.

The visible consequence is that a turn which fails midway leaves a user message
with no reply. That is not a defect to clean up — it is an accurate record of
what happened, and the grace window is what covers it.

**Step 3 depends on step 2 having already happened**, and that is a trap rather
than a convenience. The message being answered is on record by the time the
situation block is built, so it is the most recent thing this person said —
measuring the gap without excluding it would report roughly zero every turn,
forever, plausibly and wrongly. Its id is passed as ``exclude_message_id``, which
makes the exclusion explicit and testable instead of an ordering coincidence.

The gate runs before the save, not after
----------------------------------------
Step 6 sits between generation and persistence deliberately (design F3). A
classification call measured **0.45 s warm** against a turn that runs 5–20
seconds, and running it here means the verdict exists before the answer becomes a
permanent record. Run it after step 7 and the only possible response to a
fabrication is to annotate something already said and already read.

**Stage 1 is flag-only**: the verdict is recorded and nothing about the answer
changes. See ``program/integrity/gate.py`` for why that is the shipping
behaviour rather than a placeholder.

**The gate never fails the turn.** An unreachable classifier produces a verdict
of ``unavailable`` — recorded as such, never as clean — and the answer is
returned. A checker being down is not a reason to withhold an answer that was
already generated.

Nothing after the answer is durable may fail the turn
-----------------------------------------------------
Once ``save_message`` has returned for the assistant's message, the answer is in
both stores and the turn has succeeded. Everything after that point is
bookkeeping *about* a turn that already happened — a verdict to file, an advisory
note, a correction link — and none of it is the answer.

Letting one of them raise turned a completed turn into an unhandled 500: the
route catches ``ConversationAccessError``, ``EmptyMessageError`` and
``OllamaError`` and nothing else, so a ``database is locked`` from a link write
past its retry deadline reached FastAPI as a server error. The person never saw a
reply that was sitting in the database, and the next turn's history contained an
answer they were never shown. Measured reachable: with a writer racing a backup
snapshot, ``database is locked`` fired 2 of 5 times, which is the contention the
background idle sweep and ``backup.py`` already produce.

``_after_durable`` is where that invariant lives, and it is deliberately the same
shape the gate uses for its own failure — log it, record nothing rather than
something false, return the answer.

Who the actor is
----------------
Obligation (c): the ``Actor`` comes from ``require_actor`` in the route, which
built it from a verified session token via ``db.get_actor()``.
``Actor.operator()`` is never constructed here. That sentinel is an
always-allowed unauthenticated path, correct only while nothing untrusted can
reach this code — which stops being true the moment a chat endpoint exists.

**No capability is registered for chat**, deliberately, on the rule
``permissions.py`` states: only capabilities something actually enforces get
registered, and an unregistered name raises rather than defaulting permissive.
What this module enforces is not a capability but **ownership** — a user may
only speak into their own conversation. That is a different axis, the same way
``docs/DECISIONS.md`` decision #20 keeps capability gating and data visibility separate.
Retrieval is deliberately *not* filtered by actor: see that decision.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from program import config
from program.artifacts import images, kinds
from program.attribution import AttributionContext
from program.engine import (
    call_timing,
    correction_jobs,
    earlier_tools,
    loop,
    notes_listing,
    ollama,
    prompt,
    reply_requests,
    turn_locks,
)
from program.engine import history as history_window
from program.engine import situation as situation_block

# Re-exported deliberately: a caller catches one name from this module beside the
# other turn-level errors, rather than importing the lock registry to name it.
from program.engine.turn_locks import TurnAlreadyRunning  # noqa: F401

# ``corrections`` is re-exported: tests and harnesses patch ``turn.corrections.*``.
from program.integrity import corrections, gate  # noqa: F401
from program.memory import db, retrieval, retrieval_capture
from program.memory import notes as notes_db
from program.memory.retrieval import RetrievalResult, RetrievedChunk
from program.settings.permissions import Actor
from program.tools.registry import ToolRegistry, default_registry

logger = logging.getLogger(__name__)


class ConversationAccessError(PermissionError):
    """A conversation that does not exist, or does not belong to this actor.

    One exception for both cases, so a caller cannot use the difference to
    discover which conversation ids exist — the same reasoning as
    ``AUTH_DESIGN.md``'s single 401 (A8).
    """


class AttachmentAccessError(PermissionError):
    """An attachment id that does not exist, is not this actor's, or is not an upload.

    One exception for every case, as :class:`ConversationAccessError` is, so the reply never
    confirms that another person's file exists (decision #47, U2).
    """


class TooManyAttachmentsError(ValueError):
    """More attachment ids than :data:`MAX_ATTACHMENTS_PER_MESSAGE`. Refused before writing."""


#: How many files one message may carry. One file per message before go-live; it may be
#: raised later, once a turn with several files has been measured (decision #47, U2).
MAX_ATTACHMENTS_PER_MESSAGE = 1

#: The artifact kinds a person can attach: the two an upload produces. A generated image or a
#: piece of the entity's writing is not "a file uploaded with this message", so it is refused
#: the same way an unknown id is.
ATTACHABLE_TYPES = frozenset({"upload", "uploaded_image"})


#: The uploaded-this-turn line (decision #47, U2): a system-prompt part after the speaker line,
#: never inside a message. Prompt-facing. The first two are approved texts; ``UPLOADED_CUT``
#: and ``UPLOADED_NOT_READ`` await review. Each is checked by ``prompt.check_authored_text``
#: with the person's name and the note in it; the filename, which the uploader chose, goes
#: through ``prompt.clean_filename``, as in a record's opening line.
UPLOADED_IMAGE = (
    '{person} attached an image to this message: "{filename}". '
    "You can see it with this message.")
UPLOADED_READ = (
    '{person} uploaded a file with this message: "{filename}". '
    "Its text is in the records below.")
UPLOADED_CUT = (
    '{person} uploaded a file with this message: "{filename}". '
    "Part of its text is in the records below.")
UPLOADED_NOT_READ = (
    '{person} uploaded a file with this message: "{filename}". '
    "It could not be read: {extraction_note}.")

#: Longest extraction note the not-read line carries; a longer one is cut with an ellipsis.
UPLOADED_NOTE_MAX_CHARS = 300
#: The not-read line's note for a document whose text was read but has no chunks (its
#: indexing failed at upload), so there are no records to send. Awaits review.
NOT_INDEXED_NOTE = "its text was stored but not indexed into memory"
#: The not-read line's note when the row records no reason. Awaits review.
NO_NOTE = "no reason was recorded"
#: The not-read line's note when a described image's stored original cannot be opened. Fixed,
#: so no path reaches the prompt. Awaits review.
IMAGE_UNOPENED_NOTE = "the stored image could not be opened"


class EmptyMessageError(ValueError):
    """An empty user message. Nothing to persist and nothing to answer."""


class MessageTooLongError(ValueError):
    """A user message over ``chat.max_message_chars``. Refused before persisting.

    Merged-queue item 16 (plan B6a). The message was unbounded: it went into the
    append-only archive before generation, every word was embedded at idle-close,
    and ``history.select_history`` sends the newest message even when it alone
    overflows the window — where the model server truncates it without an error.
    """


@dataclass(frozen=True)
class TurnOutcome:
    """What the turn did, for the route to render."""

    conversation_id: str
    user_message_id: str
    assistant_message_id: str
    content: str
    trace: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0
    stop_reason: str = loop.ANSWERED
    #: True when the conversation the caller named could not be continued and a
    #: fresh one was started. The caller's own id is then stale, so this is
    #: reported rather than left to be noticed.
    new_conversation: bool = False
    #: The fabrication gate's verdict. Carried so the route and the eval harness
    #: can read it without re-querying; stage 1 does not act on it.
    integrity: gate.GateVerdict | None = None


def _resolve_conversation(actor: Actor, conversation_id: str | None) -> tuple[str, bool]:
    """Return ``(conversation_id, is_new)``.

    A **closed** conversation starts a new one rather than being reopened.
    Closing is what triggers final chunking and sets ``chunked``; appending to a
    conversation that has already been chunked in full would leave the appended
    turns indexed by nothing, which is precisely the state idle-close exists to
    prevent. The new id comes back in the response, so the client is told rather
    than silently redirected.

    An **unowned or unknown** conversation raises. Starting a fresh one instead
    would quietly turn "post into someone else's conversation" into a success.
    """
    if conversation_id is None:
        return db.start_conversation(actor.user_id), True

    row = db.get_conversation(conversation_id)
    if row is None or row["user_id"] != actor.user_id:
        raise ConversationAccessError(
            f"no conversation {conversation_id!r} belonging to {actor.name}."
        )
    if row["ended_at"] is not None:
        logger.info(
            "conversation %s is closed; starting a new one for %s",
            conversation_id[:8],
            actor.name,
        )
        return db.start_conversation(actor.user_id), True
    return conversation_id, False


def _resolve_attachments(actor: Actor, attachment_ids: Sequence[str]) -> list:
    """The ``artifacts`` rows for ``attachment_ids``, each checked to be this actor's upload.

    Runs **before anything is written**, so a refused id leaves no message, no conversation
    and no model call. Ownership is ``artifacts.user_id == actor.user_id``; anything else,
    an unknown id included, raises the one :class:`AttachmentAccessError`.
    """
    ids = list(attachment_ids or ())
    if len(ids) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise TooManyAttachmentsError(
            f"a message can carry at most {MAX_ATTACHMENTS_PER_MESSAGE} file; "
            f"{len(ids)} were attached.")
    rows = []
    for artifact_id in ids:
        row = db.get_artifact(artifact_id) if isinstance(artifact_id, str) else None
        if (row is None or row["user_id"] != actor.user_id
                or row["artifact_type"] not in ATTACHABLE_TYPES):
            raise AttachmentAccessError("attachment not found")
        rows.append(row)
    return rows


@dataclass(frozen=True)
class _Attached:
    """What this turn's attached file adds to the prompt, prepared before anything is written."""

    rows: tuple = ()
    chunks: tuple[RetrievedChunk, ...] = ()
    uploaded: prompt.UploadedLine | None = None
    #: A described image's downscaled copy, base64, for this turn's user message only.
    image: str | None = None


def _cut_at_upload(row) -> bool:
    """Whether extraction kept only part of the file (``ingestion.max_extracted_chars``).

    Read from the row: extraction clips the text to exactly the ceiling and its note says
    so. A file exactly at the ceiling also reads as cut, which is the safe direction.
    """
    text = row["extracted_text"] or ""
    return (len(text) >= config.ingestion_max_extracted_chars()
            or "truncated" in (row["extraction_note"] or ""))


def _is_described_image(row) -> bool:
    return (row["artifact_type"] == "uploaded_image" and row["extraction_status"] == "extracted"
            and bool((row["extracted_text"] or "").strip()))


def _image_copy(row) -> str:
    """The model copy of a described image, re-derived from the stored original (U1's
    ``images`` module), base64. Raises ``images.ImageError`` or ``OSError``."""
    original = (kinds.root_for(row["artifact_type"]) / row["storage_path"]).read_bytes()
    copy = images.prepare_for_model(original, row["content_type"])
    return base64.b64encode(copy.data).decode("ascii")


def _uploaded_line(actor: Actor, row, chunk_count: int,
                   image_error: str | None = None) -> prompt.UploadedLine:
    """The uploaded-this-turn line for one attached file. Never claims text that is not sent:
    an image's line says it is shown, a read document's says its text is in the records
    (``cut`` when only part is), and anything else says it could not be read and why."""
    person = (actor.name or "").strip()
    filename = prompt.clean_filename(row["filename"]) or "unnamed"

    def line(template: str, note: str = "") -> str:
        # The system's words, the name and the note are checked; the filename is the
        # uploader's text and is cleaned, never checked (S9's rule for a person's words).
        prompt.check_authored_text(
            template.format(person=person, filename="", extraction_note=note),
            "uploaded-this-turn line")
        return template.format(person=person, filename=filename, extraction_note=note)

    status = row["extraction_status"]
    if _is_described_image(row) and image_error is None:
        return prompt.UploadedLine(line(UPLOADED_IMAGE))
    if row["artifact_type"] == "upload" and status == "extracted":
        if chunk_count:
            cut = line(UPLOADED_CUT)
            return prompt.UploadedLine(cut if _cut_at_upload(row) else line(UPLOADED_READ), cut)
        return prompt.UploadedLine(line(UPLOADED_NOT_READ, NOT_INDEXED_NOTE))
    note = prompt.clean_filename(image_error or row["extraction_note"], UPLOADED_NOTE_MAX_CHARS)
    note = (note or "").rstrip(". ") or NO_NOTE
    return prompt.UploadedLine(line(UPLOADED_NOT_READ, note))


def _prepare_attachments(actor: Actor, rows: Sequence) -> _Attached:
    """The attached file's records and line, from reads only: run before anything is written,
    so a line that fails the authored-text check leaves no message behind."""
    if not rows:
        return _Attached()
    chunks = _attached_chunks(actor, rows)
    # One file per message (MAX_ATTACHMENTS_PER_MESSAGE), so one line and at most one image.
    row = rows[0]
    image = image_error = None
    if _is_described_image(row):
        try:
            image = _image_copy(row)
        except (images.ImageError, OSError) as exc:
            # The line then says it could not be read, and no image is sent.
            logger.warning("attached image %s could not be prepared: %s", row["id"][:8], exc)
            image_error = (str(exc) if isinstance(exc, images.ImageError) else None) \
                or IMAGE_UNOPENED_NOTE
    return _Attached(rows=tuple(rows), chunks=tuple(chunks), image=image,
                     uploaded=_uploaded_line(actor, row, len(chunks), image_error))


def _attached_chunks(actor: Actor, attachments: Sequence) -> list[RetrievedChunk]:
    """The chunks, in order, of each attached document whose text was read (U2).

    Built from the file's own rows, never from retrieval, so they cannot enter the turn's
    ``RetrievalResult``. An image's description is not sent this way: the image itself is.
    """
    chunks: list[RetrievedChunk] = []
    for row in attachments:
        if row["artifact_type"] != "upload" or row["extraction_status"] != "extracted":
            continue
        for chunk in db.get_artifact_chunks(row["id"]):
            chunks.append(RetrievedChunk(
                chunk_id=chunk["id"], text=chunk["text"], created_at=chunk["created_at"],
                user_id=chunk["user_id"], chunk_index=chunk["chunk_index"],
                artifact_id=row["id"], source_type=chunk["source_type"],
                source_trust=chunk["source_trust"], uploader_name=actor.name,
                filename=row["filename"]))
    return chunks


@db.retry_on_locked
def _link_attachments(message_id: str, attachments: Sequence) -> None:
    """Record which files came with the person's message (migration 12). ``working.db`` only,
    in its own transaction after the message is saved; the message text is never touched."""
    if not attachments:
        return
    with db.transaction() as conn:
        conn.executemany(
            "INSERT INTO message_attachments (message_id, artifact_id) VALUES (?, ?)",
            [(message_id, row["id"]) for row in attachments])


def _history_room() -> int:
    """Tokens history surely has, with every other part of the prompt at its largest."""
    schemas = json.dumps(default_registry().ollama_schema())
    return history_window.plan_budget(
        system_prompt_chars=(prompt.SOUL_MAX_CHARS + prompt.OPERATIONAL_MAX_CHARS
                             + config.notes_listing_max_chars() + earlier_tools.LIST_MAX_CHARS
                             + notes_db.REPLY_SECTION_MAX_CHARS
                             + _SMALL_PARTS_CHARS),
        retrieved_chars=prompt.retrieved_records_max_chars() + _CORRECTION_LINES_CHARS,
        tool_schema_chars=len(schemas),
        attached_chars=config.ingestion_attached_chars(),
    ).history_tokens


#: The situation block, the speaker line and the uploaded line together (config/defaults.toml,
#: ``[chat] max_message_chars``' derivation), and the correction lines' bound from the same place.
_SMALL_PARTS_CHARS = 1300
_CORRECTION_LINES_CHARS = 6000


def still_sent_chunks(conversation_id: str) -> frozenset[str]:
    """This conversation's chunks whose every message is still sent as history (review finding 19).

    As records they would repeat what is already in the prompt, and from about the ninth reply on
    they took more than half the places. Counted from the newest message back, in the room
    history has when everything else is at its largest, so a chunk is left out only when its text
    is there anyway. In a conversation longer than that, the older chunks are offered as before.

    A tool result can still push the oldest messages out later in the same turn; they come back
    as records on the next one, and ``memory_search`` leaves nothing out.
    """
    chunks = db.get_conversation_chunks(conversation_id)
    if not chunks:
        return frozenset()
    room, sent = _history_room(), set()
    for message in reversed(db.get_conversation_messages(conversation_id)):
        room -= history_window.estimate_message_tokens(message)
        if room < 0:
            break
        sent.add(message["id"])
    return frozenset(c["id"] for c in chunks if c["first_message_id"] in sent)


def _repeats(conversation_id: str) -> frozenset[str]:
    """:func:`still_sent_chunks`, or none of them if it cannot be told."""
    try:
        return still_sent_chunks(conversation_id)
    except Exception as exc:  # noqa: BLE001 - repeated records cost less than none
        logger.warning("could not tell which records this conversation repeats, so none were "
                       "left out: %s", exc)
        return frozenset()


def _retrieve(query: str, leave_out: frozenset[str] = frozenset()) -> RetrievalResult | None:
    """Hybrid retrieval for this turn, or ``None`` if it could not run.

    **Degrades rather than aborts**, on the criterion recorded in ``prompt.py``:
    a person is waiting and nothing can be corrupted by answering without
    retrieved records. ``retrieval.search()`` already survives one leg being
    down on its own; this covers the case where the whole call fails, which
    would otherwise take a turn the model could still have answered from
    history.
    """
    try:
        return (retrieval.search(query, leave_out=leave_out) if leave_out
                else retrieval.search(query))
    except Exception as exc:  # noqa: BLE001 - degraded deliberately, see docstring
        logger.warning("retrieval failed for this turn, continuing without: %s", exc)
        return None


def _log_unsaved_reply(
    conversation_id: str, question_id: str, reply: str, exc: BaseException,
) -> None:
    """Log that a generated reply could not be saved: **the fact, never the text** (decision #56).

    The reply exists nowhere else once this raises, but its words are a person's conversation and
    the log is not the place for them (``AGENTS.md`` rule 3). What is logged: the conversation, the
    question's message id (the reply never got one), the reply's length and the error.
    """
    logger.error(
        "a generated reply could not be saved and is lost: conversation %s, question message "
        "%s, reply of %d characters; %s: %s",
        conversation_id, question_id, len(reply), type(exc).__name__, exc,
    )


def _save_reply(
    conversation_id: str, user_id: str, text: str, trace_json: str | None, question_id: str,
) -> str:
    """``db.save_message`` for the assistant's reply; a failure is logged as a fact, then raised.

    :class:`db.ConversationClosed` is not a failure here: the caller saves the reply into a new
    conversation, so it passes through unlogged.
    """
    try:
        return db.save_message(
            conversation_id, user_id, "assistant", text, tool_trace=trace_json)
    except db.ConversationClosed:
        raise
    except Exception as exc:
        _log_unsaved_reply(conversation_id, question_id, text, exc)
        raise


@contextmanager
def _keeping_partial_trace(
    actor: Actor, conversation_id: str, user_message_id: str,
) -> Iterator[None]:
    """When the model fails after a tool round, keep the record of the tools that ran.

    Review finding 3. ``loop.run_turn`` raises on a failed model call with the trace so
    far as ``partial_trace``. If it holds a tool call, a piece may be saved or a draft
    queued, so it is stored as the turn's reply: **empty content**, the trace in
    ``tool_trace``, as a reply that produced no text already is. The system writes no word
    for the entity. The earlier-tools list, the conversation view's receipts and
    ``moltbook_drafts.source_turn`` then find the call from this row, as from any reply.
    No gate verdict is recorded (``integrity_check`` stays ``NULL``, "no verdict
    recorded"); corrections and the retrieval capture are skipped.
    The original error is then re-raised, so the route still answers 503. A failure to
    save is logged with the tools' names and call ids, and the original error still raised.
    """
    try:
        yield
    except ollama.OllamaError as exc:
        calls = loop.call_entries(getattr(exc, "partial_trace", None) or [])
        if not calls:
            raise
        trace_json = json.dumps(loop.storable_trace(exc.partial_trace))
        try:
            _save_reply(conversation_id, actor.user_id, "", trace_json, user_message_id)
            logger.error(
                "the model failed after %d tool call(s) in conversation %s; the trace is "
                "kept on an empty reply: %s", len(calls), conversation_id[:8], exc)
        except Exception as save_exc:  # noqa: BLE001 - the model failure is what is raised
            logger.error(
                "the model failed after tool calls (%s) in conversation %s and their trace "
                "could not be saved: %s",
                ", ".join(f"{c.get('tool')} {c.get('call_id')}" for c in calls),
                conversation_id[:8], save_exc)
        raise


@contextmanager
def _after_durable(step: str, conversation_id: str) -> Iterator[None]:
    """A step that runs after the answer is durable must never fail the turn.

    ``step`` names what was being recorded, for the log line — the operator needs
    to know *which* piece of bookkeeping was lost, since each has a different
    consequence and none of them is the answer.

    **What is lost, per step, stated rather than left to be worked out.**
    The integrity verdict: ``messages.integrity_check`` stays ``NULL``, which
    ``gate.py`` defines as *no verdict recorded*, never as clean — so the record
    stays honest and the turn is simply unchecked. The advisory note: a
    non-authoritative signal is missing; it could never change a verdict. A
    correction link: a correction is missed, which leaves the record accurate and
    merely uncorrected — the same direction of failure ``corrections.py`` already
    chose when it decided never to link by default. The retrieval capture: the turn
    has no capture row, and migration 9's status view lists it as
    ``not_captured``, never as empty; nothing at runtime reads it.

    Every one of those is better than the alternative, which is what this replaces:
    the person gets a 500 for a turn that succeeded and never sees an answer that
    is already in both stores.

    ``except Exception``, never ``BaseException`` — ``KeyboardInterrupt``,
    ``SystemExit`` and the test suite's ``StoreIsolationViolation`` must still
    propagate. That is the same line ``registry.dispatch`` draws, for the same
    reason.
    """
    try:
        yield
    except Exception as exc:  # noqa: BLE001 - never past a durable answer
        logger.warning(
            "%s could not be recorded for conversation %s; the answer was already "
            "saved and is returned unchanged: %s: %s",
            step, conversation_id[:8], type(exc).__name__, exc,
        )


def _record_corrections(
    actor: Actor,
    conversation_id: str,
    retrieved,
    user_text: str,
    user_message_id: str,
    answer_text: str,
    assistant_message_id: str,
    answer_trace: list | None = None,
    *,
    defer: bool = False,
) -> None:
    """Link anything this turn corrected. Never edits.

    Up to three classifier calls — the person against their own statements, the
    person against the entity's, the entity against its own (stage 3, D1) — over candidates
    drawn from the turn's own retrieval plus the open trailing group — see
    ``docs/CORRECTION_DESIGN.md`` C4.

    **Two halves** (``correction_jobs.py``, C8 revised 2026-11-27). ``prepare`` builds the
    candidate pool and freezes every input, reading only the database; ``run`` makes the
    calls and writes the links. Inline (the default, and what every direct caller of
    :func:`handle_user_message` gets) both run here. With ``defer`` (the chat route) only
    ``prepare`` runs here, and ``run`` goes to the process-wide worker, after the response.

    **A classifier failure is not a turn failure.** The answer has already been
    generated and saved; losing a link is a missed correction, which leaves the
    record accurate and merely uncorrected. Same shape as the fabrication gate
    declining to take a turn down with it.

    **The "never raises" half of that promise is the caller's** inline: ``run`` covers
    classifying, not the write loop after it, and ``corrections.record()`` catches only
    ``sqlite3.IntegrityError`` — an expected schema refusal — while
    ``db.create_supersedes_link`` can still raise ``OperationalError`` past its retry
    deadline. The guarantee lives in ``_after_durable`` at the call site, once. On the
    worker, the job's own ``try`` is that guarantee.
    """
    chunk_ids = [hit.chunk_id for hit in retrieved.results] if retrieved else []
    try:
        # Built here, before the response, from the store as it stands at this turn: a
        # message saved later in the conversation can never enter the pool.
        pool = corrections.candidates(
            actor.user_id,
            conversation_id,
            chunk_ids,
            exclude_message_ids=(user_message_id, assistant_message_id),
            user_name=actor.name,
        )
        job = correction_jobs.prepare(
            pool=pool,
            actor_name=actor.name,
            conversation_id=conversation_id,
            user_text=user_text,
            user_message_id=user_message_id,
            answer_text=answer_text,
            assistant_message_id=assistant_message_id,
            answer_trace=answer_trace,
        )
    except Exception as exc:  # noqa: BLE001 — a missed link, never a failed turn
        correction_jobs.classifier_could_not_run(
            conversation_id, user_message_id, assistant_message_id, exc)
        return
    if defer:
        correction_jobs.submit(job)
    else:
        correction_jobs.run(job)


#: D5, kept under its old name: ``tests/test_corrections_stage3.py`` and readers of this
#: module find it here. The rule itself lives with the job (``correction_jobs.py``).
_unless_person_took_it = correction_jobs.unless_person_took_it


def _build_situation(actor: Actor, user_message_id: str) -> str:
    """The current-situation block for this turn (decision #5).

    ``user_message_id`` is excluded from the lookup because it has already been
    persisted — see the module docstring. The figure is scoped to **this
    actor's** own messages across every conversation: it is the entity's sense of
    time with the person in front of it, not a question about what anyone else
    has been doing, and not conversation-scoped (idle-close would then
    manufacture a "first message" on nearly every session).
    """
    previous = db.get_previous_user_message_time(actor.user_id, user_message_id)
    return situation_block.build_situation(
        now=datetime.now(timezone.utc),
        previous_message_at=datetime.fromisoformat(previous) if previous else None,
        speaker=actor.name,
    )


def handle_user_message(
    actor: Actor,
    text: str,
    conversation_id: str | None = None,
    *,
    situation: str | None = None,
    registry: ToolRegistry | None = None,
    defer_corrections: bool = False,
    check_reply_requests: bool = False,
    attachment_ids: Sequence[str] = (),
) -> TurnOutcome:
    """Take one message from a person and produce one answer.

    ``situation`` is the current-situation block — timestamp, elapsed time and
    its confabulation pairing. It is **built here when not supplied**; passing a
    string overrides that, and passing ``""`` deliberately sends no block at all,
    which is what most tests of other behaviour want. Passing an elapsed-time
    statement without its pairing raises in ``prompt.build_system_prompt()``
    rather than reaching the model.

    Raises ``ConversationAccessError``, ``EmptyMessageError``,
    ``MessageTooLongError``, ``AttachmentAccessError``, ``TooManyAttachmentsError``,
    ``TurnAlreadyRunning``, and whatever ``ollama`` raises when the model cannot be reached.

    **``attachment_ids``** (decision #47, U2): at most :data:`MAX_ATTACHMENTS_PER_MESSAGE`
    uploads, each checked to be this actor's **before anything is written**. After the
    person's message is saved, one ``message_attachments`` row links it to each file; the
    message text is stored exactly as typed.

    **One turn at a time per conversation.** The guard is taken after the
    conversation is resolved — it needs the id — and before anything is written,
    so a refused second send leaves no message and makes no model call. A send
    with no ``conversation_id`` is never refused: the id does not exist until
    ``db.start_conversation`` returns, so two first sends simply produce two
    conversations.

    **``defer_corrections``** (the chat route only) runs the correction calls after the
    response, on ``correction_jobs``' worker. Default ``False``: every direct caller (the
    scripts, harnesses and tests) keeps them inline, so a harness's timing differs from the
    route's while what is judged is identical. Either way, a turn **waits for this
    conversation's pending job** before it retrieves (``correction_jobs.wait_for``).

    **``check_reply_requests``** (the chat route only; decision #71) queues the check for a
    lasting request about replies, when Notes is on (``reply_requests``). Nothing waits for it.
    """
    content = (text or "").strip()
    if not content:
        raise EmptyMessageError("an empty message has nothing to answer.")
    limit = config.chat_max_message_chars()
    if len(content) > limit:
        # Before anything is written: the archive is append-only, so an over-long
        # message stored first could never be taken back out.
        raise MessageTooLongError(
            f"the message is {len(content):,} characters; the limit is {limit:,}. "
            f"Longer text can be uploaded as a file instead."
        )
    # Before the conversation is resolved: resolving a new one writes a row.
    attachments = _prepare_attachments(actor, _resolve_attachments(actor, attachment_ids))

    conversation_id, is_new = _resolve_conversation(actor, conversation_id)

    # Every model call inside is logged with Ollama's timing fields (call_timing.py).
    with turn_locks.turn(conversation_id), call_timing.turn(conversation_id):
        return _answer(
            actor,
            content,
            conversation_id,
            is_new=is_new,
            situation=situation,
            registry=registry,
            defer_corrections=defer_corrections,
            check_reply_requests=check_reply_requests,
            attachments=attachments,
        )


def _answer(
    actor: Actor,
    content: str,
    conversation_id: str,
    *,
    is_new: bool,
    situation: str | None,
    registry: ToolRegistry | None,
    defer_corrections: bool = False,
    check_reply_requests: bool = False,
    attachments: _Attached = _Attached(),
) -> TurnOutcome:
    """The turn itself, with the conversation already resolved and held.

    Split out of :func:`handle_user_message` so the guard reads as one line there
    rather than as an indented block around everything.
    """
    # Before generation. See the module docstring — this ordering is what makes
    # an in-flight turn distinguishable from a finished one.
    try:
        user_message_id = db.save_message(
            conversation_id, actor.user_id, "user", content)
    except db.ConversationClosed:
        # A close landed between resolving the conversation and writing into it.
        # Nothing has been generated yet, so this is simply the closed-conversation
        # path arriving a moment later: start a fresh one and answer there. One
        # attempt only — a brand new conversation cannot be closed, so a second
        # refusal would be a defect and is left to raise.
        conversation_id = db.start_conversation(actor.user_id)
        is_new = True
        logger.warning(
            "the conversation closed before this turn's question could be saved; "
            "continuing in %s", conversation_id[:8],
        )
        user_message_id = db.save_message(
            conversation_id, actor.user_id, "user", content)
    _link_attachments(user_message_id, attachments.rows)
    call_timing.set_message(conversation_id, user_message_id)
    asked_in = conversation_id  # a reply saved after a close may land in a new conversation

    if situation is None:
        situation = _build_situation(actor, user_message_id)

    # The previous turn's corrections may still be running after its response (the chat
    # route defers them). Retrieval must see their links, so wait, up to the job's own
    # worst case. Other conversations never wait here.
    correction_jobs.wait_for(conversation_id)
    with call_timing.step("query_embedding"):
        repeats = _repeats(conversation_id)
        retrieved = _retrieve(content, repeats) if repeats else _retrieve(content)
    history = db.get_conversation_messages(conversation_id)
    with call_timing.step("main"), _keeping_partial_trace(
            actor, conversation_id, user_message_id):
        result = loop.run_turn(
            # History goes as stored. What earlier replies' tools did is one system-written list
            # in the system message, never a line inside the entity's own messages (#30, #32 D4).
            history,
            situation,
            retrieved,
            registry=registry,
            # Q2b: the person present. They asked for the thing, so the record of it
            # belongs in their history. This is attribution, not authorization — the
            # actor's role is deliberately not carried inside it (see `program/attribution.py`).
            attribution=AttributionContext(user_id=actor.user_id),
            # Authorization, separately (decision #60): reaches only tools that declare a
            # capability (the Moltbook tools, Lyle's only, #58). The loop narrows the offered
            # tools to what this speaker may use; no other tool ever sees it.
            actor=actor,
            # Named on every turn, apart from the situation block, which names them only on a
            # first message or after a gap of 15 minutes or more and is what the gate reads.
            speaker=actor.name,
            # The entity's notes, one line each, when Notes is on (Notes v2 section 3). Read fresh
            # every turn: a note Lyle approved between turns is listed on the next one. Just before
            # them, what this speaker has asked about replies (decision #71).
            notes_listing=notes_listing.for_turn(actor.user_id, actor.name),
            earlier_tools=earlier_tools.system_list(history),
            # The file attached to this message, apart from retrieval (U2): it never enters
            # `retrieved`, so the capture and the correction candidates below never see it.
            attached_records=attachments.chunks,
            # Beside the speaker line: that a file came with this message, and where it is.
            uploaded=attachments.uploaded,
            # On this turn's user message only, on every call of the turn (U2).
            image=attachments.image,
        )

    if not result.text.strip():
        # Visible rather than papered over: an empty answer is a real event
        # (usually a model that emitted only tool calls), and inventing text
        # here would be the system speaking in the entity's voice.
        logger.warning(
            "turn in conversation %s produced no text after %d iteration(s) "
            "(stop reason: %s)",
            conversation_id[:8],
            result.iterations,
            result.stop_reason,
        )

    # Before the save. Both users go through this identically — see the gate's
    # own docstring on why fabrication is not a permissions question.
    # The gate reasons over tool calls; B21's window-event markers are not calls.
    with call_timing.step("gate"):
        verdict = gate.check(result.text, loop.call_entries(result.trace), situation)
    if not verdict.clean:
        logger.warning(
            "integrity gate: turn in conversation %s recorded as %s (%d finding(s): %s)",
            conversation_id[:8],
            verdict.status.value,
            len(verdict.findings),
            # The error's type only: its text can quote the classifier's reply.
            ", ".join(f.rule for f in verdict.findings)
            or (verdict.semantic_error or "").split(":", 1)[0],
        )

    # Stored form: snippets dropped while search.store_snippets is off (decision #39).
    trace_json = json.dumps(loop.storable_trace(result.trace)) if result.trace else None
    try:
        assistant_message_id = _save_reply(
            conversation_id, actor.user_id, result.text, trace_json, user_message_id)
    except db.ConversationClosed:
        # The conversation closed while this turn was running (another process's
        # sweep, or the operator). The answer exists and the person is waiting for
        # it, so it is saved into a new conversation and the new id is reported —
        # the same contract the caller already handles for a conversation that was
        # closed before the turn began.
        #
        # The reply goes there ALONE. The question is already on record in the old
        # conversation, and chunked with it, and copying it would put a second
        # archive row under one utterance — a record of something that did not
        # happen. The cost is that the new conversation's first chunk is an answer
        # with no question in front of it, and that nothing links the two.
        closed_conversation_id = conversation_id
        try:
            conversation_id = db.start_conversation(actor.user_id)
        except Exception as exc:
            _log_unsaved_reply(closed_conversation_id, user_message_id, result.text, exc)
            raise
        is_new = True
        logger.warning(
            "conversation %s closed while a turn was running; the reply is saved "
            "in %s, on its own",
            closed_conversation_id[:8], conversation_id[:8],
        )
        assistant_message_id = _save_reply(
            conversation_id, actor.user_id, result.text, trace_json, user_message_id)

    # --- the answer is durable from here. Nothing below may fail the turn. ---

    with _after_durable("the integrity verdict", conversation_id):
        db.set_message_integrity_check(assistant_message_id, verdict.to_json())
    if verdict.advisory:
        # A record, never a verdict: this column cannot change whether the turn
        # was flagged. See docs/FABRICATION_GATE_DESIGN.md revision 7.
        with _after_durable("the integrity advisory", conversation_id):
            db.set_message_integrity_advisory(
                assistant_message_id, verdict.advisory_json())
            logger.info(
                "integrity gate: %d advisory note(s) on a turn the rules did not "
                "flag (conversation %s)",
                len(verdict.advisory), conversation_id[:8],
            )

    with _after_durable("the retrieval capture", conversation_id):
        # What retrieval put into the prompt the reply came from (decision #33). For review
        # only: nothing reads it at runtime.
        retrieval_capture.record(
            assistant_message_id, result.prompt.records if result.prompt else None,
            retrieved)

    with _after_durable("correction links", conversation_id), call_timing.step("corrections"):
        _record_corrections(actor, conversation_id, retrieved, content,
                            user_message_id, result.text, assistant_message_id,
                            answer_trace=loop.call_entries(result.trace),
                            defer=defer_corrections)

    if check_reply_requests and config.notes_enabled():
        with _after_durable("the reply request check", conversation_id):
            reply_requests.submit(reply_requests.Job(
                user_id=actor.user_id, speaker=actor.name, conversation_id=asked_in,
                user_message_id=user_message_id, message=content,
                before=next((m["content"] for m in reversed(history)
                             if m["role"] == "assistant"), ""),
                model=config.chat_model()))

    return TurnOutcome(
        conversation_id=conversation_id,
        user_message_id=user_message_id,
        assistant_message_id=assistant_message_id,
        content=result.text,
        trace=result.trace,
        iterations=result.iterations,
        stop_reason=result.stop_reason,
        new_conversation=is_new,
        integrity=verdict,
    )
