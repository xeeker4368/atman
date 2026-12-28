"""The chat endpoint. Task 2.2.

The HTTP shape around ``program/engine/turn.py``, which holds the substance —
the same split ``routes/auth.py`` has against ``program/auth.py``.

**This is the first authenticated route in the application.** ``require_actor``
turns the ``Authorization: Bearer`` header into an ``Actor`` built from a users
row, so the actor the turn records is proven rather than asserted. There is no
unauthenticated path to here and no ``Actor.operator()`` fallback: that sentinel
means *a human is at a shell on this machine*, which a request over the LAN is
not.

The idle sweep runs after the response, not during the turn
-----------------------------------------------------------
``idle.close_idle_conversations()`` is scheduled as a background task with the
active conversation excluded, so a sweep can never close the turn that
triggered it. Running it inline would put final chunking — an embedding call per
idle conversation — inside the user's wait, and would put an unbounded number of
them inside the in-flight-grace floor's arithmetic, since the floor has to cover
everything a turn can do. Deferring it keeps the floor derivable from the loop's
own limits.

The cost is that a sweep can now overlap the next turn's writes. That is the
write contention ``db.py``'s retry already handles and measures.

Except the speaker's own idle conversations, which close before the turn
-------------------------------------------------------------------------
Review finding 1 (2026-12-20): with only the after-response sweep, the first
message after a break retrieved before the previous conversation was closed, so
that conversation's open trailing group (the whole of a short one) was in no
chunk and could not be found. ``_sweep_own`` therefore closes and chunks **this
person's** idle conversations, never the one being continued, before the turn
starts. Limiting it to the speaker bounds the added wait to their own idle
conversations, normally one: one or two embedding calls. It runs before the
person's message is saved, so it is outside the in-flight grace window the
paragraph above protects. Other people's idle conversations still close after
the response, as before.

Mid-conversation chunking runs there too
----------------------------------------
``chunking.checkpoint_conversation()`` is scheduled the same way, for the active
conversation (merged-queue item 5, plan B1). Its docstring always said it was
*"called after a completed assistant turn"*, but nothing called it, so every turn
of an open conversation sat in no chunk until idle-close. With the token-budgeted
history window that meant a long session's early turns were in neither the
resent window nor retrieval. It runs after the response for the same reason the
sweep does: a sealed group costs an embedding call, and inside the turn it would
enter the in-flight-grace floor's arithmetic. A checkpoint racing a sweep or a
close of the same conversation is resolved by ``chunking``'s per-conversation
lock and the ``(conversation_id, chunk_index)`` unique index, as it already was
between the two existing entry points.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from pydantic import BaseModel, Field

from program.api import trace_view
from program.api.routes.auth import CurrentActor
from program.engine import correction_jobs, ollama, turn, turn_locks
from program.memory import chunking, idle
from program.settings.permissions import Actor
from program.tools import receipts

logger = logging.getLogger(__name__)

router = APIRouter()


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    #: Omit to start a new conversation. A conversation that has been closed
    #: cannot be continued; a new one is started and its id comes back with
    #: ``new_conversation`` set.
    conversation_id: str | None = None
    #: Uploads (``/api/upload``'s ``artifact_id``) that come with this message, each the
    #: sender's own (decision #47, U2). At most ``turn.MAX_ATTACHMENTS_PER_MESSAGE``: one file
    #: per message before go-live, which may be raised later.
    attachment_ids: list[str] = Field(
        default_factory=list, max_length=turn.MAX_ATTACHMENTS_PER_MESSAGE)


class ChatResponse(BaseModel):
    conversation_id: str
    message_id: str
    content: str
    iterations: int
    stop_reason: str
    new_conversation: bool
    #: The turn's tool-call trace, as stored, except that the entity's own writing is
    #: replaced by its length (``trace_view``, decision #10). The stored trace is unchanged.
    #: Returned rather than logged: the chat page's trace panel renders it.
    trace: list[dict] = Field(default_factory=list)
    #: What the person is shown about any side-effect tool this turn (O23, F50):
    #: mechanical facts from the trace and the artifacts rows, never the entity's
    #: words. Beside ``content``, never inside it. Empty means no such tool was called.
    receipts: list[dict] = Field(default_factory=list)


def _sweep(conversation_id: str) -> None:
    """Close idle conversations, after the response has gone out.

    Failures are logged, never raised: this runs after the turn the user was
    waiting for has already succeeded, and ``IdleCloseError`` here would only
    surface as an unhandled background exception. The conversations it failed
    to close stay open and are retried on the next sweep.

    It also drains **one** conversation from the recovery queue — a close whose
    final chunking failed. One per turn is deliberate: the drain embeds, so it is
    real work, and it belongs here rather than at startup, where a slow model
    would delay serving.

    **It never runs a note pass** (Notes v2, 2026-10-27). Ollama runs one chat at a
    time, so a pass here would occupy the model while later turns wait. Since finding
    9's fix (``ollama._ChatSlot``) the queue is in this process and a call's timeout
    starts when it is sent, so waiting no longer times out a gate call; but a turn's
    own call still waits for the call in flight, and a pass is many calls. Passes run
    from the server's own runner after a quiet spell (``quiet_notes``, decision #72), and
    from ``/kit/end``, the close script and ``scripts.note pass``; the last two refuse
    while a server holds the store (``docs/NOTES_V2_DESIGN.md`` sections 1 and 9).
    """
    try:
        result = idle.close_idle_conversations(
            exclude_conversation_id=conversation_id,
            # In-process, and a snapshot: a conversation whose turn lock is held
            # is left open. The conditional close inside the sweep is what covers
            # another process, so this is an improvement on top, not the guard.
            is_busy=turn_locks.held,
            # A conversation's last turn may still have correction calls running on the
            # worker; closing waits for them, bounded (CORRECTION_DESIGN C8).
            wait_pending=lambda cid: correction_jobs.wait_for(cid, before="closing it"),
        )
        if result.closed:
            logger.info(
                "post-turn sweep closed %d conversation(s), chunked %d",
                result.closed,
                result.chunked,
            )
    except Exception as exc:  # noqa: BLE001 - background, logged not raised
        logger.warning("post-turn idle sweep failed: %s", exc)

    try:
        drained = idle.drain_recovery_queue(limit=1)
        if drained.chunked:
            logger.info(
                "post-turn drain chunked %d conversation(s) from the recovery queue",
                drained.chunked,
            )
    except Exception as exc:  # noqa: BLE001 - background, logged not raised
        logger.warning("post-turn recovery-queue drain failed: %s", exc)


def _sweep_own(actor: Actor, conversation_id: str | None) -> None:
    """Close this person's idle conversations before the turn retrieves (review finding 1).

    ``conversation_id`` is the one the request continues, if any; it is never closed here
    (the turn resolves it next). Same guards as ``_sweep``: a conversation with a turn
    running is left open, and a close waits for its pending correction calls. Failures are
    logged, never raised: the turn still runs, and a conversation closed but not chunked
    waits in the recovery queue that ``_sweep`` drains.
    """
    try:
        result = idle.close_idle_conversations(
            exclude_conversation_id=conversation_id,
            is_busy=turn_locks.held,
            wait_pending=lambda cid: correction_jobs.wait_for(cid, before="closing it"),
            user_id=actor.user_id,
        )
        if result.closed:
            logger.info(
                "pre-turn sweep closed %d of the speaker's conversation(s), chunked %d",
                result.closed,
                result.chunked,
            )
    except Exception as exc:  # noqa: BLE001 - the turn must still run
        logger.warning("pre-turn idle sweep failed: %s", exc)


def _checkpoint(conversation_id: str) -> None:
    """Chunk whatever sealed during this turn, after the response has gone out.

    Logged, never raised, as ``_sweep`` is. A failure leaves nothing lost: the
    groups stay unsealed-in-the-store and the next checkpoint or the final chunking
    at idle-close writes them. ``ChunkIntegrityError`` is logged at ERROR rather
    than WARNING because it means the boundary rule disagrees with the store, which
    is a defect to investigate, not a transient.
    """
    try:
        result = chunking.checkpoint_conversation(conversation_id)
        if result.chunks_written:
            logger.info(
                "post-turn checkpoint wrote %d chunk(s) for %s",
                result.chunks_written,
                conversation_id[:8],
            )
    except chunking.ChunkIntegrityError as exc:
        logger.error("post-turn checkpoint found a chunk integrity error: %s", exc)
    except Exception as exc:  # noqa: BLE001 - background, logged not raised
        logger.warning("post-turn checkpoint failed: %s", exc)


@router.post("/api/chat", response_model=ChatResponse)
def chat(
    payload: ChatRequest,
    background: BackgroundTasks,
    actor: Actor = CurrentActor,
) -> ChatResponse:
    """One turn: the user's message in, the entity's answer out."""
    _sweep_own(actor, payload.conversation_id)
    try:
        outcome = turn.handle_user_message(
            actor, payload.message, payload.conversation_id,
            # The correction calls run after the response, on correction_jobs' worker
            # (CORRECTION_DESIGN C8, revised 2026-11-27). Only this route opts in.
            defer_corrections=True,
            # And, with Notes on, whether they asked how the system should reply (decision #71).
            check_reply_requests=True,
            attachment_ids=payload.attachment_ids,
        )
    except turn.AttachmentAccessError:
        # 404 whether the file is missing or someone else's: never confirm that it exists.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="attachment not found"
        ) from None
    except turn.TooManyAttachmentsError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from None
    except turn.ConversationAccessError:
        # 404 rather than 403: a 403 would confirm the conversation exists.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="conversation not found"
        ) from None
    except turn.TurnAlreadyRunning as exc:
        # 409, not a queue: a turn is bounded at roughly 35 minutes, so holding
        # the second request could take longer than answering it. Nothing was
        # written for this request, so a client retry is harmless.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from None
    except turn.MessageTooLongError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)
        ) from None
    except turn.EmptyMessageError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from None
    except ollama.OllamaError as exc:
        # The specific exception carries what to check — an unreachable host, a
        # model that is not pulled, a timeout. Reported rather than flattened
        # into "something went wrong", because the operator can act on it.
        logger.error("chat turn failed against the model: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from None

    background.add_task(_checkpoint, outcome.conversation_id)
    background.add_task(_sweep, outcome.conversation_id)

    return ChatResponse(
        conversation_id=outcome.conversation_id,
        message_id=outcome.assistant_message_id,
        content=outcome.content,
        iterations=outcome.iterations,
        stop_reason=outcome.stop_reason,
        new_conversation=outcome.new_conversation,
        trace=trace_view.for_response(outcome.trace),
        receipts=[r.to_dict() for r in receipts.for_trace(outcome.trace)],
    )
