"""The claim check: each cited sentence of a research note against the page it cites.

Design of record: ``docs/RESEARCH_DESIGN.md`` R18; decision #65. **Warning only.** It did not pass
the bars frozen for its measurement (7 of 60 good sentences wrongly flagged, limit 6); Lyle
approved building it as an exception. So nothing acts on a result: the note is stored word for
word, the gate's verdict is untouched, and storing and indexing never look at it. The results are
printed to Lyle (``report.claim_check_lines``) and reach no prompt.

A **citation** here is one sentence and one source it cites: ``[S1, S2]`` is two.

* :func:`split` cuts the note mechanically. The model writes the note and code decides what is
  sent; every citation it finds is either sent or recorded as not checked, with a reason.
* :func:`check` makes one model call per citation (S16, S17), grouped by page so Ollama can reuse
  the page it has just read, with the settings the measurement used.

**An unchecked sentence never looks checked.** Every citation starts with ``result`` ``None`` and
the reason ``error``, and changes only when a label is read. An unreadable answer is not retried.
A failed call, the time limit, an error or an interrupt ends the check and leaves the rest as not
checked; :func:`check` never raises for any of them, so the note is kept.

What it returns goes in the run record, which holds no note text and no page text (R1): positions
in the note, never sentences, and never the model's quote. Neither is logged.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby
from typing import Any

from program import config
from program.engine import ollama
from program.research import texts

#: Recorded with the results: which texts, splitting rules and settings produced them.
#: v2: a word straight after a marker no longer holds a sentence back by itself.
REVISION = "claim-check-v2"

#: The one model the check was measured with. With any other chat model it does not run.
MODEL = "gemma4:26b"

#: The measurement's settings, sent whatever ``[model_options]`` says.
OPTIONS = {"think": False, "temperature": 0, "num_ctx": 32_768, "num_predict": 2_000}

#: One call's timeout; less when less of the check's own time is left.
CALL_TIMEOUT_SECONDS = 120.0

LABELS = ("SUPPORTED", "PARTLY", "NOT FOUND", "CONTRADICTED")

#: Why a citation was not checked. ``report.NOT_CHECKED_WORDS`` has the line for each.
REASONS = ("describes_sources", "no_such_page", "out_of_time", "call_failed", "unreadable",
           "prompt_size", "interrupted", "error", "other_model")

_MARKER = r"\[S\d+(?:\s*,\s*S\d+)*\]"
CITATION = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")
#: The end of a sentence: a stop, closing marks, any markers after it, then a space. It never ends
#: just before a marker, so a line's last "... faster. [S1]" keeps its citation.
_STOP = re.compile(r"[.!?][\"”')*_]*(?P<markers>(?:\s*" + _MARKER + r")*)\s+(?=\S)(?!"
                   + _MARKER + r")")
_ABBREVIATION = re.compile(
    r"(?:\b(?:e\.g|i\.e|etc|vs|Rev|No|Dr|Mr|Ms|Inc|St|Fig|approx|U\.S|U\.K)\.|\b[A-Z]\.)$")
#: A marker with a word right after it is part of the sentence ("[S1] states that ..."), and is
#: sent: without it the sentence would lose its subject. Any other marker is removed.
_CITING = re.compile(r"\s*" + _MARKER + r"(?!\s+[\w\"“*`])")
#: What a sentence that only describes its sources says: "Source [S1] focuses on ...". These are
#: the verbs such sentences used in seven real notes. Any other is sent: a wasted call is better
#: than a claim nobody checks.
_DESCRIBING = re.compile(_MARKER + r"\s+(?:focus(?:es)?|provides?|discuss(?:es)?)\b")
#: Unless it goes on to say something the page can be checked for: "... noting that", or a figure.
_SAYS_SOMETHING = re.compile(r"\bthat\b|\d")
_LIST_ITEM = re.compile(r"(?:[-*•]|\d+[.)])\s+")
_LEAD_IN = re.compile(r"\*\*([^*]+:)\*\*\s*")
_LABEL = re.compile(r"^[\W_]*(" + "|".join(LABELS) + r")\b")


@dataclass(frozen=True)
class Sentence:
    """One sentence of the note: where it is in the model's text, and what would be sent."""

    start: int
    end: int
    #: Markdown and citing markers removed, spaces collapsed, a bullet's lead-in repeated.
    text: str
    #: The source numbers it cites, each once, in order.
    sources: tuple[int, ...]
    #: It only describes its sources, or has no words of its own.
    describes_sources: bool


def _cuts(line: str) -> list[tuple[int, int]]:
    """Where each sentence of one line starts and ends."""
    found, start = [], 0
    for stop in _STOP.finditer(line):
        following = line[stop.end():].lstrip("\"“'(*_`")
        end = stop.end()
        if _ABBREVIATION.search(line[start:stop.start() + 1]):
            continue
        if following[:1].islower():
            if stop["markers"]:     # "in depth. [S1] provides": the marker opens the next one
                end = stop.start("markers")
            elif not line[start:stop.start()].rstrip("*_").endswith("]"):
                continue            # "[S1]. macOS ..." does end a sentence
        found.append((start, end))
        start = end
    found.append((start, len(line)))
    return found


def _clean(text: str) -> str:
    text = _CITING.sub("", text)
    return re.sub(r"\s+", " ", re.sub(r"[*`]", "", text)).strip()


def split(body: str) -> list[Sentence]:
    """The model's text as sentences. Blank lines, and headings citing nothing, are skipped."""
    found: list[Sentence] = []
    offset = 0
    for whole in body.split("\n"):
        line_start, offset = offset, offset + len(whole) + 1
        line = whole.strip()
        at = line_start + len(whole) - len(whole.lstrip())
        if not line or (line.startswith("#") and not CITATION.search(line)):
            continue
        marker = re.match(r"#+\s*", line) or _LIST_ITEM.match(line)
        if marker:
            line, at = line[marker.end():], at + marker.end()
        lead = _LEAD_IN.match(line) if marker else None
        for number, (start, end) in enumerate(_cuts(line)):
            raw = line[start:end].strip()
            if not raw:
                continue
            first = at + start + len(line[start:end]) - len(line[start:end].lstrip())
            sources = tuple(dict.fromkeys(
                int(part.strip()[1:]) for group in CITATION.findall(raw)
                for part in group.split(",")))
            text = _clean(raw)
            words = re.sub(_MARKER, "", raw)
            describes = not re.search(r"\w", words) or bool(
                _DESCRIBING.search(raw) and not _SAYS_SOMETHING.search(words))
            if number and lead:
                text = f"{lead[1]} {text}"
            found.append(Sentence(first, first + len(raw), text, sources, describes))
    return found


def read_label(answer: str) -> str | None:
    """The label the first non-empty line starts with, or ``None``. The quote is not read."""
    for line in answer.split("\n"):
        if line.strip():
            match = _LABEL.match(line.strip())
            return match[1] if match else None
    return None


def _may_be_cut(counted: Any) -> bool:
    """Whether Ollama may have cut the prompt, or did not say how much of it was read."""
    window = OPTIONS["num_ctx"]
    return (not isinstance(counted, int) or counted <= 0
            or counted >= ollama.NEAR_WINDOW_FRACTION * window
            or counted == window // 2 + ollama.TRUNCATION_SIGNATURE_EXTRA)


@contextmanager
def _without_the_size_warning() -> Iterator[None]:
    """Drop the client's "prompt may have been cut" warning for this thread's calls in here.

    Page text has more characters to a token than the client's estimate, so it would warn on
    about half of these calls. :func:`_may_be_cut` covers the real cuts, more strictly.
    """
    me = threading.get_ident()

    def keep(record: logging.LogRecord) -> bool:
        return not (record.thread == me
                    and str(record.msg).startswith("chat prompt may have been cut"))

    ollama.logger.addFilter(keep)
    try:
        yield
    finally:
        ollama.logger.removeFilter(keep)


def _ask(entry: dict[str, Any], page: str, sentence: str, left: float) -> str | None:
    """One call, recorded in ``entry``. Returns the reason the whole check must stop, if any."""
    timeout = min(CALL_TIMEOUT_SECONDS, left)
    try:
        response = ollama.chat(
            [{"role": "system", "content": texts.claim_system()},
             {"role": "user", "content": texts.claim_message(page, sentence)}],
            model=MODEL, options=dict(OPTIONS), timeout=timeout)
    except ollama.OllamaTimeout:
        return "out_of_time" if timeout < CALL_TIMEOUT_SECONDS else "call_failed"
    except ollama.OllamaError:
        return "call_failed"
    label = read_label((response.get("message") or {}).get("content") or "")
    if _may_be_cut(response.get("prompt_eval_count")):
        entry["reason"] = "prompt_size"
    elif label is None:
        entry["reason"] = "unreadable"
    else:
        entry.update(result=label, reason=None)
    return None


def _give_up(found: dict[str, Any], reason: str) -> None:
    """Give every citation still waiting its reason."""
    for entry in found["citations"] or []:
        if entry["result"] is None and entry["reason"] == "error":
            entry["reason"] = reason


def _progress(found: dict[str, Any]) -> str:
    results = [entry["result"] for entry in found["citations"]]
    checked = [result for result in results if result is not None]
    flagged = sum(result != "SUPPORTED" for result in checked)
    return (f"claim check: {len(checked)} of {len(results)} citations checked, "
            f"{flagged} flagged")


def _run(found: dict[str, Any], body: str, pages: Mapping[int, str], seconds: float,
         clock: Callable[[], float], say: Callable[[str], None]) -> None:
    deadline = clock() + seconds
    sentences = split(body)
    entries: list[dict[str, Any]] = []
    waiting: list[tuple[int, dict[str, Any], str]] = []
    for sentence in sentences:
        for number in sentence.sources:
            entry = {"start": sentence.start, "end": sentence.end, "source": number,
                     "result": None, "reason": "error"}
            if sentence.describes_sources:
                entry["reason"] = "describes_sources"
            elif number not in pages:
                entry["reason"] = "no_such_page"
            else:
                waiting.append((number, entry, sentence.text))
            entries.append(entry)
    found["uncited"] = sum(not sentence.sources for sentence in sentences)
    found["citations"] = entries
    if config.chat_model() != MODEL:
        _give_up(found, "other_model")
        waiting = []
    waiting.sort(key=lambda item: item[0])      # stable: the note's order within each page
    with _without_the_size_warning(), ollama.background():
        for number, group in groupby(waiting, key=lambda item: item[0]):
            for _, entry, text in group:
                left = deadline - clock()
                stop = "out_of_time"
                if left > 0:
                    found["model_calls"] += 1
                    stop = _ask(entry, pages[number], text, left)
                if stop:
                    _give_up(found, stop)
                    say(_progress(found))
                    return
            say(_progress(found))
    if not waiting:
        say(_progress(found))


def check(body: str, pages: Mapping[int, str], *, seconds: float, clock: Callable[[], float],
          say: Callable[[str], None]) -> dict[str, Any]:
    """Check the note's citations; the record's ``claim_check`` entry.

    ``pages`` is each page the writer saw, by its number, in its S5 frame. ``say`` gets the
    progress lines: counts only. **Never raises for an error or an interrupt** (Ctrl-C): what was
    not checked is recorded as not checked. ``citations`` stays ``None`` only if the note could
    not be split at all, which reads as no check on record.
    """
    found: dict[str, Any] = {"revision": REVISION, "model": MODEL, "uncited": None,
                             "citations": None, "model_calls": 0, "seconds": 0.0,
                             "error_type": None}
    started = clock()
    try:
        _run(found, body, pages, seconds, clock, say)
    except KeyboardInterrupt:
        _give_up(found, "interrupted")
        found["error_type"] = "KeyboardInterrupt"
        say("claim check interrupted; the note is kept")
    except Exception as exc:  # noqa: BLE001 - its type only; the note must not be lost to it
        found["error_type"] = type(exc).__name__
    found["seconds"] = round(clock() - started, 3)
    return found
