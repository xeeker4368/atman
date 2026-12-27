"""Database layer: two SQLite stores, written atomically together.

Two databases with different jobs:

* ``archive.db``  — the durable record. Append-only, two tables, shape frozen,
  never migrated. What actually happened.
* ``working.db``  — operational, partly derived. Migrated freely. **Not**
  rebuildable from the archive: roles and password hashes, correction links,
  notes and approvals, upload rows and image descriptions, gate verdicts and
  settings exist only here (``schema/working.sql`` lists them). Restore means
  bringing back the pair of databases from one backup.

**Why the writes are atomic across both.** A message that reached one store and
not the other is a memory the system is wrong about, in one of two directions:
either the archive has a turn the operational store cannot see, or the
operational store shows a turn the durable record never kept. Both are silent.
So a message is written inside a single transaction over a connection that has
the archive ``ATTACH``ed, and either both rows land or neither does.

**Why DELETE journaling and not WAL.** SQLite only guarantees atomicity across
attached databases when no participating database is in WAL mode; in WAL the
commit is atomic within each database separately, which is exactly the
half-written state this design exists to prevent. WAL would be the faster
choice, and it is deliberately not taken. Do not switch this without re-reading
the SQLite documentation on atomic commit across attached databases.

**Foreign keys do not span attached databases** in SQLite, so the archive has
none pointing into working and vice versa. The two stores are joined by
convention on shared ids, not by constraint.

The entity never reads either database directly. These serve retrieval, the
operator, and background processes.
"""

from __future__ import annotations

import functools
import json
import logging
import random
import sqlite3
import time
import uuid
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

from program import config

logger = logging.getLogger(__name__)

T = TypeVar("T")

SCHEMA_DIR = Path(__file__).resolve().parent / "schema"


def archive_path() -> Path:
    """Location of archive.db. Resolved at call time, never cached."""
    return config.data_dir() / "archive.db"


def working_path() -> Path:
    """Location of working.db. Resolved at call time, never cached."""
    return config.data_dir() / "working.db"


def now_iso() -> str:
    """Current UTC time as an ISO-8601 string. One definition, used everywhere."""
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def _read_schema(name: str) -> str:
    return (SCHEMA_DIR / name).read_text(encoding="utf-8")


def _configure(conn: sqlite3.Connection) -> None:
    conn.row_factory = sqlite3.Row
    # DELETE, not WAL — see the module docstring. This is load-bearing.
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA foreign_keys = ON")


def _connect_archive_only() -> sqlite3.Connection:
    """Direct connection to archive.db. Used for initialisation only."""
    conn = sqlite3.connect(str(archive_path()), timeout=config.db_busy_timeout_seconds())
    _configure(conn)
    return conn


def _connect_working_only() -> sqlite3.Connection:
    """Direct connection to working.db. Used for initialisation and migration."""
    conn = sqlite3.connect(str(working_path()), timeout=config.db_busy_timeout_seconds())
    _configure(conn)
    return conn


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    """Working database with the archive attached as ``archive``.

    This is the normal way to touch the stores. The attachment is what makes a
    cross-store write a single transaction.
    """
    conn = sqlite3.connect(str(working_path()), timeout=config.db_busy_timeout_seconds())
    _configure(conn)
    conn.execute("ATTACH DATABASE ? AS archive", (str(archive_path()),))
    # The attached database carries its own journal mode and needs setting too;
    # a WAL archive would silently break the atomicity guarantee above.
    conn.execute("PRAGMA archive.journal_mode = DELETE")
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction(*, write_first: bool = False) -> Iterator[sqlite3.Connection]:
    """A connection inside an explicit transaction, committed or rolled back.

    Python's sqlite3 opens transactions implicitly and inconsistently depending
    on statement type, which makes "did that roll back?" hard to answer. Being
    explicit here means a failure part-way through a multi-store write leaves
    nothing behind.

    ``write_first`` takes the write lock on both stores before the body runs, working
    first (``BEGIN IMMEDIATE``). **Every writer of the archive passes it**, so two of
    them queue. With a plain ``BEGIN`` each took its locks as its statements needed
    them, and two saves could each hold what the other was waiting for: both then
    waited out the whole ``busy_timeout`` (measured 2026-12-26, 10 to 21 seconds).
    It is not the default: a body that writes through a second connection (the
    entity's row, on first use) would then wait on itself.

    The rollback runs only when a transaction is open. ``BEGIN IMMEDIATE`` can fail
    on a held lock with none open, and a failing ``ROLLBACK`` would replace the lock
    error that ``retry_on_locked`` has to see.
    """
    with connection() as conn:
        try:
            conn.execute("BEGIN IMMEDIATE" if write_first else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


# ---------------------------------------------------------------------------
# Write contention
# ---------------------------------------------------------------------------

#: SQLite's lock-contention messages. Matched on text because the sqlite3 module
#: surfaces SQLITE_BUSY and SQLITE_LOCKED as a bare ``OperationalError`` with no
#: distinguishing code.
_LOCK_MESSAGES = ("database is locked", "database table is locked")


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    text = str(exc).lower()
    return any(message in text for message in _LOCK_MESSAGES)


def retry_on_locked(fn: Callable[..., T]) -> Callable[..., T]:
    """Retry a write that lost a lock race, until a wall-clock deadline.

    **Why this exists.** Measured: writer-vs-writer contention is absorbed
    by ``busy_timeout`` (0 failures in 320 concurrent writes; writers of both stores
    also need ``write_first``, see :func:`transaction`), but a lock held *longer*
    than the timeout fails ~8% of writes. ``ops/backup.py``
    creates exactly that shape, holding a read transaction across both stores
    for the length of a snapshot. The failure is transient by construction — the
    holder will finish — so retrying matches the failure's nature.

    **Why it wraps whole functions rather than living in ``transaction()``.** A
    ``@contextmanager`` cannot replay its caller's body: by the time ``__exit__``
    sees the exception the body has already run. And the failures land *inside*
    the body and at ``COMMIT`` (measured), not during connection setup, so there
    is no earlier point to retry from. Each decorated function is already a
    self-contained unit of work.

    **Why this cannot break the atomicity guarantee.** Retry runs entirely
    outside ``transaction()``: it only sees the exception after the context
    manager has committed or rolled back and ``connection()``'s ``finally`` has
    closed the connection. It never observes or resumes a half-open transaction,
    and each attempt opens a *fresh* connection that re-``ATTACH``es and
    re-applies both journal-mode pragmas. Nothing about the transaction's
    semantics, the ``ATTACH``, or the ``DELETE`` journaling choice changes —
    retry changes how many transactions are attempted, never what one does.

    **Only lock errors are retried.** ``sqlite3.IntegrityError`` in particular
    must not be: ``insert_chunk`` relies on a duplicate-index violation as the
    arbiter between two concurrent writers, so retrying it would spin on a real
    conflict. Other ``OperationalError``s (``no such table``) are permanent.

    **A ``COMMIT`` that raises ``SQLITE_BUSY`` did not commit.** In rollback-journal
    mode it failed to take the exclusive lock, the transaction stays open, and
    ``transaction()`` rolls it back — so a retry cannot duplicate a write that
    already landed.

    **Not applied to migrations.** ``run_working_migrations()`` calls arbitrary
    ``migration.apply(conn)`` and mutates Python state inside its ``with`` block,
    which a rollback cannot undo. It also runs once, single-threaded, at startup.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        deadline = config.db_write_retry_deadline_seconds()
        base = config.db_write_retry_base_delay_seconds()
        started = time.monotonic()
        attempt = 0

        while True:
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                if not _is_lock_error(exc):
                    raise
                elapsed = time.monotonic() - started
                remaining = deadline - elapsed
                if remaining <= 0:
                    logger.warning(
                        "%s gave up after %.1fs of lock contention (%d retries): %s",
                        fn.__name__, elapsed, attempt, exc,
                    )
                    raise

                attempt += 1
                delay = min(base * (2 ** (attempt - 1)), _RETRY_DELAY_CAP)
                delay *= 0.5 + random.random()          # +/-50% jitter
                delay = min(delay, remaining)
                logger.warning(
                    "%s hit lock contention (attempt %d, %.1fs elapsed); "
                    "retrying in %.2fs: %s",
                    fn.__name__, attempt, elapsed, delay, exc,
                )
                time.sleep(delay)

    return wrapper


#: Longest single backoff sleep. JUDGMENT value — the common case is a lock
#: about to free, so sleeping longer than this mostly adds latency.
_RETRY_DELAY_CAP = 1.0


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------


class ArchiveGuardError(RuntimeError):
    """``archive.db``'s triggers are not the guards ``archive.sql`` defines (decision #51)."""


def _normalised_sql(sql: str) -> str:
    return " ".join(sql.split())


def expected_archive_guards() -> dict[str, str]:
    """Trigger name to normalised SQL, as ``archive.sql`` defines them.

    Read by building the file in an in-memory database, so the comparison sees exactly what
    SQLite stores (``IF NOT EXISTS`` is not kept) rather than a parse of the file.
    """
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(_read_schema("archive.sql"))
        rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'").fetchall()
    finally:
        conn.close()
    return {name: _normalised_sql(sql) for name, sql in rows}


def verify_archive_guards(conn: sqlite3.Connection, schema: str = "main") -> None:
    """Refuse an archive whose triggers are not exactly the guards in ``archive.sql``.

    ``init_databases()`` runs ``archive.sql`` first, so ``IF NOT EXISTS`` has already installed
    any guard that was missing; what is left to catch is a guard of the same name with
    **different** SQL (``IF NOT EXISTS`` keeps the old one) and a trigger the file does not
    define. Either is refused, naming it, rather than run on: a guard that is silently not the
    one reviewed is the unmounted-gate shape (B22). Whitespace is ignored. ``schema`` is
    ``"main"`` on an archive-only connection and ``"archive"`` on an attached one.
    """
    expected = expected_archive_guards()
    actual = {
        name: _normalised_sql(sql or "")
        for name, sql in conn.execute(
            f"SELECT name, sql FROM {schema}.sqlite_master WHERE type = 'trigger'")
    }
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    differ = sorted(n for n in set(expected) & set(actual) if expected[n] != actual[n])
    if missing or extra or differ:
        parts = []
        if missing:
            parts.append(f"missing {', '.join(missing)}")
        if differ:
            parts.append(f"different from archive.sql: {', '.join(differ)}")
        if extra:
            parts.append(f"not defined by archive.sql: {', '.join(extra)}")
        raise ArchiveGuardError(
            f"archive.db at {archive_path()} does not carry the append-only guards "
            f"archive.sql defines ({'; '.join(parts)}). Refusing to start: the archive must "
            f"not run unguarded or with guards nobody reviewed (decision #51)."
        )


class StoreWouldMigrateError(RuntimeError):
    """A command that must never migrate was pointed at a store whose schema is not the code's."""


def require_store_not_migrating() -> None:
    """Refuse to go on if ``init_databases()`` would migrate an existing store.

    For commands other than the server (``scripts/write_journal.py``, ``program/ops/seed.py``),
    called **before** ``init_databases()``. Migrations run only at server startup
    (``program/api/app.py``'s lifespan): a script that migrated would change the real store's
    schema as a side effect of, say, ``write_journal --show-records`` (demonstrated on a scratch
    store, 2026-10-03: v6 became v8).

    - ``working.db`` absent: returns. A fresh directory may be created, which migrates nothing.
    - Present: opened **read-only** (``mode=ro`` URI, so nothing is created or written) and its
      ``MAX(version)`` compared with the latest version the code knows. Below it, the store would
      be migrated; above it, the store is newer than this code and its schema is unknown to it.
      Either raises :class:`StoreWouldMigrateError`. A file with no ``schema_version`` table reads
      as version 0 and is refused; any other read error (locked, unable to open) also raises, with
      its own message, and is never reported as a version.
    """
    working = working_path()
    if not working.exists():
        return
    from program.memory import migrations

    latest = max([migrations.INITIAL_VERSION, *(m.version for m in migrations.MIGRATIONS)])
    try:
        conn = sqlite3.connect(f"file:{working}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise StoreWouldMigrateError(f"cannot open {working} read-only: {exc}") from exc
    try:
        try:
            version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
        except sqlite3.OperationalError as exc:
            # Only a missing table means "no schema yet". Anything else (locked, unable to open,
            # disk I/O) says nothing about the version, so it is not reported as one.
            if "no such table" not in str(exc):
                raise StoreWouldMigrateError(
                    f"cannot read the schema version of {working}: {exc}") from exc
            version = 0
    finally:
        conn.close()
    if version != latest:
        relation = "below" if version < latest else "above"
        raise StoreWouldMigrateError(
            f"the store at {working} is at schema version {version}, {relation} this code's "
            f"version {latest}. This command never migrates: migrations run only when the "
            f"server starts."
        )


def init_databases() -> None:
    """Create both databases and bring the working schema up to date.

    Safe to run repeatedly. The archive is created from its frozen definition
    and never migrated; the working store is created then migrated forward.
    """
    config.data_dir().mkdir(parents=True, exist_ok=True)

    conn = _connect_archive_only()
    try:
        conn.executescript(_read_schema("archive.sql"))
        conn.commit()
        verify_archive_guards(conn)
    finally:
        conn.close()

    conn = _connect_working_only()
    try:
        conn.executescript(_read_schema("working.sql"))
        conn.commit()
    finally:
        conn.close()

    # Imported here rather than at module scope: migrations imports this module
    # for its connection helpers.
    from program.memory import migrations

    migrations.run_working_migrations()


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------


#: Longest user name, in characters. **Owned here and imported by ``auth``** as
#: ``auth.MAX_NAME_CHARS``, because ``auth`` imports ``db`` and not the reverse, so one
#: constant serves both creation and login (B18). Before B18 only login enforced it,
#: so a user could be created with a name that could never log in. A judgment value
#: sized far above any real name; see ``auth.py``.
USER_NAME_MAX_CHARS = 128


@retry_on_locked
def create_user(name: str, role: str = "user", user_id: str | None = None) -> str:
    """Create a user in both stores atomically. Returns the user id.

    Refuses a name longer than :data:`USER_NAME_MAX_CHARS` before anything is written.
    Enforced in code rather than by a ``CHECK`` constraint, which would need a
    table-recreating migration, on the same terms as the role being fixed at creation.
    **Empty or whitespace-only names are out of scope and not refused here**: B18 is
    only the length mismatch with login, and that gap is recorded, not closed.
    """
    if role not in ("admin", "user"):
        raise ValueError(f"unknown role: {role!r}")
    if len(name) > USER_NAME_MAX_CHARS:
        raise ValueError(
            f"a user name may be at most {USER_NAME_MAX_CHARS} characters, the same "
            f"limit login applies (got {len(name)}); a longer name could never log in")

    uid = user_id or new_id()
    created = now_iso()
    with transaction(write_first=True) as conn:
        conn.execute(
            "INSERT INTO archive.users (id, name, created_at) VALUES (?, ?, ?)",
            (uid, name, created),
        )
        conn.execute(
            "INSERT INTO users (id, name, role, created_at) VALUES (?, ?, ?, ?)",
            (uid, name, role, created),
        )
    return uid


#: The entity's own row in ``users``, for a write with no person present
#: (Phase 4 Q2c). **NEVER RENDER THIS VALUE.** It is a sentinel, not a label, and
#: deliberately unspeakable: CLAUDE.md says the entity *"has no name and must not
#: be given one — not by code, prompt, config, or docs."*
#:
#: The first attempt here was ``"the system"``, on the grounds that it reads as a
#: role description rather than a name. **A reachability trace killed that**, and
#: the path is worth keeping written down because it is not obvious:
#:
#: * ``chunking._format_line()`` renders every user message as
#:   ``f"{user_name}: {content}"``, where ``user_name`` comes from
#:   ``db.get_user(conversation["user_id"])["name"]`` — so a **conversation owned
#:   by this row would bake its name into chunk text**, which is what reaches
#:   FTS5, the embedding vector, and the retrieved-records block of the prompt.
#:   That is permanent: re-chunking reproduces it, and the embedding cannot be
#:   edited after the fact.
#: * ``turn.py`` passes ``actor.name`` into the correction classifier's prompt
#:   (``corrections._render``) and into ``situation``'s speaker field, both
#:   model-facing.
#:
#: Neither is reachable *today* — this row owns no conversation and cannot produce
#: an ``Actor``, because it cannot log in. But a reflection journal or a research
#: run owning its own conversation is one ordinary Phase 5 task away, and the
#: chunk-text path is irreversible once taken. A sentinel nobody could mistake for
#: a name meant to be spoken costs nothing now and cannot be un-taken later.
#:
#: Underscore-delimited rather than ``operator``-style bare, because
#: ``permissions.OPERATOR_NAME`` is a word a person might legitimately be called
#: and this must not be.
ENTITY_USER_NAME = "__entity__"

#: The entity's row takes ``role = 'user'``, and that is forced rather than
#: chosen: ``users.role`` is ``CHECK (role IN ('admin', 'user'))`` in
#: ``working.sql``, so a third value needs the table recreated — and the reviewed
#: decision was a real row in the existing table with no schema change. ``user``
#: over ``admin`` on least privilege.
#:
#: **What actually keeps this row from being an account**: ``password_hash`` stays
#: ``NULL``, and *a NULL hash never authenticates*. Nothing here relies on the
#: role to make that true. See the design doc for the residual — an operator could
#: set a password on this row with ``scripts/set_password.py``, and closing that
#: needs an auth-side guard, which is a separate Tier 3 change.
ENTITY_USER_ROLE = "user"


@retry_on_locked
def entity_user_id() -> str:
    """The entity's ``users.id``, created on first use.

    Created lazily rather than in ``init_databases()`` so that an empty store
    stays empty — every test run builds a store, and a user row appearing in all
    of them would change what existing tests see.

    The ``UNIQUE`` constraint on ``name`` is what makes this safe under two
    concurrent first writes: the loser catches ``IntegrityError`` and re-reads,
    rather than both inserting or one silently winning.
    """
    existing = get_user_by_name(ENTITY_USER_NAME)
    if existing is not None:
        return existing["id"]
    try:
        return create_user(ENTITY_USER_NAME, role=ENTITY_USER_ROLE)
    except sqlite3.IntegrityError:
        row = get_user_by_name(ENTITY_USER_NAME)
        if row is None:
            raise
        return row["id"]


def get_user(user_id: str) -> sqlite3.Row | None:
    with connection() as conn:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def get_user_by_name(name: str) -> sqlite3.Row | None:
    with connection() as conn:
        return conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()


@retry_on_locked
def set_password_hash(user_id: str, password_hash: str) -> None:
    """Store a password hash for a user. Working store only.

    ``password_hash`` lives only in working: the archive holds the append-only
    record of who existed and when, not their credentials, so this is a
    single-store write with no cross-store atomicity to preserve.

    Written by ``scripts/set_password.py`` and by nothing else. There is no
    self-service reset flow and no password-change endpoint — for a two-person
    household the operator setting a new password *is* the reset path
    (docs/AUTH_DESIGN.md A9).
    """
    if not password_hash:
        raise ValueError("refusing to store an empty password hash")

    with transaction() as conn:
        row = conn.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is not None and row["name"] == ENTITY_USER_NAME:
            # A NULL hash is what keeps the entity's row from being an account:
            # "a NULL hash never authenticates". Setting one would create a working
            # login for a row that is not a person (NOW.md backlog, plan B6b).
            raise ValueError("refusing to set a password on the entity's reserved row")
        cursor = conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id),
        )
        if cursor.rowcount == 0:
            raise ValueError(f"no such user: {user_id}")


@retry_on_locked
def touch_last_seen(user_id: str) -> None:
    """Record that a user just authenticated.

    Called on login only, never per request. A write on the request path would
    put database contention on every chat turn, which the retry decorator
    exists to survive rather than to invite (A6).
    """
    with transaction() as conn:
        conn.execute(
            "UPDATE users SET last_seen_at = ? WHERE id = ?", (now_iso(), user_id)
        )


def get_actor(user_id: str):
    """Load a user row as an :class:`~program.settings.permissions.Actor`.

    Returns ``None`` for an unknown id rather than inventing an actor — an
    unrecognised user must not resolve to a default role.

    Imported here rather than at module scope: ``permissions`` is a leaf that
    should not pull the database layer in, and this is the only direction the
    dependency runs.
    """
    from program.settings.permissions import Actor, Role

    row = get_user(user_id)
    if row is None:
        return None
    return Actor(user_id=row["id"], name=row["name"], role=Role(row["role"]))


def list_users() -> list[sqlite3.Row]:
    with connection() as conn:
        return conn.execute("SELECT * FROM users ORDER BY created_at").fetchall()


# ---------------------------------------------------------------------------
# Conversations
# ---------------------------------------------------------------------------


class ConversationClosed(RuntimeError):
    """A message was offered to a conversation whose ``ended_at`` is set.

    Closing is what runs final chunking and sets ``chunked``, so a message added
    afterwards is indexed by nothing: the trailing group is already sealed, and
    the conversation is no longer in ``get_unchunked_ended_conversations()``
    either. Refusing the write is what makes "the trailing group is indexed
    exactly once, by the close" true rather than hoped for.

    The caller decides what to do with it. ``turn.py`` starts a new conversation
    and saves the reply there, reporting the new id.
    """


@retry_on_locked
def start_conversation(user_id: str, conversation_id: str | None = None) -> str:
    cid = conversation_id or new_id()
    with transaction() as conn:
        conn.execute(
            "INSERT INTO conversations (id, user_id, started_at) VALUES (?, ?, ?)",
            (cid, user_id, now_iso()),
        )
    return cid


def get_conversation(conversation_id: str) -> sqlite3.Row | None:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()


#: Characters of a conversation's first user message shown in the chat page's list.
#: Display only: nothing reads the preview back, and it is cut here so a long first
#: message never crosses the wire whole just to label a list row.
CONVERSATION_PREVIEW_CHARS = 80


def list_user_conversations(user_id: str) -> list[sqlite3.Row]:
    """One user's conversations, open and closed, newest first, for the chat page.

    A plain read. Each row: ``id``, ``started_at``, ``ended_at``, ``preview`` (the first
    user message cut to :data:`CONVERSATION_PREVIEW_CHARS`, NULL when there is none) and
    ``preview_cut`` (1 when the message was longer than that).
    """
    with connection() as conn:
        return conn.execute(
            """
            SELECT c.id, c.started_at, c.ended_at,
                   substr(f.content, 1, :n) AS preview,
                   length(f.content) > :n AS preview_cut
            FROM conversations c
            LEFT JOIN messages f ON f.id = (
                SELECT m.id FROM messages m
                WHERE m.conversation_id = c.id AND m.role = 'user'
                ORDER BY m.timestamp, m.id LIMIT 1)
            WHERE c.user_id = :user_id
            ORDER BY c.started_at DESC, c.id DESC
            """,
            {"n": CONVERSATION_PREVIEW_CHARS, "user_id": user_id},
        ).fetchall()


@retry_on_locked
def end_conversation(conversation_id: str, *, not_after: str | None = None) -> bool:
    """Close a conversation. Returns whether this call closed it.

    ``not_after`` is the caller's own snapshot of the conversation's last message
    time: the close then happens only if no message has arrived since. The idle
    sweep passes it, because it decides a conversation is idle at one moment and
    closes it at another, and a message in between means the conversation is not
    idle after all — closing it would seal a trailing group under a turn that is
    still running.

    Omitting it keeps the unconditional close, for callers that mean it: a close
    driven by a person (the kit's end route, a script) is not racing its own
    snapshot.

    The return value matters to the sweep: it must not run final chunking for a
    conversation it did not close, and it must not count one either.
    """
    sql = "UPDATE conversations SET ended_at = ? WHERE id = ? AND ended_at IS NULL"
    params: list = [now_iso(), conversation_id]
    if not_after is not None:
        sql += (
            " AND NOT EXISTS (SELECT 1 FROM messages "
            "WHERE conversation_id = ? AND timestamp > ?)"
        )
        params.extend([conversation_id, not_after])
    with transaction() as conn:
        return conn.execute(sql, params).rowcount == 1


# ---------------------------------------------------------------------------
# Messages — the dual write
# ---------------------------------------------------------------------------


@retry_on_locked
def save_message(
    conversation_id: str,
    user_id: str,
    role: str,
    content: str,
    tool_trace: str | None = None,
    message_id: str | None = None,
    timestamp: str | None = None,
) -> str:
    """Write one message to both stores in a single transaction.

    Either both rows land or neither does. See the module docstring for why
    that matters and why WAL is not used.

    **Refuses a conversation that has ended**, raising
    :class:`ConversationClosed` with nothing written. The conversation cannot be
    closed between the check and the write: the transaction holds the write lock
    on both stores from its start (``write_first``), so a close committed earlier is
    visible to the guard while one attempted later waits until this transaction
    ends. **That atomicity rests on both databases being in ``DELETE`` journal
    mode** — one writer at a time
    across the pair, which is the same property the dual write itself depends on
    (see the module docstring on why WAL is excluded).

    A conversation that does not exist is deliberately *not* this exception: the
    archive insert proceeds, the working insert fails its foreign key, and the
    caller gets ``IntegrityError`` exactly as before.
    """
    if role not in ("user", "assistant"):
        raise ValueError(f"unknown role: {role!r}")

    mid = message_id or new_id()
    ts = timestamp or now_iso()

    with transaction(write_first=True) as conn:
        written = conn.execute(
            """INSERT INTO archive.messages
                   (id, conversation_id, user_id, role, content, tool_trace, timestamp)
               SELECT ?, ?, ?, ?, ?, ?, ?
               WHERE NOT EXISTS (
                   SELECT 1 FROM main.conversations
                   WHERE id = ? AND ended_at IS NOT NULL
               )""",
            (mid, conversation_id, user_id, role, content, tool_trace, ts,
             conversation_id),
        ).rowcount
        if written == 0:
            raise ConversationClosed(
                f"conversation {conversation_id[:8]} has ended; a message cannot be "
                f"added to it. Start a new conversation instead."
            )
        conn.execute(
            """INSERT INTO messages
                   (id, conversation_id, user_id, role, content, tool_trace, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (mid, conversation_id, user_id, role, content, tool_trace, ts),
        )
        conn.execute(
            "UPDATE conversations SET message_count = message_count + 1 WHERE id = ?",
            (conversation_id,),
        )
    return mid


@retry_on_locked
def set_message_integrity_check(message_id: str, verdict_json: str) -> None:
    """Record the fabrication gate's verdict for one assistant message.

    Working store only. The archive's shape is frozen, and a verdict is a
    derived judgment about a message rather than part of the message itself —
    which is `migrations.py`'s own test for what belongs in working.
    """
    with transaction() as conn:
        conn.execute(
            "UPDATE messages SET integrity_check = ? WHERE id = ?",
            (verdict_json, message_id),
        )


@retry_on_locked
def set_message_integrity_advisory(message_id: str, advisory_json: str) -> None:
    """Record what the classifier said about tool claims — a signal, not a verdict.

    Separate from :func:`set_message_integrity_check` because the two mean
    different things: that column decides whether a turn was flagged, this one
    never does. Working store only, for the same reason.
    """
    with transaction() as conn:
        conn.execute(
            "UPDATE messages SET integrity_advisory = ? WHERE id = ?",
            (advisory_json, message_id),
        )


def get_messages_in_chunk(chunk_id: str) -> list[sqlite3.Row]:
    """The messages a chunk was built from.

    **A timestamp-window join, because there is no ordinal to use.**
    ``chunks.first_message_id``/``last_message_id`` are uuid4 hex and therefore
    unordered, and ``messages`` carries no sequence number — only ``timestamp``,
    which is indexed. So the range is resolved by looking up the two endpoint
    messages' timestamps and taking everything between them in that conversation.
    The endpoints are exact (they are named by id); only the interior relies on
    the window, which is why a same-second collision between *interior* messages
    is harmless. See ``docs/CORRECTION_DESIGN.md`` C3 and CO2.
    """
    with connection() as conn:
        return conn.execute(
            """
            SELECT m.* FROM messages m
              JOIN chunks c ON c.id = ?
              JOIN messages f ON f.id = c.first_message_id
              JOIN messages l ON l.id = c.last_message_id
             WHERE m.conversation_id = c.conversation_id
               AND m.timestamp >= f.timestamp
               AND m.timestamp <= l.timestamp
             ORDER BY m.timestamp, m.id
            """,
            (chunk_id,),
        ).fetchall()


def get_messages_by_chunk(chunk_ids: Sequence[str]) -> dict[str, list[sqlite3.Row]]:
    """The messages each chunk was built from, keyed by chunk id, in one query.

    :func:`get_messages_in_chunk`'s join, batched and kept per chunk, with the speaking
    person's name read from ``users`` **now** (never from chunk text). For presentation:
    a retrieved record shows when its conversation happened and who said what. A chunk
    with no message range (an artifact) is absent from the result.
    """
    ids = list(dict.fromkeys(chunk_ids))
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    with connection() as conn:
        rows = conn.execute(
            f"""
            SELECT c.id AS chunk_id, m.id AS message_id, m.role, m.content, m.timestamp,
                   m.user_id, u.name AS speaker
              FROM chunks c
              JOIN messages f ON f.id = c.first_message_id
              JOIN messages l ON l.id = c.last_message_id
              JOIN messages m ON m.conversation_id = c.conversation_id
                             AND m.timestamp >= f.timestamp
                             AND m.timestamp <= l.timestamp
              LEFT JOIN users u ON u.id = m.user_id
             WHERE c.id IN ({placeholders})
             ORDER BY c.id, m.timestamp, m.id
            """,
            ids,
        ).fetchall()
    found: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        found.setdefault(row["chunk_id"], []).append(row)
    return found


def get_messages_in_chunks(chunk_ids: Sequence[str]) -> list[sqlite3.Row]:
    """The messages several chunks were built from, in one query on one connection.

    :func:`get_messages_in_chunk`'s join, batched. ``corrections.candidates()``
    called that once per retrieved chunk — up to ``top_k`` (10) fresh connections
    per turn, each paying ``_configure()``'s ``PRAGMA journal_mode`` on a path with
    no retry, the shape :func:`get_supersedes_for_chunks` was written to avoid.
    A message in two chunks (split siblings) is returned once. No ``chunk_id``
    column is returned, because no caller needs to know which chunk it came from.
    """
    ids = list(dict.fromkeys(chunk_ids))
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with connection() as conn:
        return conn.execute(
            f"""
            SELECT DISTINCT m.* FROM messages m
              JOIN chunks c ON c.id IN ({placeholders})
              JOIN messages f ON f.id = c.first_message_id
              JOIN messages l ON l.id = c.last_message_id
             WHERE m.conversation_id = c.conversation_id
               AND m.timestamp >= f.timestamp
               AND m.timestamp <= l.timestamp
             ORDER BY m.timestamp, m.id
            """,
            ids,
        ).fetchall()


def get_messages_by_ids(message_ids: Sequence[str]) -> list[sqlite3.Row]:
    """Several messages by id, in one query. Read-only; order not guaranteed.

    ``corrections.record()`` reads the two ends of a link here to check who may
    correct whom before writing it (CO4 as amended at B11 stage 3).
    """
    ids = list(dict.fromkeys(message_ids))
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    with connection() as conn:
        return conn.execute(
            f"SELECT * FROM messages WHERE id IN ({placeholders})", ids,
        ).fetchall()


#: What ``supersedes.replacement`` may hold, matching the column's CHECK. Here as
#: well as in the schema so a caller can validate before the database refuses —
#: but the CHECK is the guarantee, since this module is not the only possible
#: writer. See RETRIEVAL_SUPERSESSION_DESIGN R4.
REPLACEMENT_STATES = ("replaced", "contradicted")


@retry_on_locked
def create_supersedes_link(
    superseding_message_id: str,
    superseded_message_id: str,
    replacement: str,
    classifier_model: str | None = None,
    confidence: float | None = None,
    rationale: str | None = None,
) -> str:
    """Record that one message supersedes another. Never edits either.

    Working store only: a correction is a judgment *about* messages rather than
    part of them, which is `migrations.py`'s own test for what belongs in working
    rather than in the frozen archive.

    ``replacement`` is ``replaced`` or ``contradicted`` (migration 6) and has **no
    default**, positioned before the optional arguments so it cannot be omitted.
    CO8 lets a correction state that a claim is wrong without saying what is true
    instead, so a link no longer implies a new value exists; task 3.5 renders the
    two differently and cannot recover the distinction from anything else on the
    row. A default here would silently manufacture whichever state is cheaper to
    render.

    ``confidence`` is written as supplied and is normally ``None`` — see
    ``docs/CORRECTION_DESIGN.md`` C7: the classifier emits no calibrated number,
    and a self-reported one would be an unmeasured constant of exactly the kind
    this build keeps refusing.
    """
    link_id = uuid.uuid4().hex
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO supersedes (
                id, superseding_message_id, superseded_message_id, replacement,
                classifier_model, confidence, rationale, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (link_id, superseding_message_id, superseded_message_id, replacement,
             classifier_model, confidence, rationale, now_iso()),
        )
    return link_id


def get_supersedes_links(message_id: str | None = None) -> list[sqlite3.Row]:
    """Every link, or every link touching one message. Read-only."""
    with connection() as conn:
        if message_id is None:
            return conn.execute(
                "SELECT * FROM supersedes ORDER BY created_at"
            ).fetchall()
        return conn.execute(
            """
            SELECT * FROM supersedes
             WHERE superseding_message_id = ? OR superseded_message_id = ?
             ORDER BY created_at
            """,
            (message_id, message_id),
        ).fetchall()


def get_supersedes_for_chunks(chunk_ids: Sequence[str]) -> list[sqlite3.Row]:
    """Corrections touching any message inside these chunks. One query, read-only.

    Task 3.5's first hop (``docs/RETRIEVAL_SUPERSESSION_DESIGN.md`` R2). Links name
    *messages* and retrieval returns *chunks*, so the mapping is the same
    timestamp-window join :func:`get_messages_in_chunk` documents — done once for
    the whole result set rather than per chunk, because per-chunk plus per-message
    would be up to ``top_k (7; 10 when this was written) x max_turns (8)`` queries inside a
    turn on a database whose lock contention is a recorded issue.

    Chunks from file ingestion have NULL message-id columns, so the join drops them
    rather than needing a guard: a document has no messages to correct.
    """
    if not chunk_ids:
        return []
    placeholders = ", ".join("?" for _ in chunk_ids)
    with connection() as conn:
        return conn.execute(
            f"""
            SELECT c.id                       AS chunk_id,
                   sup.replacement            AS replacement,
                   sd.id                      AS superseded_id,
                   sd.content                 AS superseded_content,
                   sd.timestamp               AS superseded_timestamp,
                   sd.role                    AS superseded_role,
                   sg.id                      AS superseding_id,
                   sg.content                 AS superseding_content,
                   sg.timestamp               AS superseding_timestamp,
                   sg.role                    AS superseding_role,
                   su.name                    AS superseding_user_name
              FROM chunks c
              JOIN messages f  ON f.id = c.first_message_id
              JOIN messages l  ON l.id = c.last_message_id
              JOIN messages sd ON sd.conversation_id = c.conversation_id
                              AND sd.timestamp >= f.timestamp
                              AND sd.timestamp <= l.timestamp
              JOIN supersedes sup ON sup.superseded_message_id = sd.id
              JOIN messages sg ON sg.id = sup.superseding_message_id
         LEFT JOIN users su    ON su.id = sg.user_id
             WHERE c.id IN ({placeholders})
             ORDER BY c.id, sd.timestamp, sd.id, sg.timestamp, sg.id
            """,
            tuple(chunk_ids),
        ).fetchall()


def get_supersedes_from(message_ids: Sequence[str]) -> list[sqlite3.Row]:
    """What supersedes each of these messages. One query per chain level.

    Task 3.5 follows a chain forward to its tip (R3) — ``A <- B <- C`` means ``C``
    is the current statement, and surfacing ``B`` would annotate a record with a
    correction that has itself been corrected. Batched by level so the usual case
    (depth 1, nothing further) costs exactly one extra query and a long chain costs
    one per level rather than one per message.
    """
    if not message_ids:
        return []
    placeholders = ", ".join("?" for _ in message_ids)
    with connection() as conn:
        return conn.execute(
            f"""
            SELECT sup.superseded_message_id AS from_id,
                   sup.replacement           AS replacement,
                   sg.id                     AS superseding_id,
                   sg.content                AS superseding_content,
                   sg.timestamp              AS superseding_timestamp,
                   sg.role                   AS superseding_role,
                   su.name                   AS superseding_user_name
              FROM supersedes sup
              JOIN messages sg ON sg.id = sup.superseding_message_id
         LEFT JOIN users su    ON su.id = sg.user_id
             WHERE sup.superseded_message_id IN ({placeholders})
             ORDER BY sg.timestamp, sg.id
            """,
            tuple(message_ids),
        ).fetchall()


def get_conversation_messages(conversation_id: str) -> list[sqlite3.Row]:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM messages WHERE conversation_id = ? ORDER BY timestamp, id",
            (conversation_id,),
        ).fetchall()


def get_messages_between(start_iso: str, end_iso: str) -> list[sqlite3.Row]:
    """Every message with ``start_iso <= timestamp < end_iso``, oldest first, all users.

    For the reflection journal (J3), which reads a whole day's raw messages directly
    rather than through retrieval. Each row carries ``owner_name``, the name of the
    **conversation's** user: an assistant message's own ``user_id`` is the person it
    was answering, so the owner is what labels a conversation. Timestamps are UTC
    ``isoformat()`` strings, which order correctly as text (checked in a test at the
    boundary, where a whole-second value omits its fraction).

    Read-only; one query.
    """
    with connection() as conn:
        return conn.execute(
            """SELECT m.*, u.name AS owner_name
                 FROM messages m
                 LEFT JOIN conversations c ON c.id = m.conversation_id
                 LEFT JOIN users u ON u.id = c.user_id
                WHERE m.timestamp >= ? AND m.timestamp < ?
                ORDER BY m.conversation_id, m.timestamp, m.id""",
            (start_iso, end_iso),
        ).fetchall()


def get_previous_user_message_time(
    user_id: str, exclude_message_id: str | None = None
) -> str | None:
    """When this person last spoke, before the message being answered now.

    Returns an ISO-8601 timestamp, or ``None`` when they have never spoken
    before — which is a real answer and must not be confused with zero elapsed
    time (the current-situation block renders the two differently).

    **Across all conversations, not scoped to one.** The question the elapsed
    figure answers is "how long since I last spoke with this person", which is a
    property of the person rather than the thread. Conversation-scoping would
    also be actively wrong here: ``idle_close_minutes`` is 15, so conversations
    close automatically after a short quiet period, and nearly every session
    would report "no prior message" — a discontinuity manufactured by a janitor
    setting rather than one that happened.

    **Scoped strictly to this user, and to what they said.** ``role = 'user'``
    because the entity's own replies are not the person speaking, and
    ``user_id`` because one household member's activity must never appear in
    another's figure. This is a different axis from decision #20, which governs
    what *retrieval* may surface and deliberately stays unfiltered by actor.

    ``exclude_message_id`` is not optional in practice, and the reason is a trap
    rather than a preference: ``turn.py`` persists the user's message *before*
    generation (task 2.2's obligation (b)), so by the time this is called the
    message being answered is already the most recent row. Without excluding it
    every turn would report a gap of roughly zero — plausible, constant, and
    always wrong. Passing the id makes the exclusion explicit and testable
    rather than making correctness depend on the order of two statements.
    """
    sql = (
        "SELECT MAX(timestamp) AS last FROM messages "
        "WHERE user_id = ? AND role = 'user'"
    )
    params: list[str] = [user_id]
    if exclude_message_id is not None:
        sql += " AND id != ?"
        params.append(exclude_message_id)

    with connection() as conn:
        row = conn.execute(sql, params).fetchone()
    return row["last"] if row else None


def get_archive_message(message_id: str) -> sqlite3.Row | None:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM archive.messages WHERE id = ?", (message_id,)
        ).fetchone()


def count_messages() -> tuple[int, int]:
    """Return (archive_count, working_count). Equal unless something is wrong."""
    with connection() as conn:
        a = conn.execute("SELECT COUNT(*) AS n FROM archive.messages").fetchone()["n"]
        w = conn.execute("SELECT COUNT(*) AS n FROM messages").fetchone()["n"]
    return a, w


# ---------------------------------------------------------------------------
# Chunks
# ---------------------------------------------------------------------------


def get_chunk_by_index(conversation_id: str, chunk_index: int) -> sqlite3.Row | None:
    """The chunk at this position, or None.

    The existence check that stops a checkpoint re-embedding what a previous
    checkpoint already wrote.
    """
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM chunks WHERE conversation_id = ? AND chunk_index = ?",
            (conversation_id, chunk_index),
        ).fetchone()


def get_conversation_chunks(conversation_id: str) -> list[sqlite3.Row]:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM chunks WHERE conversation_id = ? ORDER BY chunk_index",
            (conversation_id,),
        ).fetchall()


@retry_on_locked
def insert_chunk(
    *,
    chunk_id: str,
    conversation_id: str | None,
    user_id: str | None,
    text: str,
    source_type: str,
    source_trust: str,
    text_sha256: str,
    chunk_index: int | None = None,
    first_message_id: str | None = None,
    last_message_id: str | None = None,
    artifact_id: str | None = None,
) -> None:
    """Write one chunk row. The FTS index follows via trigger, same transaction.

    Raises ``sqlite3.IntegrityError`` if a row already occupies this
    ``(conversation_id, chunk_index)`` — which is how two concurrent writers are
    resolved rather than by locking alone.
    """
    with transaction() as conn:
        _insert_chunk_row(
            conn,
            chunk_id=chunk_id,
            conversation_id=conversation_id,
            user_id=user_id,
            text=text,
            source_type=source_type,
            source_trust=source_trust,
            text_sha256=text_sha256,
            chunk_index=chunk_index,
            first_message_id=first_message_id,
            last_message_id=last_message_id,
            artifact_id=artifact_id,
            now=now_iso(),
        )


class ArtifactAlreadyIndexed(Exception):
    """``insert_chunks(only_if_unindexed=...)`` found the artifact already has chunks."""

    def __init__(self, artifact_id: str) -> None:
        super().__init__(f"artifact {artifact_id} already has chunks")
        self.artifact_id = artifact_id


@retry_on_locked
def insert_chunks(
    rows: Sequence[dict[str, Any]], *, only_if_unindexed: str | None = None
) -> None:
    """Write several chunk rows in ONE transaction — all of them or none.

    ``only_if_unindexed`` names an artifact id: inside the **same transaction** as the
    insert, the artifact is checked for existing chunks and
    :class:`ArtifactAlreadyIndexed` is raised (rolling everything back) if there are
    any. The reflection journal's ``--index`` needs the check and the write to be one
    unit, or two concurrent runs could both pass a separate check and write duplicates.
    Every other caller passes nothing and is unchanged.

    Each row takes :func:`insert_chunk`'s keyword arguments. Exists for the
    artifact path (``indexing.index_text``), where a document is one unit: a
    failure part-way through a per-row loop left chunks 0…N-1 committed under an
    artifacts row claiming ``extracted``, and the duplicate-upload check then made
    that permanent.

    **Not used for conversation chunks, deliberately.** There the partial unique
    index on ``(conversation_id, chunk_index)`` is the per-row concurrency arbiter
    :func:`insert_chunk` documents; batching would move a collision from one row to
    the whole batch, which is a change to that guarantee and needs its own review.
    Artifact chunks carry ``conversation_id = NULL`` and are outside that index, so
    batching them changes no arbiter.
    """
    if not rows:
        return
    now = now_iso()
    with transaction() as conn:
        if only_if_unindexed is not None and conn.execute(
            "SELECT 1 FROM chunks WHERE artifact_id = ? LIMIT 1", (only_if_unindexed,)
        ).fetchone():
            raise ArtifactAlreadyIndexed(only_if_unindexed)
        for row in rows:
            _insert_chunk_row(conn, now=now, **row)


def _insert_chunk_row(
    conn: sqlite3.Connection,
    *,
    chunk_id: str,
    conversation_id: str | None,
    user_id: str | None,
    text: str,
    source_type: str,
    source_trust: str,
    text_sha256: str,
    now: str,
    chunk_index: int | None = None,
    first_message_id: str | None = None,
    last_message_id: str | None = None,
    artifact_id: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO chunks
               (id, conversation_id, user_id, text, source_type, source_trust,
                chunk_index, first_message_id, last_message_id, text_sha256,
                artifact_id, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            chunk_id, conversation_id, user_id, text, source_type, source_trust,
            chunk_index, first_message_id, last_message_id, text_sha256,
            artifact_id, now, now,
        ),
    )


# ---------------------------------------------------------------------------
# Artifacts (task 2.6). Design of record: docs/INGESTION_DESIGN.md.
# ---------------------------------------------------------------------------


@retry_on_locked
def insert_artifact(
    *,
    artifact_id: str,
    user_id: str,
    filename: str,
    content_type: str,
    size_bytes: int,
    sha256: str,
    storage_path: str,
    artifact_type: str,
    extraction_status: str,
    extracted_text: str | None = None,
    extraction_note: str | None = None,
    integrity_check: str | None = None,
) -> None:
    """Record one ingested file. Working store only — see INGESTION_DESIGN I2.

    Keyword-only for the same reason ``insert_chunk`` is: eleven columns, several
    of them strings that would be silently interchangeable positionally.

    ``integrity_check`` is the gate's verdict JSON (migration 7), written **in the
    same insert** as the row, so a verdict can never be lost between the row and a
    later update. ``None`` means no verdict recorded — never clean — and is what
    every writer that does not run the gate passes, by default.
    """
    with transaction() as conn:
        conn.execute(
            """INSERT INTO artifacts
                   (id, user_id, filename, content_type, size_bytes, sha256,
                    storage_path, artifact_type, extraction_status,
                    extracted_text, extraction_note, integrity_check, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (artifact_id, user_id, filename, content_type, size_bytes, sha256,
             storage_path, artifact_type, extraction_status, extracted_text,
             extraction_note, integrity_check, now_iso()),
        )


# ---------------------------------------------------------------------------
# The approval log (Notes, migration 8). Design of record: docs/NOTES_DESIGN.md N10.
# ---------------------------------------------------------------------------

#: The decisions each capability may record. **The vocabulary lives here, not in the
#: schema** (ruling of 2026-10-02): ``approval_log`` is shared across capabilities, so a
#: ``CHECK`` on it would need a migration for every capability's new decision. Keyed by
#: capability so one capability's decision is never accepted for another.
APPROVAL_DECISIONS: dict[str, frozenset[str]] = {
    "notes": frozenset({
        "approved", "edited", "rejected", "applied_without_review",
        "operator_add", "operator_revise", "operator_retire",
        "approval_required_on", "approval_required_off",
        # Written after a turn's loop, for a proposal that was applied at once, because a decided
        # proposal is frozen and its untrusted_context could not be recorded on the row.
        "untrusted_context_recorded",
    }),
    # Moltbook posting (docs/MOLTBOOK_POST_DESIGN.md P3, P11). `approved` and `rejected` are Lyle's
    # decisions on a draft; the rest are written with approval off, where nobody decides (#59).
    "moltbook.post": frozenset({
        "approved", "rejected",
        "posted_without_approval", "refused_after_untrusted_read", "refused_ceiling",
        # Not a decision: Moltbook held a sent post hidden pending its verification challenge
        # (Job L). Logged so the audit shows it beside the approval that sent it.
        "submitted_hidden",
        # Lyle clears the stop on answering verification challenges (Job M, P12).
        "verify_reset",
        # Approval off, a post refused because answering is stopped (Job N): nothing reserved.
        "refused_verify_stopped",
    }),
    # The research queue (docs/RESEARCH_DESIGN.md R9 piece 6): Lyle's decisions on an item.
    "research.queue": frozenset({"approved", "rejected"}),
}


def record_approval(
    conn: sqlite3.Connection,
    *,
    capability: str,
    subject_kind: str,
    subject_id: str,
    decision: str,
    decided_by: str,
    detail: dict[str, Any] | None = None,
) -> str:
    """Append one row to ``approval_log`` **inside the caller's transaction**.

    Takes the connection because every decision is written in the same transaction as
    the change it records (N10): if the log row cannot be written, the change must not
    happen. Hence it opens no transaction of its own and carries no retry; the caller's
    transaction does, like ``_insert_chunk_row``. An unknown capability or a decision the
    capability does not allow raises ``ValueError`` before anything is written.
    """
    allowed = APPROVAL_DECISIONS.get(capability)
    if allowed is None:
        raise ValueError(
            f"{capability!r} has no registered approval decisions; add them to "
            f"db.APPROVAL_DECISIONS in the change that introduces the capability"
        )
    if decision not in allowed:
        raise ValueError(
            f"{decision!r} is not a decision {capability!r} may record. "
            f"Allowed: {', '.join(sorted(allowed))}"
        )
    log_id = new_id()
    conn.execute(
        """INSERT INTO approval_log
               (id, capability, subject_kind, subject_id, decision, decided_by, detail,
                created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (log_id, capability, subject_kind, subject_id, decision, decided_by,
         json.dumps(detail or {}), now_iso()),
    )
    return log_id


def get_artifact(artifact_id: str) -> sqlite3.Row | None:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (artifact_id,)
        ).fetchone()


def get_artifacts_by_ids(artifact_ids: Iterable[str]) -> dict[str, sqlite3.Row]:
    """The ``artifacts`` rows that exist for these ids, keyed by id. One query.

    What a receipt reads to say "saved" (O23, F50): the row, the primary record,
    rather than the trace's say-so. An id with no row is simply absent from the
    result. No ids means no connection at all.
    """
    ids = sorted(set(artifact_ids))
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with connection() as conn:
        rows = conn.execute(
            f"SELECT id, artifact_type, created_at FROM artifacts WHERE id IN ({marks})",
            ids,
        ).fetchall()
    return {row["id"]: row for row in rows}


def get_note_proposals_by_ids(proposal_ids: Iterable[str]) -> dict[str, sqlite3.Row]:
    """The ``note_proposals`` rows that exist for these ids, keyed by id. One query.

    What a receipt reads to say what became of a proposal (N8): the row's CURRENT status, the
    primary record, never the trace. An id with no row is absent. No ids means no connection.
    """
    ids = sorted(set(proposal_ids))
    if not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    with connection() as conn:
        rows = conn.execute(
            f"SELECT id, status, created_at, decided_at FROM note_proposals "
            f"WHERE id IN ({marks})", ids,
        ).fetchall()
    return {row["id"]: row for row in rows}


def get_artifact_by_hash(sha256: str, user_id: str) -> sqlite3.Row | None:
    """An identical file already uploaded by this user, if there is one."""
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM artifacts WHERE sha256 = ? AND user_id = ? "
            "ORDER BY created_at LIMIT 1",
            (sha256, user_id),
        ).fetchone()


def list_artifacts(user_id: str | None = None) -> list[sqlite3.Row]:
    with connection() as conn:
        if user_id is None:
            return conn.execute(
                "SELECT * FROM artifacts ORDER BY created_at DESC"
            ).fetchall()
        return conn.execute(
            "SELECT * FROM artifacts WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()


def get_artifact_chunks(artifact_id: str) -> list[sqlite3.Row]:
    with connection() as conn:
        return conn.execute(
            "SELECT * FROM chunks WHERE artifact_id = ? ORDER BY chunk_index",
            (artifact_id,),
        ).fetchall()


@retry_on_locked
def mark_conversation_chunked(conversation_id: str) -> None:
    """Record that a conversation has been chunked *in full*.

    Set only by final chunking at close. A checkpoint never reaches this, because
    it always leaves the trailing group open.
    """
    with transaction() as conn:
        conn.execute(
            "UPDATE conversations SET chunked = 1 WHERE id = ?", (conversation_id,)
        )


def get_unchunked_ended_conversations(limit: int | None = None) -> list[sqlite3.Row]:
    """Closed conversations that final chunking has not completed for.

    The recovery queue: final chunking that aborted part-way leaves a row here
    for a later pass to retry.
    """
    sql = (
        "SELECT * FROM conversations "
        "WHERE ended_at IS NOT NULL AND chunked = 0 ORDER BY ended_at"
    )
    params: tuple = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    with connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_open_conversations_with_activity() -> list[sqlite3.Row]:
    """Open conversations, each with its last message time and role.

    ``last_message_at`` falls back to ``started_at`` for a conversation that has
    no messages — otherwise it would be NULL and the conversation could never be
    judged idle, so it would never close.

    ``last_role`` is what distinguishes an in-flight turn from a completed one:
    an assistant message means the model has answered, a user message means a
    turn may still be running. Idle-close applies a different window to each.

    **The pick is deterministic when two messages share a timestamp.** It used to
    read ``role`` as a bare column beside ``MAX(timestamp)``, which SQLite takes
    from *an* arbitrary row of the matching group — so a user and an assistant
    message stamped in the same second could report either role, and the sweep
    would then choose either window. The role is now read from the latest row by
    ``timestamp`` with ``rowid`` (insertion order) as the tie-break. Nothing runs
    ``VACUUM`` (``tests/test_notes_schema.py`` enforces that), and even a renumber
    would only change which of two simultaneous messages names the role.
    """
    with connection() as conn:
        return conn.execute(
            """
            SELECT
                c.id,
                c.user_id,
                c.started_at,
                c.message_count,
                COALESCE(m.last_timestamp, c.started_at) AS last_message_at,
                m.last_role
            FROM conversations c
            LEFT JOIN (
                SELECT
                    g.conversation_id,
                    g.last_timestamp,
                    (
                        SELECT x.role FROM messages x
                        WHERE x.conversation_id = g.conversation_id
                          AND x.timestamp = g.last_timestamp
                        ORDER BY x.rowid DESC
                        LIMIT 1
                    ) AS last_role
                FROM (
                    SELECT conversation_id, MAX(timestamp) AS last_timestamp
                    FROM messages
                    GROUP BY conversation_id
                ) g
            ) m ON m.conversation_id = c.id
            WHERE c.ended_at IS NULL
            ORDER BY last_message_at
            """
        ).fetchall()
