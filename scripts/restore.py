#!/usr/bin/env python3
"""Restore a backup into a new, empty folder.

    python -m scripts.restore BACKUP_DIR TARGET_DIR

Brings back the pair of databases from one backup, with the uploaded files, the workspace and the
vector store copy beside them (decisions #52 and #54). ``TARGET_DIR`` must not exist; its parent
must. Nothing is written in place and the live store is never opened. The backup is verified first
(sha256 and integrity_check of both databases, row counts against the manifest, schema version),
and the restored copies again after. The vector store is reported on, not rebuilt.

It prints what it restored and the three ``ANAM_*`` values that would point a server at it; it
changes no configuration. See ``program/ops/restore.py``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from scripts._scratch import scratch_env

# Before any program import: every configured directory points at a scratch root, so nothing this
# command does can resolve the real store. Restore itself uses only the two paths it is given.
scratch_env("restore")

from program.ops import restore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Restore an Anam backup into a new folder")
    parser.add_argument("backup", type=Path, help="A backup directory (anam-backup-...)")
    parser.add_argument("target", type=Path, help="A new folder; it must not exist")
    args = parser.parse_args()
    try:
        result = restore.restore_backup(args.backup, args.target)
    except restore.RestoreError as exc:
        print(f"Restore refused: {exc}", file=sys.stderr)
        return 1
    print(restore.describe(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
