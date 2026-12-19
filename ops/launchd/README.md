# Nightly backup with launchd (decision #55)

`anam-backup.plist.template` runs `python -m scripts.backup --prune` at 03:30 every night. It is a
**template**: nothing in the repository installs it, and Claude Code never does. Lyle installs it.

What the job does: one backup of the configured store into `backup_dir` (both databases under one
read lock, plus the vector store, uploads and workspace; `program/ops/backup.py`). Then, only if that
backup succeeded, it removes this tool's own backup folders beyond the newest `backup.keep` (7 in
`config/defaults.toml`, override in `config/local.toml`), never the one just made
(`program/ops/backup_prune.py`). A backup taken while the server runs is safe: writers wait for the
snapshot, which takes milliseconds.

To install (by hand; the label and file name are yours to change):

1. Copy the template to `~/Library/LaunchAgents/local.anam.backup.plist`.
2. Replace `__REPO__` with the repository's absolute path and `__LOG_DIR__` with an existing folder
   for its output, outside the repository. A path with a space is fine inside `<string>`.
3. `plutil -lint ~/Library/LaunchAgents/local.anam.backup.plist`
4. `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.anam.backup.plist`
5. To try it now: `launchctl kickstart gui/$(id -u)/local.anam.backup`, then read the log.

To remove it: `launchctl bootout gui/$(id -u)/local.anam.backup` and delete the file.

A Mac asleep at 03:30 runs the job when it wakes. A restore is `python -m scripts.restore BACKUP
NEW_FOLDER`, into a new folder only (decision #52).

To check that a restored folder boots: `python -m scripts.restore_check NEW_FOLDER`. It runs the
app's startup path (config, databases and migration check, vector store, tool registry, Moltbook
off) on a temporary copy of the folder, deletes the copy, and prints one PASS, FAIL or SKIP line
per check: integrity, schema version, archive guards, message counts, startup, vectors (with the
missing count and `python -m scripts.reconcile_vectors` if any are missing) and one retrieval
probe. It prints counts and versions only, never message or chunk text. The probe needs Ollama;
when Ollama is down that line is SKIP, which says nothing about the restore. The copy needs
about the folder's size in free space beside it. It refuses a folder that is not a restore output
and the configured live data folder. Exit 0 pass, 1 a check failed, 2 refused.
