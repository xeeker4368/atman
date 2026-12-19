# 2026-12-18: restore boot check (`scripts.restore_check`), and the Moltbook texts approved

**Branch** `cc/restore-boot-check`. Tier 3 (restore); the command is read-only toward what it checks.

**Texts (`3da9c8f`).** Lyle approved the Job L to N model-facing text as worded, 2026-12-18
("Wording is fine"). The placeholder marks on those strings are gone and
`tests/test_moltbook_texts_approved.py` pins all 13 verbatim; no string changed by a character.
`EMPTY`, `SENT_NO_ID` and `NOT_SENT` keep their PLACEHOLDER marks: the approval did not name them.

**Restore check.** `python -m scripts.restore_check RESTORED_DIR` answers what `scripts.restore`
does not: does the restored copy boot? One PASS, FAIL or SKIP line per check: integrity, schema
version, archive guards, message counts, the startup path (capability probe, `init_databases`,
vector store, tool registry, Moltbook off), vectors against chunks, one retrieval probe, and the
folder unchanged. Each reuses the existing check (`program/ops/restore_check.py`). Counts and
versions only, never user content.

- **No-modify approach: a temporary sibling copy, deleted after,** plus a before/after fingerprint
  as a cross-check. A fingerprint alone cannot keep the folder unchanged; it only reports the change
  after the fact, and the startup path writes (schema scripts, ChromaDB on open, a migration on an
  older store). Cost: free space about the folder's size.
- Schema and guards are checked read-only **before** the startup path, because `init_databases`
  would reinstall a missing guard and migrate an older store.
- Ollama unreachable: the probe is SKIP, exit 0.
- Refused (exit 2): a folder that is not a restore output; the configured live store.

**Tested** on synthetic stores only (`tests/test_restore_check.py`, 16 tests): backup, restore,
check, in a subprocess and in process, with one failure per check; five mutations caught.

**Not verified:** the retrieval probe against the real Ollama (stubbed in tests; the synthetic run
pointed Ollama at a closed port); any run on a real backup. The go-live "tested restore" stays open.
