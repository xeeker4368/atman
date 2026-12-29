"""The vector-store boundary, and the ChromaDB implementation behind it.

The chunking pipeline needs somewhere to put an embedding. It must not need to
know *where*. This module is that seam: a narrow protocol, a real store, and a
null store that keeps nothing.

**The null store is deliberately loud about being a null store.** A no-op that
reports success is the failure pattern this project keeps designing against, so
``indexes_vectors`` is part of the protocol and the chunking pipeline reports it,
keeping "the chunk was written" and "the chunk is vector-retrievable" separate
claims.

**Paths resolve at call time**, and stores are cached per resolved path rather
than globally. A module-level client bound at import is unreachable by test
patching — the mechanism that had the reference build's suite writing into its
production store for weeks.
"""

from __future__ import annotations

import logging
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable

from program import config

logger = logging.getLogger(__name__)

#: One collection, named once. The go-live wipe and any rebuild both key on it.
COLLECTION_NAME = "chunks"


@runtime_checkable
class VectorStore(Protocol):
    """What the chunking pipeline needs from a vector store."""

    #: Whether this store actually persists vectors. False for the null store.
    indexes_vectors: bool

    def upsert(self, chunk_id: str, vector: list[float], metadata: dict[str, Any]) -> None:
        """Store a vector under ``chunk_id``, replacing any existing one."""
        ...

    def delete(self, chunk_id: str) -> None:
        """Remove a vector. Absent ids are not an error."""
        ...

    def has(self, chunk_id: str) -> bool:
        """Whether a vector exists for this id. Used by reconciliation."""
        ...

    def query(
        self,
        vector: list[float],
        n_results: int = 10,
        ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Nearest neighbours. Task 1.5 consumes this; nothing else should.

        ``ids``, when given, restricts the search to those chunk ids — the
        allow-list task 1.5's time filter uses to pre-filter the vector leg
        (design D5). ``None`` means no restriction; an **empty** sequence means
        nothing is allowed and yields no results, which is a real state the
        time filter can produce and must not be confused with "unfiltered".
        """
        ...


class VectorDimensionError(RuntimeError):
    """A vector was the wrong width for the configured store.

    Distinct from ``ollama.EmbeddingDimensionError``, which catches a bad vector
    as it leaves the model. This catches one as it reaches the store — the last
    point before it would define, or violate, the collection's width.
    """


class NullVectorStore:
    """Accepts vectors and keeps none of them.

    Retained after ChromaDB landed because tests want a store that provably
    holds nothing, and because it makes "no vectors were written" expressible
    rather than merely observed.

    ``has()`` returns False for everything, which is honest — it holds nothing —
    and is exactly what makes reconciliation pick every chunk up.
    """

    indexes_vectors = False

    def upsert(self, chunk_id: str, vector: list[float], metadata: dict[str, Any]) -> None:
        return None

    def delete(self, chunk_id: str) -> None:
        return None

    def has(self, chunk_id: str) -> bool:
        return False

    def query(
        self,
        vector: list[float],
        n_results: int = 10,
        ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Always empty, in Chroma's result shape.

        It holds nothing, so it finds nothing. The shape matters: retrieval
        reads ``result["ids"][0]`` and must not need to special-case which store
        it was handed.
        """
        return {"ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]]}


class ChromaVectorStore:
    """Vectors in a local, on-disk ChromaDB collection.

    **Dimension is checked here, before Chroma sees the vector.** Chroma infers a
    collection's width from the first vector written to it and then enforces that
    width — so a wrong-width vector arriving first would silently define the
    collection wrongly, and every correct vector afterwards would be rejected
    against it. Checking against the configured dimension first means the
    collection can only ever be defined by a vector of the expected width.

    That is a second line: ``ollama.embed()`` already asserts the width as the
    vector leaves the model. This one exists because a vector can reach a store
    from somewhere other than a fresh embed call — a reconciliation pass, a
    future backfill — and the collection's width is defined exactly once, by
    whatever arrives first.

    Cosine distance, set at creation. It is a property of the collection, not of
    a query, so changing it later means rebuilding.
    """

    indexes_vectors = True

    def __init__(self, path: str, collection_name: str = COLLECTION_NAME):
        self.path = path
        self.collection_name = collection_name
        self._open()

    def _open(self) -> None:
        """Build this store's client and collection. Also the recovery's second half."""
        import chromadb

        path, collection_name = self.path, self.collection_name
        self._client = chromadb.PersistentClient(path=path)
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            # We supply our own vectors from Ollama. Leaving this unset would
            # have Chroma silently embed text with its own bundled model.
            embedding_function=None,
            metadata={"hnsw:space": "cosine"},
        )

    def _recover_stale_reader(self) -> None:
        """Rebuild this store's view of the collection after another process wrote.

        **B23.** A process that has queried the collection keeps a stale view of
        it once another process upserts: either every later query raises
        ``InternalError`` (when nothing was on disk at the first query), or — and
        this one is silent — the new vectors are simply never returned.

        Both are cured by the same two steps, and **both steps are needed**,
        measured: clearing Chroma's shared system cache alone leaves this object
        holding the old collection, and rebuilding the client alone gets handed
        the same cached system back.

        ``SharedSystemClient.clear_system_cache()`` is an **internal** Chroma API
        (a static method that empties two class-level dicts). That is why chromadb
        is pinned, and why ``tests/test_vectors.py`` fails loudly if the attribute
        stops existing. It is process-wide: it drops every cached Chroma system,
        which in this application is only ours.
        """
        from chromadb.api.shared_system_client import SharedSystemClient

        SharedSystemClient.clear_system_cache()
        self._open()

    def _check_dimension(self, chunk_id: str, vector: list[float]) -> None:
        expected = config.expected_embedding_dimension()
        if len(vector) != expected:
            raise VectorDimensionError(
                f"refusing to store a {len(vector)}-dimension vector for chunk "
                f"{chunk_id}: the collection is for {expected} dimensions "
                f"(embedding.expected_dimension). Either the embedding model "
                f"changed or that setting is wrong; storing this would define "
                f"or corrupt the collection's width."
            )

    def upsert(self, chunk_id: str, vector: list[float], metadata: dict[str, Any]) -> None:
        self._check_dimension(chunk_id, vector)
        # Chroma metadata values must be scalars; drop Nones rather than sending
        # them, since a None user_id is absence, not a value to index on.
        clean = {k: v for k, v in metadata.items() if v is not None}
        # An *empty* dict is rejected outright ("Expected metadata to be a
        # non-empty dict") while omitting it is fine — verified against the
        # library. A chunk whose metadata is entirely absent is legitimate, so
        # this must not be a crash.
        self._collection.upsert(
            ids=[chunk_id],
            embeddings=[vector],
            metadatas=[clean] if clean else None,
        )

    def delete(self, chunk_id: str) -> None:
        self._collection.delete(ids=[chunk_id])

    def has(self, chunk_id: str) -> bool:
        return bool(self._collection.get(ids=[chunk_id])["ids"])

    def count(self) -> int:
        """How many vectors the collection holds. For reporting and reconciliation."""
        return self._collection.count()

    #: Chroma's own empty-result shape, returned without calling it.
    _EMPTY: dict[str, Any] = {
        "ids": [[]], "distances": [[]], "metadatas": [[]], "documents": [[]],
    }

    def query(
        self,
        vector: list[float],
        n_results: int = 10,
        ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Nearest neighbours, optionally restricted to an id allow-list.

        Two Chroma behaviours are handled here because both were found by
        running it, and both would otherwise surface as crashes in retrieval:

        1. **An id the collection does not hold raises ``InternalError``** —
           not "no match", a hard failure. A chunk row can legitimately exist
           with no vector (exactly what ``reconcile.py`` repairs), so an
           allow-list built from the ``chunks`` table can contain such ids.
           ``get()`` tolerates missing ids and returns only what exists, so it
           is used to sanitise the list first. Retrieval must degrade when a
           vector is missing, never crash.
        2. **``get(ids=[])`` raises ``ValueError``**, so an empty allow-list is
           short-circuited before it reaches Chroma at all.

        ``n_results`` is clamped by Chroma to the collection size, so
        over-asking is safe and needs no guard here.

        **A stale reader is recovered once** (B23, see
        :meth:`_recover_stale_reader`). A second failure propagates, and
        ``retrieval._vector_leg`` degrades the leg rather than the turn.
        """
        import chromadb.errors

        try:
            return self._query(vector, n_results, ids)
        except chromadb.errors.InternalError as exc:
            logger.warning(
                "the vector store's reader was stale (another process wrote "
                "vectors); clearing Chroma's system cache, reopening and retrying "
                "once: %s", exc,
            )
            self._recover_stale_reader()
            return self._query(vector, n_results, ids)

    def _query(
        self,
        vector: list[float],
        n_results: int,
        ids: Sequence[str] | None,
    ) -> dict[str, Any]:
        if ids is None:
            return self._collection.query(
                query_embeddings=[vector], n_results=n_results
            )

        allowed = list(dict.fromkeys(ids))
        if not allowed:
            return dict(self._EMPTY)

        present = self._collection.get(ids=allowed)["ids"]
        if not present:
            return dict(self._EMPTY)

        return self._collection.query(
            query_embeddings=[vector], n_results=n_results, ids=present
        )


# ---------------------------------------------------------------------------
# Store selection
# ---------------------------------------------------------------------------


def chroma_path() -> str:
    """Where the collection lives. Resolved at call time, never cached."""
    return str(config.data_dir() / "chromadb")


REBUILD_COMMAND = "python -m scripts.reconcile_vectors --rebuild"

#: The signals a crash in native code ends a process with.
CRASH_SIGNALS = (signal.SIGSEGV, signal.SIGBUS, signal.SIGABRT, signal.SIGILL, signal.SIGTRAP,
                 signal.SIGFPE)
#: Code for a child process that may crash on a damaged store. macOS shows a crash dialog when one
#: of those signals kills a process, so there the process exits instead, with the signal's number
#: as its exit code. C's own ``_exit`` is the handler, because Python would only run one after the
#: crashing instruction, which never finishes. If this cannot be set up, the crash is ordinary.
CRASH_QUIETLY = f"""
try:
    import ctypes
    _c = ctypes.CDLL(None)
    _c.signal.argtypes, _c.signal.restype = [ctypes.c_int, ctypes.c_void_p], ctypes.c_void_p
    for _number in {tuple(int(s) for s in CRASH_SIGNALS)}:
        _c.signal(_number, ctypes.cast(_c._exit, ctypes.c_void_p))
except Exception:
    pass
"""
#: Opens a store exactly as this module does, and reads it, in another process.
_OPEN_AND_COUNT = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from program.memory.vectors import ChromaVectorStore as Store; "
    "print(Store(sys.argv[2]).count())")
#: Far above the 0.4 s measured. A store that is only slow is opened anyway: see below.
_CHECK_TIMEOUT_SECONDS = 60


class VectorStoreDamaged(RuntimeError):
    """The vector store cannot be opened. Operator text; the entity never sees it."""


def check_opens() -> None:
    """Raise :class:`VectorStoreDamaged` if opening the store kills or fails a process.

    Review finding 22. A process killed during a vector write can leave a store that makes
    Chroma's native code crash whoever opens it, before any ``except`` can run. So the first one
    to try is a child process. Call it with the store lock held, before
    :func:`get_vector_store`. A store that does not exist yet is not opened.

    A check that runs out of time says nothing about the store, so it is logged and not refused.
    """
    path = Path(chroma_path())
    if _override is not None or not path.is_dir() or not any(path.iterdir()):
        return
    root = str(Path(__file__).resolve().parents[2])
    try:
        tried = subprocess.run(
            [sys.executable, "-c", CRASH_QUIETLY + _OPEN_AND_COUNT, root, str(path)],
            capture_output=True, text=True, timeout=_CHECK_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning("the vector store at %s was not checked: opening it took over %d s", path,
                       _CHECK_TIMEOUT_SECONDS)
        return
    if tried.returncode == 0:
        return
    said = tried.stderr.strip().splitlines()
    crashed = tried.returncode < 0 or tried.returncode in CRASH_SIGNALS  # killed, or CRASH_QUIETLY
    why = (f"the process that tried was killed by signal {abs(tried.returncode)}"
           if crashed else said[-1][:200] if said else "no reason given")
    raise VectorStoreDamaged(
        f"The vector store at {path} cannot be opened ({why}). No memory is lost: the databases "
        f"hold everything and the vectors can be made again. With the server stopped and Ollama "
        f"running, run:  {REBUILD_COMMAND}")


_override: VectorStore | None = None
_cache: dict[str, ChromaVectorStore] = {}


def get_vector_store() -> VectorStore:
    """The store the pipeline writes through.

    Defaults to ChromaDB at the configured data directory, built on first use
    and cached **per resolved path** — so redirecting the data directory, as
    tests do, produces a different store rather than reusing one pointed at the
    real one.
    """
    if _override is not None:
        return _override
    path = chroma_path()
    if path not in _cache:
        _cache[path] = ChromaVectorStore(path)
    return _cache[path]


def set_vector_store(store: VectorStore | None) -> None:
    """Force a specific store, or pass None to fall back to the default."""
    global _override
    _override = store


def reset_vector_store() -> None:
    """Drop the override and every cached client. Used between tests."""
    global _override
    _override = None
    _cache.clear()


def forget_stores() -> None:
    """:func:`reset_vector_store`, and Chroma's own per-path cache with it.

    For a path whose folder was moved away: without the second half, a process that had opened it
    is handed the old store back for the new folder. The internal call is the one
    ``_recover_stale_reader`` explains.
    """
    from chromadb.api.shared_system_client import SharedSystemClient

    reset_vector_store()
    SharedSystemClient.clear_system_cache()
