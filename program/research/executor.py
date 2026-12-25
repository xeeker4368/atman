"""The research executor: ``run(topic, bounds, origin)`` and ``store(result)``. Research piece 2.

Design of record: ``docs/RESEARCH_DESIGN.md`` R1, R2, R4, R5, R6, R13 b; the plan and its
decisions, reviewed 2026-12-21. Tier 3: it reads the web.

**A fixed pipeline in code, not the agent loop** (R2). The model never holds a tool, and no model
call passes ``tools=``:

1. **plan** (model): the topic only, so no web text can choose a query (S1, S2);
2. **search** (no model): at most ``max_queries`` queries through :func:`web_search.find`, the
   function chat's ``web_search`` renders, so the fallback rule is the one rule (decisions #38,
   #39). Inside ``brave.turn_scope()``: the run takes Brave's per-turn cap on purpose. A result
   whose URL cannot be fetched (:func:`_fetchable`) is dropped before the model sees the list;
3. **select** (model): the topic and the numbered results. **Only a number naming a listed
   result is fetched**, so a URL written inside a snippet can never be;
4. **fetch** (no model): at most ``max_fetches`` pages through ``web_fetch.fetch`` (its SSRF
   guard and time budget unchanged). A PDF's text is read with ``extract.extract_pdf``, uploads'
   own extractor, under research's own download cap (``Bounds.pdf_bytes``); chat's ``web_fetch``
   still only describes a PDF;
5. **write** (model): soul.md and operational.md through ``prompt.build_system_prompt`` with the
   S10 and S6 block; the pages framed (S4, S5). Pages are dropped, last first, until the prompt
   fits the window; the drop is recorded;
6. **check** (model): ``gate.check_identity``, flag-only, as the journal does (J8);
7. **claim check** (model, one call per citation): ``claims.check``, a warning for Lyle only
   (R18, decision #65). It changes nothing in the note or the verdict, and no error or interrupt
   in it loses the note.

**Search and fetch are dispatched** through a module-private ``ToolRegistry`` that is never
offered to a model, so dispatch's thread timeout and its never-raises contract hold (R2).

**What it does not do** (R13 b): print, take the store lock, check a flag, or index. Those belong
to the caller. **What it stores**: a ``research_runs`` row for every run, from before the first
external call (``begin``) to its one outcome (``finish``). Never page text, never a snippet, never
the note's text: the note is stored only by :func:`store`, in its ``artifacts`` row.

**When the gate cannot judge** (decision 10, the journal's way): ``check_identity`` never raises
for a classifier failure. It returns a verdict whose status is ``unavailable``. The note is still
written and stored unchanged; ``artifacts.integrity_check`` holds that verdict's JSON (unchecked,
never clean); the run record's ``check`` says ``unavailable`` with the error's type name only.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from program import config
from program.artifacts import extract, research_note
from program.engine import history, loop, ollama, prompt
from program.integrity import gate
from program.memory import db, research_candidates, research_runs
from program.research import claims, texts
from program.settings import permissions
from program.tools import brave, web_fetch, web_search
from program.tools.registry import Tool, ToolOutcome, ToolRegistry

logger = logging.getLogger(__name__)

#: The prompt texts' revision, stored in the run record as the journal stores its own.
#: v2: S6's wording of 2026-12-24.
PROMPT_REVISION = "research-v2"

#: A plan line longer than this is not a search query; it is dropped and counted.
QUERY_MAX_CHARS = 200

_RUN_ID = re.compile(r"[0-9a-f]{32}")
_LIST_MARKER = re.compile(r"^(?:[-*•]+|\d+[.)])\s*")


# --- What a caller passes ----------------------------------------------------------------------

@dataclass(frozen=True)
class Bounds:
    """The run's bounds (R2). Every default is a PLACEHOLDER until piece 11 measures it.

    The write budget is ``history.plan_budget``; Brave's cap is ``search.brave_max_per_turn``
    through ``brave.turn_scope()`` (decision 9). Neither is a field.
    """

    max_queries: int = 3
    max_fetches: int = 4
    #: plan, select, write, check: the pipeline makes exactly four, with no retries. The claim
    #: check's calls are counted apart, in its own entry.
    max_model_calls: int = 4
    wall_clock_seconds: float = 900.0
    #: Text per page handed to the write call (R2 ``PAGE_CHARS``), passed to
    #: ``web_fetch.render_page(limit=...)``. Research's own bound, not chat's: ``web_fetch``'s
    #: cap exists to fit a chat tool result and would show only a page's opening. Four pages at
    #: this size fit ``num_ctx`` and ``ollama.timeout_seconds`` (the arithmetic is in
    #: ``changelog/2026-12-21-research-page-limit.md``); a page past it carries
    #: ``render_page``'s own truncation line.
    page_chars: int = 15_000
    #: The largest PDF downloaded, the ceiling an upload has (``ingestion.max_upload_bytes``). A
    #: PDF's index is at its end, so one cut short gives no text: past this it is recorded as
    #: ``too_large``, never read in part. Other pages keep ``web_fetch.max_download_bytes``.
    pdf_bytes: int = 10_000_000
    #: The claim check's own time, started when it starts, after the note is written. It is not
    #: part of ``wall_clock_seconds``.
    claim_check_seconds: float = 300.0

    def __post_init__(self) -> None:
        if self.max_queries < 1 or self.max_fetches < 1:
            raise ValueError("a run needs at least one query and one fetch")
        if self.max_model_calls < 4:
            raise ValueError("the pipeline makes four model calls (plan, select, write, check)")
        if self.wall_clock_seconds <= 0:
            raise ValueError("a run needs a positive wall clock")
        if self.page_chars < 1:
            raise ValueError("a run needs a positive page limit")
        if self.pdf_bytes < 1:
            raise ValueError("a run needs a positive PDF size limit")
        if self.claim_check_seconds <= 0:
            raise ValueError("a run needs a positive claim check time")

    def to_dict(self) -> dict[str, Any]:
        return {"max_queries": self.max_queries, "max_fetches": self.max_fetches,
                "max_model_calls": self.max_model_calls,
                "wall_clock_seconds": self.wall_clock_seconds,
                "page_chars": self.page_chars, "pdf_bytes": self.pdf_bytes,
                "claim_check_seconds": self.claim_check_seconds,
                "max_brave_calls": config.brave_max_per_turn()}


@dataclass(frozen=True)
class Origin:
    """Who or what asked (R13 b): ``operator`` for a typed topic, ``queue_item`` for an approved
    item of the queue (:func:`queue_item` builds it). ``scheduler`` is not accepted yet."""

    kind: str
    started_by: str
    #: ``queue_item`` only: the item, and the approval this run uses.
    candidate_id: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    #: Who proposed the topic, for the note's header (S11, S12). ``None`` for a topic of Lyle's.
    #: Not recorded: the item's row has it.
    proposal: research_note.Proposal | None = None

    def to_json(self) -> dict[str, str]:
        found = {"kind": self.kind, "started_by": self.started_by}
        if self.kind != "operator":
            found.update(candidate_id=self.candidate_id, approved_by=self.approved_by,
                         approved_at=self.approved_at)
        return found


OPERATOR = Origin("operator", permissions.OPERATOR_ID)


def queue_item(prefix: str) -> tuple[str, Origin]:
    """An approved item's topic and origin, for a run a person starts. Reads only.

    Raises ``CandidateError`` for an item that is not approved, whose approval is not in the log,
    or that :func:`run` would refuse. Taking the item is ``research_runs.begin``'s, in the run's
    own transaction.
    """
    with db.connection() as conn:
        item = research_candidates.by_prefix(conn, prefix)
        approval = research_candidates.approval(conn, item["id"])
        speaker = conn.execute("SELECT name FROM users WHERE id = ?",
                               (item["speaker_user_id"],)).fetchone()
    short = item["id"][:8]
    if item["status"] != "approved":
        raise research_candidates.CandidateError(
            f"item {short} is {item['status']}; only an approved item is run")
    if approval is None:
        raise research_candidates.CandidateError(
            f"item {short} is marked approved, but no approval is in the log")
    proposal = None
    if item["proposed_by"] != "operator":
        proposed = datetime.fromisoformat(item["created_at"])
        proposal = research_note.Proposal(
            how="conversation" if item["proposed_by"] == "self_flag" else "mining",
            on=proposed.astimezone(ZoneInfo(config.timezone())).date(),
            name=speaker["name"], reason=item["reason"])
    origin = Origin("queue_item", permissions.OPERATOR_ID, item["id"], approval["decided_by"],
                    approval["created_at"], proposal)
    try:
        return _validate(item["topic"], origin), origin
    except ValueError as exc:
        raise research_candidates.CandidateError(f"item {short} cannot be run: {exc}") from exc


@dataclass(frozen=True)
class ResearchResult:
    run_id: str
    #: ``written``, ``stopped`` or ``failed`` (an unexpected error raises after recording).
    status: str
    stop_reason: str | None
    bound_hit: str | None
    topic: str
    origin: Origin
    #: The model's text exactly as written; the header and source list are added by :func:`store`.
    note_body: str | None
    #: The cited sources only, by their number in the note.
    sources: tuple[research_note.Source, ...]
    verdict: gate.GateVerdict | None
    record: dict[str, Any]


@dataclass(frozen=True)
class StoredNote:
    artifact_id: str
    run_id: str
    filename: str
    storage_path: str
    absolute_path: Path
    characters: int
    sha256: str


class _Stop(Exception):
    def __init__(self, reason: str, bound: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.bound = bound


# --- The private registry: search and fetch, never offered to a model -------------------------

class _SearchFailed(Exception):
    """A search that did not run. Carries ``web_search``'s short reason, never a response body."""


def _search_handler(query: str) -> web_search.Found:
    try:
        return web_search.find(query)
    except web_search.WebSearchError as exc:
        raise _SearchFailed(exc.reason) from None


@dataclass(frozen=True)
class _Fetched:
    page: web_fetch.FetchedPage
    #: Characters of readable text extracted (0 for an image, an empty page, an unread PDF). For
    #: a PDF, the characters of the pages read, which stop once ``page_chars`` is passed.
    text_chars: int
    #: A PDF's text; ``None`` for any other page.
    pdf_text: str | None = None
    #: Why a PDF gave no text: ``too_large`` or ``extract.Extraction.reason``.
    pdf_reason: str | None = None


def _text_chars(page: web_fetch.FetchedPage) -> int:
    mime = (page.content_type or "").split(";")[0].strip().lower()
    if mime in web_fetch._HTML_TYPES:
        return len(web_fetch.extract_text(page.body.decode("utf-8", errors="replace"))[0])
    if mime.startswith("text/") or mime in web_fetch._PLAIN_TYPES:
        return len(page.body.decode("utf-8", errors="replace").strip())
    return 0


def _is_pdf(page: web_fetch.FetchedPage) -> bool:
    """By its bytes, as an upload is judged, or by its declared type (a cut or damaged one)."""
    return page.body.startswith(b"%PDF-") or web_fetch._is_pdf_type(page.content_type)


def _fetch_handler(url: str, page_chars: int, pdf_bytes: int) -> _Fetched:
    page = web_fetch.fetch(url, pdf_max_bytes=pdf_bytes)
    if not _is_pdf(page):
        return _Fetched(page, _text_chars(page))
    if page.truncated_download:
        return _Fetched(page, 0, "", "too_large")
    found = extract.extract_pdf(page.body, max_chars=page_chars)
    text = found.text.strip()
    return _Fetched(page, len(text), text, found.reason)


_INTERNAL = "Internal to the research executor. Never offered to a model."
_QUERY_SCHEMA = {"type": "object", "properties": {"query": {"type": "string"}},
                 "required": ["query"]}
_FETCH_SCHEMA = {"type": "object",
                 "properties": {"url": {"type": "string"}, "page_chars": {"type": "integer"},
                                "pdf_bytes": {"type": "integer"}},
                 "required": ["url", "page_chars", "pdf_bytes"]}
#: Reading a PDF happens after the download, inside the same dispatch. DERIVED: 20 s for the
#: download (``web_fetch.total_timeout_seconds``) and 15 s for pypdf on 10 MB (0.66 MB/s, the
#: measurement beside ``ingestion.max_upload_bytes``) is 35 s; chat's tool allows 25.
PDF_EXTRACTION_SECONDS = 10.0

RESEARCH_SEARCH = Tool(name="research_search", description=_INTERNAL, parameters=_QUERY_SCHEMA,
                       handler=_search_handler,
                       timeout_seconds=web_search.WEB_SEARCH.timeout_seconds)
RESEARCH_FETCH = Tool(name="research_fetch", description=_INTERNAL, parameters=_FETCH_SCHEMA,
                      handler=_fetch_handler,
                      timeout_seconds=(web_fetch.WEB_FETCH.timeout_seconds
                                       + PDF_EXTRACTION_SECONDS))
_REGISTRY = ToolRegistry([RESEARCH_SEARCH, RESEARCH_FETCH])


# --- The run ---------------------------------------------------------------------------------

@dataclass
class _Run:
    run_id: str
    topic: str
    origin: Origin
    bounds: Bounds
    clock: Callable[[], float]
    deadline: float
    record: dict[str, Any]
    model_calls: int = 0
    used: dict[str, Any] = field(default_factory=lambda: {"queries": 0, "fetches": 0})

    def check_clock(self) -> None:
        if self.clock() >= self.deadline:
            raise _Stop("wall_clock", "wall_clock")


def _validate(topic: str, origin: Origin) -> str:
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("a research run needs a topic")
    if len(topic) > research_note.TOPIC_MAX_CHARS:
        raise ValueError(f"a topic is at most {research_note.TOPIC_MAX_CHARS} characters; "
                         f"this one is {len(topic)}")
    if "\n" in topic or "\r" in topic:
        raise ValueError("a topic is one line")
    item = (origin.candidate_id, origin.approved_by, origin.approved_at)
    if (origin.kind not in ("operator", "queue_item")
            or origin.started_by != permissions.OPERATOR_ID):
        raise ValueError(f"only the operator starts a run; origin {origin.kind!r} started by "
                         f"{origin.started_by!r} is not accepted yet")
    if origin.kind == "operator" and (any(item) or origin.proposal is not None):
        raise ValueError("a typed topic has no queue item, approval or proposal")
    if origin.kind == "queue_item":
        if not all(item):
            raise ValueError("a queue item's run names the item, who approved it and when")
        # A header that cannot be written is refused now, not after the run has written its note.
        research_note.header(origin.to_json(), datetime.now().date(), topic, origin.proposal)
    return topic


def check_topic(topic: str) -> str:
    """The topic as a run would take it, or ``ValueError``. Nothing is recorded."""
    return _validate(topic, OPERATOR)


def run(topic: str, bounds: Bounds | None = None, origin: Origin = OPERATOR, *,
        clock: Callable[[], float] = time.monotonic, run_id: str | None = None) -> ResearchResult:
    """One run: one topic, at most one note. Records a ``research_runs`` row whatever happens.

    Raises ``ValueError`` before anything is recorded for a topic, origin or ``run_id`` it will
    not run, and ``CandidateError`` for a queue item that is not approved. ``run_id`` lets a
    caller print the id before the run starts (R1); it must be 32 lowercase hex characters, and
    a fresh uuid4 hex is made when it is omitted. An unexpected
    error, or an interrupt (``KeyboardInterrupt``), is recorded as ``failed`` / ``unexpected``
    (its type name only) and raised, except during the claim check, which keeps the note.
    """
    bounds = bounds or Bounds()
    topic = _validate(topic, origin)
    if run_id is None:
        run_id = uuid.uuid4().hex
    elif not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise ValueError("a run id is 32 lowercase hex characters")
    started_at = db.now_iso()
    research_runs.begin(run_id, topic, origin.to_json(), started_at)
    record: dict[str, Any] = {
        "run_id": run_id, "topic": topic, "origin": origin.to_json(), "started_at": started_at,
        "finished_at": None, "model": config.chat_model(), "prompt_revision": PROMPT_REVISION,
        "plan": None, "searches": [], "selection": None, "fetches": [], "sources_used": [],
        "citations": None, "check": None, "claim_check": None, "model_calls": [],
        "bounds": {"values": bounds.to_dict(), "used": {}, "stopped_by": None,
                   "pages_dropped_to_fit": 0},
    }
    state = _Run(run_id, topic, origin, bounds, clock, clock() + bounds.wall_clock_seconds,
                 record)
    logger.info("research run %s: started", run_id[:8])

    try:
        body, sources, verdict = _pipeline(state)
    except _Stop as stop:
        return _finish(state, "stopped", stop_reason=stop.reason, bound_hit=stop.bound)
    except BaseException as exc:   # an interrupt too: the row never stays `running` after it
        record["error_type"] = type(exc).__name__
        _finish(state, "failed", stop_reason="unexpected")
        raise
    return _finish(state, "written", body=body, sources=sources, verdict=verdict)


@dataclass(frozen=True)
class PlanPreview:
    """What :func:`plan_only` found: the queries a run would search, or why it stopped."""

    queries: tuple[str, ...]
    #: Distinct usable lines the plan gave (a run searches at most ``bounds.max_queries``).
    usable: int
    #: An R5 stop code (``ollama_unavailable``, ``model_failed``, ``output_truncated``,
    #: ``no_queries``), or ``None``.
    stop_reason: str | None
    #: The purpose of the model call that stopped it, when one did.
    failed_step: str | None = None


def plan_only(topic: str, bounds: Bounds | None = None, *,
              clock: Callable[[], float] = time.monotonic) -> PlanPreview:
    """The plan call alone, for ``--dry-run`` (R0): the same call a run makes first, seeing the
    topic only. **No row, no search, no fetch, nothing written**: it is not a run and makes no
    external call. Raises ``ValueError`` for a topic a run would refuse."""
    bounds = bounds or Bounds()
    topic = check_topic(topic)
    if not ollama.is_available():
        return PlanPreview((), 0, "ollama_unavailable")
    record: dict[str, Any] = {"plan": None, "model_calls": [],
                              "bounds": {"values": bounds.to_dict(), "stopped_by": None}}
    state = _Run("dry-run", topic, OPERATOR, bounds, clock, clock() + bounds.wall_clock_seconds,
                 record)
    try:
        queries = _plan(state)
    except _Stop as stop:
        calls = record["model_calls"]
        step = calls[-1]["purpose"] if calls and stop.reason != "no_queries" else None
        usable = (record["plan"] or {}).get("usable", 0)
        return PlanPreview((), usable, stop.reason, step)
    return PlanPreview(tuple(queries), record["plan"]["usable"], None)


def _finish(state: _Run, status: str, *, stop_reason: str | None = None,
            bound_hit: str | None = None, body: str | None = None,
            sources: tuple[research_note.Source, ...] = (),
            verdict: gate.GateVerdict | None = None) -> ResearchResult:
    record = state.record
    record["finished_at"] = db.now_iso()
    record["bounds"]["used"] = {**state.used, "model_calls": state.model_calls}
    # The bound that stopped the run, or else the one that cut something short on the way.
    bound_hit = bound_hit or record["bounds"]["stopped_by"]
    record["bounds"]["stopped_by"] = bound_hit
    research_runs.finish(state.run_id, status, record, stop_reason=stop_reason,
                         bound_hit=bound_hit, finished_at=record["finished_at"])
    logger.info("research run %s: %s%s", state.run_id[:8], status,
                f" ({stop_reason})" if stop_reason else "")
    return ResearchResult(state.run_id, status, stop_reason, bound_hit, state.topic, state.origin,
                          body, sources, verdict, record)


def _pipeline(state: _Run):
    if not ollama.is_available():
        raise _Stop("ollama_unavailable")
    queries = _plan(state)
    results = _search(state, queries)
    chosen = _select(state, results)
    pages = _fetch(state, chosen)
    body, block, shown = _write(state, pages)
    sources = _cited(state, body, shown)
    verdict = _check(state, body, block)
    _check_claims(state, body, shown)
    return body, sources, verdict


def _chat(state: _Run, purpose: str, system: str, user: str) -> str:
    """One model call, no tools, no retry. Stops the run on a failure or a truncated reply."""
    state.model_calls += 1
    if state.model_calls > state.bounds.max_model_calls:  # unreachable with a 4-step pipeline
        raise _Stop("model_failed")
    started = time.monotonic()
    try:
        with ollama.background():
            response = ollama.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                options={"num_predict": loop.output_cap()},
            )
    except ollama.OllamaError as exc:
        state.record["model_calls"].append(
            {"purpose": purpose, "seconds": round(time.monotonic() - started, 3),
             "prompt_eval_count": None, "eval_count": None, "error_type": type(exc).__name__})
        raise _Stop("model_failed") from None
    state.record["model_calls"].append(
        {"purpose": purpose, "seconds": round(time.monotonic() - started, 3),
         "prompt_eval_count": response.get("prompt_eval_count"),
         "eval_count": response.get("eval_count")})
    if response.get("done_reason") == "length":
        raise _Stop("output_truncated")
    return ((response.get("message") or {}).get("content") or "").strip()


def _plan(state: _Run) -> list[str]:
    state.check_clock()
    reply = _chat(state, "plan", texts.plan_system(state.bounds.max_queries),
                  texts.topic_line(state.topic))
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    usable: list[str] = []
    too_long = 0
    for line in lines:
        query = _LIST_MARKER.sub("", line).strip().strip('"').strip()
        if not query:
            continue
        if len(query) > QUERY_MAX_CHARS:
            too_long += 1
            continue
        if query.lower() not in {q.lower() for q in usable}:
            usable.append(query)
    queries = usable[:state.bounds.max_queries]
    state.record["plan"] = {"lines_returned": len(lines), "usable": len(usable),
                            "too_long": too_long, "queries_run": len(queries)}
    if not queries:
        raise _Stop("no_queries")
    if len(usable) > len(queries):
        state.record["bounds"]["stopped_by"] = "max_queries"
    logger.info("research run %s: plan gave %d usable queries, running %d", state.run_id[:8],
                len(usable), len(queries))
    return queries


def _fetchable(url: str) -> bool:
    """Whether a result's URL is one ``web_fetch`` could ask for: http or https, a host, a usable
    port. Shape only: no resolver and no request, so a private address is still refused at the
    fetch. ``validate_url`` raises a bare ``ValueError`` for a bad port or a bad IPv6 host. It is
    caught here and not changed there, because chat's model reads that error's type and text."""
    try:
        web_fetch.validate_url(url)
    except (web_fetch.UnsafeURLError, ValueError):
        return False
    return True


def _search(state: _Run, queries: list[str]) -> list[dict[str, Any]]:
    listed: list[dict[str, Any]] = []
    seen: set[str] = set()
    ran = 0
    with brave.turn_scope():
        for query in queries:
            state.check_clock()
            result = _REGISTRY.dispatch("research_search", {"query": query})
            state.used["queries"] += 1
            entry: dict[str, Any] = {"query": query, "source": None, "results": 0}
            if result.outcome is ToolOutcome.OK:
                found: web_search.Found = result.value
                ran += 1
                entry.update(source=found.source, results=len(found.results),
                             outcome="ok" if found.results else "empty")
                unusable = []
                for item in found.results:
                    url = (item.get("url") or "").strip()
                    if not _fetchable(url):
                        unusable.append(item)
                    elif url not in seen:
                        seen.add(url)
                        listed.append(item)
                if unusable:   # which engine sent them, never the URL itself
                    entry.update(unusable=len(unusable),
                                 unusable_from=web_search._answered(unusable) or [found.source])
            else:
                entry["outcome"] = "failed"
            state.record["searches"].append(entry)
    logger.info("research run %s: %d of %d searches ran, %d results listed", state.run_id[:8],
                ran, len(queries), len(listed))
    if not ran:
        raise _Stop("no_search_ran")
    if not listed:
        raise _Stop("nothing_found")
    return listed


def _listing(results: list[dict[str, Any]]) -> str:
    """The numbered results, in ``web_search``'s own result shape (title, URL, snippet)."""
    return "\n\n".join(web_search._render_result(r, i) for i, r in enumerate(results, start=1))


def _select(state: _Run, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    state.check_clock()
    user = "\n\n".join([texts.topic_line(state.topic), texts.S4_OUTSIDE_TEXT, _listing(results)])
    reply = _chat(state, "select", texts.select_system(state.bounds.max_fetches), user)
    numbers = [int(n) for n in re.findall(r"\d+", reply)]
    accepted: list[int] = []
    for n in numbers:
        if 1 <= n <= len(results) and n not in accepted:
            accepted.append(n)
    chosen = accepted[:state.bounds.max_fetches]
    # accepted: distinct numbers naming a listed result; ignored: the rest (out of range or
    # repeated); chosen: the accepted ones within max_fetches.
    state.record["selection"] = {"results_listed": len(results),
                                 "numbers_returned": len(numbers), "accepted": len(accepted),
                                 "ignored": len(numbers) - len(accepted), "chosen": len(chosen)}
    if not chosen:
        raise _Stop("nothing_selected")
    if len(accepted) > len(chosen):
        state.record["bounds"]["stopped_by"] = "max_fetches"
    return [results[n - 1] for n in chosen]


def _fetch(state: _Run, chosen: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """The chosen pages fetched, each paired with the text the write call frames: rendered by
    ``web_fetch.render_page`` at the run's own ``page_chars``, not chat's cap."""
    pages: list[tuple[dict[str, Any], str]] = []
    for item in chosen:
        state.check_clock()
        url = (item.get("url") or "").strip()
        entry: dict[str, Any] = {"url": url, "chars": 0}
        result = _REGISTRY.dispatch("research_fetch", {
            "url": url, "page_chars": state.bounds.page_chars,
            "pdf_bytes": state.bounds.pdf_bytes})
        state.used["fetches"] += 1
        if result.outcome is ToolOutcome.OK:
            fetched: _Fetched = result.value
            entry.update(final_url=fetched.page.final_url, chars=fetched.text_chars,
                         outcome="ok" if fetched.text_chars else "no_text")
            if fetched.pdf_text is not None:
                entry["kind"] = "pdf"
                if fetched.pdf_reason:
                    entry["reason"] = fetched.pdf_reason
            if fetched.text_chars:
                pages.append((item, web_fetch.render_page(fetched.page,
                                                          limit=state.bounds.page_chars,
                                                          extracted=fetched.pdf_text)))
        elif result.outcome is ToolOutcome.TIMEOUT:
            entry["outcome"] = "timeout"
        else:
            entry["outcome"] = "failed"
        state.record["fetches"].append(entry)
    logger.info("research run %s: %d of %d pages fetched with text", state.run_id[:8],
                len(pages), len(chosen))
    if not pages:
        raise _Stop("no_page_fetched")
    return pages


def _frame_pages(pages: list[tuple[dict[str, Any], str]]) -> str:
    framed = [texts.page_frame(n, _one_line_url(item), rendered)
              for n, (item, rendered) in enumerate(pages, start=1)]
    return "\n\n".join([texts.S4_OUTSIDE_TEXT, *framed])


def _one_line_url(item: dict[str, Any]) -> str:
    return prompt.clean_filename(item.get("url"), research_note.URL_MAX_CHARS) or ""


def _write(state: _Run, pages):
    state.check_clock()
    block = texts.write_block(state.topic)
    system = prompt.build_system_prompt(block)
    shown = list(pages)
    while shown and history.plan_budget(
            system_prompt_chars=len(system) + len(_frame_pages(shown))).over_committed:
        shown.pop()
    dropped = len(pages) - len(shown)
    state.record["bounds"]["pages_dropped_to_fit"] = dropped
    if not shown:
        raise _Stop("write_budget", "write_budget")
    if dropped:
        state.record["bounds"]["stopped_by"] = "write_budget"
    body = _chat(state, "write", system, _frame_pages(shown))
    if not body:
        raise _Stop("empty_note")
    return body, block, shown


def _cited(state: _Run, body: str, shown) -> tuple[research_note.Source, ...]:
    """The sources the note cites by number. A citation naming no shown page is counted and
    left in the text: the entity's words are not edited."""
    numbers: list[int] = []
    for group in claims.CITATION.findall(body):
        numbers.extend(int(part.strip()[1:]) for part in group.split(","))
    known = sorted({n for n in numbers if 1 <= n <= len(shown)})
    state.record["citations"] = {"cited": len(known),
                                 "unknown": len({n for n in numbers if n not in known})}
    if not known:
        raise _Stop("no_citations")
    sources = tuple(
        research_note.Source(n, (shown[n - 1][0].get("url") or "").strip(),
                             shown[n - 1][0].get("title"))
        for n in known)
    state.record["sources_used"] = [{"n": s.n, "url": s.url, "title": s.title} for s in sources]
    return sources


def _check(state: _Run, body: str, block: str) -> gate.GateVerdict:
    """The identity gate on the note, as the journal runs it. Runs once the note exists, even
    past the wall clock (decision 10); the classifier keeps its own timeout."""
    state.model_calls += 1
    started = time.monotonic()
    verdict = gate.check_identity(body, situation=block)
    seconds = round(time.monotonic() - started, 3)
    status = verdict.status.value
    error_type = (verdict.semantic_error or "").split(":", 1)[0] or None
    state.record["check"] = {"status": status, "error_type": error_type, "seconds": seconds}
    state.record["model_calls"].append({"purpose": "check", "seconds": seconds,
                                        "prompt_eval_count": None, "eval_count": None})
    return verdict


def _check_claims(state: _Run, body: str, shown: list[tuple[dict[str, Any], str]]) -> None:
    """Each cited sentence against the page the writer saw (R18). Runs once the note exists, on
    its own clock, and only adds the record's ``claim_check``."""
    pages = {n: texts.page_frame(n, _one_line_url(item), rendered)
             for n, (item, rendered) in enumerate(shown, start=1)}
    state.record["claim_check"] = claims.check(
        body, pages, seconds=state.bounds.claim_check_seconds, clock=state.clock,
        say=lambda line: logger.info("research run %s: %s", state.run_id[:8], line))


# --- Storing ---------------------------------------------------------------------------------

def store(result: ResearchResult) -> StoredNote:
    """The one path from a result to an ``artifacts`` row: the header (S7), the model's text, the
    source list (S8); the bytes, then the row and the run's ``stored`` link in one transaction. A
    queue item becomes ``done`` in that transaction, or ``failed`` if storing does not succeed.
    Indexes nothing (R3: Lyle reads the note first)."""
    if result.status != "written" or not result.note_body:
        raise ValueError(f"only a written run is stored; run {result.run_id} is {result.status}")
    tz = ZoneInfo(config.timezone())
    local_date = datetime.fromisoformat(result.record["started_at"]).astimezone(tz).date()
    verdict_json = result.verdict.to_json() if result.verdict is not None else None
    try:
        note_header = research_note.header(result.origin.to_json(), local_date, result.topic,
                                           result.origin.proposal)
        text = research_note.compose(note_header, result.note_body, result.sources)
        stored = research_note.store_bytes(text, result.run_id, local_date, result.record,
                                           verdict_json)
    except BaseException:   # an interrupt too: the item's approval is used up either way
        if result.origin.candidate_id is not None:
            try:
                research_candidates.fail(result.origin.candidate_id)
            except Exception as exc:  # noqa: BLE001 - never hides why storing failed
                logger.warning("research run %s: its queue item was not marked failed: %s",
                               result.run_id[:8], type(exc).__name__)
        raise
    return StoredNote(stored.artifact_id, result.run_id, stored.filename, stored.storage_path,
                      stored.absolute_path, stored.characters, stored.sha256)
