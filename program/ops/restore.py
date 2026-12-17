"""Restoring a backup into a new, empty folder (decisions #52 and #54).

What "restore" means here
=========================

**Restore brings back the pair of databases from one backup**, with the uploaded files and the
workspace beside them. It does not rebuild ``working.db`` from ``archive.db``: much of
``working.db`` exists nowhere else (decision #54, ``schema/working.sql``).

**It writes only into a new folder, never in place** (decision #52). The target must not exist;
the live store is never opened, let alone overwritten. Lyle points the configuration at the
restored folder (the three ``ANAM_*`` values it prints) when he chooses to.

**It never writes a half-restored target.** Everything goes into a staging folder beside the
target, is verified there, and the staging folder is renamed to the target as the last step. A
failure removes the staging folder this run created and nothing else.

Layout of a restored folder::

    <target>/data/working.db, archive.db, chromadb/   -> ANAM_DATA_DIR
    <target>/artifacts/                              -> ANAM_ARTIFACT_DIR
    <target>/workspace/                              -> ANAM_WORKSPACE_DIR

Checks, before anything is copied (on the backup's own files, opened read-only):
  * the manifest parses and lists both databases;
  * each database's sha256 equals the manifest's;
  * ``PRAGMA integrity_check`` is ``ok`` on both;
  * the row counts equal the manifest's, and both stores hold the same number of messages;
  * the schema version is not newer than this code knows (an older one is migrated forward by
    the next server start, as any store is).
And after copying: the sha256 and ``integrity_check`` of the restored databases, and a check that
each ``artifacts`` row's file is present with its recorded sha256 (a missing or different file is
reported, not refused: the backup's directory copies are best-effort).

**The vector store is reported on, not rebuilt.** The backup's ChromaDB copy is best-effort, so it
is copied as it is and the report says how many chunks the restored store holds and what to run
to fill any missing vectors (``scripts.reconcile_vectors``, which needs the embedding model).
Rebuilding here would make a restore depend on Ollama.

**Pre-guard backups** (decision #53) are restored as they are; the next server start gives the
archive its guards.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from program.ops import backup

DATABASES = ("working.db", "archive.db")


class RestoreError(RuntimeError):
    """A restore was refused or failed. Nothing is left at the target."""


@dataclass
class RestoreResult:
    target: Path
    backup: Path
    restored: list[str]
    row_counts: dict[str, int]
    schema_version: int | None
    chunks: int
    vectors: str
    warnings: list[str] = field(default_factory=list)

    def environment(self) -> dict[str, str]:
        """The values that point a server at the restored folder."""
        return {
            "ANAM_DATA_DIR": str(self.target / "data"),
            "ANAM_ARTIFACT_DIR": str(self.target / "artifacts"),
            "ANAM_WORKSPACE_DIR": str(self.target / "workspace"),
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _integrity(path: Path) -> str:
    conn = _read_only(path)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        return "; ".join(str(r[0]) for r in rows) if rows else "no result"
    except sqlite3.DatabaseError as exc:
        return f"unreadable: {exc}"
    finally:
        conn.close()


def _latest_schema_version() -> int:
    from program.memory import migrations

    return max(m.version for m in migrations.MIGRATIONS)


def _verify_backup(source: Path) -> dict:
    """Every check that can be made before a byte is copied. Returns the manifest."""
    try:
        manifest = backup.read_manifest(source)
    except (OSError, ValueError) as exc:
        raise RestoreError(f"{source} has no readable backup manifest: {exc}") from exc

    by_name = {a.get("name"): a for a in manifest.get("artifacts", [])}
    for name in DATABASES:
        entry = by_name.get(name)
        path = source / name
        if entry is None or not entry.get("sha256"):
            raise RestoreError(f"the manifest in {source} does not record {name}")
        if not path.is_file():
            raise RestoreError(f"{path} is missing from the backup")
        if _sha256(path) != entry["sha256"]:
            raise RestoreError(
                f"{name} in {source} does not match the sha256 its manifest records; "
                f"the backup has changed since it was taken")
        check = _integrity(path)
        if check != "ok":
            raise RestoreError(f"{name} in {source} fails PRAGMA integrity_check: {check}")

    counts = backup._row_counts(source)
    if counts != manifest.get("row_counts"):
        raise RestoreError(
            f"the row counts in {source} ({counts}) differ from its manifest's "
            f"({manifest.get('row_counts')})")
    if counts["archive.messages"] != counts["working.messages"]:
        raise RestoreError(
            f"the backup's two stores disagree: archive holds {counts['archive.messages']} "
            f"messages and working {counts['working.messages']}")

    version = backup._schema_version(source)
    latest = _latest_schema_version()
    if version is not None and version > latest:
        raise RestoreError(
            f"the backup's schema version is {version}, newer than this code's {latest}; "
            f"restore it with the code that made it")
    return manifest


def _check_artifact_files(staging: Path, warnings: list[str]) -> None:
    """Every ``artifacts`` row's file present with its recorded sha256, or a warning naming it."""
    from program import config
    from program.artifacts import kinds

    roots = {config.artifact_dir: staging / "artifacts",
             config.workspace_dir: staging / "workspace"}
    conn = _read_only(staging / "data" / "working.db")
    try:
        try:
            rows = conn.execute(
                "SELECT id, artifact_type, storage_path, sha256 FROM artifacts").fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return
            raise
    finally:
        conn.close()
    for artifact_id, artifact_type, relative, digest in rows:
        try:
            entry = kinds.kind(artifact_type)
        except kinds.UnknownArtifactKindError:
            warnings.append(f"artifact {artifact_id[:8]} has an unknown kind {artifact_type!r}")
            continue
        base = roots.get(entry.root)
        if base is None:
            warnings.append(f"artifact {artifact_id[:8]}: no restored root for {artifact_type!r}")
            continue
        path = (base / entry.subdirectory if entry.subdirectory else base) / relative
        if not path.is_file():
            warnings.append(f"artifact {artifact_id[:8]} ({artifact_type}): file missing")
        elif _sha256(path) != digest:
            warnings.append(f"artifact {artifact_id[:8]} ({artifact_type}): sha256 differs")


def restore_backup(backup_dir: Path, target: Path) -> RestoreResult:
    """Restore ``backup_dir`` into ``target``, which must not exist. See the module docstring."""
    source = Path(backup_dir).resolve()
    target = Path(target).absolute()

    if target.exists() or target.is_symlink():
        raise RestoreError(
            f"{target} already exists. Restore writes only into a new folder, never into or "
            f"over an existing one (decision #52).")
    if not target.parent.is_dir():
        raise RestoreError(f"{target.parent} does not exist; create it first")
    if not source.is_dir():
        raise RestoreError(f"{source} is not a backup directory")
    if source == target or target.is_relative_to(source) or source.is_relative_to(target):
        raise RestoreError("the target must be outside the backup")

    manifest = _verify_backup(source)

    staging = target.parent / f".{target.name}.restoring-{os.getpid()}"
    if staging.exists():
        raise RestoreError(f"{staging} exists from an earlier attempt; move it aside")
    staging.mkdir()
    warnings: list[str] = []
    restored: list[str] = []
    try:
        data = staging / "data"
        data.mkdir()
        by_name = {a["name"]: a for a in manifest["artifacts"]}
        for name in DATABASES:
            copied = data / name
            shutil.copyfile(source / name, copied)
            if _sha256(copied) != by_name[name]["sha256"]:
                raise RestoreError(f"the restored {name} does not match the backup's sha256")
            check = _integrity(copied)
            if check != "ok":
                raise RestoreError(f"the restored {name} fails integrity_check: {check}")
            restored.append(f"data/{name}")

        for name, dest in (("chroma", data / "chromadb"), ("artifacts", staging / "artifacts"),
                           ("workspace", staging / "workspace")):
            if (source / name).is_dir():
                shutil.copytree(source / name, dest)
                restored.append(str(dest.relative_to(staging)) + "/")
            else:
                warnings.append(f"the backup holds no {name} directory; none restored")

        _check_artifact_files(staging, warnings)

        conn = _read_only(data / "working.db")
        try:
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        finally:
            conn.close()
        if (data / "chromadb").is_dir():
            vectors = (
                f"copied as backed up (best-effort). The store holds {chunks} chunk(s); "
                f"to fill any missing vectors, with the server stopped and ANAM_DATA_DIR "
                f"pointed here: python -m scripts.reconcile_vectors")
        else:
            vectors = (
                f"none in the backup. The store holds {chunks} chunk(s); rebuild every vector "
                f"with the server stopped and ANAM_DATA_DIR pointed here: "
                f"python -m scripts.reconcile_vectors")

        staging.rename(target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return RestoreResult(
        target=target,
        backup=source,
        restored=restored,
        row_counts=dict(manifest["row_counts"]),
        schema_version=backup._schema_version(source),
        chunks=chunks,
        vectors=vectors,
        warnings=warnings,
    )


def describe(result: RestoreResult) -> str:
    """What was restored, for the operator."""
    lines = [f"restored : {result.backup}", f"into     : {result.target}"]
    lines += [f"  {item}" for item in result.restored]
    lines.append(f"schema version: {result.schema_version}")
    lines += [f"  {k:<26} {v}" for k, v in sorted(result.row_counts.items())]
    lines.append(f"vectors  : {result.vectors}")
    lines += [f"warning  : {w}" for w in result.warnings]
    lines.append("To run a server on it, set (nothing has been changed for you):")
    lines += [f"  {k}={v}" for k, v in result.environment().items()]
    return "\n".join(lines)


__all__ = ["RestoreError", "RestoreResult", "describe", "restore_backup"]

