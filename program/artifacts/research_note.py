"""The research note: its origin, and the text code writes around it. Research piece 1.

Design of record: ``docs/RESEARCH_DESIGN.md`` R1, R3, R11 and R15 (strings S7, S8, S11 and S12,
approved by Lyle as written, 2026-12-21), R12 c and d. The kind itself is registered in
``kinds.KINDS``; its render label (S9) is ``prompt._SOURCE_LABELS["research_note"]``.

**The model writes neither the header nor the source list.** The stored note is the header
(:func:`header`), the model's text, then the numbered source list (:func:`source_list`), joined by
:func:`compose`. Every model-facing word here is an approved string; code fills only the
placeholders.

**Untrusted fields are one line each.** A topic, a page title, a URL, a person's name and a stated
reason are cleaned as an uploaded filename is (``prompt.clean_filename``): control and separator
characters become spaces and runs collapse, so none can break its line or forge another header or
source line. When retrieved, a header line that reads like a speaker label (``Topic: ...``) is
indented by the record renderer like any such line (``prompt._hold``); its words are unchanged.

:func:`store_bytes` (piece 2) writes a composed note: its bytes, then its ``artifacts`` row and
its run's ``stored`` link in one transaction. It indexes nothing: a note cannot be indexed until
piece 5 adds the kind to ``indexing.HELD_KINDS``. The executor that calls it is
``program/research/executor.py``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

from program import config
from program.artifacts import kinds
from program.attribution import AttributionContext
from program.engine import prompt
from program.memory import db, research_runs
from program.settings import permissions

logger = logging.getLogger(__name__)

ARTIFACT_TYPE = "research_note"
CONTENT_TYPE = "text/markdown"
EXTRACTION_STATUS = "extracted"

#: Who started a run from the shell (R1, R12 c): the ``operator`` sentinel, because a script has
#: no login and cannot name a users row honestly. S7 names Lyle on his ruling, since only Lyle has
#: the shell. The run record (piece 2) stores this as its ``origin``.
OPERATOR_ORIGIN = {"kind": "operator", "started_by": permissions.OPERATOR_ID}

# --- The approved strings, verbatim (R11 S7 and S8; R15 S11 and S12) ----------------------------

#: S7, the stored note's header: three lines.
HEADER_TITLE = "Research note · started by Lyle · {local_date}"
HEADER_TOPIC = "Topic: {topic}"
HEADER_SOURCE = (
    "Written from the web pages listed under Sources. What they say has not been checked as true."
)
#: S11, the provenance line, in its two forms.
PROPOSED_IN_CONVERSATION = "Proposed by the entity during a conversation with {name} on {date}."
PROPOSED_BY_MINING = "Proposed by the nightly look through recent conversations on {date}."
#: S12, the reason line, or the line for no reason.
REASON = "Why, in the entity's words when it proposed this: {reason}"
NO_REASON = "The entity gave no reason when it proposed this."
#: S8, the source list's heading and line.
SOURCES_HEADING = "Sources"
SOURCE_LINE = "[S{n}] {title} — {url}"

#: Every fixed text above, checked as authored text before any note is composed.
APPROVED_TEXTS = (HEADER_TITLE, HEADER_TOPIC, HEADER_SOURCE, PROPOSED_IN_CONVERSATION,
                  PROPOSED_BY_MINING, REASON, NO_REASON, SOURCES_HEADING, SOURCE_LINE)

# Caps for the untrusted one-line fields. A URL is cleaned but kept whole up to a generous cap.
TOPIC_MAX_CHARS = 300
TITLE_MAX_CHARS = 200
URL_MAX_CHARS = 2000
REASON_MAX_CHARS = 500


class NoteTextError(ValueError):
    """A header or source list that cannot be written truthfully from what was given."""


@dataclass(frozen=True)
class Proposal:
    """Who or what proposed the topic, for S11 and S12. ``None`` for a topic Lyle typed."""

    how: Literal["conversation", "mining"]
    #: The local date it was proposed.
    on: date
    #: The speaker of the conversation (``conversation`` only), their stored name.
    name: str | None = None
    #: The entity's stated reason, stored at proposal time; ``None`` or blank when none was given.
    reason: str | None = None


@dataclass(frozen=True)
class Source:
    """One cited source: its number in the note, its URL and its page title."""

    n: int
    url: str
    title: str | None = None


def _day(day: date) -> str:
    """A local date as the prompt writes dates: ``Monday 21 December 2026``."""
    return f"{day:%A} {day.day} {day:%B %Y}"


def _line(text: str | None, limit: int) -> str | None:
    return prompt.clean_filename(text, limit)


def _check_texts() -> None:
    for text in APPROVED_TEXTS:
        prompt.check_authored_text(text, "research note header")


def header(origin: dict, local_date: date, topic: str, proposal: Proposal | None = None) -> str:
    """S7, then S11 and S12 when the topic was proposed rather than typed by Lyle.

    Refuses an origin not started by the operator: S7 says "started by Lyle", which is true only
    of a run started from the shell (R12 c): a typed topic, or a queue item run by hand.
    """
    _check_texts()
    if origin.get("started_by") != permissions.OPERATOR_ID:
        raise NoteTextError(f"S7 says the run was started by Lyle; this origin was started by "
                            f"{origin.get('started_by')!r}, which has no approved header")
    one_line = _line(topic, TOPIC_MAX_CHARS)
    if not one_line:
        raise NoteTextError("a research note needs a topic")
    lines = [HEADER_TITLE.format(local_date=_day(local_date)),
             HEADER_TOPIC.format(topic=one_line),
             HEADER_SOURCE]
    if proposal is not None:
        lines.append(_provenance(proposal))
        reason = _line(proposal.reason, REASON_MAX_CHARS)
        lines.append(REASON.format(reason=reason) if reason else NO_REASON)
    return "\n".join(lines)


def _provenance(proposal: Proposal) -> str:
    if proposal.how == "conversation":
        name = _line(proposal.name, prompt.HEADER_NAME_MAX_CHARS)
        if not name:
            raise NoteTextError("S11's conversation form names the speaker; none was given")
        return PROPOSED_IN_CONVERSATION.format(name=name, date=_day(proposal.on))
    if proposal.how == "mining":
        return PROPOSED_BY_MINING.format(date=_day(proposal.on))
    raise NoteTextError(f"no approved provenance line for a proposal made by {proposal.how!r}")


def source_list(sources: Sequence[Source]) -> str:
    """S8: the heading, then one line per cited source in number order.

    A source with no usable title shows its URL in the title's place, so the line keeps S8's
    form. Refuses an empty list (the header says the note was written from the sources listed),
    a number below 1, a repeated number and a source with no URL.
    """
    _check_texts()
    if not sources:
        raise NoteTextError("a research note lists the sources it cites; none was given")
    numbers = [source.n for source in sources]
    if len(set(numbers)) != len(numbers) or min(numbers) < 1:
        raise NoteTextError(f"source numbers must be distinct and from 1: {numbers}")
    lines = [SOURCES_HEADING]
    for source in sorted(sources, key=lambda s: s.n):
        url = _line(source.url, URL_MAX_CHARS)
        if not url:
            raise NoteTextError(f"source S{source.n} has no URL")
        title = _line(source.title, TITLE_MAX_CHARS) or url
        lines.append(SOURCE_LINE.format(n=source.n, title=title, url=url))
    return "\n".join(lines)


def compose(note_header: str, body: str, sources: Sequence[Source]) -> str:
    """The stored note: the header, the model's text, the source list, a blank line between."""
    text = (body or "").strip()
    if not text:
        raise NoteTextError("a research note needs the model's text")
    return f"{note_header}\n\n{text}\n\n{source_list(sources)}\n"


# --- Storing (piece 2) ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StoredBytes:
    artifact_id: str
    filename: str
    #: Relative to ``kinds.root_for("research_note")``, never absolute.
    storage_path: str
    absolute_path: Path
    characters: int
    sha256: str


def filename_for(local_date: date, artifact_id: str) -> str:
    """Readable (R3), and **never used to build the path**: that is the id's job."""
    return f"research-{local_date.isoformat()}-{artifact_id[:8]}.md"


def store_bytes(text: str, run_id: str, local_date: date, record: dict[str, Any],
                verdict_json: str | None) -> StoredBytes:
    """Write a composed note's bytes, then, in one transaction, its ``artifacts`` row (the
    verdict in the same insert, J7) and its run's ``written`` → ``stored`` link.

    ``user_id`` is the entity's row: the entity wrote the note (R3). ``extraction_note`` is the
    run record, a copy of the one in ``research_runs`` (R1). ``verdict_json`` ``None`` means no
    verdict recorded, never clean. Bytes before the row, as ``journal.store`` and ``ingest``:
    a file with no row is a walkable orphan, a row with no file points at nothing. Indexes nothing.
    """
    body = (text or "").strip()
    if not body:
        raise NoteTextError("refusing to store an empty research note")
    limit = config.ingestion_max_extracted_chars()
    if len(body) > limit:
        raise NoteTextError(f"this note is {len(body):,} characters, over the {limit:,}-character "
                            f"ceiling on one artifact (ingestion.max_extracted_chars)")
    artifact_id = uuid.uuid4().hex
    filename = filename_for(local_date, artifact_id)
    relative, absolute = kinds.storage_path(ARTIFACT_TYPE, artifact_id)
    encoded = body.encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    user_id = AttributionContext.for_entity().user_id

    absolute.write_bytes(encoded)
    _insert_and_link(run_id, (
        artifact_id, user_id, filename, CONTENT_TYPE, len(encoded), digest, relative,
        ARTIFACT_TYPE, EXTRACTION_STATUS, body,
        json.dumps({**record, "run_id": run_id}, sort_keys=True), verdict_json, db.now_iso()))
    logger.info("stored research note %s for run %s (%d chars)", artifact_id[:8], run_id[:8],
                len(body))
    return StoredBytes(artifact_id, filename, relative, absolute, len(body), digest)


@db.retry_on_locked
def _insert_and_link(run_id: str, row: tuple[Any, ...]) -> None:
    """The note's row and its run's link, in one transaction. Apart from :func:`store_bytes`
    so that a retry repeats only this: the file is written once, under one id."""
    with db.transaction() as conn:
        # The column list is db.insert_artifact's; run here so the row and the run's link
        # commit together (tests/test_research_executor.py checks the two stay alike).
        conn.execute(
            """INSERT INTO artifacts
                   (id, user_id, filename, content_type, size_bytes, sha256,
                    storage_path, artifact_type, extraction_status,
                    extracted_text, extraction_note, integrity_check, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            row,
        )
        research_runs.link_artifact(conn, run_id, row[0])
