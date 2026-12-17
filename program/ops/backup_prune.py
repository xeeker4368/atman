"""Removing old backups, for the nightly job only (decision #55).

``program/ops/backup.py`` only ever creates files, and still does. Removing old copies is this
separate step, which ``python -m scripts.backup --prune`` runs **only after a backup that
succeeded**, keeping the newest ``backup.keep`` (7 by default).

What it may remove, and nothing else:
  * a folder directly under ``backup_dir()`` (never a file, never a symlink, never deeper);
  * whose name is this tool's own (``anam-backup-YYYYMMDD-HHMMSS`` with an optional ``-N``);
  * that holds a manifest which parses and records ``created_at``.
Anything else in the folder is left alone and never counted. The newest ``keep`` by the manifest's
``created_at`` are kept, and so is the backup just made (``protect``), whatever its time says.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from program import config
from program.ops import backup

_NAME = re.compile(r"^anam-backup-\d{8}-\d{6}(-\d+)?$")


def _created_at(folder: Path) -> str | None:
    try:
        manifest = json.loads((folder / backup.MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = manifest.get("created_at") if isinstance(manifest, dict) else None
    return value if isinstance(value, str) and value else None


def own_backups(root: Path) -> list[tuple[str, Path]]:
    """``(created_at, folder)`` for each of this tool's backups under ``root``, newest first."""
    found = []
    if not root.is_dir():
        return found
    for child in root.iterdir():
        if child.is_symlink() or not child.is_dir() or not _NAME.match(child.name):
            continue
        created = _created_at(child)
        if created is not None:
            found.append((created, child))
    return sorted(found, key=lambda item: (item[0], item[1].name), reverse=True)


def prune_backups(keep: int | None = None, *, protect: Path | None = None) -> list[Path]:
    """Remove this tool's backups beyond the newest ``keep``. Returns what was removed."""
    keep = config.backup_keep() if keep is None else keep
    if keep < 1:
        raise ValueError(f"keep must be at least 1, not {keep}")
    root = config.backup_dir()
    protected = protect.resolve() if protect is not None else None
    removed = []
    for _, folder in own_backups(root)[keep:]:
        if protected is not None and folder.resolve() == protected:
            continue
        shutil.rmtree(folder)
        removed.append(folder)
    return removed
