"""A full disk during a backup (test plan 2026-12-20, section 2c; Job U2).

**Injected.** In turn, the database snapshot, each ``shutil.copytree`` in
``program/ops/backup.py`` (vector store, artifacts, workspace) and the manifest write raise
``OSError(errno.ENOSPC)``, each as a real full disk would: a copy fails after writing part of
its tree, the manifest after writing part of its text. Each must raise ``BackupError``, leave no
manifest and leave the source store unchanged. What is left in the target folder is recorded in
the assertion that it should be gone (review findings 8 and 26, fixed in Job V2: the run now
removes its own partial folder and raises ``BackupError`` for every ``OSError``).

**Real** (marked ``slow``; ``--run-slow``). A 20 MB APFS disk image from ``hdiutil``, attached
under a temporary mount point; the scratch backup folder on it; a scratch store larger than the
image; ``python -m scripts.backup --prune`` run seven times in a child with an empty environment.
Then a companion with the scratch data folder itself on a small image, turns sent with a stubbed
model until writes fail. The image is always detached and deleted in a ``finally``, and its
absence is checked. No other volume is touched.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import plistlib
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from program import config
from program.memory import db, vectors
from program.ops import backup
from tests import conftest
from tests.test_upload_images import _embedding

REPO = Path(__file__).resolve().parents[1]


def _enospc(what: str) -> OSError:
    return OSError(errno.ENOSPC, f"No space left on device (injected: {what})")


@pytest.fixture
def source(isolated_data_dir):
    """A store with messages, a vector, an uploaded file and a workspace file."""
    db.init_databases()
    user_id = db.create_user("Lyle", role="admin")
    conversation_id = db.start_conversation(user_id)
    for i in range(5):
        db.save_message(conversation_id, user_id, "user", f"question {i} about ferns")
        db.save_message(conversation_id, user_id, "assistant", f"answer {i} about ferns")
    vectors.get_vector_store().upsert("v-1", _embedding("ferns"), {"conversation_id": "c"})
    for directory, name in ((config.artifact_dir(), "upload.txt"),
                            (config.workspace_dir(), "poem.txt")):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "sub").mkdir(exist_ok=True)
        (directory / name).write_text("first file " * 50)
        (directory / "sub" / name).write_text("second file " * 50)
    vectors.reset_vector_store()
    return Path(isolated_data_dir)


def _fingerprint(root: Path, skip: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and skip not in path.parents:
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def _left_in(root: Path) -> list[str]:
    """What a failed backup left: every file under each target folder, with its size."""
    return sorted(f"{p.relative_to(root)} ({p.stat().st_size} B)"
                  for p in root.rglob("*") if p.is_file()) + sorted(
        f"{p.relative_to(root)}/" for p in root.rglob("*") if p.is_dir() and not any(
            p.iterdir()))


def _partial_copytree(fail_on: int, calls: list[str]):
    """``shutil.copytree`` that, on its ``fail_on``-th call, copies one file then runs out."""
    real = shutil.copytree

    def copytree(src, dst, *args, **kwargs):
        if not Path(dst).parent.name.startswith("anam-backup-"):
            return real(src, dst, *args, **kwargs)  # copytree's own recursion into subfolders
        calls.append(Path(dst).name)
        if len(calls) != fail_on:
            return real(src, dst, *args, **kwargs)
        Path(dst).mkdir(parents=True)
        first = next(p for p in sorted(Path(src).rglob("*")) if p.is_file())
        shutil.copy2(first, Path(dst) / first.name)
        raise _enospc(f"copying {Path(dst).name}")

    return copytree


STAGES = ["database snapshot", "copytree chroma", "copytree artifacts", "copytree workspace",
          "manifest write"]

# Review findings 8 and 26 were strict xfails here; fixed in Job V2, every stage must pass.
@pytest.mark.parametrize("stage", STAGES)
def test_a_full_disk_at_each_stage_fails_loudly_and_leaves_nothing(source, monkeypatch, stage):
    backups = config.backup_dir()
    before = _fingerprint(source, backups)
    calls: list[str] = []
    if stage == "database snapshot":
        def snapshot(destination):
            (destination / "working.db").write_bytes(b"SQLite format 3\x00" + b"\x00" * 4080)
            raise _enospc("the database snapshot")
        monkeypatch.setattr(backup, "_snapshot_databases", snapshot)
    elif stage.startswith("copytree"):
        fail_on = ["chroma", "artifacts", "workspace"].index(stage.split()[1]) + 1
        monkeypatch.setattr(backup.shutil, "copytree", _partial_copytree(fail_on, calls))
    else:
        real_write_text = Path.write_text

        def write_text(self, data, *args, **kwargs):
            # The manifest is written to manifest.json.tmp, then renamed (finding 8).
            if not self.name.startswith(backup.MANIFEST_NAME):
                return real_write_text(self, data, *args, **kwargs)
            with open(self, "w", encoding="utf-8") as handle:
                handle.write(data[: len(data) // 3])
            raise _enospc("writing the manifest")
        monkeypatch.setattr(Path, "write_text", write_text)

    with pytest.raises(backup.BackupError):
        backup.create_backup()

    targets = [p for p in backups.iterdir()] if backups.exists() else []
    assert len(targets) <= 1
    assert not any((t / backup.MANIFEST_NAME).exists() for t in targets), "a manifest exists"
    assert _fingerprint(source, backups) == before, "the source store changed"
    if stage.startswith("copytree"):
        assert calls[-1] == stage.split()[1], calls
    # What the failure left, recorded here; it should be nothing.
    left = _left_in(backups)
    assert targets == [], f"left behind after a full disk at the {stage}: {left}"


def test_a_full_disk_when_creating_the_folder_is_a_backup_error(source, monkeypatch):
    """Finding 26, the create-folder stage: an OSError from mkdir is a BackupError."""
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if self.name.startswith("anam-backup-"):
            raise _enospc("creating the backup folder")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(backup.BackupError, match="could not create the backup folder"):
        backup.create_backup()


def test_a_folder_that_appears_before_mkdir_is_refused_and_left_alone(source, monkeypatch):
    """The run removes only a folder it created: one made by someone else between the
    existence check and mkdir is refused and kept."""
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if self.name.startswith("anam-backup-"):
            real_mkdir(self, parents=True)
            (self / "someone_elses.txt").write_text("keep me")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    with pytest.raises(backup.BackupError, match="already exists"):
        backup.create_backup()
    kept = list(config.backup_dir().glob("anam-backup-*/someone_elses.txt"))
    assert len(kept) == 1 and kept[0].read_text() == "keep me"


# --- real: a small disk image (slow; --run-slow) -----------------------------------------------


@pytest.fixture
def small_disk(tmp_path):
    """A 20 MB APFS image of our own, attached at a private mount point (never under /Volumes).

    Always detached and deleted in ``finally``; the teardown then checks that the image file is
    gone and that ``hdiutil info`` no longer lists it."""
    image = tmp_path / "anamfull.dmg"
    mount = tmp_path / "anamfull"
    mount.mkdir()
    subprocess.run(["hdiutil", "create", "-size", "20m", "-fs", "APFS", "-volname", "anamfull",
                    str(image), "-quiet"], check=True)
    attached = False
    try:
        info = plistlib.loads(subprocess.run(
            ["hdiutil", "attach", str(image), "-mountpoint", str(mount), "-nobrowse", "-plist"],
            check=True, capture_output=True).stdout)
        attached = True
        assert any(e.get("mount-point") == str(mount) for e in info["system-entities"])
        yield mount
    finally:
        vectors.reset_vector_store()  # nothing may hold a file on the image open
        if attached:
            done = subprocess.run(["hdiutil", "detach", str(mount), "-quiet"])
            if done.returncode != 0:
                subprocess.run(["hdiutil", "detach", str(mount), "-force", "-quiet"], check=True)
        image.unlink(missing_ok=True)
    assert not image.exists(), "the disk image was not deleted"
    listed = subprocess.run(["hdiutil", "info"], capture_output=True, text=True).stdout
    assert str(image) not in listed and str(mount) not in listed, "the image is still attached"


def _point_at(base: Path, monkeypatch, **overrides: Path) -> dict[str, str]:
    """Every [paths] directory under ``base`` (as ``scripts._scratch`` lays them out), with
    ``overrides`` by key, in this process and in the returned child environment."""
    from scripts._scratch import path_variables

    child = {"ANAM_CONFIG_DIR": str(conftest.TRACKED_CONFIG_DIR), "PYTHONDONTWRITEBYTECODE": "1",
             "HOME": str(base / "home")}
    for var, key in path_variables().items():
        value = overrides.get(key, base / key.removesuffix("_dir"))
        monkeypatch.setenv(var, str(value))
        child[var] = str(value)
    config.reload()
    vectors.reset_vector_store()
    return child


def _free_kb(path: Path) -> int:
    stats = os.statvfs(path)
    return stats.f_bavail * stats.f_frsize // 1024


@pytest.mark.slow
def test_the_nightly_job_on_a_full_backup_disk(small_disk, tmp_path, monkeypatch):
    base = tmp_path / "scratch"
    child = _point_at(base, monkeypatch, backup_dir=small_disk / "backups")
    db.init_databases()
    user_id = db.create_user("Lyle", role="admin")
    conversation_id = db.start_conversation(user_id)
    for i in range(60):  # 60 x 100 KB, in both stores: about 12 MB
        db.save_message(conversation_id, user_id, "user", f"{i} " + "fern " * 20_000)
    config.artifact_dir().mkdir(parents=True)
    (config.artifact_dir() / "big.bin").write_bytes(os.urandom(10 * 1024 * 1024))
    vectors.get_vector_store().upsert("v-1", _embedding("ferns"), {"conversation_id": "c"})
    vectors.reset_vector_store()
    store_bytes = sum(p.stat().st_size for p in base.rglob("*") if p.is_file())
    assert store_bytes > 20 * 1024 * 1024, store_bytes
    before = _fingerprint(base, small_disk)

    runs = []
    for night in range(1, 8):
        done = subprocess.run([sys.executable, "-m", "scripts.backup", "--prune"], cwd=REPO,
                              env=child, capture_output=True, text=True, timeout=300)
        folders = sorted(p.name for p in (small_disk / "backups").iterdir())
        runs.append({"night": night, "exit": done.returncode,
                     "said": (done.stderr.strip().splitlines() or [""])[-1][:160],
                     "traceback": "Traceback" in done.stderr,
                     "raised_at": next((line.strip() for line in reversed(
                         done.stderr.splitlines()) if line.strip().startswith("File ")), None),
                     "folders": len(folders), "free_kb": _free_kb(small_disk)})
    print("\nREAL-DISK RUNS " + json.dumps({"store_bytes": store_bytes, "runs": runs}))

    assert _fingerprint(base, small_disk) == before, "the source store changed"
    folders = list((small_disk / "backups").iterdir())
    assert not any((f / backup.MANIFEST_NAME).exists() for f in folders), "a manifest exists"
    assert all(r["exit"] != 0 for r in runs), runs
    assert not any(r["traceback"] for r in runs), f"a run ended in a traceback: {runs}"
    assert folders == [], f"{len(folders)} partial folder(s) left on the full disk: {runs}"


@pytest.mark.slow
def test_turns_until_the_data_disk_is_full_leave_both_stores_whole(small_disk, tmp_path,
                                                                   monkeypatch):
    """The companion: the scratch data folder itself on the small image."""
    from program.engine import ollama, turn, turn_locks
    from program.integrity import classifier
    from program.memory import chunking
    from program.settings.permissions import Actor, Role

    _point_at(tmp_path / "scratch", monkeypatch, data_dir=small_disk / "data")
    assert config.data_dir() == small_disk / "data"
    monkeypatch.setattr(ollama, "chat", lambda messages, **kw: {
        "message": {"role": "assistant", "content": "A long answer. " + "frond " * 7_000}})
    monkeypatch.setattr(ollama, "embed", lambda text, **kw: _embedding(text))
    monkeypatch.setattr(classifier, "classify", lambda prompt: "NONE")
    db.init_databases()
    lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)

    conversation_id, turns, failure = None, 0, None
    for i in range(400):
        try:
            outcome = turn.handle_user_message(
                lyle, f"Turn {i}. " + "spore " * 7_000, conversation_id)
        except Exception as exc:  # noqa: BLE001 - the first failed write is what is measured
            failure = f"{type(exc).__name__}: {exc}"[:200]
            break
        conversation_id = outcome.conversation_id
        turns += 1
        try:
            chunking.checkpoint_conversation(conversation_id)  # what the route runs after
        except Exception:  # noqa: BLE001 - the route logs this and carries on
            pass
    vectors.reset_vector_store()
    print("\nDATA-DISK TURNS " + json.dumps({"turns": turns, "failure": failure,
                                             "free_kb": _free_kb(small_disk)}))
    assert failure is not None, "the disk never filled"

    for path in (db.working_path(), db.archive_path()):
        conn = sqlite3.connect(path)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)], path
        finally:
            conn.close()
    with db.connection() as conn:
        working = {r[0] for r in conn.execute("SELECT id FROM main.messages")}
        archive = {r[0] for r in conn.execute("SELECT id FROM archive.messages")}
    assert working == archive, "a message in one store only"
    assert not turn_locks.any_held()
