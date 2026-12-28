"""Ollama HTTP client: chat completions and embeddings.

A thin wrapper over two endpoints. It does not decide what to say, what to
retrieve, or what to remember — it moves requests and responses, and it fails
loudly when it cannot.

**Failure is explicit, never silent and never indefinite.** Every request
carries a timeout, and every failure mode maps to a distinct exception:

* ``OllamaUnreachable``   — nothing is listening. Ollama is not running.
* ``OllamaTimeout``       — reachable but did not answer in time.
* ``OllamaModelNotFound`` — the model is not pulled on this machine.
* ``OllamaResponseError`` — answered, but not with what was asked for.
* ``OllamaOutputTruncated`` — answered, but stopped at the output cap. Raised by
  the agent loop rather than here: a classifier call hits its own small cap on
  purpose, so whether ``done_reason == "length"`` is a failure depends on the
  caller.

That granularity is the point. "Something went wrong talking to the model" is
not a useful thing for a caller to receive when the actual situation is "you
have not pulled this model" — and a caller that cannot distinguish a timeout
from an empty answer cannot report honestly to the user which one happened.

**``num_ctx`` is pinned, not left to the server's default.** See
``config/defaults.toml`` for the value and the task 1.2 changelog for the
measurements behind it.

**Embeddings are dimension-checked on every call.** A model swap that silently
changed the vector width would corrupt the store one row at a time, and the
first symptom would be bad retrieval months later rather than an error now.
"""

from __future__ import annotations

import itertools
import json
import logging
import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

import requests

from program import config
from program.engine import call_timing

logger = logging.getLogger(__name__)


class OllamaError(RuntimeError):
    """Base for every failure talking to Ollama."""


class OllamaUnreachable(OllamaError):
    """Nothing is listening at the configured host."""


class OllamaTimeout(OllamaError):
    """Reachable, but did not respond within the timeout."""


class OllamaModelNotFound(OllamaError):
    """The requested model is not available on this machine."""


class OllamaResponseError(OllamaError):
    """Responded, but the payload was not usable."""


class OllamaOutputTruncated(OllamaError):
    """The reply stopped because it reached ``num_predict``, not because it ended.

    Measured 2026-09-27 (plan B8): a truncated tool call comes back as a
    complete, valid ``tool_calls`` entry whose argument value is simply cut off
    — HTTP 200, parsed JSON, a required key present and possibly empty. The
    only thing distinguishing it from a finished call is ``done_reason``.
    """


class EmbeddingDimensionError(OllamaError):
    """An embedding came back the wrong width for the configured store."""


class _ChatSlot:
    """One chat call in flight per process; a waiting main call goes before a background one.

    Finding 9 (probe of 2026-12-20): the server runs one sequence per model, so a gate call
    sent during another conversation's main call queued **at Ollama**, where its 45 s timeout
    counted the queue; one rep in three timed out and the verdict became ``unavailable``. The
    queue is now here, in front of the request: the timeout starts when ``requests.post``
    sends, after the slot is taken, so waiting can never use it up.

    Two classes. A **main** call (the default: the turn's own calls, image description,
    anything not marked) waits for the call in flight and for main calls that queued before
    it, never for background work. A **background** call (inside :func:`background`: the
    gate, corrections, the note pass, the journal) goes only when no main call is waiting.
    Each class is first come, first served. The cost: a background call can be delayed for
    as long as main calls keep coming, and is then late rather than lost.

    Released in ``finally`` on every path (an error, a timeout, an interruption while waiting,
    a stream closed early), and a thread already holding the slot is not made to wait on
    itself. In-process only: another process's calls still queue at Ollama.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._owner: int | None = None
        self._depth = 0
        self._tickets = itertools.count()
        self._waiting: dict[bool, deque[int]] = {False: deque(), True: deque()}

    def _may_go(self, ticket: int, is_background: bool) -> bool:
        if self._owner is not None or self._waiting[is_background][0] != ticket:
            return False
        return not (is_background and self._waiting[False])

    @contextmanager
    def held(self, is_background: bool) -> Iterator[None]:
        me = threading.get_ident()
        with self._cond:
            if self._owner == me:
                self._depth += 1
            else:
                ticket = next(self._tickets)
                queue = self._waiting[is_background]
                queue.append(ticket)
                try:
                    while not self._may_go(ticket, is_background):
                        self._cond.wait()
                finally:
                    queue.remove(ticket)
                    self._cond.notify_all()  # if this waiter gave up, the next may go
                self._owner, self._depth = me, 1
        try:
            yield
        finally:
            with self._cond:
                self._depth -= 1
                if self._depth == 0:
                    self._owner = None
                self._cond.notify_all()

    def state(self) -> dict[str, Any]:
        """For tests: who holds the slot and how many wait in each class."""
        with self._cond:
            return {"held": self._owner is not None, "main_waiting": len(self._waiting[False]),
                    "background_waiting": len(self._waiting[True])}


_slot = _ChatSlot()
_background: ContextVar[bool] = ContextVar("ollama_background", default=False)


@contextmanager
def background() -> Iterator[None]:
    """Mark the chat calls made inside as background: they yield to any waiting main call."""
    token = _background.set(True)
    try:
        yield
    finally:
        _background.reset(token)


#: (B) What counts as a prompt Ollama may have cut. Ollama drops the oldest messages, or keeps
#: the first few tokens and the last half of the window, and still answers 200 (probe of
#: 2026-12-20, "Context overflow"); the only trace the program gets is ``prompt_eval_count``.
NEAR_WINDOW_FRACTION = 0.95
BELOW_ESTIMATE_FRACTION = 0.10
#: Ollama's own truncation leaves ``prompt_eval_count`` at exactly half the window plus this
#: (measured at ``num_ctx`` 32,768: 16,387). It catches dense text, whose estimate can sit
#: below the truncated count, which neither condition above sees (V5 decision 2).
TRUNCATION_SIGNATURE_EXTRA = 3


def _estimated_prompt_tokens(messages: list[dict[str, Any]],
                             tools: list[dict[str, Any]] | None) -> int:
    from program.engine import history  # imports only config; kept local all the same

    total = sum(history.estimate_message_tokens(m) for m in messages)
    if tools:
        total += history.estimate_tokens(json.dumps(tools))
    return total


def _check_prompt_size(model: str, opts: dict[str, Any], messages: list[dict[str, Any]],
                       tools: list[dict[str, Any]] | None, data: Any) -> None:
    """Log one WARNING, counts only, when a reply's prompt count suggests Ollama cut the prompt.

    Never raises and never changes the call: a check that could fail a turn would be worse
    than the silence it reports. Nothing is truncated, retried or resent here.
    """
    try:
        counted = data.get("prompt_eval_count") if isinstance(data, dict) else None
        if not isinstance(counted, int) or counted <= 0:
            return
        num_ctx = opts.get("num_ctx")
        estimated = _estimated_prompt_tokens(messages, tools)
        reasons = []
        if isinstance(num_ctx, int) and num_ctx > 0 and counted >= NEAR_WINDOW_FRACTION * num_ctx:
            reasons.append(f"at least {NEAR_WINDOW_FRACTION:.0%} of num_ctx")
        if estimated > 0 and counted < (1 - BELOW_ESTIMATE_FRACTION) * estimated:
            reasons.append(f"more than {BELOW_ESTIMATE_FRACTION:.0%} below the estimate")
        if (isinstance(num_ctx, int) and num_ctx > 0
                and counted == num_ctx // 2 + TRUNCATION_SIGNATURE_EXTRA):
            reasons.append("exactly Ollama's truncation signature (num_ctx // 2 + 3)")
        if reasons:
            logger.warning(
                "chat prompt may have been cut by Ollama (%s): prompt_eval_count=%d "
                "num_ctx=%s estimated=%d messages=%d model=%s",
                " and ".join(reasons), counted, num_ctx, estimated, len(messages), model)
    except Exception:  # noqa: BLE001 - a diagnostic must never fail the call it watches
        logger.debug("prompt size check failed", exc_info=True)


def _url(path: str) -> str:
    return f"{config.ollama_host().rstrip('/')}{path}"


def _split_options(overrides: dict[str, Any] | None) -> tuple[dict[str, Any], bool]:
    """Return (options, think).

    Ollama takes ``think`` at the top level of the payload, not inside
    ``options``. Sending it in the wrong place is silently ignored rather than
    rejected, which is the kind of mistake that survives for months.
    """
    options = dict(config.model_options())
    if overrides:
        options.update(overrides)
    think = bool(options.pop("think", False))
    options.pop("timeout_seconds", None)
    return options, think


def _keep_alive(payload: dict[str, Any]) -> None:
    """Add ``keep_alive`` to a chat payload for the chat model, when it is configured.

    ``ollama.chat_keep_alive`` absent or empty sends nothing, which leaves Ollama's own
    default in force (5 minutes). It applies only when the call is for the chat model, so a
    classifier pinned to a different model is left alone, and embeddings never carry it.
    """
    keep_alive = config.chat_keep_alive()
    if keep_alive is not None and payload["model"] == config.chat_model():
        payload["keep_alive"] = keep_alive


def _post(path: str, payload: dict[str, Any], *, timeout: int, stream: bool = False):
    try:
        response = requests.post(_url(path), json=payload, timeout=timeout, stream=stream)
    except requests.exceptions.ConnectTimeout as exc:
        raise OllamaTimeout(
            f"Ollama did not accept a connection at {config.ollama_host()} "
            f"within {timeout}s."
        ) from exc
    except requests.exceptions.ReadTimeout as exc:
        raise OllamaTimeout(
            f"Ollama accepted the request but did not respond within {timeout}s. "
            f"A cold model load can exceed this; raise ollama.timeout_seconds if "
            f"that is expected."
        ) from exc
    except requests.exceptions.ConnectionError as exc:
        raise OllamaUnreachable(
            f"Cannot reach Ollama at {config.ollama_host()}. Is it running? "
            f"Check with `ollama ps`."
        ) from exc
    except requests.exceptions.RequestException as exc:
        # Any other requests failure (a broken chunked body, too many redirects, a bad URL) is
        # the same event for every caller: the call failed. Before this it escaped as a bare
        # RequestException, which callers that catch OllamaError did not (finding 25 follow-up).
        raise OllamaError(f"The call to Ollama at {path} failed: {exc}") from exc

    if response.status_code == 404:
        # Ollama returns 404 both for an unknown route and an unpulled model;
        # the body distinguishes them.
        body = response.text.lower()
        if "model" in body:
            raise OllamaModelNotFound(
                f"Ollama does not have this model: {payload.get('model')!r}. "
                f"Pull it with `ollama pull {payload.get('model')}`."
            )
        raise OllamaResponseError(f"Ollama returned 404 for {path}: {response.text[:200]}")

    if response.status_code >= 400:
        raise OllamaResponseError(
            f"Ollama returned HTTP {response.status_code} for {path}: "
            f"{response.text[:300]}"
        )

    return response


def chat(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    options: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """One non-streaming chat completion.

    Returns the parsed response dict, which carries ``message`` plus Ollama's
    own counters, ``prompt_eval_count`` and ``eval_count``. **Nothing in
    ``program/`` decides anything on ``prompt_eval_count``**; it is only compared with the
    window and the estimate, to log a WARNING (``_check_prompt_size``). The history window's token
    estimate is a fixed characters-per-token ratio (``history.py``) and is not calibrated
    against these counters at run time. Within ``program/``, ``eval_count`` is read
    only to word the error for a truncated reply (``loop.py``, ``journal.py``). Inside a
    chat turn the counters and durations are logged per call (``call_timing.py``); note
    there that ``prompt_eval_count`` counts the whole prompt even when the cache held most
    of it, so ``prompt_eval_duration`` is the measure of work done.
    """
    model = model or config.chat_model()
    opts, think = _split_options(options)
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": think,
        "options": opts,
    }
    if tools:
        payload["tools"] = tools
    _keep_alive(payload)

    # The timeout starts at the send, inside the slot: waiting for the slot never uses it up.
    with _slot.held(_background.get()):
        response = _post(
            "/api/chat",
            payload,
            timeout=timeout if timeout is not None else config.ollama_timeout_seconds(),
        )

    try:
        data = response.json()
    except ValueError as exc:
        raise OllamaResponseError(
            f"Ollama returned a non-JSON body: {response.text[:200]}"
        ) from exc

    call_timing.record("chat", model, data)
    _check_prompt_size(model, opts, messages, tools, data)
    if "message" not in data:
        raise OllamaResponseError(
            f"Ollama response had no 'message' field. Keys: {sorted(data)}"
        )
    return data


def chat_text(messages: list[dict[str, Any]], **kwargs: Any) -> str:
    """``chat`` reduced to the assistant's text. Convenience for simple callers."""
    return chat(messages, **kwargs).get("message", {}).get("content", "")


def chat_stream(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    options: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
    timeout: int | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream a chat completion, yielding each decoded chunk.

    The agent loop in task 2.2 consumes this. Malformed lines raise rather than
    being skipped: a dropped chunk is missing output the caller would never know
    it was missing.
    """
    model = model or config.chat_model()
    opts, think = _split_options(options)
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "think": think,
        "options": opts,
    }
    if tools:
        payload["tools"] = tools
    _keep_alive(payload)

    # The slot is held until the stream ends or the generator is closed: the model is busy
    # for all of it.
    with _slot.held(_background.get()):
        response = _post(
            "/api/chat",
            payload,
            timeout=timeout if timeout is not None else config.ollama_timeout_seconds(),
            stream=True,
        )

        try:
            for line in response.iter_lines():
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except ValueError as exc:
                    raise OllamaResponseError(
                        f"Ollama streamed an undecodable line: {line[:200]!r}"
                    ) from exc
                if isinstance(chunk, dict) and chunk.get("done"):
                    _check_prompt_size(model, opts, messages, tools, chunk)
                yield chunk
        except requests.exceptions.ReadTimeout as exc:
            raise OllamaTimeout("Ollama stopped sending mid-stream.") from exc
        finally:
            response.close()


def embed(text: str, *, model: str | None = None, timeout: int | None = None) -> list[float]:
    """Embed one string, checking the width of what comes back.

    Does **not** truncate over-length input. The embedding model rejects input
    past its context with an HTTP error, and Ollama's own ``truncate`` flag does
    not reliably prevent that — so sizing the input is the application's job, and
    silently shortening it here would hide the fact that a chunk was too big.
    The splitter that enforces the budget is task 1.3.
    """
    model = model or config.embed_model()
    response = _post(
        "/api/embed",
        {"model": model, "input": text},
        timeout=timeout if timeout is not None else config.ollama_timeout_seconds(),
    )

    try:
        data = response.json()
    except ValueError as exc:
        raise OllamaResponseError(
            f"Ollama returned a non-JSON body for /api/embed: {response.text[:200]}"
        ) from exc
    call_timing.record("embed", model, data)

    embeddings = data.get("embeddings")
    if not embeddings or not isinstance(embeddings, list):
        raise OllamaResponseError(
            f"Ollama returned no embeddings. Keys: {sorted(data)}"
        )

    vector = embeddings[0]
    expected = config.expected_embedding_dimension()
    if len(vector) != expected:
        raise EmbeddingDimensionError(
            f"Embedding model {model!r} returned {len(vector)} dimensions, "
            f"expected {expected}. The vector store cannot hold both widths — "
            f"either the model changed or embedding.expected_dimension is wrong."
        )
    return vector


def is_available() -> bool:
    """Whether Ollama answers at all. For health reporting, not for control flow.

    Callers that need a model call should just make it and handle the exception:
    checking first and then calling leaves a window where the answer changes,
    and turns one round trip into two. The one exception is the quiet-time runner
    (``quiet_notes``), where a failed call is not free: it uses up one of a pass's attempts.
    """
    try:
        requests.get(_url("/api/version"), timeout=5).raise_for_status()
        return True
    except requests.exceptions.RequestException:
        return False


def loaded_models() -> list[dict[str, Any]]:
    """What Ollama currently holds in memory — the API behind ``ollama ps``."""
    try:
        response = requests.get(_url("/api/ps"), timeout=10)
        response.raise_for_status()
    except requests.exceptions.ConnectionError as exc:
        raise OllamaUnreachable(
            f"Cannot reach Ollama at {config.ollama_host()}."
        ) from exc
    except requests.exceptions.Timeout as exc:
        raise OllamaTimeout("Ollama did not respond to /api/ps.") from exc
    return response.json().get("models", [])
