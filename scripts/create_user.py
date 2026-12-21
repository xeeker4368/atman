#!/usr/bin/env python3
"""Create a user. Operator-run, from a shell on this machine, with the server stopped.

    python -m scripts.create_user NAME --role admin|user

The only way an account is made (review finding 2). A user row is **permanent**: it is written
to ``archive.users`` as well as ``users``, and the archive's guards refuse UPDATE and DELETE
(decision #51), so a misspelt name or a wrong role can never be corrected. Hence, in order, and
with **nothing written until the last step**:

1. the name is checked: not empty, no leading or trailing whitespace, no control or invisible
   character, at most ``db.USER_NAME_MAX_CHARS``, not the entity's reserved row, and unchanged
   by Unicode NFC normalisation (login matches a name exactly as typed, so a name stored in one
   form could not be typed in the other on another device);
2. the store lock is taken (refused while a server or another script holds the store; there is
   no force flag);
3. the store is created if it does not exist, by the path ``scripts.seed_dataset`` uses
   (``db.require_store_not_migrating`` then ``db.init_databases``), and an existing store that
   would be migrated is refused;
4. a name equal to an existing one after NFC and ``casefold()`` is refused ("lyle" beside
   "Lyle");
5. the password is read twice, hidden, by ``set_password.read_new_password`` (the same rules
   as ``scripts/set_password.py``);
6. the operator retypes the name to confirm;
7. ``db.create_user`` writes the two rows, then ``db.set_password_hash`` the password.

It writes no conversation and no message. The password is never taken as an argument and never
printed. Step 7's two writes are two transactions: a crash between them leaves a user with no
password, whom login refuses and ``scripts/set_password.py`` can finish.

Like ``set_password.py``, this is a human at the shell driving the action (``GUIDANCE.md``'s
carve-out), so no capability is checked.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import unicodedata

from program import auth
from program.memory import db
from program.ops import store_lock
from program.settings.permissions import Actor
from scripts.set_password import read_new_password

ROLES = ("admin", "user")


def _folded(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def name_problem(name: str) -> str | None:
    """Why ``name`` cannot be a user's name, or ``None``. Checked before anything else."""
    if not name:
        return "the name is empty"
    if name != name.strip():
        return "the name starts or ends with whitespace"
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name):
        return "the name holds a control or invisible character"
    if len(name) > db.USER_NAME_MAX_CHARS:
        return (f"the name is {len(name)} characters; at most {db.USER_NAME_MAX_CHARS} can "
                f"log in")
    if _folded(name) == _folded(db.ENTITY_USER_NAME):
        return "that is the entity's reserved row, not a person"
    if unicodedata.normalize("NFC", name) != name:
        return ("the name changes under Unicode normalisation (NFC), so it could be typed in "
                "a form login would not match; type it again in its composed form")
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.create_user",
        description="Create a user (permanent). Run with the server stopped.")
    parser.add_argument("name", help="the name the person logs in with, exactly")
    parser.add_argument("--role", required=True, choices=ROLES)
    args = parser.parse_args(argv)
    name, role = args.name, args.role

    problem = name_problem(name)
    if problem:
        print(f"refused: {problem}; nothing written", file=sys.stderr)
        return 1

    try:
        store_lock.hold_or_refuse("create a user")
    except store_lock.StoreInUse as exc:
        print(exc, file=sys.stderr)
        return 1
    try:
        db.require_store_not_migrating()
    except db.StoreWouldMigrateError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    db.init_databases()

    for row in db.list_users():
        if _folded(row["name"]) == _folded(name):
            # Named plainly: this is the operator at a shell, not a login attempt.
            print(f"refused: a user named {row['name']!r} already exists; nothing written",
                  file=sys.stderr)
            return 1

    password = read_new_password(f"{name} ({role})")
    if password is None:
        return 1

    print(f"Create {name} (role: {role})? A user cannot be renamed, re-roled or removed.")
    if input("Type the name again to confirm: ") != name:
        print("the name did not match; nothing written")
        return 1

    password_hash = auth.hash_password(password)  # before any write: a failure here writes none
    try:
        user_id = db.create_user(name, role=role)
    except sqlite3.IntegrityError:
        print(f"refused: a user named {name!r} already exists; nothing written",
              file=sys.stderr)
        return 1
    db.set_password_hash(user_id, password_hash)
    print(f"created {name} ({role}), id {user_id[:8]}…; password set "
          f"(by {Actor.operator().name})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
