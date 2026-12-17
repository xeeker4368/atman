# Archive guards (B22) and the unsaved-reply log line — 2026-12-17

Tier 3 (`archive.db` schema). Decisions #51 and #56 (recorded on `cc/backup-truth`).

## Item 1: `archive.db` is append-only in its schema
- **What changed:** `program/memory/schema/archive.sql` gains eight triggers, four per table:
  - `no_update` and `no_delete` refuse `UPDATE` and `DELETE`;
  - `no_replace` refuses an `INSERT` whose id or explicit rowid exists (a REPLACE deletes without
    firing a DELETE trigger);
  - `no_negative_rowid` refuses a negative explicit rowid.
  This is the `approval_log` pattern from migration 8. No table or column changes.
- **Why `archive.sql` was frozen, and what this changes:** the archive has no migration path, so a
  column added there is permanent everywhere. The freeze now covers the shape (tables and columns),
  not the file, and a change to the guards is an archive schema change (Tier 3).
- **Startup:** `init_databases()` already re-runs `archive.sql`, so `IF NOT EXISTS` installs any
  missing guard on an existing archive. `db.verify_archive_guards()` then refuses to start when a
  trigger differs from the file or is not defined by it (whitespace ignored).
- **Tests:** `tests/test_archive_guards.py` (46). Eleven statements are tried on three routes each
  (the production attached connection, a direct connection, and another database that attaches the
  file), and the archive is unchanged afterwards. Also covered:
  - both legitimate INSERT paths;
  - the working verdict `UPDATE`;
  - an archive created before the guards gaining them;
  - refusals for a differing guard and for an extra trigger;
  - a backup carrying the guards.
- **Mutation checks** (`PYTHONDONTWRITEBYTECODE=1`): removing `archive_messages_no_replace` fails
  11 tests; removing the startup check fails 2.
- **Not done:** working.db's `messages` copy is still unguarded (B22's second half). A determined
  `DROP TRIGGER` still works and is caught only at the next start.

## Item 11: a reply that fails to save is logged as a fact
- **What changed:** `program/engine/turn.py` saves the reply through `_save_reply`. On any failure
  except `ConversationClosed`, `_log_unsaved_reply` logs one ERROR line with:
  - the conversation id;
  - the question's message id (the reply never got one);
  - the reply's length;
  - the error's type and text.
  The reply's text is never logged. The same applies when starting the replacement conversation
  fails.
- **Tests:** two in `tests/test_turn.py`. Both fail against the old `turn.py`.
- **Found, not changed:** the gate's "no usable verdict" warning quotes the classifier's raw reply
  (`gate.py`), which can echo words of the reply.
