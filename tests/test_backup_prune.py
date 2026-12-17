"""Scheduled backups keep the newest N (decision #55); backup.py itself still only creates files.
"""

from __future__ import annotations

import plistlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

from program import config
from program.memory import db
from program.ops import backup, backup_prune

START = datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc)


@pytest.fixture
def store(isolated_data_dir):
    db.init_databases()
    uid = db.create_user("Lyle", role="admin")
    db.save_message(db.start_conversation(uid), uid, "user", "hello")
    return isolated_data_dir


def _backups(n, start=START):
    return [backup.create_backup(include_vectors=False, now=start + timedelta(days=i)).directory
            for i in range(n)]


def test_keep_is_seven_by_default_and_must_be_at_least_one(store, monkeypatch):
    assert config.backup_keep() == 7
    monkeypatch.setitem(config._config()["backup"], "keep", 0)
    with pytest.raises(config.ConfigError, match="at least 1"):
        config.backup_keep()


def test_the_newest_n_are_kept_and_the_rest_removed(store):
    made = _backups(5)
    removed = backup_prune.prune_backups(keep=3)
    assert sorted(removed) == sorted(made[:2])
    assert [p.exists() for p in made] == [False, False, True, True, True]


def test_nothing_is_removed_while_there_are_n_or_fewer(store):
    made = _backups(3)
    assert backup_prune.prune_backups(keep=3) == []
    assert all(p.exists() for p in made)


def test_the_backup_just_made_is_never_removed_whatever_its_time_says(store):
    """A clock set back: the newest backup carries the oldest time."""
    later = _backups(3)
    just_made = backup.create_backup(include_vectors=False, now=START - timedelta(days=30))
    removed = backup_prune.prune_backups(keep=1, protect=just_made.directory)
    assert just_made.directory.exists()
    assert just_made.directory not in removed
    assert [p.exists() for p in later] == [False, False, True]


def test_anything_that_is_not_this_tools_own_backup_is_left_alone(store):
    _backups(2)
    root = config.backup_dir()
    others = {
        "named_by_hand": root / "my-important-copy",
        "no_manifest": root / "anam-backup-20200101-000000",
        "bad_manifest": root / "anam-backup-20200102-000000",
        "a_file": root / "anam-backup-20200103-000000-2",
    }
    others["named_by_hand"].mkdir()
    (others["named_by_hand"] / backup.MANIFEST_NAME).write_text('{"created_at": "1999"}')
    others["no_manifest"].mkdir()
    others["bad_manifest"].mkdir()
    (others["bad_manifest"] / backup.MANIFEST_NAME).write_text("not json")
    others["a_file"].write_text("a file, not a folder")
    link = root / "anam-backup-20200104-000000"
    link.symlink_to(others["named_by_hand"], target_is_directory=True)

    backup_prune.prune_backups(keep=1)

    assert all(p.exists() for p in others.values())
    assert link.is_symlink() and (others["named_by_hand"] / backup.MANIFEST_NAME).exists()


def test_keep_below_one_is_refused_before_anything_is_removed(store):
    made = _backups(2)
    with pytest.raises(ValueError, match="at least 1"):
        backup_prune.prune_backups(keep=0)
    assert all(p.exists() for p in made)


def test_the_backup_module_itself_still_has_no_prune_surface():
    surface = {n for n in dir(backup) if not n.startswith("_")}
    assert not {"prune", "prune_backups", "rotate", "cleanup", "delete_backup"} & surface


# --- the command ------------------------------------------------------------------------


def _run(monkeypatch, *argv):
    from scripts import backup as command

    monkeypatch.setattr(sys, "argv", ["backup", *argv])
    return command.main()


def test_prune_runs_after_a_backup_that_succeeded(store, monkeypatch):
    monkeypatch.setitem(config._config()["backup"], "keep", 2)
    made = _backups(3)
    assert _run(monkeypatch, "--no-vectors", "--prune") == 0
    remaining = [p for _, p in backup_prune.own_backups(config.backup_dir())]
    assert len(remaining) == 2
    assert not made[0].exists() and not made[1].exists()


def test_without_the_flag_nothing_is_removed(store, monkeypatch):
    monkeypatch.setitem(config._config()["backup"], "keep", 1)
    made = _backups(3)
    assert _run(monkeypatch, "--no-vectors") == 0
    assert all(p.exists() for p in made)


def test_a_failed_backup_prunes_nothing(store, monkeypatch):
    monkeypatch.setitem(config._config()["backup"], "keep", 1)
    made = _backups(3)

    def fail(**kwargs):
        raise backup.BackupError("disk full")

    monkeypatch.setattr(backup, "create_backup", fail)
    assert _run(monkeypatch, "--prune") == 1
    assert all(p.exists() for p in made)


# --- the launchd template ---------------------------------------------------------------


def test_the_launchd_template_is_a_valid_plist_running_the_backup_with_prune():
    text = (config.PROJECT_ROOT / "ops" / "launchd" / "anam-backup.plist.template").read_text()
    assert "__REPO__" in text and "__LOG_DIR__" in text
    assert "/Users/" not in text and "/Volumes/" not in text
    filled = text.replace("__REPO__", "/repo").replace("__LOG_DIR__", "/logs")
    plist = plistlib.loads(filled.encode())
    assert plist["ProgramArguments"] == [
        "/repo/venv/bin/python", "-m", "scripts.backup", "--prune"]
    assert plist["WorkingDirectory"] == "/repo"
    assert set(plist["StartCalendarInterval"]) == {"Hour", "Minute"}
    assert plist["RunAtLoad"] is False
