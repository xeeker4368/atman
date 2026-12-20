"""A process killed mid-write (test plan 2026-12-20, section 2d; Job U2). Marked ``slow``.

A child process (an empty environment apart from a keyless config copy, as the suite uses, and
``scripts._scratch.scratch_env``) loops one kind of write on a scratch store. Once it says
``READY`` the parent sleeps an interval drawn from a seeded generator and sends ``SIGKILL``. The
parent then opens the store through ``db.connection()`` (which recovers any hot journal) and
checks: ``integrity_check`` is ``ok`` on both files, the set of message ids in
``archive.messages`` equals the set in ``working.messages``, and the archive guards verify.

Four loops, the same shape:

* ``db.save_message``;
* ``chunking.finalise_conversation`` (stubbed embedder, the real scratch vector store):
  reconcile may find chunk rows with no vector, never a vector with no row;
* ``backup.create_backup``: an interrupted backup has no manifest, so every manifest that
  exists parses and matches its files;
* ``restore.restore_backup``: the interrupted target does not exist (the rename is the last
  step), so every target that exists is whole.

``SIGKILL`` tests a crashed process, not a power cut: the operating system still flushes what
was written, so this says nothing about ``synchronous`` settings.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from program import config
from program.memory import db, vectors
from program.ops import backup
from tests import conftest

pytestmark = pytest.mark.slow

REPO = Path(__file__).resolve().parents[1]
SEED = 20261220
ITERATIONS = 200
NAME = "u2kill"

#: The child's preamble: the scratch layout first, then a deterministic embedder.
PREAMBLE = """
import hashlib, os, sys
from pathlib import Path
sys.path.insert(0, {repo!r})
from scripts._scratch import scratch_env
scratch_env({name!r}, root=Path({root!r}))
from program.engine import ollama
def _embed(text, **kwargs):
    digest = hashlib.sha256(text.encode()).digest()
    return [digest[i % len(digest)] / 255.0 for i in range(768)]
ollama.embed = _embed
"""

LOOPS = {
    "save_message": """
from program.memory import db
conversation, user = sys.argv[1], sys.argv[2]
print("READY", flush=True)
i = 0
while True:
    db.save_message(conversation, user, "user", f"kill-test message {{i}}")
    i += 1
""",
    "finalise_conversation": """
from program.memory import chunking, db, vectors
user = sys.argv[2]
vectors.get_vector_store()
print("READY", flush=True)
i = 0
while True:
    conversation = db.start_conversation(user)
    for t in range(3):
        db.save_message(conversation, user, "user", f"q{{i}}.{{t}} " + "alpha " * 230)
        db.save_message(conversation, user, "assistant", f"a{{i}}.{{t}} " + "beta " * 280)
    db.end_conversation(conversation)
    chunking.finalise_conversation(conversation)
    i += 1
""",
    "probe_vectors": """
import json
from program.memory import vectors
store = vectors.get_vector_store()
print(json.dumps(store._collection.get(include=[])["ids"]), flush=True)
""",
    "create_backup": """
from program.ops import backup
print("READY", flush=True)
while True:
    backup.create_backup()
""",
    "restore_backup": """
from program.ops import restore
source, targets = Path(sys.argv[1]), Path(sys.argv[2])
print("READY", flush=True)
i = 0
while True:
    target = targets / f"r{{os.getpid()}}-{{i}}"
    print("START", target, flush=True)
    restore.restore_backup(source, target)
    print("DONE", target, flush=True)
    i += 1
""",
}

#: The kill lands in this window after READY (seconds), wide enough for several writes.
DELAY = {"save_message": (0.0, 0.08), "finalise_conversation": (0.0, 1.0),
         "create_backup": (0.0, 0.8), "restore_backup": (0.0, 0.8)}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """This process pointed at the same scratch layout the children's ``scratch_env`` builds."""
    from scripts._scratch import path_variables

    root = tmp_path / "root"
    base = root / NAME
    for var, key in path_variables().items():
        monkeypatch.setenv(var, str(base / key.removesuffix("_dir")))
    config.reload()
    vectors.reset_vector_store()
    db.init_databases()
    user = db.create_user("Lyle", role="admin")
    env = {"ANAM_CONFIG_DIR": str(conftest.TRACKED_CONFIG_DIR), "PYTHONDONTWRITEBYTECODE": "1"}
    yield {"root": root, "base": base, "user": user, "env": env, "tmp": tmp_path}
    vectors.reset_vector_store()


def _spawn(scratch, kind: str, *args: str) -> subprocess.Popen:
    code = PREAMBLE.format(repo=str(REPO), name=NAME, root=str(scratch["root"])) + \
        textwrap.dedent(LOOPS[kind]).format()
    log = open(scratch["tmp"] / f"{kind}.stderr", "a")
    return subprocess.Popen([sys.executable, "-c", code, *args], cwd=REPO, env=scratch["env"],
                            stdout=subprocess.PIPE, stderr=log, text=True)


def _kill_after_ready(child: subprocess.Popen, rng: random.Random, kind: str) -> str:
    ready = child.stdout.readline().strip()
    assert ready == "READY", f"the {kind} child did not start: {ready!r}"
    time.sleep(rng.uniform(*DELAY[kind]))
    assert child.poll() is None, f"the {kind} child exited by itself ({child.returncode})"
    os.kill(child.pid, signal.SIGKILL)
    child.wait(timeout=30)
    assert child.returncode == -signal.SIGKILL
    return child.stdout.read()


def _store_is_whole() -> tuple[int, int]:
    """The checks after every kill. Returns (messages, conversations)."""
    with db.connection() as conn:
        for schema in ("main", "archive"):
            checked = [tuple(r) for r in conn.execute(f"PRAGMA {schema}.integrity_check")]
            assert checked == [("ok",)], f"{schema}: {checked[:5]}"
        working = {r[0] for r in conn.execute("SELECT id FROM main.messages")}
        archive = {r[0] for r in conn.execute("SELECT id FROM archive.messages")}
        assert working == archive, (
            f"a message in one store only: working-only {sorted(working - archive)[:5]}, "
            f"archive-only {sorted(archive - working)[:5]}")
        db.verify_archive_guards(conn, schema="archive")
        conversations = conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    return len(working), conversations


def _summary(kind: str, **counts) -> None:
    print(f"\nKILL {kind} " + json.dumps({"seed": SEED, "iterations": ITERATIONS, **counts}))


def test_save_message_killed_at_random_leaves_both_stores_whole(scratch):
    rng = random.Random(SEED)
    conversation = db.start_conversation(scratch["user"])
    for _ in range(ITERATIONS):
        child = _spawn(scratch, "save_message", conversation, scratch["user"])
        _kill_after_ready(child, rng, "save_message")
        messages, _ = _store_is_whole()
    _summary("save_message", messages=messages)


def _probe_vectors(scratch) -> tuple[int, list[str]]:
    """Open the vector store in a child, never here: a corrupt one segfaults whoever opens it."""
    child = _spawn(scratch, "probe_vectors")
    out, _ = child.communicate(timeout=120)
    return child.returncode, (json.loads(out) if child.returncode == 0 else [])


@pytest.mark.xfail(strict=True, reason=(
    "finding 22 (new, Job U2; beside review finding 8): a process killed during a vector write "
    "can leave the Chroma store corrupt (an HNSW link_lists.bin of 1.8 TB apparent size), and "
    "every later process that opens it segfaults; the server opens it at startup"))
def test_finalise_killed_at_random_leaves_a_vector_store_that_opens(scratch):
    """Reconcile may find chunk rows with no vector; never a vector with no row, never a store
    that cannot be opened. Every look at the vector store is from a child process."""
    rng = random.Random(SEED + 1)
    for iteration in range(1, ITERATIONS + 1):
        child = _spawn(scratch, "finalise_conversation", "-", scratch["user"])
        assert child.stdout.readline().strip() == "READY"
        time.sleep(rng.uniform(*DELAY["finalise_conversation"]))
        crashed = child.poll()  # the loop child may die by itself on a store already broken
        if crashed is None:
            os.kill(child.pid, signal.SIGKILL)
            child.wait(timeout=30)
        _store_is_whole()
        code, stored = _probe_vectors(scratch)
        with db.connection() as conn:
            rows = {r[0] for r in conn.execute("SELECT id FROM chunks")}
        _summary("finalise_conversation", iteration=iteration, child_exit_by_itself=crashed,
                 probe_exit=code, chunks=len(rows), vectors=len(stored),
                 rows_without_vector=len(rows - set(stored)))
        assert crashed is None and code == 0, (
            f"the vector store is broken after iteration {iteration}: the loop child exited by "
            f"itself with {crashed}, opening the store in a fresh process exited {code}")
        assert set(stored) <= rows, f"a vector with no row: {sorted(set(stored) - rows)[:5]}"


def _manifest_is_whole(folder: Path) -> None:
    manifest = json.loads((folder / backup.MANIFEST_NAME).read_text())
    for artifact in manifest["artifacts"]:
        if artifact.get("sha256"):
            data = (folder / artifact["relative_path"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == artifact["sha256"], folder


@pytest.mark.xfail(strict=True, reason=(
    "review finding 8 (empty manifest.json): the manifest is written in place, so a kill "
    "between its creation and its write leaves a 0-byte manifest.json beside the copies"))
def test_create_backup_killed_at_random_never_leaves_a_manifest_for_a_partial_copy(scratch):
    rng = random.Random(SEED + 2)
    conversation = db.start_conversation(scratch["user"])
    for i in range(40):
        db.save_message(conversation, scratch["user"], "user", f"backup source {i} " * 50)
    complete = partial = 0
    broken: list[str] = []
    for iteration in range(1, ITERATIONS + 1):
        child = _spawn(scratch, "create_backup")
        _kill_after_ready(child, rng, "create_backup")
        _store_is_whole()
        for folder in sorted(config.backup_dir().iterdir()):
            manifest = folder / backup.MANIFEST_NAME
            if not manifest.exists():
                partial += 1
            else:
                try:
                    _manifest_is_whole(folder)
                    complete += 1
                except (ValueError, KeyError) as exc:
                    broken.append(f"iteration {iteration}: {manifest.stat().st_size} B, "
                                  f"{type(exc).__name__}")
            shutil.rmtree(folder)  # this test's own scratch copies, to bound the disk used
    _summary("create_backup", complete_backups=complete, partial_folders_without_manifest=partial,
             broken_manifests=broken)
    assert broken == [], f"a manifest that does not parse, after a kill: {broken}"


def test_restore_killed_at_random_never_leaves_a_partial_target(scratch):
    rng = random.Random(SEED + 3)
    conversation = db.start_conversation(scratch["user"])
    for i in range(40):
        db.save_message(conversation, scratch["user"], "user", f"restore source {i} " * 50)
    source = backup.create_backup().directory
    targets = scratch["tmp"] / "targets"
    targets.mkdir()
    killed_before_rename = renamed_before_kill = staging_left = done = 0
    for _ in range(ITERATIONS):
        child = _spawn(scratch, "restore_backup", str(source), str(targets))
        out = _kill_after_ready(child, rng, "restore_backup").splitlines()
        started = [line.split(" ", 1)[1] for line in out if line.startswith("START ")]
        finished = {line.split(" ", 1)[1] for line in out if line.startswith("DONE ")}
        done += len(finished)
        for target in map(Path, started):
            if str(target) in finished:
                continue
            if target.exists():  # renamed into place, killed before it could say so
                renamed_before_kill += 1
                for name in ("working.db", "archive.db"):
                    path = target / "data" / name
                    assert path.exists(), f"{target} exists without {name}"
            else:
                killed_before_rename += 1
        for leftover in targets.iterdir():
            staging_left += leftover.name.startswith(".")
            shutil.rmtree(leftover)  # this test's own scratch copies
        _store_is_whole()
    _summary("restore_backup", restores_completed=done, killed_before_rename=killed_before_rename,
             renamed_before_the_kill=renamed_before_kill, staging_folders_left=staging_left)
