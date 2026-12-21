"""``scripts/create_user.py``, the only way an account is made (review finding 2; Job V4).

Every test runs on the isolated scratch store. ``getpass`` and ``input`` are replaced, so the
password and the retyped name come from the test. Each refusal is checked to write nothing:
no ``users`` row in either store, and never an ``archive.messages`` row. The whole first run
starts from an empty data folder, creates both accounts, logs in as each through the real
routes and reads the role back from ``/api/me``.
"""

from __future__ import annotations

import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

from program import auth, config
from program.api.app import create_app
from program.memory import db
from program.ops import store_lock
from scripts import create_user, set_password

SECRET = "create-user-signing-secret-0123456789abc"
PASSWORD = "first run horse battery 7"


@pytest.fixture(autouse=True)
def fast_hashing(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    config.reload()
    auth.throttle.reset()
    yield
    auth.throttle.reset()


def _run(monkeypatch, *argv, passwords=(PASSWORD, PASSWORD), retype=None, ask_confirm=True):
    """Run the command with scripted answers. ``ask_confirm=False``: asking fails the test."""
    answers = iter(passwords)

    def getpass(prompt=""):
        try:
            return next(answers)
        except StopIteration:
            raise AssertionError(f"asked for a password it should not have: {prompt!r}")

    def confirm(prompt=""):
        if not ask_confirm:
            raise AssertionError("asked to confirm when it should have refused first")
        return argv[0] if retype is None else retype

    monkeypatch.setattr(set_password.getpass, "getpass", getpass)
    monkeypatch.setattr("builtins.input", confirm)
    try:
        return create_user.main(list(argv))
    finally:
        # What the process's exit does for a real run: the lock goes with it.
        store_lock.release_for_process()


def _archive(sql: str) -> list[tuple]:
    if not db.archive_path().exists():
        return []
    conn = sqlite3.connect(db.archive_path())
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _users() -> list[str]:
    """Names in the archive, after checking both stores hold the same users."""
    archive = sorted(r[0] for r in _archive("SELECT name FROM users"))
    working = sorted(r["name"] for r in db.list_users()) if db.working_path().exists() else []
    assert archive == working, (archive, working)
    return archive


def _nothing_written(before: list[str]):
    assert _users() == before
    assert _archive("SELECT COUNT(*) FROM messages") in ([], [(0,)])


# --- the whole first run -------------------------------------------------------------------------


def test_the_whole_first_run_from_an_empty_folder(monkeypatch, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    assert not db.working_path().exists() and not db.archive_path().exists(), "an empty folder"

    assert _run(monkeypatch, "Lyle", "--role", "admin") == 0
    assert _run(monkeypatch, "Jodie", "--role", "user",
                passwords=("jodie dummy pass 2", "jodie dummy pass 2")) == 0

    assert _users() == ["Jodie", "Lyle"], "exactly the two rows, in both stores"
    assert _archive("SELECT COUNT(*) FROM messages") == [(0,)], "no conversation, no message"

    with TestClient(create_app()) as client:  # the server's own startup, after the script exits
        for name, password, role in (("Lyle", PASSWORD, "admin"),
                                     ("Jodie", "jodie dummy pass 2", "user")):
            login = client.post("/api/login", json={"name": name, "password": password})
            assert login.status_code == 200, (name, login.text)
            me = client.get("/api/me",
                            headers={"Authorization": f"Bearer {login.json()['token']}"})
            assert me.status_code == 200 and me.json()["name"] == name
            assert me.json()["role"] == role
        wrong = client.post("/api/login", json={"name": "Lyle", "password": "not it"})
        assert wrong.status_code == 401
    assert _archive("SELECT COUNT(*) FROM messages") == [(0,)]

    out = capsys.readouterr()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (PASSWORD, "jodie dummy pass 2"):
        assert secret not in out.out and secret not in out.err and secret not in logged
    assert "created Lyle (admin)" in out.out and "created Jodie (user)" in out.out


# --- refusals: each writes nothing ---------------------------------------------------------------


@pytest.mark.parametrize("name, why", [
    ("", "empty"),
    ("   ", "whitespace"),
    (" Lyle", "whitespace"),
    ("Lyle ", "whitespace"),
    ("Ly\nle", "control"),
    ("Ly​le", "invisible"),
    ("x" * 129, "129 characters"),
    ("__entity__", "reserved"),
    ("__Entity__", "reserved"),
    ("Zoé", "normalisation"),
])
def test_a_bad_name_is_refused_before_the_lock_and_writes_nothing(monkeypatch, capsys, name, why):
    code = _run(monkeypatch, name, "--role", "user", passwords=(), ask_confirm=False)

    assert code == 1
    assert why in capsys.readouterr().err
    assert not store_lock.lock_path().exists(), "refused before the store lock was taken"
    _nothing_written([])


@pytest.mark.parametrize("existing, new", [
    ("Lyle", "Lyle"),
    ("Lyle", "lyle"),
    ("Lyle", "LYLE"),
    ("Zoé", "Zoé"),  # stored decomposed by another path, typed composed
])
def test_a_duplicate_name_is_refused_and_writes_nothing(monkeypatch, capsys, existing, new):
    db.init_databases()
    db.create_user(existing, role="user")
    before = _users()

    code = _run(monkeypatch, new, "--role", "admin", passwords=(), ask_confirm=False)

    assert code == 1
    assert "already exists" in capsys.readouterr().err
    _nothing_written(before)


@pytest.mark.parametrize("passwords, said", [
    (("", ""), "empty password"),
    (("p" * (auth.MAX_PASSWORD_CHARS + 1),), "over"),
    (("one dummy pass", "another dummy"), "did not match"),
])
def test_a_refused_password_writes_no_user(monkeypatch, capsys, passwords, said):
    code = _run(monkeypatch, "Lyle", "--role", "admin", passwords=passwords,
                ask_confirm=False)

    assert code == 1
    assert said in capsys.readouterr().out
    _nothing_written([])


def test_a_wrong_retype_writes_nothing(monkeypatch, capsys):
    code = _run(monkeypatch, "Lyle", "--role", "admin", retype="Lyel")

    assert code == 1
    assert "did not match; nothing written" in capsys.readouterr().out
    _nothing_written([])


def test_the_command_is_refused_while_a_server_holds_the_store(monkeypatch, capsys):
    db.init_databases()
    with store_lock.hold_for_server():
        code = _run(monkeypatch, "Lyle", "--role", "admin", passwords=(), ask_confirm=False)

    assert code == 1
    err = capsys.readouterr().err
    assert "create a user" in err and "pid" in err
    _nothing_written([])


def test_a_store_that_would_be_migrated_is_refused(monkeypatch, capsys):
    db.init_databases()
    conn = sqlite3.connect(db.working_path())
    try:
        conn.execute("DELETE FROM schema_version WHERE version = "
                     "(SELECT MAX(version) FROM schema_version)")
        conn.commit()
    finally:
        conn.close()

    code = _run(monkeypatch, "Lyle", "--role", "admin", passwords=(), ask_confirm=False)

    assert code == 2
    assert "refused" in capsys.readouterr().err
    _nothing_written([])


def test_a_role_must_be_given_and_be_one_of_the_two(monkeypatch):
    for argv in (["Lyle"], ["Lyle", "--role", "owner"]):
        with pytest.raises(SystemExit) as exited:
            _run(monkeypatch, *argv, passwords=(), ask_confirm=False)
        assert exited.value.code == 2
    _nothing_written([])


# --- the shared password prompt ------------------------------------------------------------------


@pytest.mark.parametrize("answers, expected", [
    (("same dummy", "same dummy"), "same dummy"),
    (("",), None),
    (("p" * (auth.MAX_PASSWORD_CHARS + 1),), None),
    (("one dummy", "two dummy"), None),
])
def test_both_scripts_share_one_password_prompt(monkeypatch, answers, expected):
    replies = iter(answers)
    monkeypatch.setattr(set_password.getpass, "getpass", lambda prompt="": next(replies))

    assert set_password.read_new_password("Lyle (admin)") == expected
    assert create_user.read_new_password is set_password.read_new_password
