"""The agent loop: call the model, dispatch its tool calls, feed the results
back, repeat until an answer or the iteration limit. Task 2.2.

This module is the iterate-and-dispatch turn and nothing else. It makes no
database writes, resolves no conversation and authenticates nobody —
``program/engine/turn.py`` does that around it, and the HTTP shape lives in
``program/api/routes/chat.py``. Keeping the loop free of persistence is what
lets it be tested against a fake registry with no store at all.

The loop always ends in an answer
---------------------------------
Iteration ``L`` — ``agent.max_iterations`` — is sent with **no tools attached**.
The model cannot ask for another round because it is not offered one, so the
turn cannot terminate on an unanswered tool call. ``L`` therefore counts model
calls, and the number of tool rounds is ``L - 1``.

The alternative, stopping after ``L`` tool-bearing calls and returning whatever
text happened to accompany the last one, produces a turn that ends mid-thought
with no answer and no explanation. This costs one model call in the worst case
and is the difference between a bounded loop and a truncated one.

Two bounds, not one
-------------------
``L`` bounds model calls. ``agent.tool_budget_seconds`` bounds the wall clock
spent waiting on tools, **in aggregate across the whole turn** — because a
single iteration may emit several tool calls, so a per-tool timeout alone leaves
the turn unbounded. Each dispatch is given ``min(the tool's own timeout, what
remains of the budget)``; once the budget is spent, further calls are recorded
as ``SKIPPED`` and the model is told so rather than being left waiting.

Together those two make the maximum turn duration a finite number, which is
what ``conversations.in_flight_grace_minutes``' floor is derived from. Neither
bound is decoration: remove either and the floor stops being a bound.

The window is re-planned every iteration
----------------------------------------
Tool results are appended to the conversation and then the whole prompt is
re-assembled, so they are priced against the same token budget as everything
else and old history is evicted to make room for them. The obvious shortcut —
budget once, then append freely — spends the turn's slack silently and hands
the overflow to the model server, which drops the oldest content without
reporting it. That is the exact failure ``history.py`` exists to prevent, and it
would have been reintroduced here.

Degrade or abort
----------------
This module **degrades** on tool failure and **propagates** on model failure, on
the criterion ``prompt.py`` and ``retrieval.py`` already record: *abort when a
failure could corrupt something or when retrying is free; degrade when nothing
can be corrupted and a person is waiting.* A failed tool is information the
model can use and answer around, so it is fed back. An unreachable model leaves
nothing to answer with, so it raises and the route reports it honestly.

A reply is bounded in length, and a truncated one is never used
----------------------------------------------------------------
Every call carries ``num_predict = history.output_reserve_tokens`` — the space
``history.py`` already reserves for the reply — so the reservation the budget
makes is enforced rather than assumed. Before plan B8 nothing bounded a reply but
the 300 s client timeout, and in the soak one *"compose something brief"* turn
decoded 7,564+ tokens until that timeout cancelled it; the longest of 11,860
completed generations was 797.

A reply that stops at the cap (``done_reason == "length"``) raises
``OllamaOutputTruncated`` **before its content or tool calls are read**. Measured
against the live model: a truncated tool call is a well-formed call with its
argument cut off mid-phrase, indistinguishable by shape from a finished one, so
dispatching it would store a fragment as a finished piece or send a half prompt
to image generation. A truncated answer is not saved either — degenerate output
does not belong in the append-only archive or in retrieval. The turn fails the
way a timeout does: the user's message stays, unanswered, which is accurate.

A model failure after a tool round
----------------------------------
A failed model call raises (above), but from the second iteration on, tools have
already run: a piece saved, an image made, a draft queued. The exception carries the
trace so far as ``partial_trace``, so the caller can record those effects
(``turn._keep_partial_trace``). A bare ``requests.RequestException`` from the call is
raised as ``ollama.OllamaError`` carrying the same (review findings 3 and 25).

The trace
---------
``TurnResult.trace`` is a list of structured entries built from
``ToolResult.to_trace_entry()`` — a return value, not a log line, as
BUILD_PLAN requires, so task 3.1's fabrication gate can check a claim against
what actually happened by lookup rather than by reading prose. Every call the
model made appears in it: successful, failed, malformed, unknown, timed out and
skipped alike. A claim about a tool that failed is only checkable if the failure
was recorded.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

import requests

from program import config
from program.artifacts import kinds
from program.attribution import AttributionContext
from program.engine import ollama, prompt
from program.memory.retrieval import RetrievalResult
from program.settings.permissions import Actor
from program.tools import brave
from program.tools import registry as tools
from program.tools.registry import ToolRegistry, ToolResult

logger = logging.getLogger(__name__)


def _output_cap() -> int:
    """``num_predict`` for every agent call: the reply space the budget reserves.

    One source on purpose — a separate cap could drift from the reservation and
    either overflow the window or truncate replies the budget made room for.
    """
    cap = config.history_output_reserve_tokens()
    if cap <= 0:
        # The reserve may be 0 for budgeting; as a cap, 0 would make every
        # reply empty-and-truncated.
        raise config.ConfigError(
            f"history.output_reserve_tokens is {cap}; it caps every reply's "
            f"length (num_predict) and must be positive."
        )
    return cap


#: Public name for the same single source, for runs that are not turns (the reflection
#: journal) and must cap their one reply by the same reservation.
output_cap = _output_cap

#: Why the loop stopped. Recorded rather than inferred from the shape of the
#: result, because "the model chose to answer" and "the model ran out of
#: iterations and was made to answer" look identical from the text alone.
ANSWERED = "answered"
ITERATION_LIMIT = "iteration_limit"


@dataclass(frozen=True)
class TurnResult:
    """One completed turn: the answer, and an account of how it was reached."""

    text: str
    trace: list[dict[str, Any]] = field(default_factory=list)
    #: In-turn messages — the assistant's tool-call messages and the tool
    #: results that answered them. Not persisted as message rows: the schema's
    #: role is ``user`` or ``assistant``, and the record of what the tools did
    #: is the trace, stored on the assistant row's ``tool_trace``.
    messages: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0
    stop_reason: str = ANSWERED
    tool_seconds_used: float = 0.0
    tool_budget_seconds: float = 0.0
    overflowed: bool = False
    prompt: prompt.AssembledPrompt | None = None

    @property
    def called_tools(self) -> bool:
        return bool(call_entries(self.trace))

    @property
    def tool_budget_exhausted(self) -> bool:
        return self.tool_seconds_used >= self.tool_budget_seconds


def call_entries(trace: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The trace's tool-call entries, without B21's window-event markers.

    The trace holds two kinds of entry: one per tool call (it has ``"tool"``), and
    one per window event (it has ``"window_event"``), so that a turn that had to
    give something up says so in the record. Anything that reasons over **calls**
    (the gate, the call/result symmetry) takes this, never the raw trace.
    """
    return [entry for entry in trace if "window_event" not in entry]


def storable_trace(trace: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The trace as it is written to ``messages.tool_trace``.

    The same entries, with each value in its stored form (``registry.stored_form``): a
    ``web_search`` result keeps its titles and URLs and drops its snippets while
    ``search.store_snippets`` is off (decision #39). What the model and the gate saw in the
    turn is unchanged; only the record is shorter.
    """
    return [
        {**entry, "value": tools.stored_form(entry["value"])} if "value" in entry else dict(entry)
        for entry in trace
    ]


def _call_name(call: Mapping[str, Any]) -> str:
    """The tool name out of Ollama's tool-call shape.

    Returns ``""`` rather than raising when the shape is wrong: an empty name
    dispatches to ``UNKNOWN_TOOL``, which is fed back to the model, and that is
    a better outcome than a crashed turn over a malformed field.
    """
    function = call.get("function") or {}
    return str(function.get("name") or call.get("name") or "")


def _call_arguments(call: Mapping[str, Any]) -> Any:
    """The arguments out of Ollama's tool-call shape.

    Ollama returns these as an object, but has returned a JSON *string* in
    other versions and other models emit one. A string is parsed; anything that
    does not parse is passed through unchanged so dispatch reports
    ``INVALID_ARGUMENTS`` — which tells the model its call was malformed —
    rather than this function inventing empty arguments and letting a call run
    with defaults nobody asked for.
    """
    function = call.get("function") or {}
    arguments = function.get("arguments", call.get("arguments"))
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except ValueError:
            return arguments
    return arguments


def render_tool_result(result: ToolResult, max_chars: int | None = None) -> str:
    """The text of a tool result as the model sees it.

    Truncation is **stated in the text**, never silent: a model that cannot tell
    a complete result from a cut one will answer confidently from a fragment.
    The untruncated value stays in the trace, so what the tool actually returned
    is still available to task 3.1 even when the model only saw part of it.
    """
    limit = max_chars if max_chars is not None else config.agent_max_tool_result_chars()

    if result.ok:
        value = result.value
        if isinstance(value, str):
            body = value
        else:
            try:
                body = json.dumps(value, default=str)
            except (TypeError, ValueError):
                body = repr(value)
    else:
        body = f"[{result.outcome.value}] {result.error or 'no detail given'}"

    if len(body) > limit:
        omitted = len(body) - limit
        body = f"{body[:limit]}\n[truncated: {omitted} more characters]"
    return body


#: The source types of a file a person uploaded: a document, or an image's description.
_UPLOAD_SOURCE_TYPES = frozenset(
    kinds.kind(artifact_type).source_type for artifact_type in ("upload", "uploaded_image"))


_RESEARCH_SOURCE_TYPE = kinds.kind("research_note").source_type
_RESEARCH_RECORD = prompt.record_opening_pattern((_RESEARCH_SOURCE_TYPE,))
_UPLOAD_RECORD = prompt.record_opening_pattern(sorted(_UPLOAD_SOURCE_TYPES))


def research_notes_in_turn(retrieval: RetrievalResult | None) -> frozenset[str]:
    """``RETRIEVED_RESEARCH_NOTE`` when retrieval returned a research note's chunk, siblings
    included (decision #61 widened, research piece 5). Counted from what the turn was given, not
    from what fit in the prompt, as :func:`uploads_in_turn` counts."""
    if retrieval is not None and any(
            chunk.source_type == _RESEARCH_SOURCE_TYPE
            for item in retrieval.results for chunk in (item, *item.siblings)):
        return frozenset({tools.RETRIEVED_RESEARCH_NOTE})
    return frozenset()


def markers_in_result(entry: Mapping[str, Any]) -> frozenset[str]:
    """The markers a ``memory_search`` result brings into the turn, recognised by its records'
    opening lines (:func:`prompt.record_opening_pattern`), continuation pieces included:
    ``RETRIEVED_RESEARCH_NOTE`` for a research note (decision #61 widened, research piece 5) and
    ``RETRIEVED_UPLOAD`` for an uploaded file or an uploaded image's description (review finding
    4, the search half). Nothing for any other tool or a result that is not text."""
    value = entry.get("value")
    if entry.get("tool") != "memory_search" or not isinstance(value, str):
        return frozenset()
    found = set()
    if _RESEARCH_RECORD.search(value):
        found.add(tools.RETRIEVED_RESEARCH_NOTE)
    if _UPLOAD_RECORD.search(value):
        found.add(tools.RETRIEVED_UPLOAD)
    return frozenset(found)


def uploads_in_turn(retrieval: RetrievalResult | None, attached_records: Sequence[Any],
                    uploaded: Any, image: str | None) -> frozenset[str]:
    """The upload markers for this turn (review finding 4): ``ATTACHED_UPLOAD`` when a file came
    with the turn's message (its text, its image or its line), ``RETRIEVED_UPLOAD`` when retrieval
    returned a record from an uploaded file, siblings included. Counted from what the turn was
    given, not from what fit in the prompt, so a record a cap later dropped still counts."""
    found = set()
    if attached_records or uploaded is not None or image is not None:
        found.add(tools.ATTACHED_UPLOAD)
    if retrieval is not None and any(
            chunk.source_type in _UPLOAD_SOURCE_TYPES
            for item in retrieval.results for chunk in (item, *item.siblings)):
        found.add(tools.RETRIEVED_UPLOAD)
    return frozenset(found)


def _dispatch_call(
    registry: ToolRegistry,
    call: Mapping[str, Any],
    seconds_left: float,
    attribution: AttributionContext | None = None,
    actor: Actor | None = None,
    tools_this_turn: Iterable[str] = (),
) -> ToolResult:
    """One tool call, bounded by whatever is left of the turn's budget."""
    name = _call_name(call)
    arguments = _call_arguments(call)

    if seconds_left <= 0:
        return tools.skipped_result(
            name,
            arguments if isinstance(arguments, Mapping) else None,
            "the turn's tool budget was spent before this call could start",
        )

    tool = registry.get(name) if registry.has(name) else None
    limit = min(tool.resolved_timeout(), seconds_left) if tool else seconds_left
    return registry.dispatch(
        name, arguments, timeout_seconds=limit, attribution=attribution, actor=actor,
        tools_this_turn=tools_this_turn,
    )


def _with_image(assembled: prompt.AssembledPrompt, image: str | None) -> list[dict[str, Any]]:
    """The call's messages, with ``image`` on this turn's user message and nowhere else."""
    sent = assembled.to_messages()
    index = assembled.current_message_index
    if image is None or index is None:
        return sent
    position = index + 1  # after the system message
    sent[position] = {**sent[position], "images": [image]}
    return sent


def run_turn(
    messages: Sequence[Mapping[str, Any]],
    situation: str = "",
    retrieval: RetrievalResult | None = None,
    *,
    registry: ToolRegistry | None = None,
    max_iterations: int | None = None,
    tool_budget_seconds: float | None = None,
    model: str | None = None,
    options: dict[str, Any] | None = None,
    soul_text: str | None = None,
    attribution: AttributionContext | None = None,
    actor: Actor | None = None,
    speaker: str | None = None,
    earlier_tools: str = "",
    notes_listing: str = "",
    attached_records: Sequence[Any] = (),
    uploaded: prompt.UploadedLine | None = None,
    image: str | None = None,
) -> TurnResult:
    """Run one turn to a terminal answer.

    ``attribution`` says whose record a *writing* tool's output belongs to
    (Phase 4 P0). It is passed straight through to dispatch and reaches only the
    tools that declare they take it — no tool built before Phase 4 sees it, and
    nothing in this module reads it. It is **not** an authorization object: see
    ``program/attribution.py``.

    ``actor`` is the speaker, for authorization only (decision #60). The registry is narrowed to
    what this actor may use (``ToolRegistry.for_actor``) before any schema is sent, so a tool
    declaring a capability the speaker lacks is never offered, and ``None`` (no person present)
    is offered none of them. It reaches dispatch as its own keyword, never inside
    ``attribution``.

    ``speaker`` is the name of the person being answered, stated in the system prompt on every
    call (``prompt.speaker_line``). ``None`` for a turn with no person, which states nothing.

    ``earlier_tools`` is the system's list of tools earlier replies used
    (``earlier_tools.system_list``), placed after the notes listing on every call.

    ``notes_listing`` is the entity's notes, one line each (``notes_listing.system_listing``),
    placed after the speaker line on every call; ``""`` when Notes is off.

    ``attached_records`` are the chunks of a file attached to this turn's message (decision
    #47, U2), sent on every call of the turn under their own cap (``prompt.render_attached``).
    ``uploaded`` is the line saying a file came with this message (built by ``turn.py``).

    ``image`` is an attached image's downscaled copy, base64 (U2). It goes in the ``images``
    of **this turn's user message only**, on every call of the turn, after assembly; the
    history the next turn sends is built from stored rows, so it never carries it.

    ``messages`` is the conversation so far, **including the user message being
    answered** — which the caller has already persisted (task 2.2's obligation
    (b)), so an interrupted turn is distinguishable from a completed one.

    Raises whatever ``ollama`` raises. A turn with no model behind it has no
    honest degraded form, and the caller needs to know which failure it was.
    """
    registry = (registry if registry is not None else tools.default_registry()).for_actor(actor)
    limit = max_iterations if max_iterations is not None else config.agent_max_iterations()
    budget = (
        tool_budget_seconds
        if tool_budget_seconds is not None
        else config.agent_tool_budget_seconds()
    )

    cap = _output_cap()
    # A caller's explicit num_predict wins (diagnostics); otherwise the reserve.
    options = {"num_predict": cap, **(options or {})}

    extras: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    spent = 0.0
    assembled: prompt.AssembledPrompt | None = None

    current_turn_start = len(messages) - 1 if messages else None
    markers = (uploads_in_turn(retrieval, attached_records, uploaded, image)
               | research_notes_in_turn(retrieval))
    # One count of paid Brave searches per turn (decision #39; brave.turn_scope).
    with brave.turn_scope():
        for iteration in range(1, limit + 1):
            final_call = iteration == limit
            # No tools on the last call: see the module docstring. Also no tools
            # when none are registered — an empty `tools: []` is not the same
            # request as one without the field, and Phase 2 registers its tools one
            # task at a time.
            payload = registry.ollama_schema() if (not final_call and len(registry)) else None
            # B20: the schemas are priced in the window. B21: this turn's user message
            # is pinned, and anything given up to fit is recorded.
            assembled = prompt.assemble_turn(
                [*messages, *extras], situation, retrieval, soul_text=soul_text,
                current_turn_start=current_turn_start,
                tool_schema_chars=len(json.dumps(payload)) if payload else 0,
                speaker=speaker, earlier_tools=earlier_tools,
                notes_listing=notes_listing, attached_records=attached_records,
                uploaded=uploaded, with_image=image is not None,
            )
            events = list(assembled.window_events)
            if assembled.needs_final_call:
                # B21's last resort: the turn does not fit beside the tool schemas even
                # with everything else given up, so this call goes without tools.
                final_call, payload = True, None
                assembled = prompt.assemble_turn(
                    [*messages, *extras], situation, retrieval, soul_text=soul_text,
                    current_turn_start=current_turn_start, tool_schema_chars=0,
                    speaker=speaker, earlier_tools=earlier_tools,
                    notes_listing=notes_listing, attached_records=attached_records,
                    uploaded=uploaded, with_image=image is not None,
                )
                events.extend(assembled.window_events)
            for event in events:
                logger.warning("turn window, iteration %d: %s", iteration, event)
                trace.append({"iteration": iteration, **event})

            try:
                response = ollama.chat(
                    _with_image(assembled, image), model=model, options=options, tools=payload
                )
                if response.get("done_reason") == "length":
                    # Before content or tool_calls are read: see "A reply is bounded".
                    raise ollama.OllamaOutputTruncated(
                        f"The model's reply reached the {options['num_predict']}-token "
                        f"output cap without finishing (iteration {iteration}, "
                        f"eval_count {response.get('eval_count')}). Nothing from it was "
                        f"used or saved."
                    )
            except requests.RequestException as exc:
                # Review finding 25: a bare requests error is not one of ollama.py's own, and
                # escaped every handler as a 500. It is the same event as theirs.
                failed = ollama.OllamaError(f"The model call failed: {exc}")
                failed.partial_trace = list(trace)
                raise failed from exc
            except ollama.OllamaError as exc:
                # Review finding 3: tools from earlier iterations have already run. The
                # caller records what they did; see "A model failure after a tool round".
                exc.partial_trace = list(trace)
                raise
            message = response.get("message") or {}
            content = message.get("content") or ""
            calls = message.get("tool_calls") or []

            if not calls:
                return TurnResult(
                    text=content,
                    trace=trace,
                    messages=extras,
                    iterations=iteration,
                    stop_reason=ITERATION_LIMIT if final_call and iteration > 1 else ANSWERED,
                    tool_seconds_used=spent,
                    tool_budget_seconds=budget,
                    overflowed=assembled.overflowed,
                    prompt=assembled,
                )

            if final_call:
                # Tool calls with no tools offered. Recorded as skipped rather than
                # dropped: the model asked for something, nothing ran, and a trace
                # that omitted the request would make that unanswerable later.
                logger.warning(
                    "model emitted %d tool call(s) on the final tool-free "
                    "iteration; none were dispatched.",
                    len(calls),
                )
                for call in calls:
                    skipped = tools.skipped_result(
                        _call_name(call),
                        None,
                        "no tools were offered on the final iteration of the turn",
                    )
                    trace.append({"iteration": iteration, **skipped.to_trace_entry()})
                return TurnResult(
                    text=content,
                    trace=trace,
                    messages=extras,
                    iterations=iteration,
                    stop_reason=ITERATION_LIMIT,
                    tool_seconds_used=spent,
                    tool_budget_seconds=budget,
                    overflowed=assembled.overflowed,
                    prompt=assembled,
                )

            extras.append({"role": "assistant", "content": content, "tool_calls": calls})

            # Every tool named so far this turn, this message's calls included, so a read and a
            # post in one message count as read first whatever their order (P11 step 0); an
            # uploaded file's text in the turn, as a marker (review finding 4); and a research
            # note retrieved for the turn (#61 widened). An upload or a research note returned
            # by a memory_search is known only once it has run, so in one message it counts for
            # the calls after it.
            named = {str(e.get("tool")) for e in trace if e.get("tool")}
            named |= {_call_name(c) for c in calls}
            named |= markers
            for entry in trace:
                named |= markers_in_result(entry)
            for call in calls:
                result = _dispatch_call(
                    registry, call, budget - spent, attribution=attribution, actor=actor,
                    tools_this_turn=frozenset(named),
                )
                spent += result.duration_seconds
                trace.append({"iteration": iteration, **result.to_trace_entry()})
                named |= markers_in_result(trace[-1])
                extras.append(
                    {
                        "role": "tool",
                        "tool_name": result.tool_name,
                        "content": render_tool_result(
                            result,
                            registry.get(result.tool_name).resolved_max_result_chars()
                            if registry.has(result.tool_name) else None),
                    }
                )

    # Unreachable: the final iteration returns from inside the loop either way.
    raise AssertionError("agent loop ended without a terminal response")
