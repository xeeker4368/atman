"""Storing an uploaded file and putting its text into memory. Task 2.6.

Design of record: ``docs/INGESTION_DESIGN.md``. This module is the orchestration
— store the bytes, extract, record the artifact, chunk and index — with the HTTP
shape in ``program/api/routes/upload.py``, the same split the chat endpoint has.

The chunking path is its own, and why
-------------------------------------
Extracted text lands in the **same ``chunks`` table**, indexed the same way, and
retrieval needs no change for it (I4). What does not transfer is
``chunking.py``: its entry points are turn-shaped — turn-preserving boundaries,
an 8-turn coherence cap, ``first_message_id``/``last_message_id`` ranges. A
document has no turns, and pushing one through that path would mean inventing
messages that were never said.

So the pieces are reused rather than the pipeline: ``splitting.py`` for
boundaries (already generic — paragraph, then line, then sentence, then
whitespace, hard cut last, all in ``str`` space so multi-byte characters
survive), ``chunking.target_chars`` for size so a document chunk and a
conversation chunk are comparable when they compete for the same retrieval slot,
and ``db.insert_chunk(conversation_id=None, artifact_id=...)``.

**Embed before write**, matching ``chunking.py``: a chunk that cannot be
embedded is not written at all, so a failure leaves the store untouched rather
than half-indexed.

Two security properties, held here
----------------------------------
* **The client's filename never becomes a path.** ``storage_path`` is built from
  a generated id; ``filename`` is recorded for display only. A file called
  ``../../program/integrity/soul.md`` is inert here because nothing joins it to
  a directory.
* **The content type is detected from the bytes**, not read from the upload
  header, which whoever is uploading controls. Same reasoning as ``web_fetch``
  validating a resolved address rather than a hostname.

The governance blocklist is its own module, ``blocklist.py``, and is checked
here before a single byte is written. It matches on **content**, because an
upload arrives as bytes with a name the client chose — see that module for why a
path check cannot work at this seam and how the directory rule still drives it.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import logging
import threading
import uuid
from dataclasses import dataclass, field

from program import config
from program.artifacts import blocklist, images, indexing, kinds
from program.artifacts import extract as extraction
from program.artifacts.extract import ExtractionStatus
from program.engine import ollama, prompt, turn_locks
from program.memory import db

logger = logging.getLogger(__name__)

#: Provenance for a chunk that came from an uploaded file (INGESTION_DESIGN O1).
#:
#: ``working.sql`` names ``program/memory/provenance.py`` as the vocabulary's
#: owner and that module does not exist yet — task 1.7 has not landed — so these
#: two constants sit here beside ``chunking.py``'s ``conversation``/``firsthand``
#: pair, in the same shape, for 1.7 to collect when it arrives.
#:
#: ``secondhand`` rather than ``firsthand`` because an uploaded document is not
#: the entity's own experience: someone handed it over, and what it says is the
#: document's claim, not a thing that happened here. Nothing reads the value —
#: `test_source_trust_does_not_change_ranking` rewrites every chunk's trust and
#: asserts ranking is byte-identical — so this is a record, not a lever.
#: Phase 4 P0 moved the authority for these to ``kinds.py``, where the storage
#: root lives too, so one kind cannot have its vocabulary in one file and its
#: directory in another. They stay exported here because callers and tests refer
#: to them by these names; the values are the registry's.
SOURCE_TYPE = kinds.kind("upload").source_type
SOURCE_TRUST = kinds.kind("upload").source_trust

#: What kind of artifact an upload is. Decision #10 uses the same column for
#: ``creative_writing``; Phase 4 adds generated images.
ARTIFACT_TYPE = "upload"


class IngestionError(RuntimeError):
    """The file could not be ingested."""


class FileTooLargeError(IngestionError):
    """Over ``ingestion.max_upload_bytes``."""


class DescriptionBusyError(IngestionError):
    """A turn is running, so an image cannot be described now. Nothing is stored."""


class DescriptionFailedError(IngestionError):
    """The model call that describes an image failed. Nothing is stored, so a retry works."""


#: What an uploaded image is recorded as (decision #47, U1).
IMAGE_ARTIFACT_TYPE = "uploaded_image"

#: The fixed, system-authored instruction for an image's description (U1). Prompt-facing:
#: ``prompt.check_authored_text`` runs over it before every call.
DESCRIPTION_INSTRUCTION = (
    "Describe this image plainly: say what is visible in it. If there is any visible "
    "text, transcribe it exactly as written. Do not guess who any person in it is. "
    "Where you are unsure of something, say that you are unsure."
)

#: The user turn the image is attached to. Fixed, so the filename (untrusted) never reaches
#: this call.
DESCRIPTION_REQUEST = "Describe this image."


@dataclass
class IngestResult:
    """What ingesting one file did."""

    artifact_id: str
    filename: str
    content_type: str
    size_bytes: int
    extraction_status: str
    extraction_note: str | None = None
    chars_extracted: int = 0
    truncated: bool = False
    chunks_written: int = 0
    chunk_ids: list[str] = field(default_factory=list)
    duplicate_of: str | None = None

    @property
    def indexed(self) -> bool:
        return self.chunks_written > 0


def _storage_path(artifact_id: str, artifact_type: str = ARTIFACT_TYPE) -> tuple[str, object]:
    """``(relative_path, absolute_path)`` for a new artifact.

    Delegates to ``kinds.storage_path``, which owns the sharding and the
    per-kind root (Phase 4 Q1). The sharding is unchanged — two hex characters of
    the generated id, never anything the client sent — and for ``upload`` the root
    is still ``config.artifact_dir()``, so nothing about this path moved.
    """
    return kinds.storage_path(artifact_type, artifact_id)


def _index_text(
    artifact_id: str, user_id: str, text: str, artifact_type: str
) -> tuple[int, list[str]]:
    """Chunk, embed and store an ingested file's extracted text.

    Delegates to ``indexing.index_text``, which Phase 4 A3 extracted from this
    function so generated images could use the same pipeline with their own
    provenance instead of a second copy of it. For an upload ``kinds`` supplies the
    same ``file``/``secondhand`` pair this module hardcoded before.

    ``artifact_type`` is passed through rather than fixed to ``ARTIFACT_TYPE``
    (merged-queue item 22a): ``ingest()`` used the caller's type for the path and
    the row but indexed under ``upload`` regardless, so any other type would have
    written a row and chunks disagreeing about provenance — the state
    ``indexing.index_text`` exists to make impossible.
    """
    return indexing.index_text(artifact_id, user_id, text, artifact_type)


#: Serialises every upload's duplicate check and row insert, in this process (a single worker).
_CHECK_AND_INSERT = threading.Lock()


def _duplicate(existing) -> IngestResult:
    """The result for a byte-identical re-upload: the existing row, nothing new written."""
    logger.info("artifact %s re-uploaded; returning the existing row", existing["id"])
    return IngestResult(
        artifact_id=existing["id"],
        filename=existing["filename"],
        content_type=existing["content_type"],
        size_bytes=existing["size_bytes"],
        extraction_status=existing["extraction_status"],
        extraction_note=existing["extraction_note"],
        chars_extracted=len(existing["extracted_text"] or ""),
        chunks_written=len(db.get_artifact_chunks(existing["id"])),
        duplicate_of=existing["id"],
    )


def _describe(copy: images.ModelCopy) -> tuple[str, str]:
    """``(description, model)``: one model call with the downscaled copy attached.

    Raises :class:`DescriptionBusyError` when any turn is running (Ollama serves one model,
    and a reply must not wait on a description), and :class:`DescriptionFailedError` when the
    call fails or returns nothing.
    """
    prompt.check_authored_text(DESCRIPTION_INSTRUCTION, "image description instruction")
    prompt.check_authored_text(DESCRIPTION_REQUEST, "image description request")
    if turn_locks.any_held():
        raise DescriptionBusyError("a reply is being written; the image was not described.")
    messages = [
        {"role": "system", "content": DESCRIPTION_INSTRUCTION},
        {"role": "user", "content": DESCRIPTION_REQUEST,
         "images": [base64.b64encode(copy.data).decode("ascii")]},
    ]
    try:
        response = ollama.chat(
            messages, timeout=config.ingestion_image_description_timeout_seconds())
    except ollama.OllamaError as exc:
        raise DescriptionFailedError(f"the image could not be described: {exc}") from None
    description = ((response.get("message") or {}).get("content") or "").strip()
    if not description:
        raise DescriptionFailedError("the image could not be described: the reply was empty.")
    return description, response.get("model") or config.chat_model()


def _unread_image_note(content_type: str, exc: images.ImageError) -> str:
    """Why a PNG or JPEG was stored without a description. It keeps today's treatment."""
    if isinstance(exc, images.ImageOverCapError):
        size = f"{exc.pixels:,} pixels" if exc.pixels is not None else "too many pixels to count"
        return (f"{content_type} is stored but not read: the image has {size}, over the "
                f"{exc.cap:,}-pixel limit, so it was not described.")
    return (f"{content_type} is stored but not read: it could not be decoded as an image, "
            f"so it was not described.")


def _ingest_image(
    data: bytes, filename: str, user_id: str, digest: str, content_type: str,
    copy: images.ModelCopy,
) -> IngestResult:
    """A PNG or JPEG (decision #47, U1) that decoded within the pixel cap: described once, at
    upload, then indexed. One that did not keeps today's ``metadata_only`` treatment, in
    :func:`ingest`.

    **Nothing is written unless a description exists**: a failed or refused model call
    leaves no file, no row and no chunks, so a retry starts clean. The lock is **never held
    across the model call**: it is taken for the duplicate check, released, and taken again
    for a second duplicate check and the insert, so an identical upload that finished while
    this one was being described is returned rather than described and stored twice.
    """
    with _CHECK_AND_INSERT:
        existing = db.get_artifact_by_hash(digest, user_id)
    if existing is not None:
        return _duplicate(existing)

    description, model = _describe(copy)
    note = f"A description of the image, written by the model {model} at upload."

    with _CHECK_AND_INSERT:
        existing = db.get_artifact_by_hash(digest, user_id)
        if existing is not None:
            return _duplicate(existing)
        artifact_id = uuid.uuid4().hex
        relative, absolute = _storage_path(artifact_id, IMAGE_ARTIFACT_TYPE)
        absolute.write_bytes(data)
        db.insert_artifact(
            artifact_id=artifact_id,
            user_id=user_id,
            filename=filename,
            content_type=content_type,
            size_bytes=len(data),
            sha256=digest,
            storage_path=relative,
            artifact_type=IMAGE_ARTIFACT_TYPE,
            extraction_status=ExtractionStatus.EXTRACTED.value,
            extracted_text=description,
            extraction_note=note,
        )

    written, chunk_ids = _index_text(artifact_id, user_id, description, IMAGE_ARTIFACT_TYPE)
    logger.info("ingested image %s (%s, %d bytes) as %s: described by %s, %d chunk(s)",
                filename, content_type, len(data), artifact_id[:8], model, written)
    return IngestResult(
        artifact_id=artifact_id,
        filename=filename,
        content_type=content_type,
        size_bytes=len(data),
        extraction_status=ExtractionStatus.EXTRACTED.value,
        extraction_note=note,
        chars_extracted=len(description),
        chunks_written=written,
        chunk_ids=chunk_ids,
    )


def _index_unindexed_duplicate(result: IngestResult) -> IngestResult:
    """Index a re-uploaded file whose first indexing failed (review finding 5).

    The row is written before indexing, so an embedding failure left a stored file with
    extracted text and no chunks, and the duplicate check then returned that row for every
    later upload of the same bytes: nothing could repair it. Here, a duplicate whose row is
    ``extracted`` with text and **no chunk rows** is indexed now. ``only_if_unindexed``
    re-checks inside the insert's transaction, so two overlapping re-uploads index it once
    (the loser's ``ArtifactAlreadyIndexed`` is reported as the existing count). A row that
    has chunks is left alone. An embedding failure raises, as a first upload's does.
    """
    row = db.get_artifact(result.duplicate_of)
    text = (row["extracted_text"] or "") if row is not None else ""
    if (row is None or row["extraction_status"] != ExtractionStatus.EXTRACTED.value
            or not text.strip() or db.get_artifact_chunks(row["id"])):
        return result
    try:
        written, chunk_ids = indexing.index_text(
            row["id"], row["user_id"], text, row["artifact_type"], only_if_unindexed=True)
    except db.ArtifactAlreadyIndexed:
        return dataclasses.replace(
            result, chunks_written=len(db.get_artifact_chunks(row["id"])))
    logger.info("artifact %s re-uploaded with no chunks; indexed %d chunk(s)",
                row["id"][:8], written)
    return dataclasses.replace(result, chunks_written=written, chunk_ids=chunk_ids)


def ingest(
    data: bytes,
    filename: str,
    user_id: str,
    *,
    artifact_type: str = ARTIFACT_TYPE,
) -> IngestResult:
    """Store one uploaded file, extract what can be read, index what was read.

    ``filename`` is recorded and never used as a path. The content type is
    detected from ``data``; any type the caller was told is ignored.

    A byte-identical re-upload returns the existing row; if that row was never indexed
    (its first indexing failed) it is indexed now, after the upload lock is released
    (:func:`_index_unindexed_duplicate`).
    """
    result = _store(data, filename, user_id, artifact_type=artifact_type)
    if result.duplicate_of is not None:
        result = _index_unindexed_duplicate(result)
    return result


def _store(
    data: bytes,
    filename: str,
    user_id: str,
    *,
    artifact_type: str = ARTIFACT_TYPE,
) -> IngestResult:
    """:func:`ingest`'s body: store, extract and index one file, or return its duplicate."""
    limit = config.ingestion_max_upload_bytes()
    if len(data) > limit:
        raise FileTooLargeError(
            f"{filename!r} is {len(data):,} bytes, over the {limit:,}-byte "
            f"limit. That limit bounds extraction time and the number of "
            f"embedding calls one upload can cost."
        )
    if not data:
        raise IngestionError(f"{filename!r} is empty.")

    digest = hashlib.sha256(data).hexdigest()
    # Before anything is written, and before the duplicate check: a governance
    # file must not reach the disk, the artifacts table, or the chunk store even
    # transiently. Raises GovernanceFileError, which is deliberately not an
    # IngestionError subclass — the route maps it to its own fixed response.
    blocklist.check(data, digest)

    content_type = extraction.detect_content_type(data, filename)
    unread_image_note = None
    if artifact_type == ARTIFACT_TYPE and images.is_accepted(content_type):
        try:
            copy = images.prepare_for_model(data, content_type)
        except images.ImageError as exc:
            # Undecodable or over the pixel cap: stored metadata_only exactly as before, with
            # the reason on the record, and never described.
            unread_image_note = _unread_image_note(content_type, exc)
        else:
            return _ingest_image(data, filename, user_id, digest, content_type, copy)

    # The duplicate check and the row insert are one step. Without this, two identical uploads
    # that overlap both pass the check and both insert (B9). The route runs ingest in a worker
    # thread so it does not block the event loop; that is what makes the overlap possible, so the
    # lock goes in with it. Held through extraction and the insert, never through embedding.
    with _CHECK_AND_INSERT:
        existing = db.get_artifact_by_hash(digest, user_id)
        if existing is not None:
            # Byte-identical re-upload. Recorded rather than re-indexed: embedding
            # the same text twice would put two copies in competition for the same
            # retrieval slots. One with no chunks is indexed by ingest(), after this lock.
            return _duplicate(existing)

        artifact_id = uuid.uuid4().hex
        relative, absolute = _storage_path(artifact_id, artifact_type)
        absolute.write_bytes(data)

        result = extraction.extract(data, content_type)
        if unread_image_note is not None:
            result = dataclasses.replace(result, note=unread_image_note)

        db.insert_artifact(
            artifact_id=artifact_id,
            user_id=user_id,
            filename=filename,
            content_type=content_type,
            size_bytes=len(data),
            sha256=digest,
            storage_path=relative,
            artifact_type=artifact_type,
            extraction_status=result.status.value,
            extracted_text=result.text or None,
            extraction_note=result.note,
        )

    written, chunk_ids = 0, []
    if result.status is ExtractionStatus.EXTRACTED and result.text.strip():
        written, chunk_ids = _index_text(
            artifact_id, user_id, result.text, artifact_type
        )

    logger.info(
        "ingested %s (%s, %d bytes) as %s: %s, %d chunk(s)",
        filename, content_type, len(data), artifact_id[:8],
        result.status.value, written,
    )
    return IngestResult(
        artifact_id=artifact_id,
        filename=filename,
        content_type=content_type,
        size_bytes=len(data),
        extraction_status=result.status.value,
        extraction_note=result.note,
        chars_extracted=len(result.text),
        truncated=result.truncated,
        chunks_written=written,
        chunk_ids=chunk_ids,
    )
