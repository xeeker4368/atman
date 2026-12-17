-- archive.db — the durable record. APPEND-ONLY. SHAPE FROZEN.
--
-- This database answers one question: what actually happened, and who said it.
-- Nothing derived lives here. Nothing here is ever updated or deleted in normal
-- operation, and nothing here is migrated — if a later phase needs a new field,
-- it belongs in working.db, not in this file.
--
-- Two tables, deliberately. Every additional table is another thing that can be
-- wrong about the past. Conversation boundaries, chunking state, retrieval
-- metadata and every other derived fact live in working.db. Working.db is NOT
-- rebuildable from this record alone (schema/working.sql lists what exists only
-- there); restore brings back the pair from one backup. This record is not
-- rebuildable from anything.
--
-- Deliberately NOT here, each considered and rejected:
--   * a conversations table — start/end times are derivable from message
--     timestamps grouped by conversation_id, so storing them here would be
--     duplicating a derived fact into the frozen store.
--   * a channel column — this build has one channel (web). iMessage is
--     deferred entirely (PROJECT.md), and user_id already resolves to a person.
--   * anything about chunks, embeddings or retrieval — all derived.

CREATE TABLE IF NOT EXISTS users (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL      -- ISO-8601 UTC
);

CREATE TABLE IF NOT EXISTS messages (
    id               TEXT PRIMARY KEY,
    conversation_id  TEXT NOT NULL,
    user_id          TEXT NOT NULL,   -- attribution; who this turn belongs to
    role             TEXT NOT NULL,   -- 'user' | 'assistant'
    content          TEXT NOT NULL,
    -- The turn's tool trace as JSON, or NULL for turns that called no tools.
    -- Stored here rather than only in working.db because the trace is part of
    -- what happened: it is the ground truth the fabrication gate checks claims
    -- against, and a claim about a tool call is only checkable for as long as
    -- the record of that call survives.
    tool_trace       TEXT,
    timestamp        TEXT NOT NULL,   -- ISO-8601 UTC
    CHECK (role IN ('user', 'assistant'))
);

CREATE INDEX IF NOT EXISTS idx_archive_messages_conversation
    ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_archive_messages_timestamp
    ON messages(timestamp);
CREATE INDEX IF NOT EXISTS idx_archive_messages_user
    ON messages(user_id);

-- ---------------------------------------------------------------------------
-- Guards: append-only in the schema, not only by convention (decision #51, B22)
-- ---------------------------------------------------------------------------
--
-- "SHAPE FROZEN" above covers the tables and columns. These triggers add none;
-- they refuse every statement that would change or remove a row already here:
-- UPDATE, DELETE, and an INSERT that would replace one (INSERT OR REPLACE and
-- REPLACE delete the old row without firing a DELETE trigger, so the insert
-- itself is guarded, by id and by an explicit rowid, as approval_log is). A
-- negative explicit rowid is refused after the insert: new.rowid is -1 in a
-- BEFORE INSERT trigger when none was given, so -1 cannot be told apart there.
--
-- init_databases() re-runs this file on every start, so IF NOT EXISTS gives an
-- existing archive.db the guards, and db.verify_archive_guards() then refuses
-- to start if the archive's triggers differ from these. Changing them is a
-- schema change to the archive (Tier 3). Keep comments outside the bodies: the
-- check compares the stored SQL.

CREATE TRIGGER IF NOT EXISTS archive_messages_no_update
BEFORE UPDATE ON messages
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: a message is never updated');
END;

CREATE TRIGGER IF NOT EXISTS archive_messages_no_delete
BEFORE DELETE ON messages
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: a message is never deleted');
END;

CREATE TRIGGER IF NOT EXISTS archive_messages_no_replace
BEFORE INSERT ON messages
WHEN EXISTS (SELECT 1 FROM messages WHERE id = new.id)
  OR (new.rowid <> -1 AND EXISTS (SELECT 1 FROM messages WHERE rowid = new.rowid))
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: an existing message is never replaced');
END;

CREATE TRIGGER IF NOT EXISTS archive_messages_no_negative_rowid
AFTER INSERT ON messages
WHEN new.rowid < 0
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: a negative rowid is refused');
END;

CREATE TRIGGER IF NOT EXISTS archive_users_no_update
BEFORE UPDATE ON users
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: a user row is never updated');
END;

CREATE TRIGGER IF NOT EXISTS archive_users_no_delete
BEFORE DELETE ON users
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: a user row is never deleted');
END;

CREATE TRIGGER IF NOT EXISTS archive_users_no_replace
BEFORE INSERT ON users
WHEN EXISTS (SELECT 1 FROM users WHERE id = new.id)
  OR (new.rowid <> -1 AND EXISTS (SELECT 1 FROM users WHERE rowid = new.rowid))
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: an existing user row is never replaced');
END;

CREATE TRIGGER IF NOT EXISTS archive_users_no_negative_rowid
AFTER INSERT ON users
WHEN new.rowid < 0
BEGIN
    SELECT RAISE(ABORT, 'archive.db is append-only: a negative rowid is refused');
END;
