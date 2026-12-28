"""Versioned migrations for working.db.

Built with the first schema rather than retrofitted when the first migration is
needed. Retrofitting means the first few schema changes happen by hand, and the
runner arrives without knowing what state any given database is actually in.

**The archive is never migrated.** Its shape is frozen (see
``schema/archive.sql``), so there is deliberately no archive equivalent of this
module. If a change seems to require altering the archive, that is a signal the
field belongs in working.db instead.

Adding a migration: append a ``Migration`` to ``MIGRATIONS`` with the next
version number. Never edit or renumber an applied migration — a database that
already ran version N will not run it again, so changing it silently produces
two different schemas that both claim to be version N.

Migrations run inside a transaction and record themselves in ``schema_version``
as part of that same transaction, so a failure leaves neither the change nor the
version row. **A multi-statement migration must use ``_execute_script``, never
``conn.executescript``**, which commits the open transaction first and so voids
that guarantee — see ``_execute_script``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Callable

from program.memory import db


@dataclass(frozen=True)
class Migration:
    """One forward schema change.

    ``apply`` receives an open connection inside a transaction. There are no
    down-migrations: reversing a schema change on a store holding real memory is
    a restore-from-backup operation, not a routine one.
    """

    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]


def _statements(script: str) -> list[str]:
    """Split a multi-statement script into complete statements, in order.

    Uses ``sqlite3.complete_statement`` rather than splitting on ``;``, because a
    trigger body carries its own semicolons (``BEGIN … END;``) and a naive split
    would cut it in half.
    """
    statements: list[str] = []
    pending = ""
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            if pending.strip():
                statements.append(pending.strip())
            pending = ""
    if pending.strip():
        raise ValueError(f"incomplete SQL statement at end of script: {pending.strip()[:80]!r}")
    return statements


def _execute_script(conn: sqlite3.Connection, script: str) -> None:
    """Run a multi-statement script **inside** the caller's transaction.

    Never ``conn.executescript()`` in a migration. ``executescript`` issues an
    implicit ``COMMIT`` of any open transaction before it runs, so inside
    ``run_working_migrations()``'s transaction it silently committed every earlier
    migration *and* the destructive steps before it, then ran the rest outside any
    transaction. A failure part-way left the database half-migrated with no
    version recorded, and ``db.transaction()``'s ``ROLLBACK`` then raised
    *"cannot rollback - no transaction is active"*, replacing the real error
    (merged-queue item 8, plan B3). Measured before the fix: ``in_transaction``
    True before ``executescript``, False after. Migration 6 drops and recreates
    ``supersedes`` before creating its two cycle-guard triggers, so a failure in
    between left the table with no cycle guards and nothing reporting it.
    """
    for statement in _statements(script):
        conn.execute(statement)
    if not conn.in_transaction:  # pragma: no cover - a guard, not a path
        raise RuntimeError("a migration statement ended the transaction it ran in")


# Version 1 is the initial schema in working.sql, recorded as applied when the
# database is first created. New changes start at 2.
INITIAL_VERSION = 1
INITIAL_NAME = "initial_schema"

def _v2_artifacts(conn: sqlite3.Connection) -> None:
    """Version 2 — ingested files. Design of record: ``docs/INGESTION_DESIGN.md``.

    **Not added to ``working.sql``**, deliberately. That file is the version 1
    definition and stays that way; a change made in both places would apply
    twice on a fresh store, and ``ALTER TABLE ADD COLUMN`` is not idempotent.
    ``init_databases()`` runs ``working.sql`` and then this, so a brand-new
    database and a database created before this task both arrive at the same
    schema by the same path — which also means this migration is exercised on
    every fresh store, including every test run, rather than once in production.
    """
    conn.execute(
        """
        CREATE TABLE artifacts (
            id                TEXT PRIMARY KEY,
            -- Uploader. NOT NULL: an artifact with nobody behind it is not a
            -- state this system should be able to represent.
            user_id           TEXT NOT NULL,
            -- As supplied by the client. UNTRUSTED — never used to build a
            -- path (see program/artifacts/ingest.py). Kept because it is what
            -- the person calls the file.
            filename          TEXT NOT NULL,
            -- Detected from content, not taken from the upload header, which
            -- the client controls.
            content_type      TEXT NOT NULL,
            size_bytes        INTEGER NOT NULL,
            -- Of the stored bytes. Same role as chunks.text_sha256: detects a
            -- file changing underneath the rows derived from it.
            sha256            TEXT NOT NULL,
            -- RELATIVE to config.artifact_dir(). An absolute path breaks the
            -- moment the store moves, and a backup is restored elsewhere.
            storage_path      TEXT NOT NULL,
            -- Decision #10 already uses this word for creative writing; Phase 4
            -- adds generated images. Deliberately not CHECK-constrained, for
            -- chunks.source_type's reason: a new kind should not need a
            -- migration.
            artifact_type     TEXT NOT NULL,
            -- Whether the content was actually read. CHECK-constrained because
            -- the vocabulary is closed and small, as users.role is. This is what
            -- makes "was this file read?" answerable structurally instead of
            -- inferred from whether extracted_text happens to be empty — the
            -- distinction task 3.1 needs, and the same one ToolResult draws
            -- between TIMEOUT and TOOL_ERROR.
            extraction_status TEXT NOT NULL
                CHECK (extraction_status IN ('extracted', 'metadata_only', 'failed')),
            -- NULL unless extraction_status = 'extracted'.
            extracted_text    TEXT,
            -- Why, when a file was not read. A file that was not read must be
            -- able to say why.
            extraction_note   TEXT,
            created_at        TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
        """
    )
    conn.execute("CREATE INDEX idx_artifacts_user ON artifacts(user_id)")
    conn.execute("CREATE INDEX idx_artifacts_sha256 ON artifacts(sha256)")
    conn.execute("CREATE INDEX idx_artifacts_type ON artifacts(artifact_type)")

    # The link a document chunk needs, symmetric with conversation_id. Without
    # it a retrieved file chunk cannot say which file it came from, and
    # first_message_id/last_message_id are meaningless for a document — so
    # provenance would be returned (D6) with nothing in it.
    conn.execute("ALTER TABLE chunks ADD COLUMN artifact_id TEXT REFERENCES artifacts(id)")
    conn.execute("CREATE INDEX idx_chunks_artifact ON chunks(artifact_id)")


def _v3_integrity_check(conn: sqlite3.Connection) -> None:
    """Version 3 — where the fabrication gate's verdict lives.

    Design of record: ``docs/FABRICATION_GATE_DESIGN.md`` O1. Nullable JSON on
    the assistant message the verdict is about.

    **Not folded into ``tool_trace``.** That column is the tool trace; a turn
    that called no tools would otherwise carry a "tool trace" describing an
    integrity check, and the fabrication gate's own evidence would share a column
    with the thing it reasons over.

    **Not log-only.** A verdict that exists only in the log is unqueryable, and
    the eval harness (a separate Tier 2 task) could never replay what production
    actually decided.

    NULL means *no verdict recorded* — a message written before this migration,
    or by a path that does not run the gate. It does not mean "clean"; the gate
    writes an explicit ``unavailable`` status for that case, which is the whole
    point of the column existing.
    """
    conn.execute("ALTER TABLE messages ADD COLUMN integrity_check TEXT")


def _v4_integrity_advisory(conn: sqlite3.Connection) -> None:
    """Version 4 — the advisory channel. Design revision 7, F33.

    Nullable JSON holding what the classifier said about **tool** claims, which
    it has no authority over: the deterministic rules own that class, and
    revision 5 made that a property of the code rather than a prompt
    instruction. This records the judgment without letting it gate anything.

    **Its own column, not a key inside ``integrity_check``.** Exactly migration
    3's own argument one layer on: that column is the authoritative verdict, and
    a non-authoritative signal sharing it invites a future reader to take one for
    the other. Here the boundary is visible in the schema, and "the advisory
    fired while the verdict was clean" is a trivial query.

    NULL means *no advisory recorded*. An empty list means *the classifier was
    asked and said nothing the rules had missed* — per O17, only misses are
    recorded, so the channel stays additive rather than duplicating the verdict.
    """
    conn.execute("ALTER TABLE messages ADD COLUMN integrity_advisory TEXT")


def _v5_supersedes_by_message(conn: sqlite3.Connection) -> None:
    """Version 5 — `supersedes` moves from chunk granularity to message.

    Design of record: ``docs/CORRECTION_DESIGN.md`` C3. Three reasons, each
    measured against the build as it is:

    * **A chunk holds content the correction says nothing about.** Up to eight
      turns packed to 2,500 characters, boundaries chosen by size. Marking one
      superseded asserts staleness for all of it.
    * **The timing gap dissolves.** Chunking never indexes the open trailing
      group, so the normal case — correcting something said a minute ago — has no
      chunk to link to yet. Messages exist the moment they are saved.
    * **Chunks are derived and rebuildable; links to them are not.** A re-chunk,
      a restore, or a change to ``chunking.target_chars`` leaves a chunk-level
      link pointing at something that no longer means what it meant.

    **This is destructive, and that is acceptable here specifically**: the table
    has no production rows — no classifier has ever written to it — and decision
    #16 wipes the database before go-live with no carve-outs. Keeping the old
    table alongside would leave two link tables, one dead, and a future reader
    guessing which one retrieval honours.

    The constraints and the cycle guards come across unchanged in substance,
    rewritten against the new columns. They still reject the *link*, never a
    message: no raw experience is touched by a correction.
    """
    conn.execute("DROP TRIGGER IF EXISTS supersedes_no_cycle_insert")
    conn.execute("DROP TRIGGER IF EXISTS supersedes_no_cycle_update")
    conn.execute("DROP TABLE IF EXISTS supersedes")
    _execute_script(conn, """
        CREATE TABLE supersedes (
            id                      TEXT PRIMARY KEY,
            superseding_message_id  TEXT NOT NULL,
            superseded_message_id   TEXT NOT NULL,
            classifier_model        TEXT,
            confidence              REAL,
            rationale               TEXT,
            created_at              TEXT NOT NULL,
            FOREIGN KEY (superseding_message_id) REFERENCES messages(id),
            FOREIGN KEY (superseded_message_id) REFERENCES messages(id),
            UNIQUE (superseding_message_id, superseded_message_id),
            CHECK (superseding_message_id <> superseded_message_id)
        );

        CREATE INDEX idx_supersedes_superseded
            ON supersedes(superseded_message_id);
        CREATE INDEX idx_supersedes_superseding
            ON supersedes(superseding_message_id);

        CREATE TRIGGER supersedes_no_cycle_insert
        BEFORE INSERT ON supersedes
        WHEN EXISTS (
            WITH RECURSIVE forward(id) AS (
                SELECT new.superseding_message_id
                UNION
                SELECT s.superseding_message_id
                  FROM supersedes s
                  JOIN forward f ON s.superseded_message_id = f.id
            )
            SELECT 1 FROM forward WHERE id = new.superseded_message_id
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'supersedes cycle: this link would make correction resolution non-terminating'
            );
        END;

        CREATE TRIGGER supersedes_no_cycle_update
        BEFORE UPDATE OF superseding_message_id, superseded_message_id ON supersedes
        WHEN EXISTS (
            WITH RECURSIVE forward(id) AS (
                SELECT new.superseding_message_id
                UNION
                SELECT s.superseding_message_id
                  FROM supersedes s
                  JOIN forward f ON s.superseded_message_id = f.id
                 WHERE s.id <> old.id
            )
            SELECT 1 FROM forward WHERE id = new.superseded_message_id
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'supersedes cycle: this link would make correction resolution non-terminating'
            );
        END;
    """)


def _v6_supersedes_replacement(conn: sqlite3.Connection) -> None:
    """Version 6 — `supersedes.replacement`: did the correction give a new value?

    Design of record: ``docs/RETRIEVAL_SUPERSESSION_DESIGN.md`` R4, approved at
    review 2026-09-18 (RO1). Required by CO8, which broadened what counts as a
    correction: a message may now state that an earlier claim is wrong **without
    saying what is true instead**, so a link no longer implies a replacement value
    exists. Task 3.5 has to render those two cases differently, and nothing in the
    store could tell them apart.

    ``replaced`` — the correction supplied the new value.
    ``contradicted`` — it said the earlier statement is wrong and gave no value.

    **NOT NULL with no default, deliberately.** A default would let a writer omit
    the label and silently get whichever state is cheaper to render; a nullable
    column would make "the classifier did not say" a third state that reads as a
    missing feature rather than a failure. The single writer
    (``corrections.record()``) can always supply it, because
    ``corrections._parse()`` refuses a reply that does not.

    **Recreated rather than ALTERed, and the reason is SQLite's**, not taste:
    ``ALTER TABLE ADD COLUMN`` with ``NOT NULL`` *requires* a non-null default,
    which is precisely the failure above. The alternative — a nullable column plus
    a ``BEFORE INSERT`` trigger enforcing both the NOT NULL and the vocabulary —
    would put one constraint in two mechanisms and leave the schema not saying what
    it means. Destructive on migration 5's own grounds: this build's data is
    disposable, decision #16 wipes before go-live, and any rows here are dev links
    written since 3.3 landed.

    The constraints and both cycle guards come across unchanged. They are verified
    by the existing cycle tests rather than by reading — a transcription error in a
    recursive trigger is exactly the kind that looks right.
    """
    conn.execute("DROP TRIGGER IF EXISTS supersedes_no_cycle_insert")
    conn.execute("DROP TRIGGER IF EXISTS supersedes_no_cycle_update")
    conn.execute("DROP TABLE IF EXISTS supersedes")
    _execute_script(conn, """
        CREATE TABLE supersedes (
            id                      TEXT PRIMARY KEY,
            superseding_message_id  TEXT NOT NULL,
            superseded_message_id   TEXT NOT NULL,
            replacement             TEXT NOT NULL,
            classifier_model        TEXT,
            confidence              REAL,
            rationale               TEXT,
            created_at              TEXT NOT NULL,
            FOREIGN KEY (superseding_message_id) REFERENCES messages(id),
            FOREIGN KEY (superseded_message_id) REFERENCES messages(id),
            UNIQUE (superseding_message_id, superseded_message_id),
            CHECK (superseding_message_id <> superseded_message_id),
            CHECK (replacement IN ('replaced', 'contradicted'))
        );

        CREATE INDEX idx_supersedes_superseded
            ON supersedes(superseded_message_id);
        CREATE INDEX idx_supersedes_superseding
            ON supersedes(superseding_message_id);

        CREATE TRIGGER supersedes_no_cycle_insert
        BEFORE INSERT ON supersedes
        WHEN EXISTS (
            WITH RECURSIVE forward(id) AS (
                SELECT new.superseding_message_id
                UNION
                SELECT s.superseding_message_id
                  FROM supersedes s
                  JOIN forward f ON s.superseded_message_id = f.id
            )
            SELECT 1 FROM forward WHERE id = new.superseded_message_id
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'supersedes cycle: this link would make correction resolution non-terminating'
            );
        END;

        CREATE TRIGGER supersedes_no_cycle_update
        BEFORE UPDATE OF superseding_message_id, superseded_message_id ON supersedes
        WHEN EXISTS (
            WITH RECURSIVE forward(id) AS (
                SELECT new.superseding_message_id
                UNION
                SELECT s.superseding_message_id
                  FROM supersedes s
                  JOIN forward f ON s.superseded_message_id = f.id
                 WHERE s.id <> old.id
            )
            SELECT 1 FROM forward WHERE id = new.superseded_message_id
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'supersedes cycle: this link would make correction resolution non-terminating'
            );
        END;
    """)


def _v7_artifact_integrity_check(conn: sqlite3.Connection) -> None:
    """Version 7 — the fabrication gate's verdict on an artifact.

    Design of record: ``docs/REFLECTION_JOURNAL_DESIGN.md`` J7. Its first writer is
    the reflection journal, whose entries are the most confabulation-prone text
    this system produces: the entity looking back on a day is the exact question
    the prior build confabulated on. A log-only verdict there would be the
    unmounted-gate shape, so it is persisted.

    **Migration 3's semantics, unchanged.** Nullable JSON, and **NULL means no
    verdict recorded, never clean**: every existing artifact, and every kind that
    does not run the gate, stays NULL. The gate writes an explicit
    ``unavailable`` when its classifier cannot run, which is what keeps NULL from
    ever standing in for "checked and fine".

    **On ``artifacts``, under the same name as on ``messages``**, so "flagged
    journal entries" and "flagged turns" are the same query shape. Generic rather
    than journal-specific: which other kinds should ever write it is a separate
    decision, and creative writing should not (fiction is not a truth claim,
    ``kinds.py``).

    **No advisory column beside it.** The journal's identity-only gate mode (J8)
    produces no advisory notes; that channel exists for tool claims.

    One statement, inside the runner's transaction like every migration. SQLite's
    ``ALTER TABLE`` is transactional, so a failure later in the same run removes
    the column again; the forced-failure test asserts exactly that.
    """
    conn.execute("ALTER TABLE artifacts ADD COLUMN integrity_check TEXT")


def _v8_notes(conn: sqlite3.Connection) -> None:
    """Version 8 — Notes. Design of record: ``docs/NOTES_DESIGN.md`` (revision 4, approved
    2026-10-01) N13; build plan ``docs/NOTES_BUILD_PLAN.md``, piece 1.

    Three tables, a view and an FTS index, all in ``working.db`` (nothing in the archive, on
    this module's rule), in **one migration** run through ``_execute_script`` inside the
    runner's transaction (B3). **Nothing in ``working.sql``.**

    Rulings of 2026-10-01/02 that shape it:

    * ``note_proposals.status`` is ``pending | approved | edited | rejected |
      applied_without_review`` (N17 #22).
    * **A proposal is always inserted ``pending`` and decided by an UPDATE in the same
      transaction, auto-apply included**, so nothing needs an insert exception: a
      ``BEFORE INSERT`` trigger refuses any other starting status (approved), and **every
      column of a decided proposal is frozen** by a ``BEFORE UPDATE`` trigger (approved at
      review; it also holds N17 #21's one-way status rule, which it subsumes).
    * ``approval_log`` is append-only in the schema: ``BEFORE UPDATE`` and ``BEFORE DELETE``
      raise (approved).
    * **A retired or superseded note is frozen** (ruling of 2026-10-02): a ``BEFORE UPDATE``
      trigger refuses every change to a note whose ``status`` is not ``active``, so nothing,
      not even a direct ``UPDATE`` back to ``active``, alters what a note said once it left
      the active set. Retiring and superseding themselves are updates **from** ``active`` and
      still work. (Applied to migration 8 in place: the real store is at version 6, so 8 has
      never run on real data.)
    * **Deletes (ruling of 2026-10-02):** a decided proposal cannot be deleted (a pending one
      may be), and **nothing can be deleted from ``notes``**: retiring and superseding change
      ``status`` and keep the text. So there is no ``AFTER DELETE`` FTS trigger: it could never
      fire.
    * ``resulting_note_id`` is **the note the proposal created or changed** (for a retire, the
      retired note's id) and is non-null exactly when ``status`` is ``approved``, ``edited`` or
      ``applied_without_review``. The note row therefore exists before the proposal is flipped,
      in the same transaction.
    * **``approval_log.decision`` is NOT closed in the schema**: the table is shared across
      capabilities, so the vocabulary is validated in code (``db.APPROVAL_DECISIONS`` and
      ``db.record_approval``), where a new capability can add its own without a migration.
    * No ``reason`` column on proposals; a reviewer's reason lives in
      ``approval_log.detail``.
    * ``evidence`` is ``NOT NULL`` and must be a **non-empty JSON array** (CHECK).
    * **REPLACE cannot get round the guards** (found by testing, 2026-10-02): SQLite skips
      DELETE triggers for the row an ``INSERT OR REPLACE`` or ``UPDATE OR REPLACE`` removes
      unless ``recursive_triggers`` is on, so those statements overwrote rows the delete guards
      protect. ``BEFORE INSERT`` triggers refuse an existing id (or explicit rowid) on all three
      tables, and ``BEFORE UPDATE`` triggers refuse changing an id or rowid on ``notes`` and
      ``note_proposals`` (``approval_log`` refuses every update), and an ``AFTER INSERT``
      trigger on each table refuses a negative rowid (``new.rowid`` is -1 when none was given,
      so an explicit -1 could not otherwise be told from none). No connection pragma is
      changed.

    **The FTS index is external content over a VIEW of the active notes, not over ``notes``.**
    Found while building: with the content table being ``notes`` itself and triggers indexing
    only ``status = 'active'`` rows, FTS5's content-comparing check
    (``INSERT INTO notes_fts(notes_fts, rank) VALUES('integrity-check', 1)``) reports
    "database disk image is malformed" as soon as one note is retired, because the index
    legitimately lacks a row the table has. Over ``active_notes`` the comparison is exact, and a
    deliberately drifted index is detected (both measured, SQLite 3.53.1). That check is what
    ``scripts.note check`` needs, so this departs from N13's "over notes(subject, text)" in
    the table named, not in the behaviour.

    **Constraints beyond N13's list, flagged for the schema review rather than assumed:**
    the ``action``/``target_note_id`` consistency CHECK (add has no target and needs text;
    revise needs both; retire needs a target), ``json_valid`` on every JSON column, and
    ``decided_at`` set exactly when the proposal is no longer pending.
    **Rowids.** ``notes`` has a ``TEXT`` primary key, so its rowid is implicit, exactly as
    ``chunks``' is under ``chunks_fts``. An implicit rowid is not guaranteed stable across a
    ``VACUUM``, which could silently re-pair index entries with the wrong rows, so **nothing in
    this build runs ``VACUUM``** (a test scans for it).
    """
    _execute_script(conn, """
        CREATE TABLE notes (
            id                 TEXT PRIMARY KEY,
            subject_kind       TEXT NOT NULL
                CHECK (subject_kind IN ('person', 'topic', 'project')),
            subject            TEXT NOT NULL,
            subject_user_id    TEXT REFERENCES users(id),
            text               TEXT NOT NULL,
            status             TEXT NOT NULL
                CHECK (status IN ('active', 'superseded', 'retired')),
            version            INTEGER NOT NULL CHECK (version >= 1),
            previous_note_id   TEXT REFERENCES notes(id),
            origin             TEXT NOT NULL CHECK (origin IN ('entity', 'operator')),
            created_at         TEXT NOT NULL,
            last_confirmed_at  TEXT NOT NULL,
            retired_at         TEXT
        );
        CREATE INDEX idx_notes_status ON notes(status);
        CREATE INDEX idx_notes_subject_user ON notes(subject_user_id);
        CREATE INDEX idx_notes_previous ON notes(previous_note_id);

        CREATE TABLE note_proposals (
            id                 TEXT PRIMARY KEY,
            action             TEXT NOT NULL CHECK (action IN ('add', 'revise', 'retire')),
            target_note_id     TEXT REFERENCES notes(id),
            subject_kind       TEXT NOT NULL
                CHECK (subject_kind IN ('person', 'topic', 'project')),
            subject            TEXT NOT NULL,
            subject_user_id    TEXT REFERENCES users(id),
            text               TEXT,
            -- A non-empty JSON array: an entity proposal always has evidence (N4).
            -- json_array_length is 0 for anything that is not an array (an object, null, a
            -- scalar), so one test covers both; the CASE keeps it from running on non-JSON.
            evidence           TEXT NOT NULL CHECK (
                CASE WHEN json_valid(evidence) THEN json_array_length(evidence) >= 1
                     ELSE 0 END
            ),
            conversation_id    TEXT NOT NULL REFERENCES conversations(id),
            user_message_id    TEXT NOT NULL REFERENCES messages(id),
            call_id            TEXT,
            user_id            TEXT NOT NULL REFERENCES users(id),
            status             TEXT NOT NULL
                CHECK (status IN ('pending', 'approved', 'edited', 'rejected',
                                  'applied_without_review')),
            untrusted_context  TEXT
                CHECK (untrusted_context IS NULL OR json_valid(untrusted_context)),
            integrity_check    TEXT
                CHECK (integrity_check IS NULL OR json_valid(integrity_check)),
            created_at         TEXT NOT NULL,
            decided_at         TEXT,
            resulting_note_id  TEXT REFERENCES notes(id),
            CHECK (
                (action = 'add' AND target_note_id IS NULL AND text IS NOT NULL)
                OR (action = 'revise' AND target_note_id IS NOT NULL AND text IS NOT NULL)
                OR (action = 'retire' AND target_note_id IS NOT NULL)
            ),
            CHECK ((status = 'pending') = (decided_at IS NULL)),
            CHECK ((status IN ('approved', 'edited', 'applied_without_review'))
                   = (resulting_note_id IS NOT NULL))
        );
        CREATE INDEX idx_note_proposals_status ON note_proposals(status);
        CREATE INDEX idx_note_proposals_target ON note_proposals(target_note_id);
        CREATE INDEX idx_note_proposals_conversation ON note_proposals(conversation_id);

        CREATE TABLE approval_log (
            id            TEXT PRIMARY KEY,
            capability    TEXT NOT NULL,
            subject_kind  TEXT NOT NULL,
            subject_id    TEXT NOT NULL,
            decision      TEXT NOT NULL,
            decided_by    TEXT NOT NULL,
            detail        TEXT NOT NULL CHECK (json_valid(detail)),
            created_at    TEXT NOT NULL
        );
        CREATE INDEX idx_approval_log_capability ON approval_log(capability, created_at);
        CREATE INDEX idx_approval_log_subject ON approval_log(subject_kind, subject_id);

        CREATE VIEW active_notes AS
            SELECT rowid AS rid, subject, text FROM notes WHERE status = 'active';

        CREATE VIRTUAL TABLE notes_fts USING fts5(
            subject,
            text,
            content = 'active_notes',
            content_rowid = 'rid',
            tokenize = 'unicode61 remove_diacritics 2'
        );

        CREATE TRIGGER notes_fts_insert AFTER INSERT ON notes
        WHEN new.status = 'active'
        BEGIN
            INSERT INTO notes_fts(rowid, subject, text)
                VALUES (new.rowid, new.subject, new.text);
        END;

        CREATE TRIGGER notes_fts_update AFTER UPDATE ON notes
        BEGIN
            INSERT INTO notes_fts(notes_fts, rowid, subject, text)
                SELECT 'delete', old.rowid, old.subject, old.text WHERE old.status = 'active';
            INSERT INTO notes_fts(rowid, subject, text)
                SELECT new.rowid, new.subject, new.text WHERE new.status = 'active';
        END;

        CREATE TRIGGER notes_inactive_is_frozen BEFORE UPDATE ON notes
        WHEN old.status <> 'active'
        BEGIN
            SELECT RAISE(
                ABORT,
                'a retired or superseded note is frozen: its text is kept as it was'
            );
        END;

        CREATE TRIGGER notes_no_delete BEFORE DELETE ON notes
        BEGIN
            SELECT RAISE(ABORT, 'notes are never deleted: retire or supersede them');
        END;

        CREATE TRIGGER note_proposals_decided_no_delete BEFORE DELETE ON note_proposals
        WHEN old.status <> 'pending'
        BEGIN
            SELECT RAISE(ABORT, 'a decided note proposal is final and is not deleted');
        END;

        CREATE TRIGGER note_proposals_insert_pending BEFORE INSERT ON note_proposals
        WHEN new.status <> 'pending'
        BEGIN
            SELECT RAISE(
                ABORT,
                'a note proposal is inserted pending and decided by an update in the same '
                || 'transaction'
            );
        END;

        CREATE TRIGGER note_proposals_decided_is_final BEFORE UPDATE ON note_proposals
        WHEN old.status <> 'pending'
        BEGIN
            SELECT RAISE(
                ABORT,
                'a decided note proposal is final: a change of mind is a new proposal'
            );
        END;

        -- REPLACE bypasses the delete triggers above: with recursive_triggers off (SQLite's
        -- default, and this build changes no connection pragma), a row deleted to resolve an
        -- INSERT OR REPLACE, REPLACE INTO or UPDATE OR REPLACE conflict fires no DELETE trigger.
        -- Measured: it overwrote a row guarded by a BEFORE DELETE trigger. These close it: an
        -- insert may not reuse an existing id (or an explicit existing rowid; ``new.rowid`` is -1
        -- when none was given), and an update may not change an id or rowid.
        CREATE TRIGGER notes_no_replace BEFORE INSERT ON notes
        WHEN EXISTS (SELECT 1 FROM notes WHERE id = new.id)
          OR (new.rowid <> -1 AND EXISTS (SELECT 1 FROM notes WHERE rowid = new.rowid))
        BEGIN
            SELECT RAISE(ABORT, 'a note is never replaced: its id or rowid exists');
        END;

        CREATE TRIGGER notes_id_is_final BEFORE UPDATE ON notes
        WHEN new.id <> old.id OR new.rowid <> old.rowid
        BEGIN
            SELECT RAISE(ABORT, 'a note keeps its id and rowid');
        END;

        CREATE TRIGGER note_proposals_no_replace BEFORE INSERT ON note_proposals
        WHEN EXISTS (SELECT 1 FROM note_proposals WHERE id = new.id)
          OR (new.rowid <> -1 AND EXISTS (SELECT 1 FROM note_proposals WHERE rowid = new.rowid))
        BEGIN
            SELECT RAISE(ABORT, 'a note proposal is never replaced: its id or rowid exists');
        END;

        CREATE TRIGGER note_proposals_id_is_final BEFORE UPDATE ON note_proposals
        WHEN new.id <> old.id OR new.rowid <> old.rowid
        BEGIN
            SELECT RAISE(ABORT, 'a note proposal keeps its id and rowid');
        END;

        CREATE TRIGGER approval_log_no_replace BEFORE INSERT ON approval_log
        WHEN EXISTS (SELECT 1 FROM approval_log WHERE id = new.id)
          OR (new.rowid <> -1 AND EXISTS (SELECT 1 FROM approval_log WHERE rowid = new.rowid))
        BEGIN
            SELECT RAISE(ABORT, 'an approval_log row is never replaced: its id (or rowid) exists');
        END;

        -- ``new.rowid`` is -1 in a BEFORE INSERT trigger when no rowid was given, so an
        -- explicit rowid of -1 cannot be told apart from none and would slip past the guards
        -- above. Auto-assigned rowids are positive; refusing a negative one after the insert
        -- (which aborts the whole statement, a REPLACE's deletion included) closes that.
        CREATE TRIGGER notes_no_negative_rowid AFTER INSERT ON notes
        WHEN new.rowid < 0
        BEGIN
            SELECT RAISE(ABORT, 'a negative rowid is refused');
        END;

        CREATE TRIGGER note_proposals_no_negative_rowid AFTER INSERT ON note_proposals
        WHEN new.rowid < 0
        BEGIN
            SELECT RAISE(ABORT, 'a negative rowid is refused');
        END;

        CREATE TRIGGER approval_log_no_negative_rowid AFTER INSERT ON approval_log
        WHEN new.rowid < 0
        BEGIN
            SELECT RAISE(ABORT, 'a negative rowid is refused');
        END;

        CREATE TRIGGER approval_log_append_only_update BEFORE UPDATE ON approval_log
        BEGIN
            SELECT RAISE(ABORT, 'approval_log is append-only');
        END;

        CREATE TRIGGER approval_log_append_only_delete BEFORE DELETE ON approval_log
        BEGIN
            SELECT RAISE(ABORT, 'approval_log is append-only');
        END;
    """)


def _v9_retrieval_capture(conn: sqlite3.Connection) -> None:
    """Version 9 — what retrieval put into each assistant turn's prompt (decision #33).

    A record for reviewing runs: before it, nothing showed which records a reply was
    answering from, so "missed a fact" could not be told apart from "was never shown it".
    Written by ``program/memory/retrieval_capture.py`` after the assistant message is
    durable, in its own transaction, the way the gate's verdict is: **no change to**
    ``db.py``**'s locking or atomicity.** **Nothing reads it at runtime** (a test scans
    ``program/`` for the table names), so the entity's prompt cannot depend on it.

    * ``turn_retrieval``: one row per captured turn. ``outcome`` is explicit, never
      inferred from a count: ``records`` (retrieval returned hits), ``empty`` (it ran and
      returned nothing) or ``not_run`` (it did not run, or failed). ``lexical_ran`` and
      ``vector_ran`` say whether each search ran, with the reason when it did not; both are
      NULL exactly when the outcome is ``not_run``.
    * ``turn_retrieved_records``: one row per ranked hit, in rank order, including hits
      left out of the prompt for the turn's room (``label`` NULL, 0 characters), with the
      hit's rank in each search before fusion (NULL where that search did not return it).
    * ``turn_capture_status``: a view with **one row per assistant message**, so a turn the
      capture missed is visible rather than absent. ``status`` is the turn's outcome, or
      ``not_captured`` for a turn after this migration with no capture row (its capture
      failed after the message was saved), or ``before_capture`` for a turn older than this
      migration. The gate keeps ``unavailable`` apart from NULL the same way. A row in the
      message's own transaction would close the gap entirely, but that transaction is
      ``db.save_message``'s, and changing it is ``db.py`` atomicity (Tier 3).
    * ``chunk_id`` has **no foreign key**: the capture describes what was sent, and must not
      stand in the way of anything that later changes ``chunks``.
    """
    _execute_script(conn, """
        CREATE TABLE turn_retrieval (
            message_id              TEXT PRIMARY KEY REFERENCES messages(id),
            outcome                 TEXT NOT NULL
                                    CHECK (outcome IN ('records', 'empty', 'not_run')),
            lexical_ran             INTEGER CHECK (lexical_ran IN (0, 1)),
            lexical_skip_reason     TEXT,
            vector_ran              INTEGER CHECK (vector_ran IN (0, 1)),
            vector_skip_reason      TEXT,
            records                 INTEGER NOT NULL CHECK (records >= 0),
            block_chars             INTEGER NOT NULL CHECK (block_chars >= 0),
            continuations_withheld  INTEGER NOT NULL CHECK (continuations_withheld >= 0),
            hits_left_out           INTEGER NOT NULL CHECK (hits_left_out >= 0),
            truncated               INTEGER NOT NULL CHECK (truncated IN (0, 1)),
            captured_at             TEXT NOT NULL,
            CHECK ((outcome = 'not_run') = (lexical_ran IS NULL AND vector_ran IS NULL)),
            CHECK ((lexical_ran IS NULL) = (vector_ran IS NULL)),
            CHECK (outcome = 'records' OR (records = 0 AND block_chars = 0))
        );

        CREATE TABLE turn_retrieved_records (
            message_id              TEXT NOT NULL REFERENCES turn_retrieval(message_id),
            rank                    INTEGER NOT NULL CHECK (rank >= 1),
            chunk_id                TEXT NOT NULL,
            source_type             TEXT,
            label                   TEXT,
            score                   REAL NOT NULL,
            lexical_rank            INTEGER CHECK (lexical_rank >= 1),
            vector_rank             INTEGER CHECK (vector_rank >= 1),
            rendered_chars          INTEGER NOT NULL CHECK (rendered_chars >= 0),
            continuations_sent      INTEGER NOT NULL CHECK (continuations_sent >= 0),
            continuations_withheld  INTEGER NOT NULL CHECK (continuations_withheld >= 0),
            PRIMARY KEY (message_id, rank)
        );
        CREATE INDEX idx_turn_retrieved_records_chunk ON turn_retrieved_records(chunk_id);

        CREATE VIEW turn_capture_status AS
            SELECT m.id AS message_id, m.conversation_id, m.timestamp,
                   COALESCE(t.outcome,
                            CASE WHEN m.timestamp < (SELECT applied_at FROM schema_version
                                                     WHERE version = 9)
                                 THEN 'before_capture' ELSE 'not_captured' END) AS status
            FROM messages m LEFT JOIN turn_retrieval t ON t.message_id = m.id
            WHERE m.role = 'assistant';
    """)



def _v10_brave_calls(conn: sqlite3.Connection) -> None:
    """Version 10 — every Brave Search API call, counted per calendar month (decisions #38, #39).

    The paid fallback's cost guard (``program/tools/brave.py``). One row per call, **reserved
    before the call is sent** by a single ``INSERT ... SELECT ... WHERE count < stop``, so two
    turns at once cannot both pass the stop; the row's outcome is filled in after. A call
    that was sent counts whether it succeeded or not.

    * ``month`` is the UTC calendar month, ``YYYY-MM``.
    * ``outcome``: ``sent`` (reserved, result not yet recorded, which still counts),
      ``ok`` or ``failed``.
    * ``month_limit`` and ``month_remaining`` are Brave's monthly ``X-RateLimit-Limit`` and
      ``X-RateLimit-Remaining`` figures when sent; NULL otherwise. On a credit-billed plan both
      read 0, and then only the local count stops calls (decision #39).
    * **No query text.** The trace already holds it, and a count does not need it.

    Written in its own transaction through ``db.transaction()``: **no change to ``db.py``'s
    locking or atomicity.**
    """
    _execute_script(conn, """
        CREATE TABLE brave_calls (
            id               TEXT PRIMARY KEY,
            month            TEXT NOT NULL CHECK (month GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]'),
            called_at        TEXT NOT NULL,
            outcome          TEXT NOT NULL CHECK (outcome IN ('sent', 'ok', 'failed')),
            http_status      INTEGER,
            latency_seconds  REAL CHECK (latency_seconds >= 0),
            month_limit      INTEGER,
            month_remaining  INTEGER
        );
        CREATE INDEX idx_brave_calls_month ON brave_calls(month);
    """)


def _v11_notes_v2(conn: sqlite3.Connection) -> None:
    """Version 11 — Notes v2 (decisions #36, #37; ``docs/NOTES_V2_DESIGN.md`` section 5).

    The design calls this migration 10; that number went to the Brave call count first.

    * **``line``** on ``notes`` and ``note_proposals``: the one-line form the listing shows,
      written by the pass and shown in review. Nullable, because rows made before it have none
      (the listing then shows the note's text, cut). One line: no newline is accepted. Its
      length limit is config's (``notes.line_max_chars``), checked in code like ``subject``'s.
      **Migration 8's freeze triggers already cover it**: they refuse every change to a retired
      or superseded note and to a decided proposal, whatever the column, so nothing is added
      (a test proves the new column is frozen with the rest).
    * **``note_passes``**: one row per attempt of the note pass over a closed conversation,
      ``UNIQUE(conversation_id, attempt)``. ``outcome`` is ``proposals``, ``none``,
      ``truncated`` or ``unavailable``; the JSON columns hold each piece's raw reply, which pieces
      were cut and each cut block's text, and the blocks dropped, refused or malformed. Written
      once, in the transaction that writes the attempt's proposals; never updated (a trigger
      refuses it), so a later attempt is a new row.
    * **``note_pass_status``**, a view with **one row per ended conversation**: the latest
      attempt's outcome; ``not_run`` when the conversation is fully chunked and has no attempt;
      ``waiting`` when it is closed but not yet chunked. A failed pass is therefore never "nothing
      to note" (#33's rule), and a cut one never reads as ``proposals`` alone.
    """
    _execute_script(conn, """
        ALTER TABLE notes ADD COLUMN line TEXT
            CHECK (line IS NULL OR (length(line) >= 1 AND instr(line, char(10)) = 0));
        ALTER TABLE note_proposals ADD COLUMN line TEXT
            CHECK (line IS NULL OR (length(line) >= 1 AND instr(line, char(10)) = 0));

        CREATE TABLE note_passes (
            id                TEXT PRIMARY KEY,
            conversation_id   TEXT NOT NULL REFERENCES conversations(id),
            attempt           INTEGER NOT NULL CHECK (attempt >= 1),
            outcome           TEXT NOT NULL
                CHECK (outcome IN ('proposals', 'none', 'truncated', 'unavailable')),
            pieces            INTEGER NOT NULL CHECK (pieces >= 0),
            proposals         INTEGER NOT NULL CHECK (proposals >= 0),
            piece_replies     TEXT NOT NULL CHECK (json_valid(piece_replies)),
            cut_pieces        TEXT NOT NULL CHECK (json_valid(cut_pieces)),
            cut_blocks        TEXT NOT NULL CHECK (json_valid(cut_blocks)),
            set_aside         TEXT NOT NULL CHECK (json_valid(set_aside)),
            notes_list_cut    INTEGER NOT NULL CHECK (notes_list_cut IN (0, 1)),
            error             TEXT,
            seconds           REAL NOT NULL CHECK (seconds >= 0),
            created_at        TEXT NOT NULL,
            UNIQUE (conversation_id, attempt),
            CHECK ((outcome = 'unavailable') = (error IS NOT NULL)),
            CHECK (outcome = 'proposals' OR outcome = 'truncated' OR proposals = 0),
            CHECK (outcome <> 'truncated' OR json_array_length(cut_pieces) >= 1)
        );

        CREATE TRIGGER note_passes_no_update BEFORE UPDATE ON note_passes
        BEGIN
            SELECT RAISE(ABORT, 'a note pass attempt is recorded once; a rerun is a new attempt');
        END;

        CREATE VIEW note_pass_status AS
            SELECT c.id AS conversation_id, c.user_id, c.ended_at, c.chunked,
                   (SELECT COUNT(*) FROM note_passes p WHERE p.conversation_id = c.id)
                       AS attempts,
                   COALESCE(
                       (SELECT p.outcome FROM note_passes p WHERE p.conversation_id = c.id
                        ORDER BY p.attempt DESC LIMIT 1),
                       CASE WHEN c.chunked = 1 THEN 'not_run' ELSE 'waiting' END) AS status,
                   (SELECT json_array_length(p.cut_pieces) FROM note_passes p
                    WHERE p.conversation_id = c.id ORDER BY p.attempt DESC LIMIT 1)
                       AS cut_pieces
            FROM conversations c
            WHERE c.ended_at IS NOT NULL;
    """)


def _v12_message_attachments(conn: sqlite3.Connection) -> None:
    """Version 12 — which uploaded file a person attached to which message (decision #47, U2).

    One row per (message, artifact), written by ``program/engine/turn.py`` after the user's
    message is saved, in its own transaction. The message text itself is stored exactly as
    the person typed it; this table is the only record that a file came with it.

    **In ``working.db``, not ``archive.db``.** ``messages`` is dual-written, but ``artifacts``
    exists only here, and SQLite enforces a foreign key only within one database file, so
    this is the one place both references can be checked. ``archive.db`` has no migration
    path (``test_archive_has_no_migration_path``), and its schema is Tier 3.
    """
    _execute_script(conn, """
        CREATE TABLE message_attachments (
            message_id   TEXT NOT NULL REFERENCES messages(id),
            artifact_id  TEXT NOT NULL REFERENCES artifacts(id),
            PRIMARY KEY (message_id, artifact_id)
        );
    """)


def _v13_moltbook_drafts(conn: sqlite3.Connection) -> None:
    """Version 13 — Moltbook posts and drafts (``docs/MOLTBOOK_POST_DESIGN.md`` P3, P11).

    One row per post the entity wrote: a **draft** (``status`` ``pending``, then ``approved`` or
    ``rejected``, decided once) while ``moltbook.approval_required`` is true, or an **immediate**
    post (``status = 'immediate'``) while it is false (#57, #59).

    * ``title``, ``content`` and ``submolt`` are the entity's words, **kept unchanged**: a trigger
      refuses any UPDATE of them, or of ``user_id`` and ``created_at`` (Lyle cannot edit in v1).
    * ``user_id`` is the person present (``AttributionContext``). There is no conversation column:
      a tool is never told its conversation; ``scripts.moltbook review`` finds the turn through the
      draft's record in that reply's ``tool_trace``.
    * ``send_state``: NULL (not sent), ``sending`` (reserved), ``sent``, ``failed`` or ``unknown``
      (a timeout: entered, outcome unknown). ``local_day`` (``YYYY-MM-DD`` in ``app.timezone``) is
      set when a send is reserved, and the daily ceiling counts every row with a ``send_state``,
      failed and unknown included, so it survives a restart (the ``brave_calls`` precedent).

    Written through ``db.transaction()``: **no change to ``db.py``'s locking or atomicity.**
    """
    _execute_script(conn, """
        CREATE TABLE moltbook_drafts (
            id          TEXT PRIMARY KEY,
            title       TEXT NOT NULL,
            content     TEXT NOT NULL,
            submolt     TEXT,
            user_id     TEXT NOT NULL REFERENCES users(id),
            status      TEXT NOT NULL
                        CHECK (status IN ('pending', 'approved', 'rejected', 'immediate')),
            send_state  TEXT CHECK (send_state IN ('sending', 'sent', 'failed', 'unknown')),
            local_day   TEXT CHECK (local_day GLOB
                                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
            post_id     TEXT,
            sent_at     TEXT,
            send_error  TEXT,
            created_at  TEXT NOT NULL,
            decided_at  TEXT,
            CHECK ((send_state IS NULL) = (local_day IS NULL)),
            CHECK (send_state IS NULL OR status IN ('approved', 'immediate'))
        );
        CREATE INDEX idx_moltbook_drafts_day ON moltbook_drafts(local_day);
        CREATE INDEX idx_moltbook_drafts_status ON moltbook_drafts(status, created_at);
        CREATE TRIGGER moltbook_drafts_words_unchanged
            BEFORE UPDATE OF title, content, submolt, user_id, created_at ON moltbook_drafts
            BEGIN
                SELECT RAISE(ABORT, 'a Moltbook draft keeps the entity''s words unchanged');
            END;
    """)


def _v14_moltbook_submitted_hidden(conn: sqlite3.Connection) -> None:
    """Version 14 — ``moltbook_drafts.send_state`` gains ``submitted_hidden`` (Job L).

    Moltbook may accept a post and hold it **hidden** until a verification challenge is answered
    (its ``skill.md``, read 2026-12-18: ``verification_status`` "pending"). Nothing here answers
    the challenge, so such a send must not be recorded as ``sent`` (which receipts read as
    "posted"). It counts toward the daily ceiling like every reserved send (``send_state IS NOT
    NULL``). No challenge text is stored anywhere.

    **Recreated rather than ALTERed**, for SQLite's reason (migration 6): a CHECK constraint
    cannot be altered. Unlike migration 6 this one **keeps every row**: a real draft exists (the
    first live approve). Every column, CHECK, index and the words trigger come across unchanged
    but for the one added value; nothing references ``moltbook_drafts``.
    """
    conn.execute("DROP TRIGGER IF EXISTS moltbook_drafts_words_unchanged")
    _execute_script(conn, """
        CREATE TABLE moltbook_drafts_v14 (
            id          TEXT PRIMARY KEY,
            title       TEXT NOT NULL,
            content     TEXT NOT NULL,
            submolt     TEXT,
            user_id     TEXT NOT NULL REFERENCES users(id),
            status      TEXT NOT NULL
                        CHECK (status IN ('pending', 'approved', 'rejected', 'immediate')),
            send_state  TEXT CHECK (send_state IN ('sending', 'sent', 'failed', 'unknown',
                                                   'submitted_hidden')),
            local_day   TEXT CHECK (local_day GLOB
                                    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
            post_id     TEXT,
            sent_at     TEXT,
            send_error  TEXT,
            created_at  TEXT NOT NULL,
            decided_at  TEXT,
            CHECK ((send_state IS NULL) = (local_day IS NULL)),
            CHECK (send_state IS NULL OR status IN ('approved', 'immediate'))
        );
        INSERT INTO moltbook_drafts_v14
            (id, title, content, submolt, user_id, status, send_state, local_day, post_id,
             sent_at, send_error, created_at, decided_at)
        SELECT id, title, content, submolt, user_id, status, send_state, local_day, post_id,
               sent_at, send_error, created_at, decided_at
          FROM moltbook_drafts;
        DROP TABLE moltbook_drafts;
        ALTER TABLE moltbook_drafts_v14 RENAME TO moltbook_drafts;
        CREATE INDEX idx_moltbook_drafts_day ON moltbook_drafts(local_day);
        CREATE INDEX idx_moltbook_drafts_status ON moltbook_drafts(status, created_at);
        CREATE TRIGGER moltbook_drafts_words_unchanged
            BEFORE UPDATE OF title, content, submolt, user_id, created_at ON moltbook_drafts
            BEGIN
                SELECT RAISE(ABORT, 'a Moltbook draft keeps the entity''s words unchanged');
            END;
    """)


def _v15_moltbook_verifications(conn: sqlite3.Connection) -> None:
    """Version 15 — ``moltbook_verifications``: every verification challenge's end (Job M, P12).

    Moltbook suspends the account when the last ten challenge attempts all fail (expired or
    incorrect; ``skill.md``). This build stops answering after three in a row until Lyle resets it
    (``scripts.moltbook reset-verify``), so it needs a count that survives a restart.

    **An append-only log, not a counter row.** One row per challenge the build met (answered or
    not) and one per reset; the consecutive-failure count is *derived*: the ``failure = 1`` rows
    after the last ``failure = 0`` row (a ``published`` or a ``reset``), in insertion order
    (``rowid``). A counter row would be a derived number with no record of how it got there;
    triggers refuse UPDATE and DELETE, so the record is the count's whole evidence.

    * ``draft_id`` has no foreign key: a ``reset`` row belongs to no draft, and
      ``moltbook_drafts`` has been rebuilt once already (migration 14).
    * ``detail`` is this build's own words or Moltbook's message fields; **never the challenge
      text**, which is stored nowhere.
    """
    _execute_script(conn, """
        CREATE TABLE moltbook_verifications (
            id          TEXT PRIMARY KEY,
            draft_id    TEXT,
            result      TEXT NOT NULL CHECK (result IN (
                            'published', 'wrong', 'expired', 'invalid_code', 'already_used',
                            'rate_limited', 'rejected', 'no_answer', 'not_sent', 'unsolved',
                            'stopped', 'no_challenge', 'reset')),
            failure     INTEGER NOT NULL CHECK (failure IN (0, 1)),
            status      INTEGER,
            detail      TEXT,
            created_at  TEXT NOT NULL,
            CHECK ((result IN ('published', 'reset')) = (failure = 0)),
            CHECK ((result = 'reset') = (draft_id IS NULL))
        );
        CREATE TRIGGER moltbook_verifications_no_update
            BEFORE UPDATE ON moltbook_verifications
            BEGIN
                SELECT RAISE(ABORT, 'moltbook_verifications is append-only');
            END;
        CREATE TRIGGER moltbook_verifications_no_delete
            BEFORE DELETE ON moltbook_verifications
            BEGIN
                SELECT RAISE(ABORT, 'moltbook_verifications is append-only');
            END;
    """)



def _v16_research_runs(conn: sqlite3.Connection) -> None:
    """Version 16 — ``research_runs``: one row per research run, failed runs included.

    Design of record: ``docs/RESEARCH_DESIGN.md`` R1, R9 piece 2, R13 b; the SQL was approved
    as written by the reviewer on 2026-12-21, gate-unavailable handling included.

    * **A row from the start.** ``research_runs.begin`` inserts it ``running`` before the first
      external call, so a run killed partway stays ``running`` and the report can show it.
    * **It finishes once:** ``running`` becomes ``written`` (a note exists, not yet stored),
      ``stopped`` (an R5 stop; ``stop_reason`` says which) or ``failed`` (an unexpected error).
      ``written`` becomes ``stored`` once, which sets ``artifact_id`` and nothing else. Every other
      update is refused, and so is every delete (triggers).
    * ``origin_kind`` already allows ``queue_item`` and ``scheduler`` (R13 b), because a CHECK
      cannot be altered without rebuilding the table (migration 14's cost); piece 2's code
      accepts ``operator`` only.
    * ``record`` is the R1 run record (JSON). **No page text, no snippet and no note text**: the
      note lives in its ``artifacts`` row, which keeps a copy of the record in
      ``extraction_note``.
    * No ``candidate_id`` yet: research piece 6 adds it with the queue's table.

    Written through ``db.transaction()``: **no change to ``db.py``'s locking or atomicity.**
    """
    _execute_script(conn, """
        CREATE TABLE research_runs (
            id           TEXT PRIMARY KEY,
            topic        TEXT NOT NULL CHECK (length(topic) BETWEEN 1 AND 300),
            origin_kind  TEXT NOT NULL
                         CHECK (origin_kind IN ('operator', 'queue_item', 'scheduler')),
            origin       TEXT NOT NULL CHECK (json_valid(origin)),
            status       TEXT NOT NULL
                         CHECK (status IN ('running', 'written', 'stored', 'stopped', 'failed')),
            stop_reason  TEXT CHECK (stop_reason IN (
                             'ollama_unavailable', 'model_failed', 'output_truncated',
                             'no_queries', 'no_search_ran', 'nothing_found', 'nothing_selected',
                             'no_page_fetched', 'write_budget', 'wall_clock', 'empty_note',
                             'no_citations', 'unexpected')),
            bound_hit    TEXT CHECK (bound_hit IN
                             ('max_queries', 'max_fetches', 'write_budget', 'wall_clock')),
            record       TEXT CHECK (record IS NULL OR json_valid(record)),
            artifact_id  TEXT REFERENCES artifacts(id),
            started_at   TEXT NOT NULL,
            finished_at  TEXT,
            CHECK ((status = 'running') = (finished_at IS NULL)),
            CHECK ((status = 'running') = (record IS NULL)),
            CHECK ((status IN ('stopped', 'failed')) = (stop_reason IS NOT NULL)),
            CHECK ((status = 'stored') = (artifact_id IS NOT NULL))
        );
        CREATE INDEX idx_research_runs_started ON research_runs(started_at);
        CREATE UNIQUE INDEX idx_research_runs_artifact ON research_runs(artifact_id)
            WHERE artifact_id IS NOT NULL;

        CREATE TRIGGER research_runs_fixed_columns
            BEFORE UPDATE OF id, topic, origin_kind, origin, started_at ON research_runs
            BEGIN SELECT RAISE(ABORT, 'a research run''s topic, origin and start are fixed'); END;

        CREATE TRIGGER research_runs_one_way
            BEFORE UPDATE ON research_runs
            WHEN NOT ((OLD.status = 'running' AND NEW.status IN ('written', 'stopped', 'failed'))
                   OR (OLD.status = 'written' AND NEW.status = 'stored'
                       AND NEW.record IS OLD.record AND NEW.finished_at IS OLD.finished_at
                       AND NEW.stop_reason IS OLD.stop_reason
                       AND NEW.bound_hit IS OLD.bound_hit))
            BEGIN SELECT RAISE(ABORT, 'a research run finishes once, then is stored at most once');
            END;

        CREATE TRIGGER research_runs_no_delete
            BEFORE DELETE ON research_runs
            BEGIN SELECT RAISE(ABORT, 'research_runs keeps every run'); END;
    """)


def _v17_research_queue(conn: sqlite3.Connection) -> None:
    """Version 17 — the research queue, and ``research_runs`` rebuilt once to go with it.

    Design of record: ``docs/RESEARCH_DESIGN.md`` R9 row 6, R12 s, R13, R15, R16; the plan was
    approved 2026-12-24.

    **``research_candidates``**, one row per proposed topic.

    * ``proposed_by`` is ``operator`` (Lyle's ``queue add``), ``self_flag`` (piece 7) or ``mining``
      (piece 8). Lyle's items have no reason and no source: a reason is printed as the entity's
      words (S12). An entity's proposal must name its conversation, message and speaker and say
      whether outside text was read first (R16), so an unknown can never pass as "no". A null
      ``reason`` means none was given (R12 o).
    * **Its life** (a trigger): ``proposed`` to ``approved`` or ``rejected``; ``approved`` to
      ``running`` or ``rejected``; ``running`` to ``done`` or ``failed``; ``failed`` to
      ``approved`` or ``rejected``. So starting a run uses up the approval, and a failed item runs
      again only when it is approved again (R12 s). It starts ``proposed`` and is never deleted or
      replaced, and what was proposed never changes.
    * Who approved it and when is in ``approval_log``, not copied here.
    * ``WITHOUT ROWID``: with no rowid there is no rowid to replace a row by (migration 8's cases).

    **``research_runs`` is recreated rather than ALTERed**, because a CHECK cannot be altered
    (migrations 6 and 14). It keeps every row and rowid, checked here before the old table is
    dropped, and every index and trigger of migration 16 word for word. It gains:

    * ``candidate_id``: null for an operator's run, required for any other origin;
    * the stop reason ``conversation_active`` (R16), which nothing writes until piece 10;
    * guards against REPLACE. SQLite fires no DELETE trigger for a row that ``OR REPLACE`` removes,
      so a run could be overwritten through its id, its rowid or its unique ``artifact_id``.

    Written through ``db.transaction()``: **no change to ``db.py``'s locking or atomicity.**
    """
    _execute_script(conn, """
        CREATE TABLE research_candidates (
            id                      TEXT PRIMARY KEY,
            topic                   TEXT NOT NULL CHECK (
                                        length(topic) BETWEEN 1 AND 300 AND trim(topic) <> ''
                                        AND instr(topic, char(10)) = 0
                                        AND instr(topic, char(13)) = 0),
            proposed_by             TEXT NOT NULL
                                    CHECK (proposed_by IN ('operator', 'self_flag', 'mining')),
            reason                  TEXT CHECK (reason IS NULL OR trim(reason) <> ''),
            source_conversation_id  TEXT REFERENCES conversations(id),
            source_message_id       TEXT REFERENCES messages(id),
            speaker_user_id         TEXT REFERENCES users(id),
            after_outside_text      INTEGER CHECK (after_outside_text IN (0, 1)),
            status                  TEXT NOT NULL CHECK (status IN
                                        ('proposed', 'approved', 'rejected', 'running', 'done',
                                         'failed')),
            created_at              TEXT NOT NULL,
            CHECK (CASE WHEN proposed_by = 'operator'
                THEN reason IS NULL AND source_conversation_id IS NULL
                     AND source_message_id IS NULL AND speaker_user_id IS NULL
                     AND after_outside_text IS NULL
                ELSE source_conversation_id IS NOT NULL AND source_message_id IS NOT NULL
                     AND speaker_user_id IS NOT NULL AND after_outside_text IS NOT NULL END)
        ) WITHOUT ROWID;
        CREATE INDEX idx_research_candidates_status ON research_candidates(status, created_at);

        CREATE TRIGGER research_candidates_start_proposed
            BEFORE INSERT ON research_candidates
            WHEN NEW.status <> 'proposed'
            BEGIN SELECT RAISE(ABORT, 'a research item starts as proposed'); END;

        CREATE TRIGGER research_candidates_no_replace
            BEFORE INSERT ON research_candidates
            WHEN EXISTS (SELECT 1 FROM research_candidates WHERE id = NEW.id)
            BEGIN SELECT RAISE(ABORT, 'a research item is never replaced: its id exists'); END;

        CREATE TRIGGER research_candidates_fixed_columns
            BEFORE UPDATE OF id, topic, proposed_by, reason, source_conversation_id,
                             source_message_id, speaker_user_id, after_outside_text, created_at
            ON research_candidates
            BEGIN SELECT RAISE(ABORT, 'what was proposed is fixed'); END;

        CREATE TRIGGER research_candidates_one_way
            BEFORE UPDATE ON research_candidates
            WHEN NOT ((OLD.status = 'proposed' AND NEW.status IN ('approved', 'rejected'))
                   OR (OLD.status = 'approved' AND NEW.status IN ('running', 'rejected'))
                   OR (OLD.status = 'running' AND NEW.status IN ('done', 'failed'))
                   OR (OLD.status = 'failed' AND NEW.status IN ('approved', 'rejected')))
            BEGIN SELECT RAISE(ABORT, 'not a move a research item may make'); END;

        CREATE TRIGGER research_candidates_no_delete
            BEFORE DELETE ON research_candidates
            BEGIN SELECT RAISE(ABORT, 'research_candidates keeps every item'); END;

        CREATE TABLE research_runs_v17 (
            id           TEXT PRIMARY KEY,
            topic        TEXT NOT NULL CHECK (length(topic) BETWEEN 1 AND 300),
            origin_kind  TEXT NOT NULL
                         CHECK (origin_kind IN ('operator', 'queue_item', 'scheduler')),
            origin       TEXT NOT NULL CHECK (json_valid(origin)),
            status       TEXT NOT NULL
                         CHECK (status IN ('running', 'written', 'stored', 'stopped', 'failed')),
            stop_reason  TEXT CHECK (stop_reason IN (
                             'ollama_unavailable', 'model_failed', 'output_truncated',
                             'no_queries', 'no_search_ran', 'nothing_found', 'nothing_selected',
                             'no_page_fetched', 'write_budget', 'wall_clock', 'empty_note',
                             'no_citations', 'conversation_active', 'unexpected')),
            bound_hit    TEXT CHECK (bound_hit IN
                             ('max_queries', 'max_fetches', 'write_budget', 'wall_clock')),
            record       TEXT CHECK (record IS NULL OR json_valid(record)),
            artifact_id  TEXT REFERENCES artifacts(id),
            started_at   TEXT NOT NULL,
            finished_at  TEXT,
            candidate_id TEXT REFERENCES research_candidates(id),
            CHECK ((status = 'running') = (finished_at IS NULL)),
            CHECK ((status = 'running') = (record IS NULL)),
            CHECK ((status IN ('stopped', 'failed')) = (stop_reason IS NOT NULL)),
            CHECK ((status = 'stored') = (artifact_id IS NOT NULL)),
            CHECK ((origin_kind = 'operator') = (candidate_id IS NULL))
        );
        INSERT INTO research_runs_v17
            (rowid, id, topic, origin_kind, origin, status, stop_reason, bound_hit, record,
             artifact_id, started_at, finished_at)
        SELECT rowid, id, topic, origin_kind, origin, status, stop_reason, bound_hit, record,
               artifact_id, started_at, finished_at
          FROM research_runs;
    """)
    columns = ("rowid, id, topic, origin_kind, origin, status, stop_reason, bound_hit, record, "
               "artifact_id, started_at, finished_at")
    old, new = (conn.execute(f"SELECT {columns} FROM {table} ORDER BY rowid").fetchall()
                for table in ("research_runs", "research_runs_v17"))
    if [tuple(row) for row in old] != [tuple(row) for row in new]:
        raise RuntimeError("migration 17 did not copy research_runs exactly; nothing was changed")
    _execute_script(conn, """
        DROP TABLE research_runs;
        ALTER TABLE research_runs_v17 RENAME TO research_runs;
        CREATE INDEX idx_research_runs_started ON research_runs(started_at);
        CREATE UNIQUE INDEX idx_research_runs_artifact ON research_runs(artifact_id)
            WHERE artifact_id IS NOT NULL;

        CREATE TRIGGER research_runs_fixed_columns
            BEFORE UPDATE OF id, topic, origin_kind, origin, started_at ON research_runs
            BEGIN SELECT RAISE(ABORT, 'a research run''s topic, origin and start are fixed'); END;

        CREATE TRIGGER research_runs_one_way
            BEFORE UPDATE ON research_runs
            WHEN NOT ((OLD.status = 'running' AND NEW.status IN ('written', 'stopped', 'failed'))
                   OR (OLD.status = 'written' AND NEW.status = 'stored'
                       AND NEW.record IS OLD.record AND NEW.finished_at IS OLD.finished_at
                       AND NEW.stop_reason IS OLD.stop_reason
                       AND NEW.bound_hit IS OLD.bound_hit))
            BEGIN SELECT RAISE(ABORT, 'a research run finishes once, then is stored at most once');
            END;

        CREATE TRIGGER research_runs_no_delete
            BEFORE DELETE ON research_runs
            BEGIN SELECT RAISE(ABORT, 'research_runs keeps every run'); END;

        CREATE INDEX idx_research_runs_candidate ON research_runs(candidate_id);

        CREATE TRIGGER research_runs_candidate_fixed
            BEFORE UPDATE OF candidate_id ON research_runs
            BEGIN SELECT RAISE(ABORT, 'a research run''s queue item is fixed'); END;

        CREATE TRIGGER research_runs_no_replace
            BEFORE INSERT ON research_runs
            WHEN EXISTS (SELECT 1 FROM research_runs WHERE id = NEW.id
                            OR (NEW.artifact_id IS NOT NULL AND artifact_id = NEW.artifact_id)
                            OR (NEW.rowid <> -1 AND rowid = NEW.rowid))
            BEGIN SELECT RAISE(ABORT, 'a research run is never replaced'); END;

        CREATE TRIGGER research_runs_no_replace_by_update
            BEFORE UPDATE ON research_runs
            WHEN NEW.rowid <> OLD.rowid
              OR (NEW.artifact_id IS NOT NULL AND EXISTS
                  (SELECT 1 FROM research_runs WHERE artifact_id = NEW.artifact_id
                                                 AND id <> OLD.id))
            BEGIN SELECT RAISE(ABORT, 'a research run keeps its rowid, and one note has one run');
            END;

        -- -1 is what NEW.rowid reads as when none was given, as in migration 8.
        CREATE TRIGGER research_runs_no_negative_rowid
            AFTER INSERT ON research_runs
            WHEN NEW.rowid < 0
            BEGIN SELECT RAISE(ABORT, 'a negative rowid is refused'); END;
    """)


def _v18_messages_guard(conn: sqlite3.Connection) -> None:
    """Version 18: the messages copy in ``working.db`` is append-only (B22's second half).

    ``archive.db`` has refused every change since decision #51; its dual-written copy did not,
    and that copy is what every reader uses (history, chunking, the correction step). Adds
    triggers only: no table, column or row changes.

    * **What was said is fixed:** the seven columns ``save_message`` writes. The gate's two
      verdict columns are written after the message and stay writable.
    * **No DELETE, no replacing INSERT and no move of the rowid**, for the reasons in
      ``archive.sql``: ``OR REPLACE`` removes a row without firing a DELETE trigger, and -1 is
      what ``NEW.rowid`` reads as when none was given.

    ``users`` has no guard here: passwords and last-seen times are updated in place.
    """
    _execute_script(conn, """
        CREATE TRIGGER messages_fixed_columns
            BEFORE UPDATE OF id, conversation_id, user_id, role, content, tool_trace, timestamp
            ON messages
            BEGIN SELECT RAISE(ABORT, 'working.db messages: what was said is never changed'); END;

        CREATE TRIGGER messages_fixed_rowid
            BEFORE UPDATE ON messages
            WHEN NEW.rowid <> OLD.rowid
            BEGIN SELECT RAISE(ABORT, 'working.db messages: a message keeps its rowid'); END;

        CREATE TRIGGER messages_no_delete
            BEFORE DELETE ON messages
            BEGIN SELECT RAISE(ABORT, 'working.db messages: a message is never deleted'); END;

        CREATE TRIGGER messages_no_replace
            BEFORE INSERT ON messages
            WHEN EXISTS (SELECT 1 FROM messages WHERE id = NEW.id)
              OR (NEW.rowid <> -1 AND EXISTS (SELECT 1 FROM messages WHERE rowid = NEW.rowid))
            BEGIN SELECT RAISE(ABORT, 'working.db messages: a message is never replaced'); END;

        CREATE TRIGGER messages_no_negative_rowid
            AFTER INSERT ON messages
            WHEN NEW.rowid < 0
            BEGIN SELECT RAISE(ABORT, 'working.db messages: a negative rowid is refused'); END;
    """)


def _v19_reply_requests(conn: sqlite3.Connection) -> None:
    """Version 19: a note or proposal can be a request about how the system replies (decision #71).

    Two columns, added; no table is rebuilt and no row changes.

    * ``reply_request``, on ``notes`` and ``note_proposals``. NULL for every other note. ``asks`` is
      a request to follow; on a proposal, ``ends`` takes an earlier request back.
    * ``replaces_proposal_id``, on ``note_proposals``: the waiting proposal this one replaces or
      ends. Deciding this one settles that one, in one transaction (``note_admin.decide``). An
      earlier request that is already a note is ``target_note_id``'s, as for any other proposal.

    **Migration 8's freeze triggers already cover both** (whatever the column), as they did
    migration 11's ``line``.
    """
    _execute_script(conn, """
        ALTER TABLE notes ADD COLUMN reply_request TEXT
            CHECK (reply_request IS NULL OR reply_request = 'asks');
        ALTER TABLE note_proposals ADD COLUMN reply_request TEXT
            CHECK (reply_request IS NULL OR reply_request IN ('asks', 'ends'));
        ALTER TABLE note_proposals ADD COLUMN replaces_proposal_id TEXT
            REFERENCES note_proposals(id);
    """)


MIGRATIONS: list[Migration] = [
    Migration(version=2, name="artifacts_and_chunk_link", apply=_v2_artifacts),
    Migration(version=3, name="message_integrity_check", apply=_v3_integrity_check),
    Migration(version=4, name="message_integrity_advisory", apply=_v4_integrity_advisory),
    Migration(version=5, name="supersedes_by_message", apply=_v5_supersedes_by_message),
    Migration(version=6, name="supersedes_replacement", apply=_v6_supersedes_replacement),
    Migration(version=7, name="artifact_integrity_check", apply=_v7_artifact_integrity_check),
    Migration(version=8, name="notes", apply=_v8_notes),
    Migration(version=9, name="retrieval_capture", apply=_v9_retrieval_capture),
    Migration(version=10, name="brave_calls", apply=_v10_brave_calls),
    Migration(version=11, name="notes_v2", apply=_v11_notes_v2),
    Migration(version=12, name="message_attachments", apply=_v12_message_attachments),
    Migration(version=13, name="moltbook_drafts", apply=_v13_moltbook_drafts),
    Migration(version=14, name="moltbook_submitted_hidden", apply=_v14_moltbook_submitted_hidden),
    Migration(version=15, name="moltbook_verifications", apply=_v15_moltbook_verifications),
    Migration(version=16, name="research_runs", apply=_v16_research_runs),
    Migration(version=17, name="research_queue", apply=_v17_research_queue),
    Migration(version=18, name="messages_guard", apply=_v18_messages_guard),
    Migration(version=19, name="reply_requests", apply=_v19_reply_requests),
]


def _applied_versions(conn: sqlite3.Connection) -> set[int]:
    rows = conn.execute("SELECT version FROM schema_version").fetchall()
    return {row["version"] for row in rows}


def _record(conn: sqlite3.Connection, version: int, name: str) -> None:
    conn.execute(
        "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
        (version, name, db.now_iso()),
    )


def current_version(conn: sqlite3.Connection | None = None) -> int:
    """Highest applied version, or 0 if the database has no schema yet."""

    def _query(c: sqlite3.Connection) -> int:
        row = c.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
        return row["v"] or 0

    if conn is not None:
        return _query(conn)
    with db.connection() as own:
        return _query(own)


def run_working_migrations() -> list[str]:
    """Apply every pending migration in order. Returns the names applied."""
    applied: list[str] = []

    with db.transaction() as conn:
        known = _applied_versions(conn)

        if INITIAL_VERSION not in known:
            # working.sql has just been executed, so the initial schema exists;
            # this records that fact rather than performing it.
            _record(conn, INITIAL_VERSION, INITIAL_NAME)
            known.add(INITIAL_VERSION)
            applied.append(INITIAL_NAME)

        for migration in sorted(MIGRATIONS, key=lambda m: m.version):
            if migration.version in known:
                continue
            if migration.version <= INITIAL_VERSION:
                raise ValueError(
                    f"migration {migration.version} ({migration.name}) collides with "
                    f"the initial schema version {INITIAL_VERSION}"
                )
            migration.apply(conn)
            _record(conn, migration.version, migration.name)
            applied.append(migration.name)

    return applied


def verify_no_duplicate_versions() -> None:
    """Fail loudly if two migrations claim the same version.

    Called by the test suite. A duplicate version means one of them will be
    skipped on a database that has already seen the other, producing two
    different schemas that both report the same version.
    """
    seen: dict[int, str] = {}
    for migration in MIGRATIONS:
        if migration.version in seen:
            raise ValueError(
                f"duplicate migration version {migration.version}: "
                f"{seen[migration.version]} and {migration.name}"
            )
        seen[migration.version] = migration.name
