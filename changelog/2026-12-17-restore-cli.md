# Restore CLI and scheduled backups — 2026-12-17

Tier 3 (restore). Decisions #52, #53, #54 and #55 (recorded on `cc/backup-truth`).

## Restore (`program/ops/restore.py`, `python -m scripts.restore BACKUP TARGET`)
- **What it does:** brings back the pair of databases from one backup, with the uploads, workspace
  and vector store copy, into a **new folder only**. An existing target is refused, whether a file,
  an empty folder or a full one.
- **Checks before copying:** the manifest, the sha256 of both databases, `integrity_check` on both,
  the row counts against the manifest, equal message counts across the two stores, and a schema
  version no newer than this code.
- **Checks after copying:** the sha256 and `integrity_check` again. Each `artifacts` row's file must
  be present with its sha256; a missing or changed file is reported, not refused.
- **Never half-written:** it works in a staging folder beside the target and renames it last. A
  failure removes only that staging folder.
- **Vectors are reported on, not rebuilt:** rebuilding needs the embedding model. The report names
  `scripts.reconcile_vectors`.
- **Output:** it prints the three `ANAM_*` values; it changes no configuration. It never resolves
  the configured store, and the CLI calls `scratch_env` first.
- **Backup manifest:** now names the restore command. `test_the_manifest_says_restore_does_not_exist`
  became `test_the_manifest_names_the_restore_command_and_its_one_rule`.
- **Tests:** `tests/test_restore.py` (17), including a full round trip in which the restored folder
  is opened by `init_databases` and written to. Mutation checks: dropping the existing-target check
  fails 3, the sha256 check fails 1, the row-count check fails 1.
- **Not done:** pre-guard backups are restored as they are (#53). No real backup has been restored.

## Scheduled backups (decision #55)
- `[backup] keep = 7` (bootstrap-only, `config.backup_keep()`, at least 1).
- `program/ops/backup_prune.py` removes only `anam-backup-*` folders under `backup_dir` that hold a
  parseable manifest, beyond the newest `keep`, never the one just made. `backup.py` still only
  creates files.
- `scripts.backup --prune` prunes only after a backup that succeeded.
- `ops/launchd/anam-backup.plist.template` and its README: 03:30 nightly. **Not installed.**
- Tests: `tests/test_backup_prune.py` (11). Each of three mutations makes at least one test fail.
