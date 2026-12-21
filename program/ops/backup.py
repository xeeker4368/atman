"""Backing up both databases and the vector store.

What "backup" means here, and why
=================================

**The two SQLite databases are captured with SQLite's own online backup API,
not a file copy** — and both are captured inside one held read lock, so they
are consistent *with each other* as well as individually.

A plain file copy is wrong here for two separate reasons:

1. *Torn pages.* A copy taken while a writer is part-way through committing can
   capture a database whose pages come from two different transactions. The
   rollback journal beside it may or may not be captured coherently with it.
   The backup API reads through SQLite, page by page, under a read lock, and
   cannot observe a half-written commit.

2. *Cross-database skew, which is the one that matters for this build.*
   ``program/memory/db.py`` exists to guarantee that a message reaches
   ``archive.db`` and ``working.db`` in a single transaction or neither. Two
   independent backups — even two individually perfect ones — would capture
   archive at one instant and working at another, and a dual write landing
   between them reproduces in the backup exactly the half-state the write path
   was built to prevent. The whole atomicity guarantee would survive in the live
   stores and be lost in the copy of them.

So the snapshot is taken on **one connection**:

* it opens a deferred transaction and reads from *both* databases, taking a
  SHARED lock on each. No writer can commit while it is held;
* it runs ``backup()`` for ``main`` and for the attached ``archive`` **itself**,
  inside that read transaction;
* it commits, releasing.

**Why one connection, and why it used to be two** (B14, 2026-09-24). This module
first took the snapshot with a *second* connection running ``backup()`` while the
first held the read lock, because ``backup()`` on a connection holding a **write**
transaction (``BEGIN IMMEDIATE``) hangs. A connection holding only a *read*
transaction was never tried, and it works. The two-connection shape had a real
defect: the second connection needs a **new** SHARED lock to read, and SQLite
refuses new SHARED locks while any writer holds PENDING — which a writer does from
the moment it starts to COMMIT. So a writer committing when a snapshot began
waited for the holder, the backup reader waited for the writer, and nothing moved
until the writer's 10 s busy timeout lapsed. Reproduced deterministically: the
snapshot stalled 10.5 s and the writer's commit failed, every time. In production
that is a chat turn arriving during a backup. Here the backup reads under the lock
it already holds, so a pending writer cannot stall it; the writer simply commits
when the snapshot releases.

*Rejected alongside it:* a ``BEGIN IMMEDIATE`` holder takes RESERVED on ``main``
then ``archive``, while ``db.save_message`` writes ``archive`` then ``main`` — a
cross-database lock-ordering deadlock, measured to fail the backup itself.

The cost is that writers block for the duration of the snapshot. At this
scale that is milliseconds, and correctness is worth more than that here.

The vector store is different, and says so
------------------------------------------
ChromaDB is a directory of SQLite plus binary HNSW index files. There is no
API that snapshots it transactionally, so it is copied as a directory and the
manifest records it as **best-effort**, not transactional. That is acceptable
precisely because it is *derived*: every vector is rebuildable from the
canonical ``chunks`` table via ``scripts/reconcile_vectors.py``. A backup with a
skewed vector store loses no information the archive does not still hold.

Scope
-----
This module **only ever creates files**, with one exception: a run that fails
removes the target folder **it created in that run** (review finding 8), so a
failed night leaves nothing that prune, which counts only folders with a
manifest, could never remove. It never deletes, prunes, rotates or overwrites
anything else — a destination that already exists is refused rather than
replaced. Every failure is a ``BackupError``, an ``OSError`` from creating the
folder or writing the manifest included (finding 26). The manifest is written
to a temporary file in the same folder and renamed into place, so a kill
never leaves a partial ``manifest.json``.
Backup rotation is deliberately absent: it is the one part of a backup tool that
can destroy data, and nothing has asked for it.

**Restore is not here**: it is ``program/ops/restore.py`` (``python -m scripts.restore``),
which brings this pair back into a new, empty folder only (decisions #52 and #54).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from program import config
from program.memory import db, vectors

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"

#: Consistency levels recorded per artifact, so a reader of the manifest never
#: has to guess which guarantee applies to which file.
TRANSACTIONAL = "transactional"
BEST_EFFORT = "best-effort"


class BackupError(RuntimeError):
    """A backup could not be completed, or could not be verified afterwards."""


@dataclass
class BackupArtifact:
    name: str
    relative_path: str
    size_bytes: int
    consistency: str
    sha256: str | None = None
    integrity_check: str | None = None
    note: str = ""


@dataclass
class BackupResult:
    directory: Path
    created_at: str
    artifacts: list[BackupArtifact] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    verified: bool = False

    @property
    def total_bytes(self) -> int:
        return sum(a.size_bytes for a in self.artifacts)


def _default_destination(now: datetime | None = None) -> Path:
    """``<backup_dir>/anam-backup-<UTC stamp>``, made unique if already taken.

    The stamp has second resolution, so two backups in the same second would
    otherwise collide and the second one would be refused. A numeric suffix
    keeps the never-overwrite rule intact while still letting them both run.
    An explicit ``--destination`` that already exists is still refused — the
    caller named that path and silently writing somewhere else would be worse.
    """
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    root = config.backup_dir()
    candidate = root / f"anam-backup-{stamp}"
    suffix = 2
    while candidate.exists():
        candidate = root / f"anam-backup-{stamp}-{suffix}"
        suffix += 1
    return candidate


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _integrity_check(path: Path) -> str:
    """Run ``PRAGMA integrity_check`` against a backed-up database."""
    conn = sqlite3.connect(str(path), timeout=10)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return row[0] if row else "no result"
    finally:
        conn.close()


def _row_counts(destination: Path) -> dict[str, int]:
    """Counts recorded in the manifest, for comparing against a restore later.

    **Read from the captured copies, not the live source.** They used to be taken
    from the source before the snapshot's lock was held, as eight separate reads,
    so they described an instant the snapshot did not capture — a message written
    between the count and the snapshot made the manifest disagree with its own
    backup (merged-queue item 19). Counting the copies ties the numbers to the
    transactional capture, and touches the live store and its locks not at all.
    """
    counts: dict[str, int] = {}
    for store, filename, tables in (
        ("archive", "archive.db", ("messages", "users")),
        ("working", "working.db",
         ("messages", "users", "conversations", "chunks", "settings", "supersedes")),
    ):
        conn = sqlite3.connect(f"file:{destination / filename}?mode=ro", uri=True)
        try:
            for table in tables:
                counts[f"{store}.{table}"] = conn.execute(
                    f"SELECT COUNT(*) FROM {table}"
                ).fetchone()[0]
        finally:
            conn.close()
    return counts


def _snapshot_databases(destination: Path) -> list[BackupArtifact]:
    """Capture both databases at one consistent instant.

    One connection holds a read lock on both databases and runs both
    ``backup()`` calls itself. See the module docstring for why it is one
    connection and not two (B14).
    """
    working_dest = destination / "working.db"
    archive_dest = destination / "archive.db"

    with db.connection() as holder:
        # Deferred transaction, then a read from each database. The reads are
        # what actually acquire the SHARED locks — BEGIN alone acquires nothing.
        holder.execute("BEGIN")
        try:
            holder.execute("SELECT COUNT(*) FROM sqlite_schema").fetchone()
            holder.execute("SELECT COUNT(*) FROM archive.sqlite_schema").fetchone()

            # The same connection reads, under the lock it already holds. A second
            # connection would need a NEW shared lock, which a committing writer's
            # PENDING lock blocks — the B14 stall.
            target = sqlite3.connect(str(working_dest))
            try:
                holder.backup(target)
            finally:
                target.close()

            target = sqlite3.connect(str(archive_dest))
            try:
                holder.backup(target, name="archive")
            finally:
                target.close()
        finally:
            holder.execute("COMMIT")

    artifacts = []
    for name, path in (("working.db", working_dest), ("archive.db", archive_dest)):
        artifacts.append(
            BackupArtifact(
                name=name,
                relative_path=name,
                size_bytes=path.stat().st_size,
                consistency=TRANSACTIONAL,
                sha256=_sha256(path),
                integrity_check=_integrity_check(path),
                note=(
                    "SQLite online backup API, taken under a read lock held "
                    "across both databases, so the pair is mutually consistent."
                ),
            )
        )
    return artifacts


def _copy_vector_store(destination: Path, warnings: list[str]) -> BackupArtifact | None:
    """Copy the ChromaDB directory. Best-effort by nature — see the docstring."""
    source = Path(vectors.chroma_path())
    if not source.exists():
        warnings.append(
            f"no vector store at {source}; nothing to copy. Vectors are "
            f"rebuildable from the chunks table regardless."
        )
        return None

    target = destination / "chroma"
    shutil.copytree(source, target)

    files = [p for p in target.rglob("*") if p.is_file()]
    return BackupArtifact(
        name="chroma",
        relative_path="chroma",
        size_bytes=sum(p.stat().st_size for p in files),
        consistency=BEST_EFFORT,
        note=(
            f"Directory copy of {len(files)} file(s). NOT transactionally "
            f"consistent: ChromaDB has no snapshot API and its HNSW index files "
            f"cannot be captured atomically. Acceptable because vectors are "
            f"derived — rebuild with scripts/reconcile_vectors.py against the "
            f"canonical chunks table, which IS captured transactionally."
        ),
    )


def _copy_artifacts(destination: Path, warnings: list[str]) -> BackupArtifact | None:
    """Copy the uploaded-file directory. Task 2.6 (INGESTION_DESIGN O5).

    **This one is not derived and cannot be rebuilt.** The ChromaDB copy above is
    best-effort because vectors can be regenerated from the chunks table; an
    uploaded file has no such source. Without this, a restore would produce
    ``artifacts`` rows whose ``storage_path`` points at nothing — rows claiming a
    file that the restored system does not have.

    Still ``best-effort`` in the manifest rather than ``transactional``, honestly:
    it is a directory copy taken outside the databases' read lock, so a file
    uploaded mid-backup may or may not be in it. What that risks is a *missing*
    file beside its row, not a corrupt one — and the row records the sha256, so
    a mismatch is detectable rather than silent.
    """
    source = config.artifact_dir()
    if not source.exists():
        warnings.append(
            f"no artifact directory at {source}; nothing to copy. Expected "
            f"until the first file is uploaded."
        )
        return None

    target = destination / "artifacts"
    shutil.copytree(source, target)
    files = [p for p in target.rglob("*") if p.is_file()]
    return BackupArtifact(
        name="artifacts",
        relative_path="artifacts",
        size_bytes=sum(p.stat().st_size for p in files),
        consistency=BEST_EFFORT,
        note=(
            f"Directory copy of {len(files)} uploaded file(s). NOT captured "
            f"under the databases' read lock, so a file uploaded during the "
            f"backup may be absent. Unlike the vector store this is NOT "
            f"rebuildable — an uploaded file exists nowhere else — so its "
            f"absence would leave an artifacts row pointing at nothing. Each "
            f"row records a sha256, which makes that detectable."
        ),
    )


def _copy_workspace(destination: Path, warnings: list[str]) -> BackupArtifact | None:
    """Copy the entity's own output directory. Phase 4 B0.

    **The least rebuildable thing in this system.** `_copy_artifacts` above covers
    files people handed over — which, in the worst case, they still have. This covers
    what the entity *made*: creative writing (decision #10) and generated images.
    There is no upstream copy of a story it wrote. Losing `workspace/` loses it.

    That is a stronger claim than the artifact directory's and a much stronger one
    than the vector store's, so it is worth being exact about what is and is not
    guaranteed: this is still a directory copy taken **outside** the databases' read
    lock, so something written during the backup may be absent. What that risks is a
    missing file beside its row, not a corrupt one, and each row records a sha256.

    It was not covered until B0, and the gap was real rather than theoretical: A2
    started writing generated images here on 2026-09-21 while `backup.py` still knew
    nothing about the directory.
    """
    source = config.workspace_dir()
    if not source.exists():
        warnings.append(
            f"no workspace directory at {source}; nothing to copy. Expected "
            f"until the entity writes or generates something."
        )
        return None

    target = destination / "workspace"
    shutil.copytree(source, target)
    files = [p for p in target.rglob("*") if p.is_file()]
    return BackupArtifact(
        name="workspace",
        relative_path="workspace",
        size_bytes=sum(p.stat().st_size for p in files),
        consistency=BEST_EFFORT,
        note=(
            f"Directory copy of {len(files)} file(s) the entity produced — "
            f"creative writing and generated images. NOT captured under the "
            f"databases' read lock, so something written during the backup may be "
            f"absent. This is the LEAST rebuildable artifact in the set: uploaded "
            f"files at least exist on whoever's machine they came from, and vectors "
            f"regenerate from the chunks table, but nothing the entity wrote exists "
            f"anywhere else. Each row records a sha256, which makes a mismatch "
            f"detectable."
        ),
    )


def create_backup(
    destination: Path | None = None,
    include_vectors: bool = True,
    now: datetime | None = None,
) -> BackupResult:
    """Back up both databases and, optionally, the vector store.

    Creates ``<backup_dir>/anam-backup-<UTC timestamp>/`` unless ``destination``
    names somewhere else. Refuses a destination that already exists — this
    module never overwrites anything.
    """
    if not db.working_path().exists() or not db.archive_path().exists():
        raise BackupError(
            f"no databases to back up. Expected {db.working_path()} and "
            f"{db.archive_path()}. Start the server once (it creates them) or run init_databases()."
        )

    created_at = (now or datetime.now(timezone.utc)).isoformat()
    target = Path(destination) if destination is not None else _default_destination(now)

    if target.exists():
        raise BackupError(
            f"{target} already exists. Backups never overwrite; choose another "
            f"destination or move the existing one aside."
        )

    try:
        target.mkdir(parents=True)
    except FileExistsError:
        # Created by something else since the check above: not ours, so never removed.
        raise BackupError(
            f"{target} already exists. Backups never overwrite; choose another "
            f"destination or move the existing one aside."
        ) from None
    except OSError as exc:
        raise BackupError(f"could not create the backup folder {target}: {exc}") from exc

    warnings: list[str] = []
    try:
        artifacts = _snapshot_databases(target)
        counts = _row_counts(target)
        if include_vectors:
            vector_artifact = _copy_vector_store(target, warnings)
            if vector_artifact is not None:
                artifacts.append(vector_artifact)
        else:
            warnings.append("vector store skipped at the caller's request")

        artifact_files = _copy_artifacts(target, warnings)
        if artifact_files is not None:
            artifacts.append(artifact_files)

        workspace_files = _copy_workspace(target, warnings)
        if workspace_files is not None:
            artifacts.append(workspace_files)

        failed = [
            a for a in artifacts
            if a.integrity_check is not None and a.integrity_check != "ok"
        ]
        if failed:
            raise BackupError(
                "backup completed but failed verification: "
                + "; ".join(f"{a.name}: {a.integrity_check}" for a in failed)
            )

        result = BackupResult(
            directory=target,
            created_at=created_at,
            artifacts=artifacts,
            row_counts=counts,
            warnings=warnings,
            verified=True,
        )
        _write_manifest(result)
    except Exception as exc:
        removed = _remove_partial(target)
        raise BackupError(f"backup to {target} failed: {exc}. {removed}") from exc
    logger.info(
        "backup written to %s (%d artifact(s), %d bytes)",
        target, len(artifacts), result.total_bytes,
    )
    return result


def _remove_partial(target: Path) -> str:
    """Remove a failed run's own target folder; say what happened, for the error message.

    Called only for a folder this run created (``create_backup`` refuses one that existed).
    A failure to remove is reported, never raised over the backup's own error.
    """
    try:
        shutil.rmtree(target)
    except OSError as exc:
        logger.error("could not remove the failed backup's folder %s: %s", target, exc)
        return f"Its partial folder could not be removed ({exc}); remove {target} by hand."
    return "Its partial folder was removed."


def _write_manifest(result: BackupResult) -> None:
    """Record what was captured, and under which guarantee.

    Written to a temporary file in the same folder, then renamed over ``manifest.json``
    (``os.replace``, atomic within one file system), so ``manifest.json`` either does not
    exist or is whole: a kill cannot leave an empty or partial one (review finding 8).
    """
    manifest = {
        "created_at": result.created_at,
        "source": {
            "working_db": str(db.working_path()),
            "archive_db": str(db.archive_path()),
            "chroma_dir": str(vectors.chroma_path()),
            # Both resolve from their own config keys, so a manifest that named only
            # the databases would not say where a restore should put these back.
            "artifact_dir": str(config.artifact_dir()),
            "workspace_dir": str(config.workspace_dir()),
        },
        "schema_version": _schema_version(result.directory),
        "row_counts": result.row_counts,
        "artifacts": [asdict(a) for a in result.artifacts],
        "warnings": result.warnings,
        "consistency": {
            TRANSACTIONAL: (
                "SQLite online backup API under a read lock held across both "
                "databases. The archive/working pair cannot be mutually skewed."
            ),
            BEST_EFFORT: (
                "Plain directory copy, not taken under the databases' read lock. "
                "The vector store (chroma) is derived and rebuildable from the "
                "transactionally captured chunks table. The uploaded files "
                "(artifacts) and the entity's own output (workspace) are NOT "
                "rebuildable: they exist nowhere else, and each artifacts row's "
                "sha256 shows a missing or different file."
            ),
        },
        "restore": (
            "python -m scripts.restore <this directory> <a new folder>. It verifies "
            "these files, restores the pair of databases with the uploads, workspace "
            "and vector store copy into the new folder only, and never writes in place "
            "(decisions #52 and #54). Do not copy these files over a live store by hand."
        ),
    }
    temporary = result.directory / f"{MANIFEST_NAME}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, result.directory / MANIFEST_NAME)


def _schema_version(destination: Path) -> int | None:
    """The schema version recorded in the manifest, **read from the captured copy**.

    Like the row counts, and for the same reason: reading the live store made the manifest
    describe an instant the snapshot did not capture, and reading it could fail on a lock. Only
    a copy with no ``schema_version`` table gives ``None``; any other error propagates, because
    a manifest that says "no version" for a copy that could not be read is a false record.
    """
    conn = sqlite3.connect(f"file:{destination / 'working.db'}?mode=ro", uri=True)
    try:
        try:
            row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            return None
        return row[0] if row else None
    finally:
        conn.close()


def read_manifest(backup_dir: Path) -> dict:
    """Read a backup's manifest. Used by tests and by whoever inspects one."""
    return json.loads((Path(backup_dir) / MANIFEST_NAME).read_text(encoding="utf-8"))
