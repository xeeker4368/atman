"""Tool registry and dispatch. Task 2.1.

The registry and the dispatch call. **Not** the agent loop that drives them —
that is task 2.2, which calls into here.

Data, not scattered conditionals
--------------------------------
A tool is a frozen :class:`Tool` record in a module-level tuple, looked up
through one function that raises on an unknown name. This is the same shape
``program/settings/permissions.py`` uses for capabilities and
``program/settings/store.py`` uses for settings keys, and it is the shape
``config.py``'s ``_ENV_MAP`` gives its reason: *"named explicitly rather than
derived, so the full set of overrides is greppable from one place."*

**The list of tools lives in** ``program/tools/catalog.py``, not here. A tool
module imports :class:`Tool` from this module to declare itself, so this module
importing tool modules would be a cycle — and a bottom-of-file import only hides
that until something imports a tool module first. ``catalog.py`` holds the
contents, this module holds the mechanism, and ``default_registry()`` reaches for
the catalogue at call time.

Central registration, not self-registration
-------------------------------------------
Tools are listed explicitly in ``catalog.TOOLS`` rather than registering
themselves via an import-time decorator.

The tradeoff is real. Self-registration keeps a tool's declaration next to its
implementation and means adding one touches a single file. But it makes the
live tool set depend on **which modules happened to be imported** — a tool
silently missing because nothing imported its module is a failure with no error
message, and the full set stops being greppable from one place. For a registry
whose contents determine what the entity can *do*, and which the fabrication
gate later reasons over, "what is registered" must be answerable by reading one
tuple rather than by tracing imports.

The cost is that adding a tool touches two files. That is the intended cost.

The dispatch contract
---------------------
``dispatch()`` **always returns a** :class:`ToolResult` **and never raises** for
the three failure modes task 2.2 has to handle, because all three are things the
agent loop must report back to the model rather than crash on:

===================  ==================================================
``ToolOutcome``      Meaning
===================  ==================================================
``OK``               the tool ran and returned
``UNKNOWN_TOOL``     the model named a tool that does not exist
``INVALID_ARGUMENTS`` the call was malformed before the tool ever ran
``TOOL_ERROR``       the tool ran and raised
===================  ==================================================

The distinction task 2.2 needs is between ``INVALID_ARGUMENTS`` — the *call* was
wrong, the model may usefully retry with different arguments — and
``TOOL_ERROR`` — the call was well-formed and the *execution* failed, where
retrying the same call will likely fail the same way. Collapsing those into one
"it didn't work" would leave the loop unable to tell a hallucinated argument
from an unreachable network.

Programmer errors still raise: registering a duplicate name, or an invalid tool
definition, is a bug in this repo rather than a model mistake, and it fails
loudly at construction.

``except Exception``, deliberately not ``BaseException``
--------------------------------------------------------
A raising tool is caught and converted to ``TOOL_ERROR``. ``KeyboardInterrupt``,
``SystemExit`` and the test suite's ``StoreIsolationViolation`` — which derives
from ``BaseException`` precisely so that ``except Exception`` cannot swallow it —
propagate untouched.

Per-tool timeouts, enforced
---------------------------
Task 2.1 left this field out deliberately, on the grounds that *"an unenforced
timeout field would read as protection that exists."* Task 2.2 adds it **with**
enforcement: every :class:`Tool` carries a ``timeout_seconds``, and the handler
runs in a daemon thread that :meth:`dispatch` waits on for exactly that long.

**What the timeout bounds is how long the turn waits, not how long the tool
runs.** Python has no safe way to kill a running thread, so a handler that
overruns keeps going in the background until it returns on its own; the daemon
flag keeps it from holding up interpreter exit. Subprocess isolation would make
the kill real, and is not worth its cost for tools that need in-process access
to the database and the vector store.

That is why a timeout is its own outcome rather than a flavour of
``TOOL_ERROR``. ``TIMEOUT`` means *the handler was entered and its outcome is
unknown* — a ``web_fetch`` that timed out may well have fetched, and a posting
tool may well have posted. ``ToolResult.ran`` is therefore **True** for a
timeout: something happened that a later claim could legitimately refer to, and
task 3.1 must be able to see that it cannot be checked.

``SKIPPED`` is the opposite state and is produced by the agent loop rather than
here: the turn's aggregate tool budget was spent, so the call was never started.
It exists so that every tool message fed back to the model has a matching trace
entry — a tool result with no trace entry is exactly the asymmetry task 3.1
cannot reason over.

Feeding the fabrication gate
----------------------------
BUILD_PLAN requires the turn's tool-call trace to be *"a first-class return
value the fabrication gate reasons over structurally — not debug/log output"*.
:meth:`ToolResult.to_trace_entry` is that value's per-call unit. Every dispatch
gets a ``call_id``, which is what makes task 3.1's structural check — *"invalid
IDs, no matching tool_result in trace"* — a lookup rather than a guess.
"""

from __future__ import annotations

import contextvars
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterable, Mapping

from program import config
from program.attribution import AttributionContext
from program.settings import permissions
from program.settings.permissions import Actor

logger = logging.getLogger(__name__)

#: Tool names as the model will emit them. Matches the function-name shape
#: Ollama and the OpenAI-style schema accept.
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")

#: The keyword an attribution-taking handler receives. Reserved: a tool may not
#: declare it in ``parameters``, so it can never be model-settable.
ATTRIBUTION_ARGUMENT = "attribution"

#: The keyword a capability-declaring handler receives: the speaker's ``Actor`` (decision #60). Its
#: own keyword, never inside ``AttributionContext``, so a tool that only READS (the Moltbook read
#: tools) does not take attribution and stays out of :func:`side_effect_tools`. Reserved: a tool may
#: not declare it in ``parameters``.
ACTOR_ARGUMENT = "actor"

#: The keyword a tool declaring ``refused_after_untrusted`` receives: the names of the tools that
#: have already been dispatched this turn, in this turn's earlier calls and in the same model
#: message (P11 step 0, decisions #59 and #61). Reserved, like the two above.
TOOLS_THIS_TURN_ARGUMENT = "tools_this_turn"

#: Not tool names (a tool's name has no space). The loop adds these to ``tools_this_turn`` when an
#: uploaded file's text is in the turn's model input: attached to the turn's message, or a record
#: from one retrieved for it (review finding 4). A tool declaring ``refused_after_untrusted``
#: counts either as untrusted text read this turn (P11 step 0).
ATTACHED_UPLOAD = "attached upload"
RETRIEVED_UPLOAD = "retrieved upload"
UPLOAD_MARKERS = frozenset({ATTACHED_UPLOAD, RETRIEVED_UPLOAD})

#: Also not a tool name. The loop adds it when the turn's model input holds a research note:
#: retrieved for the turn, or returned by an earlier ``memory_search`` this turn (decision #61
#: widened, research piece 5, ``docs/RESEARCH_DESIGN.md`` R4). A note is what web pages said, so a
#: tool declaring ``refused_after_untrusted`` counts it as text from outside the household.
RETRIEVED_RESEARCH_NOTE = "retrieved research note"
RESEARCH_MARKERS = frozenset({RETRIEVED_RESEARCH_NOTE})

_RESERVED_ARGUMENTS = (ATTRIBUTION_ARGUMENT, ACTOR_ARGUMENT, TOOLS_THIS_TURN_ARGUMENT)

# MODEL-FACING TEXT (Moltbook build, piece 1). Awaiting Lyle's approval; listed in
# ~/anam-measurements/reports/moltbook-model-text-2026-12-18.md.
#: The result of a call to a tool the speaker may not use (decision #58). Fixed, and the same for
#: every such tool, so it says nothing about why or about whom.
REFUSED_TEXT = "This tool is not available in this conversation."

#: JSON Schema primitives this validator understands. Deliberately small — see
#: ``_validate_arguments``.
_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}


class ToolError(RuntimeError):
    """A problem with the registry itself. Not a tool failing at runtime."""


class UnknownToolError(KeyError):
    """A tool name that is not registered was looked up directly."""


class DuplicateToolError(ToolError):
    """Two tools were registered under one name."""


#: The kinds of record a side-effect call can report (N8, option A). One table, owned here so the
#: registry can refuse an unknown kind at construction; ``receipts.READERS`` must name the same
#: set (a test pins it), so a kind cannot be reportable and unreadable.
RECORD_KINDS = ("artifact", "note_proposal", "moltbook_draft")


@dataclass(frozen=True)
class Record:
    """One record a call wrote: its ``kind`` and its ``id`` in that kind's own table.

    The trace carries ``{"kind", "id"}`` and nothing else. What the record *says* (its status,
    its type, its time) is read from its row when a receipt is built, never from the trace."""

    kind: str
    id: str

    def __post_init__(self) -> None:
        if self.kind not in RECORD_KINDS:
            raise ToolError(f"unknown record kind {self.kind!r}; known: {', '.join(RECORD_KINDS)}")
        if not isinstance(self.id, str) or not self.id:
            raise ToolError("a record needs a non-empty id")

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "id": self.id}


@dataclass(frozen=True)
class ToolOutput:
    """A handler's result when it also wrote records (O23 receipts, F50; N8).

    ``text`` is what the model sees, stored in ``ToolResult.value`` exactly as a
    plain string return is. ``artifact_ids`` names the artifact rows **this call** wrote
    (kept so the three existing handlers are unchanged); ``records`` names any other kind.
    Both reach the trace as ONE key, ``records``, which is what a receipt reads.

    A handler that writes nothing keeps returning a plain string. Only a tool
    declaring ``takes_attribution`` may report records; see :func:`side_effect_tools`.
    """

    text: str
    artifact_ids: tuple[str, ...] = ()
    records: tuple[Record, ...] = ()

    @property
    def all_records(self) -> tuple[Record, ...]:
        return tuple(Record("artifact", i) for i in self.artifact_ids) + tuple(self.records)


class StoredText(str):
    """A result the model sees in full but whose STORED form is shorter (decision #39).

    It is the string the model reads, so everything in the turn (the loop, the gate, the
    receipts) handles it as that string. ``stored`` is what ``loop.storable_trace`` puts in
    ``messages.tool_trace`` instead. Used by ``web_search`` when ``search.store_snippets`` is
    off: the stored trace keeps each result's title and URL and drops its snippet.
    """

    stored: str

    def __new__(cls, text: str, stored: str) -> "StoredText":
        obj = super().__new__(cls, text)
        obj.stored = stored
        return obj


def stored_form(value: Any) -> Any:
    """The form of a trace value that is written to the store."""
    return value.stored if isinstance(value, StoredText) else value


class ArtifactWriteError(Exception):
    """A write failed **after** one or more artifact rows were committed.

    The only way ids reach the trace on the failure path, because a handler that
    raises has no return value to carry them. Without it, a ``TOOL_ERROR`` whose
    row exists (measured 2026-09-30: indexing failed, row and file kept) would
    read as "nothing was saved", which is false. The message is what the model is
    told, so it must say what was kept.
    """

    def __init__(self, message: str, artifact_ids: Iterable[str]) -> None:
        super().__init__(message)
        self.artifact_ids = tuple(artifact_ids)


@dataclass(frozen=True)
class Tool:
    """One callable the entity can invoke.

    ``parameters`` is a JSON Schema *object* schema — the same structure Ollama
    expects inside a function definition — carried as data rather than derived
    from the handler's signature. Deriving it from Python annotations would make
    the schema the model sees an accident of the implementation; declaring it
    means the contract is the thing that was written down.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]
    #: Whether this tool's handler is passed an ``AttributionContext`` alongside
    #: the model's arguments (Phase 4 P0). Declared rather than inferred from the
    #: handler's signature, for the same reason ``parameters`` is declared: the
    #: contract should be the thing that was written down.
    #:
    #: **It is never part of ``parameters``**, and ``__post_init__`` refuses a
    #: tool that puts it there. If the model could set it, the model could
    #: attribute a write to the other household member — so the value arrives
    #: from the caller and the model is not asked.
    takes_attribution: bool = False
    #: Whether this tool returns **text written outside the household** (a web page, a post by
    #: another agent): untrusted input that could carry an instruction. Declared, never inferred.
    #: A note pass over a conversation in which such a tool ran flags its proposals to the reviewer
    #: (N7, Notes v2); the flag is derived from this, so a new external tool is covered the moment
    #: it declares it.
    untrusted_output: bool = False
    #: The **exact sentence this search-like tool returns when it matched nothing**, or ``None``
    #: when it has no fixed one. Declared, never inferred, and the same constant the tool itself
    #: returns (so rewording the sentence moves everything that reads it). The correction pool
    #: uses it to tell that an entity message reported an empty search (CO17): see
    #: :func:`empty_result_tools` and ``corrections.reports_nothing_found``. A tool that appends a
    #: note to its empty result (a degraded retrieval leg, an unresponsive engine) is matched by
    #: prefix, so the declaration is the sentence alone.
    empty_result: str | None = None
    #: Whether this capability exists right now (decision #12's first axis). A
    #: **call-time predicate**, not a boolean, so the answer comes from config when
    #: the registry is built rather than from whatever it was at import. ``None``
    #: means unconditional, which is every tool built before Phase 4.
    #:
    #: A disabled tool is omitted from ``default_registry()`` entirely — the model is
    #: never shown a schema for something it cannot use. Offering it and refusing the
    #: call would burn a turn on the discovery.
    enabled: Callable[[], bool] | None = None
    #: The capability (``permissions.CAPABILITIES``) a speaker needs to use this tool, or ``None``
    #: for every speaker. A tool declaring one is **not offered** to a speaker without it
    #: (:meth:`ToolRegistry.for_actor`), is **refused at dispatch** when the actor is missing or
    #: lacks it, and receives the actor as ``ACTOR_ARGUMENT`` so its handler checks again
    #: (decision #58, P10). Fails closed at each layer.
    capability: str | None = None
    #: Whether this tool is refused, by its own handler, in a turn in which a tool declaring
    #: ``untrusted_output`` already ran (P11 step 0; #59, #61). Such a handler receives
    #: ``TOOLS_THIS_TURN_ARGUMENT``; when that keyword is missing it must refuse (fail closed).
    refused_after_untrusted: bool = False
    #: The **opening of the only result that means this tool's effect took place** (a post that
    #: was sent), or ``None`` for a tool whose every ``ok`` result means it did. Declared, never
    #: inferred, and the same constant the tool returns. Any other ``ok`` result is a result that
    #: did NOT take effect (a draft queued, a refusal, a failure, no answer): the gate does not let
    #: such a call clear an ACTION claim, flags a completion claim over it
    #: (``completed_over_pending``) and tells the classifier so (``docs/MOLTBOOK_POST_DESIGN.md``
    #: P6). See :func:`completed_result_tools`.
    completed_result: str | None = None
    #: The **opening of a result that kept something here without the effect taking place** (a
    #: Moltbook draft saved for Lyle), or ``None``. Such a call does not clear a claim that the
    #: effect took place, but it does clear a claim to have saved something: see
    #: :func:`kept_something` (Lyle's ruling, 2026-12-18, Job K).
    stored_result: str | None = None
    #: How long a turn will wait for this handler. ``None`` means *use
    #: ``tools.default_timeout_seconds``* — it does **not** mean "no limit".
    #: There is deliberately no way to declare an unbounded tool: an unbounded
    #: handler makes the turn unbounded, and the idle-close floor is derived
    #: from a bounded turn.
    timeout_seconds: float | None = None
    #: The most characters of this tool's result the model is sent, or ``None`` for
    #: ``agent.max_tool_result_chars``. Never "no limit", as with ``timeout_seconds``.
    max_result_chars: int | None = None

    def __post_init__(self) -> None:
        if self.max_result_chars is not None and self.max_result_chars < 1:
            raise ToolError(
                f"tool {self.name!r} has max_result_chars={self.max_result_chars!r}. It must be "
                f"at least 1, or None to take agent.max_tool_result_chars."
            )
        if self.empty_result is not None and not (
                isinstance(self.empty_result, str) and self.empty_result.strip()):
            # An empty sentence would match EVERY result by prefix and exclude every message.
            raise ToolError(
                f"tool {self.name!r} declares an empty `empty_result`. It must be the exact, "
                f"non-empty sentence the tool returns when nothing matched, or None."
            )
        declared = set(self.parameters.get("properties") or {})
        reserved = declared & {ACTOR_ARGUMENT, TOOLS_THIS_TURN_ARGUMENT}
        if reserved:
            raise ToolError(
                f"tool {self.name!r} declares {', '.join(sorted(reserved))} in its parameters. "
                f"These reach the handler from the caller, never from the model."
            )
        if self.capability is not None:
            permissions.capability(self.capability)  # raises on an unregistered name
        if self.takes_attribution and ATTRIBUTION_ARGUMENT in (
            self.parameters.get("properties") or {}
        ):
            raise ToolError(
                f"tool {self.name!r} declares {ATTRIBUTION_ARGUMENT!r} in its "
                f"parameters. Attribution comes from the caller, never from the "
                f"model — a model that could set it could attribute a write to "
                f"the other household member."
            )
        if not _NAME.match(self.name):
            raise ToolError(
                f"tool name {self.name!r} must be lowercase alphanumeric with "
                f"underscores, starting with a letter — it is emitted by the "
                f"model as a function name."
            )
        if not self.description.strip():
            raise ToolError(
                f"tool {self.name!r} has no description. The description is how "
                f"the model decides whether to call it; an empty one makes the "
                f"tool undiscoverable rather than merely undocumented."
            )
        if self.parameters.get("type") != "object":
            raise ToolError(
                f"tool {self.name!r} parameters must be a JSON Schema object "
                f"schema (\"type\": \"object\"), got {self.parameters.get('type')!r}."
            )
        if not callable(self.handler):
            raise ToolError(f"tool {self.name!r} handler is not callable.")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ToolError(
                f"tool {self.name!r} has timeout_seconds="
                f"{self.timeout_seconds!r}. It must be positive, or None to "
                f"take tools.default_timeout_seconds."
            )

    @property
    def properties(self) -> dict[str, Any]:
        return self.parameters.get("properties", {}) or {}

    @property
    def required(self) -> tuple[str, ...]:
        return tuple(self.parameters.get("required", ()) or ())

    def resolved_timeout(self) -> float:
        """This tool's timeout, falling back to the configured default."""
        if self.timeout_seconds is not None:
            return float(self.timeout_seconds)
        return config.tool_default_timeout_seconds()

    def resolved_max_result_chars(self) -> int:
        """This tool's result limit, falling back to the configured default."""
        if self.max_result_chars is not None:
            return self.max_result_chars
        return config.agent_max_tool_result_chars()

    def to_ollama_schema(self) -> dict[str, Any]:
        """This tool in the shape ``ollama.chat(tools=...)`` accepts."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolOutcome(str, Enum):
    """What happened. See the module docstring for why these are distinct."""

    OK = "ok"
    UNKNOWN_TOOL = "unknown_tool"
    INVALID_ARGUMENTS = "invalid_arguments"
    TOOL_ERROR = "tool_error"
    #: Entered, then abandoned. Whether it finished is unknown; side effects
    #: are possible. See the module docstring.
    TIMEOUT = "timeout"
    #: Never started — the turn's aggregate tool budget was spent. Produced by
    #: the agent loop, not by dispatch.
    SKIPPED = "skipped"
    #: Never started — the speaker may not use this tool (``Tool.capability``, decision #58).
    #: The handler was not entered, so nothing happened that a claim could refer to.
    REFUSED = "refused"


@dataclass(frozen=True)
class ToolResult:
    """The outcome of one dispatch, and the trace's per-call unit."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    outcome: ToolOutcome
    value: Any = None
    error: str | None = None
    duration_seconds: float = 0.0
    #: The bound that was in force for this call, in seconds. Recorded so the
    #: trace answers "how long was it given" as well as "how long did it take".
    timeout_seconds: float | None = None
    #: Records this call wrote (O23 receipts; N8). Empty for every tool that
    #: writes nothing, and on a timeout, where the handler's result was lost and
    #: whether it wrote anything is unknown.
    records: tuple[Record, ...] = ()

    @property
    def artifact_ids(self) -> tuple[str, ...]:
        return tuple(r.id for r in self.records if r.kind == "artifact")

    @property
    def ok(self) -> bool:
        return self.outcome is ToolOutcome.OK

    @property
    def ran(self) -> bool:
        """Whether the handler was actually entered.

        False for ``UNKNOWN_TOOL``, ``INVALID_ARGUMENTS`` and ``SKIPPED`` —
        nothing executed, so nothing happened that a later claim could
        legitimately refer to.

        **True for ``TIMEOUT``.** The handler was entered and may have completed
        after the wait was abandoned, so its side effects are unknown rather
        than absent. Task 3.1 needs that distinction: "this did not happen" and
        "whether this happened cannot be determined" are different claims.
        """
        return self.outcome in (
            ToolOutcome.OK,
            ToolOutcome.TOOL_ERROR,
            ToolOutcome.TIMEOUT,
        )

    def to_trace_entry(self) -> dict[str, Any]:
        """Structured record for the turn's tool-call trace.

        Consumed by task 3.1's fabrication gate, which checks a claimed result
        against what actually happened. It is a return value, not a log line.
        """
        return {
            "call_id": self.call_id,
            "tool": self.tool_name,
            "arguments": self.arguments,
            "outcome": self.outcome.value,
            "ran": self.ran,
            "value": self.value,
            "error": self.error,
            "duration_seconds": round(self.duration_seconds, 6),
            "timeout_seconds": self.timeout_seconds,
            # On every entry, empty when nothing was written, so a reader never has
            # to interpret an absent key. A stored trace with ``artifact_ids`` and no
            # ``records`` predates N8 and reads as artifact records; one with neither
            # predates O23. ``receipts.records_of`` is the one place that knows both.
            "records": [r.to_dict() for r in self.records],
        }


def _validate_arguments(tool: Tool, arguments: Mapping[str, Any]) -> str | None:
    """Return an error message, or None when the arguments are acceptable.

    **Deliberately a small subset of JSON Schema**: required-key presence,
    unexpected keys, and top-level primitive types. It is not a JSON Schema
    implementation and does not pretend to be — no ``$ref``, no nested object
    validation, no ``enum``, no numeric bounds.

    That is enough to make the ``INVALID_ARGUMENTS`` / ``TOOL_ERROR``
    distinction real, which is the contract task 2.2 depends on. Going further
    means either a large hand-rolled validator or an external dependency, and
    neither is justified before a single real tool exists to show which
    constructs are actually used. A tool needing stricter checks validates
    inside its own handler and raises, which surfaces as ``TOOL_ERROR``.
    """
    missing = [key for key in tool.required if key not in arguments]
    if missing:
        return (
            f"missing required argument(s): {', '.join(sorted(missing))}. "
            f"Expected: {', '.join(sorted(tool.properties)) or '(none)'}"
        )

    unexpected = [key for key in arguments if key not in tool.properties]
    if unexpected:
        return (
            f"unexpected argument(s): {', '.join(sorted(unexpected))}. "
            f"Accepted: {', '.join(sorted(tool.properties)) or '(none)'}"
        )

    for key, value in arguments.items():
        declared = tool.properties.get(key, {}).get("type")
        if declared is None:
            continue
        expected = _JSON_TYPES.get(declared)
        if expected is None:
            continue
        # bool is a subclass of int in Python; the schema types are distinct.
        if declared in ("integer", "number") and isinstance(value, bool):
            return f"argument {key!r} must be {declared}, got boolean"
        if not isinstance(value, expected):
            return (
                f"argument {key!r} must be {declared}, got "
                f"{type(value).__name__}"
            )
    return None


def _run_in_thread(
    tool: Tool, kwargs: dict[str, Any], timeout: float
) -> tuple[Any, BaseException | None, bool]:
    """Run ``tool.handler`` and wait at most ``timeout`` seconds for it.

    Returns ``(value, exception, timed_out)``. The thread is a daemon, so a
    handler that never returns cannot keep the interpreter alive at exit.

    ``BaseException`` is captured rather than only ``Exception`` because the
    calling thread must re-raise it to preserve dispatch's contract: a
    ``KeyboardInterrupt``, ``SystemExit`` or the suite's
    ``StoreIsolationViolation`` raised inside the worker would otherwise vanish
    with the thread and read here as a timeout.
    """
    box: dict[str, Any] = {}

    def target() -> None:
        try:
            box["value"] = tool.handler(**kwargs)
        except BaseException as exc:  # noqa: BLE001 - re-raised or converted below
            box["exception"] = exc

    # The caller's context goes with the handler, so a per-turn ContextVar (the Brave
    # fallback's per-turn count, decision #39) is the turn's own inside the thread too.
    context = contextvars.copy_context()
    thread = threading.Thread(
        target=context.run, args=(target,), name=f"tool-{tool.name}", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return None, None, True
    return box.get("value"), box.get("exception"), False


def skipped_result(
    name: str, arguments: Mapping[str, Any] | None, reason: str
) -> ToolResult:
    """A call the caller refused to start, as a first-class trace entry.

    The agent loop uses this when the turn's aggregate tool budget is spent.
    It is a real :class:`ToolResult` rather than a bare message so that every
    tool result fed back to the model has a matching entry in the trace.
    """
    return ToolResult(
        call_id=uuid.uuid4().hex,
        tool_name=name,
        arguments=dict(arguments or {}),
        outcome=ToolOutcome.SKIPPED,
        error=reason,
    )


class ToolRegistry:
    """A set of tools, looked up by name.

    Instantiable rather than a module-level dict so a test can build its own
    registry without mutating global state — the same reason
    ``program/memory/vectors.py`` resolves its store per path instead of binding
    one at import.
    """

    def __init__(self, tools: Iterable[Tool] = ()) -> None:
        self._tools: dict[str, Tool] = {}
        #: Tools this registry knows but does not offer, because the speaker it was built for
        #: lacks their capability (:meth:`for_actor`). A call to one is refused with
        #: ``REFUSED_TEXT``, never reported as an unknown tool, so the record says what happened.
        self._withheld: dict[str, Tool] = {}
        for tool in tools:
            self.register(tool)

    def for_actor(self, actor: Actor | None) -> "ToolRegistry":
        """A copy offering only the tools ``actor`` may use (decision #58, P10).

        A tool declaring a capability the actor lacks, or any capability when ``actor`` is
        ``None`` (no person present), is **withheld**: its schema is never sent, and a call to it
        anyway is refused at dispatch. Tools with no capability are unchanged."""
        copy = ToolRegistry()
        copy._withheld = dict(self._withheld)
        for tool in self:
            if tool.capability is None or (actor is not None and actor.can(tool.capability)):
                copy.register(tool)
            else:
                copy._withheld[tool.name] = tool
        return copy

    def register(self, tool: Tool) -> Tool:
        """Add a tool. Raises on a duplicate name — that is a repo bug."""
        if tool.name in self._tools:
            raise DuplicateToolError(
                f"a tool named {tool.name!r} is already registered. Names are "
                f"how the model addresses a tool, so two would make dispatch "
                f"ambiguous and silently pick one."
            )
        self._tools[tool.name] = tool
        return tool

    def get(self, name: str) -> Tool:
        """Look up a tool. Raises for an unknown name.

        Note ``dispatch()`` does **not** go through this — a model naming a
        tool that does not exist is an expected runtime event, not an error,
        and comes back as ``UNKNOWN_TOOL``.
        """
        try:
            return self._tools[name]
        except KeyError:
            raise UnknownToolError(
                f"no tool named {name!r}. Registered: "
                f"{', '.join(sorted(self._tools)) or '(none)'}"
            ) from None

    def has(self, name: str) -> bool:
        return name in self._tools

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._tools))

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self):
        return iter(self._tools.values())

    def ollama_schema(self) -> list[dict[str, Any]]:
        """Every tool in the shape ``ollama.chat(tools=...)`` accepts."""
        return [tool.to_ollama_schema() for tool in self]

    def dispatch(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        timeout_seconds: float | None = None,
        attribution: AttributionContext | None = None,
        actor: Actor | None = None,
        tools_this_turn: Iterable[str] | None = None,
    ) -> ToolResult:
        """Invoke a tool by name. Always returns; never raises for the
        model-facing failure modes. See the module docstring for the contract.

        ``actor`` is the speaker (decision #60). It reaches **only** a tool declaring a
        ``capability``, as ``ACTOR_ARGUMENT``, and such a tool is **refused here**, before its
        handler runs, when ``actor`` is ``None`` or lacks the capability: a ``REFUSED`` result
        with ``REFUSED_TEXT``. ``tools_this_turn`` reaches only a tool declaring
        ``refused_after_untrusted``; ``None`` is passed on as ``None`` and the handler refuses.

        ``attribution`` is passed on **only** to a tool that declares
        ``takes_attribution``, and only ever as a handler keyword — it never joins
        the model's arguments, never appears in the trace, and never reaches a
        tool that did not ask for it. So the three Phase 2 tools are dispatched
        exactly as they were before it existed.

        ``timeout_seconds`` overrides the tool's own declared timeout for this
        one call. The agent loop passes the turn's *remaining* tool budget, so
        a tool declaring 30 seconds gets 8 when 8 are left — the aggregate
        bound the idle-close floor is derived from holds regardless of how many
        calls the model makes.
        """
        call_id = uuid.uuid4().hex

        # Shape-check before coercing. `dict(some_list)` raises, and a raise
        # here would break the never-raises contract for exactly the case the
        # contract exists to cover — a model emitting the wrong JSON shape.
        if arguments is not None and not isinstance(arguments, Mapping):
            return ToolResult(
                call_id=call_id,
                tool_name=name,
                arguments={},
                outcome=ToolOutcome.INVALID_ARGUMENTS,
                error=(
                    f"arguments must be an object, got "
                    f"{type(arguments).__name__}"
                ),
            )

        supplied: dict[str, Any] = dict(arguments) if arguments else {}

        withheld = self._withheld.get(name)
        tool = self._tools.get(name)
        if withheld is not None or (tool is not None and tool.capability is not None and (
                actor is None or not actor.can(tool.capability))):
            return ToolResult(
                call_id=call_id,
                tool_name=name,
                arguments=supplied,
                outcome=ToolOutcome.REFUSED,
                error=REFUSED_TEXT,
            )
        if tool is None:
            return ToolResult(
                call_id=call_id,
                tool_name=name,
                arguments=supplied,
                outcome=ToolOutcome.UNKNOWN_TOOL,
                error=(
                    f"no tool named {name!r}. Available: "
                    f"{', '.join(self.names) or '(none)'}"
                ),
            )

        problem = _validate_arguments(tool, supplied)
        if problem is not None:
            return ToolResult(
                call_id=call_id,
                tool_name=name,
                arguments=supplied,
                outcome=ToolOutcome.INVALID_ARGUMENTS,
                error=problem,
            )

        # Attribution is kept OUT of `supplied` on purpose. `supplied` is what
        # `_validate_arguments` checks (it rejects unexpected keys), what reaches
        # `ToolResult.arguments`, and therefore what reaches the tool trace the
        # fabrication gate reasons over. Mixing it in would change the recorded
        # shape of every call for a value the model never sent.
        call_kwargs = dict(supplied)
        if tool.takes_attribution:
            if attribution is None:
                raise ToolError(
                    f"tool {name!r} takes attribution and none was supplied. "
                    f"This is a wiring bug, not a model error: the caller knows "
                    f"whose record the write belongs to and the model does not, "
                    f"so there is no honest value to substitute here."
                )
            call_kwargs[ATTRIBUTION_ARGUMENT] = attribution
        if tool.capability is not None:
            call_kwargs[ACTOR_ARGUMENT] = actor
        if tool.refused_after_untrusted:
            call_kwargs[TOOLS_THIS_TURN_ARGUMENT] = (
                None if tools_this_turn is None else frozenset(tools_this_turn))

        limit = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else tool.resolved_timeout()
        )
        if limit <= 0:
            return skipped_result(
                name,
                supplied,
                f"no time remained in the turn's tool budget (limit {limit}s)",
            )

        started = time.monotonic()
        value, exc, timed_out = _run_in_thread(tool, call_kwargs, limit)
        elapsed = time.monotonic() - started

        if timed_out:
            logger.warning(
                "tool %s exceeded its %.1fs timeout; the turn stopped waiting. "
                "The handler is still running and may still complete.",
                name,
                limit,
            )
            return ToolResult(
                call_id=call_id,
                tool_name=name,
                arguments=supplied,
                outcome=ToolOutcome.TIMEOUT,
                error=(
                    f"timed out after {limit:g}s; the call was abandoned and "
                    f"whether it completed is unknown"
                ),
                duration_seconds=elapsed,
                timeout_seconds=limit,
            )

        if exc is not None:
            if not isinstance(exc, Exception):
                # KeyboardInterrupt, SystemExit, StoreIsolationViolation.
                raise exc
            logger.warning("tool %s raised: %s: %s", name, type(exc).__name__, exc)
            # A failure after a row was committed still names the row, so a
            # TOOL_ERROR is never read as "nothing was saved" when something was.
            written = (tuple(Record("artifact", i) for i in exc.artifact_ids)
                       if isinstance(exc, ArtifactWriteError) else ())
            _check_reported_ids(tool, written)
            return ToolResult(
                call_id=call_id,
                tool_name=name,
                arguments=supplied,
                outcome=ToolOutcome.TOOL_ERROR,
                error=f"{type(exc).__name__}: {exc}",
                duration_seconds=elapsed,
                timeout_seconds=limit,
                records=written,
            )

        written = ()
        if isinstance(value, ToolOutput):
            written = value.all_records
            value = value.text
        _check_reported_ids(tool, written)
        return ToolResult(
            call_id=call_id,
            tool_name=name,
            arguments=supplied,
            outcome=ToolOutcome.OK,
            value=value,
            duration_seconds=elapsed,
            timeout_seconds=limit,
            records=written,
        )


def _check_reported_ids(tool: Tool, records: tuple[Record, ...]) -> None:
    """Only a tool that writes records may say it wrote one.

    "Which tools write" is defined once, by ``takes_attribution`` (see
    :func:`side_effect_tools`). A tool reporting records without declaring it would
    make receipts and the gate disagree about what a side effect is, so it
    raises as the wiring bug it is, the same class as a duplicate registration.
    """
    if records and not tool.takes_attribution:
        raise ToolError(
            f"tool {tool.name!r} reported records but does not declare "
            f"takes_attribution. Only a tool that writes a record may report one."
        )


def empty_result_tools() -> dict[str, str]:
    """``{tool name: the sentence it returns when nothing matched}``, from the full catalogue.

    Derived from ``Tool.empty_result`` rather than a copy of the sentences, the way
    :func:`untrusted_tools` derives from ``Tool.untrusted_output``: the catalogue, not the enabled
    registry, because a stored trace can name a tool that has since been disabled."""
    from program.tools import catalog

    return {tool.name: tool.empty_result for tool in catalog.TOOLS if tool.empty_result}


def completed_result_tools() -> dict[str, str]:
    """``{tool name: the opening of its one took-effect result}``, from the full catalogue."""
    from program.tools import catalog

    return {tool.name: tool.completed_result for tool in catalog.TOOLS if tool.completed_result}


def took_effect(entry: Mapping[str, Any]) -> bool:
    """Whether a trace entry's call **took effect**: it ran, and, for a tool declaring
    ``completed_result``, its result opens with that sentence. A timeout of such a tool is not
    known to have taken effect, so it counts as having run, as for every other tool."""
    if not entry.get("ran"):
        return False
    opening = completed_result_tools().get(str(entry.get("tool")))
    if opening is None or entry.get("outcome") == "timeout":
        return True
    return str(entry.get("value") or "").startswith(opening)


def kept_something(entry: Mapping[str, Any]) -> bool:
    """Whether a call **made or stored something here**: it took effect, or, for a tool declaring
    ``stored_result``, its result opens with that sentence (a draft saved for review). This is
    the ACTION rule's question ("did it save something?"); :func:`took_effect` is the posted
    question."""
    if took_effect(entry):
        return True
    from program.tools import catalog

    opening = {t.name: t.stored_result for t in catalog.TOOLS if t.stored_result}.get(
        str(entry.get("tool")))
    return opening is not None and str(entry.get("value") or "").startswith(opening)


def untrusted_tools() -> tuple[str, ...]:
    """Names of tools returning text written outside the household, from the full catalogue.

    Derived from ``Tool.untrusted_output`` rather than a second list, the way
    :func:`side_effect_tools` derives from ``takes_attribution``."""
    from program.tools import catalog

    return tuple(sorted(tool.name for tool in catalog.TOOLS if tool.untrusted_output))


def side_effect_tools() -> tuple[str, ...]:
    """Tools whose call *makes or stores something*. Revision 9, moved here for O23.

    Derived from ``Tool.takes_attribution`` rather than from a second list, and
    that is a deliberate coupling with a stated reason. A tool declares
    ``takes_attribution`` precisely because it writes a record that has to be
    attributed to somebody, so "needs attribution" and "has a side effect" are
    the same set, and keeping one source of truth is worth more here than a
    dedicated flag that could drift out of step with it.

    **Read from the full catalogue, not the enabled registry**, because a receipt
    is also built from a *stored* trace, which may name a tool that has since
    been disabled. For the gate this is behaviour-identical: a disabled tool is
    not registered, so it can never appear in a live trace as having run.

    Lives here rather than in the gate so receipts never import the gate: the two
    are independent by design (F50).

    **What would break it:** a future tool that takes attribution without writing
    anything, or one that writes without needing attribution. Either would make
    this predicate wrong, and neither exists today.
    """
    from program.tools.catalog import TOOLS

    return tuple(sorted(tool.name for tool in TOOLS if tool.takes_attribution))


_default: ToolRegistry | None = None


def default_registry() -> ToolRegistry:
    """The registry built from ``catalog.TOOLS``, constructed once.

    The import is deferred into the function body rather than placed at module
    scope, because every tool module imports :class:`Tool` from here: importing
    the catalogue at the top would be a cycle, and importing it at the bottom
    would be one whenever a tool module is imported first. By the time this runs,
    this module is fully initialised and the direction is unambiguous.
    """
    global _default
    if _default is None:
        from program.tools.catalog import TOOLS

        # A disabled capability is not registered at all, so its schema never
        # reaches the model. The predicate is evaluated here, once, which is why
        # flipping a flag needs `reset_default_registry()` — recorded in
        # config/defaults.toml beside the flag.
        _default = ToolRegistry(
            [tool for tool in TOOLS if tool.enabled is None or tool.enabled()]
        )
    return _default


def reset_default_registry() -> None:
    """Drop the cached default registry. For tests."""
    global _default
    _default = None


def dispatch(
    name: str,
    arguments: Mapping[str, Any] | None = None,
    timeout_seconds: float | None = None,
    attribution: AttributionContext | None = None,
    actor: Actor | None = None,
    tools_this_turn: Iterable[str] | None = None,
) -> ToolResult:
    """Dispatch against the default registry."""
    return default_registry().dispatch(
        name, arguments, timeout_seconds, attribution=attribution, actor=actor,
        tools_this_turn=tools_this_turn,
    )


def require_capability(actor: Actor | None, capability: str) -> None:
    """The handler-side check (P10's second refusal): raises ``PermissionDenied`` unless
    ``actor`` holds ``capability``. ``None`` (no person present) is refused, never let through."""
    if actor is None:
        raise permissions.PermissionDenied(
            f"no speaker was given, and {capability} needs one. Nothing was done.")
    permissions.require(actor, capability)
