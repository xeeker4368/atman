"""Does a restored copy boot? The checks behind ``python -m scripts.restore_check`` (Job O).

``scripts.restore`` verifies the databases it copies; it does not start anything on them. This
module answers the next question, **whether the app's own startup path runs on the restored
store**, with every check reusing the code that already makes it:

* both databases open and pass ``PRAGMA integrity_check`` (``restore._integrity``);
* the schema version equals this code's (``db.require_store_not_migrating``, the check every
  never-migrating command makes) and the archive's triggers are exactly ``archive.sql``'s
  (``db.verify_archive_guards``, the startup check). Both run **before** the startup path,
  because ``init_databases()`` reinstalls a missing guard and migrates an older store;
* ``archive.messages`` and ``working.messages`` reconcile, counted as the restore report counts
  them (``backup._row_counts``);
* the startup path: config load, the capability probe, ``db.init_databases()``, the vector store
  and the tool registry, with the Moltbook tools off;
* the vector store opens; its vector count against ``working.chunks``, and the chunks with no
  vector (``reconcile.find_chunks_without_vectors``);
* one retrieval query with a fixed neutral probe (``retrieval.search``, as a turn runs it). It
  needs the embedding model: when Ollama does not answer, the line says so and is **skipped**,
  not failed, because that says nothing about the restore.

**It prints no user content**: no message, conversation, chunk or note text, only counts,
versions, paths and pass/fail lines. **It runs on a copy, never on the restored folder**:
:func:`check_copy` assumes the caller has pointed the configuration at a copy
(``scripts/restore_check.py`` makes it and deletes it after), because the startup path writes
(``init_databases`` runs its schema scripts, ChromaDB writes on open).
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

#: What ``scripts.restore`` puts in a restored folder (``program/ops/restore.py``), nothing else.
RESTORE_LAYOUT = frozenset({"data", "artifacts", "workspace"})
DATABASES = ("working.db", "archive.db")
#: The retrieval probe: neutral, fixed, and about nothing anyone said.
PROBE = "restore check probe: a neutral query about nothing in particular"
PROBE_TOP_K = 5

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"
#: The overall result when nothing failed but a check was skipped. Not PASS: a skipped check
#: proved nothing about the restore, so a PASS would claim more than was checked (review
#: finding 13).
INCOMPLETE = "INCOMPLETE"


class RestoreCheckError(RuntimeError):
    """The folder is refused before anything is copied or opened."""


@dataclass(frozen=True)
class Line:
    status: str
    check: str
    detail: str

    def __str__(self) -> str:
        return f"{self.status}  {self.check:<15} {self.detail}"


def summary(lines: list[Line]) -> str:
    """The result line's text: FAIL when any check failed; otherwise INCOMPLETE when any was
    skipped, naming each skipped check; PASS only when every check passed."""
    failed = sum(line.status == FAIL for line in lines)
    skipped = [line.check for line in lines if line.status == SKIP]
    passed = len(lines) - failed - len(skipped)
    overall = FAIL if failed else INCOMPLETE if skipped else PASS
    text = f"{overall} ({passed} passed, {failed} failed, {len(skipped)} skipped)"
    if skipped:
        text += f"; NOT checked: {', '.join(skipped)}"
    return text


def validate(restored: Path, live_dirs: list[Path]) -> Path:
    """Refuse anything that is not a ``scripts.restore`` output, or that is the live store."""
    restored = Path(restored).resolve()
    if not restored.is_dir():
        raise RestoreCheckError(f"{restored} is not a folder")
    for live in live_dirs:
        live = Path(live).resolve()
        if (restored == live or restored / "data" == live or restored.is_relative_to(live)
                or live.is_relative_to(restored)):
            raise RestoreCheckError(
                f"{restored} is, holds or sits inside the configured live store ({live}). This "
                f"command checks a restored copy only.")
    entries = {p.name for p in restored.iterdir() if not p.name.startswith(".")}
    extra = sorted(entries - RESTORE_LAYOUT)
    missing = [name for name in DATABASES if not (restored / "data" / name).is_file()]
    if extra or missing:
        reasons = []
        if missing:
            reasons.append(f"no data/{', data/'.join(missing)}")
        if extra:
            reasons.append(f"entries a restore does not make: {', '.join(extra)}")
        raise RestoreCheckError(
            f"{restored} is not a folder made by scripts.restore ({'; '.join(reasons)}).")
    return restored


def fingerprint(root: Path) -> tuple[str, int]:
    """Every file's relative path, size and mtime: what would change if anything wrote here."""
    rows = []
    for folder, _, files in os.walk(root):
        for name in files:
            path = Path(folder) / name
            stat = path.stat()
            rows.append(f"{path.relative_to(root)}\t{stat.st_size}\t{stat.st_mtime_ns}")
    rows.sort()
    return hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16], len(rows)


def _error(exc: BaseException) -> str:
    """An exception as its kind and message, short. These are this code's and SQLite's words."""
    return f"{type(exc).__name__}: {str(exc)[:600]}"


def check_integrity(data: Path) -> Line:
    from program.ops import restore

    results = {name: restore._integrity(data / name) for name in DATABASES}
    bad = {n: r for n, r in results.items() if r != "ok"}
    if bad:
        return Line(FAIL, "integrity", "; ".join(f"{n}: {r[:120]}" for n, r in bad.items()))
    return Line(PASS, "integrity", "working.db ok; archive.db ok")


def check_schema(data: Path) -> Line:
    from program.memory import db, migrations
    from program.ops import backup

    latest = max([migrations.INITIAL_VERSION, *(m.version for m in migrations.MIGRATIONS)])
    try:
        version = backup._schema_version(data)
        db.require_store_not_migrating()
    except Exception as exc:  # noqa: BLE001 - reported as the check's failure
        return Line(FAIL, "schema", f"{_error(exc)} (this code expects version {latest})")
    return Line(PASS, "schema", f"version {version}; this code expects {latest}")


def check_guards(data: Path) -> Line:
    import sqlite3

    from program.memory import db

    conn = sqlite3.connect(f"file:{data / 'archive.db'}?mode=ro", uri=True)
    try:
        db.verify_archive_guards(conn)
    except Exception as exc:  # noqa: BLE001 - reported as the check's failure
        return Line(FAIL, "archive guards", _error(exc))
    finally:
        conn.close()
    return Line(PASS, "archive guards",
                f"{len(db.expected_archive_guards())} triggers, exactly as archive.sql defines")


def check_messages(data: Path) -> Line:
    from program.ops import backup

    try:
        counts = backup._row_counts(data)
    except Exception as exc:  # noqa: BLE001
        return Line(FAIL, "messages", _error(exc))
    archive, working = counts["archive.messages"], counts["working.messages"]
    status = PASS if archive == working else FAIL
    return Line(status, "messages", f"archive {archive}, working {working}"
                + ("" if status == PASS else " (they must be equal)"))


def check_startup() -> Line:
    """The app's startup path, as ``program/api/app.py``'s lifespan runs it, minus the secret
    checks (which read keys) and the server's lock (no server is started)."""
    from program import config
    from program.memory import capability, db, vectors
    from program.tools import registry

    try:
        config.reload()
        capability.probe()
        db.init_databases()
        vectors.get_vector_store()
        registry.reset_default_registry()
        names = registry.default_registry().names
    except Exception as exc:  # noqa: BLE001
        return Line(FAIL, "startup", _error(exc))
    moltbook = sorted(n for n in names if n.startswith("moltbook"))
    if moltbook:
        return Line(FAIL, "startup", f"Moltbook tools are on: {', '.join(moltbook)}")
    return Line(PASS, "startup", f"config, capability probe, databases and migrations, vector "
                                 f"store; {len(names)} tools registered, Moltbook tools off")


def check_vectors() -> Line:
    from program.memory import db, reconcile, vectors

    try:
        store = vectors.get_vector_store()
        count = store.count() if hasattr(store, "count") else None
        with db.connection() as conn:
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        missing = len(reconcile.find_chunks_without_vectors(store))
    except Exception as exc:  # noqa: BLE001
        return Line(FAIL, "vectors", _error(exc))
    detail = f"{count} vectors for {chunks} chunks; {missing} chunk(s) with no vector"
    if missing:
        return Line(FAIL, "vectors", detail + ". To fill them, with no server running and "
                    "ANAM_DATA_DIR pointed at the restored data/: python -m "
                    "scripts.reconcile_vectors")
    return Line(PASS, "vectors", detail)


def check_retrieval() -> Line:
    from program import config
    from program.engine import ollama
    from program.memory import retrieval

    if not ollama.is_available():
        return Line(SKIP, "retrieval", f"Ollama is not reachable at {config.ollama_host()}, so "
                    f"the probe query was not run. This says nothing about the restore.")
    try:
        result = retrieval.search(PROBE, top_k=PROBE_TOP_K)
    except Exception as exc:  # noqa: BLE001
        return Line(FAIL, "retrieval", _error(exc))
    if not result.vector.ran:
        return Line(FAIL, "retrieval", f"the vector leg did not run: "
                                       f"{(result.vector.skip_reason or '')[:200]}")
    return Line(PASS, "retrieval", f"probe query ran; {len(result)} hit(s), "
                                   f"{result.vector.candidates} vector candidate(s)")


def check_copy(copy: Path) -> list[Line]:
    """Every check, in order, on a copy the configuration already points at."""
    data = Path(copy) / "data"
    lines = [check_integrity(data), check_schema(data), check_guards(data),
             check_messages(data), check_startup(), check_vectors(), check_retrieval()]
    return lines


__all__ = ["Line", "RestoreCheckError", "check_copy", "fingerprint", "validate", "PROBE"]
