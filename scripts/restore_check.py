#!/usr/bin/env python3
"""Check that a restored copy boots. Read-only toward the folder it is given.

    python -m scripts.restore_check RESTORED_DIR

``RESTORED_DIR`` is a folder ``python -m scripts.restore`` made (``data/``, ``artifacts/``,
``workspace/``). The checks are in ``program/ops/restore_check.py``. It prints counts, versions,
paths and one PASS, FAIL or SKIP line per check, **never message, conversation, chunk or note
text**.

**It never modifies RESTORED_DIR: it works on a temporary copy and deletes it after.** The app's
startup path writes (``init_databases`` runs its schema scripts, ChromaDB writes on open, an older
store would be migrated), so running it on the folder itself would change what is being checked.
The copy is a sibling, ``.<name>.restore-check-<pid>``, so it needs about as much free space as
the folder. As a cross-check, the folder's fingerprint (every file's path, size and mtime) is
taken before and after and printed; a difference is a failure.

**Directories.** Every configured directory is pointed at a scratch root first
(``scripts/_scratch.scratch_env``), so nothing can resolve the real store. Then ``ANAM_DATA_DIR``,
``ANAM_ARTIFACT_DIR`` and ``ANAM_WORKSPACE_DIR`` are pointed at the copy, as ``scripts.restore``
describes. The Moltbook tools are switched off for the run.

**Refused:** a folder that is not a restore output, and one that is, holds or sits inside the
configured live data directory.

**Ollama.** The retrieval probe needs the embedding model. When Ollama does not answer, that line
is SKIP, not FAIL: an unreachable model says nothing about the restore.

**The result line** says PASS only when every check passed. When none failed but one was
skipped it says INCOMPLETE and names what was NOT checked, so a skipped probe never reads as a
pass. FAIL when any check failed.

Exit status: 0 every check passed or was skipped (PASS or INCOMPLETE); 1 a check failed; 2
refused.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path

from scripts._scratch import path_variables, scratch_env

#: The three directories a restored folder supplies (``program/ops/restore.py``).
RESTORED = {"ANAM_DATA_DIR": "data", "ANAM_ARTIFACT_DIR": "artifacts",
            "ANAM_WORKSPACE_DIR": "workspace"}
#: Off for the run, whatever the configuration says.
OFF = {"ANAM_MOLTBOOK_ENABLED": "false", "ANAM_MOLTBOOK_POSTING_ENABLED": "false"}


def _live_dirs(config, scratch: dict[str, str], original: dict[str, str | None]) -> list[Path]:
    """The configured live directories, resolved from the real layers (local.toml, the
    environment) the way a server would, then the scratch values put back. ``config`` is
    ``program.config``, passed in so nothing here imports ``program`` before ``scratch_env``."""
    for var, value in original.items():
        if value is None:
            os.environ.pop(var, None)
        else:
            os.environ[var] = value
    config.reload()
    try:
        return [config.data_dir(), config.artifact_dir(), config.workspace_dir()]
    finally:
        os.environ.update(scratch)
        config.reload()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.restore_check",
        description="Check that a folder made by scripts.restore boots (read-only toward it)")
    parser.add_argument("restored", type=Path, help="The folder scripts.restore made")
    args = parser.parse_args(argv)

    original = {var: os.environ.get(var) for var in path_variables()}
    scratch_root = Path(tempfile.mkdtemp(prefix="anam-restore-check-"))
    copy: Path | None = None
    try:
        scratch_env("scratch", root=scratch_root, local_config=True)  # _live_dirs needs it
        scratch = {var: os.environ[var] for var in path_variables()}

        from program import config
        from program.ops import restore_check as checks

        try:
            restored = checks.validate(args.restored, _live_dirs(config, scratch, original))
        except checks.RestoreCheckError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        copy = restored.parent / f".{restored.name}.restore-check-{os.getpid()}"
        if copy.exists():
            print(f"refused: {copy} exists from an earlier run; move it aside", file=sys.stderr)
            copy = None
            return 2

        before = checks.fingerprint(restored)
        print(f"restore check : {restored}")
        print(f"working copy  : {copy} (deleted after; the folder itself is only read, to "
              f"copy it)")
        shutil.copytree(restored, copy, symlinks=True)

        os.environ.update({var: str(copy / sub) for var, sub in RESTORED.items()})
        os.environ.update(OFF)
        from program.memory import vectors

        config.reload()
        vectors.reset_vector_store()
        lines = checks.check_copy(copy)
        vectors.reset_vector_store()

        after = checks.fingerprint(restored)
        unchanged = before == after
        lines.append(checks.Line(
            checks.PASS if unchanged else checks.FAIL, "unchanged",
            f"the folder's fingerprint is {'identical' if unchanged else 'DIFFERENT'} before "
            f"and after ({after[1]} files)"))
        for line in lines:
            print(line)
        print(f"result        : {checks.summary(lines)}")
        return 1 if any(line.status == checks.FAIL for line in lines) else 0
    finally:
        if copy is not None:
            shutil.rmtree(copy, ignore_errors=True)
        shutil.rmtree(scratch_root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
