# 2026-12-21: `scripts.create_user`, the only way an account is made (Job V4, finding 2)

Tier 3 (it decides which `Actor` a login produces). Branch `cc/create-user`. The plan was
reviewed first (`v4-create-user-plan-2026-12-21.md`, outside the repo); its five decisions were
taken as recommended.

**What it does.** `python -m scripts.create_user NAME --role admin|user`, server stopped. Nothing
is written until the last step. In order: check the name; take the store lock; create a missing
store by `seed_dataset`'s path and refuse one that would be migrated; refuse a name equal to an
existing one after NFC and `casefold()`; read the password twice, hidden; have the operator
retype the name. Only then does `db.create_user` write one `users` row in each store, and the
password hash is set. No conversation or message is written, and the password is never an
argument and never printed.

**Name rules.** A name is refused if it is empty, padded, holds a control or invisible character,
is over 128 characters, is the entity's row in any case, or would change under NFC (login
matches exactly).

**Shared prompt.** `set_password.py`'s prompt is now `read_new_password()`, used by both scripts
with unchanged messages. The password is read before any write, so a typo leaves no permanent
user without one. Also: an `OPERATOR` entry, a `NOW.md` go-live line and an `ARCHITECTURE.md`
line.

**Tests (26, scratch stores).** The whole first run from an empty folder: create both users, log
in as each, roles from `/api/me`. Every refusal writes nothing; the lock and migration refusals
are covered; the password appears in no output or log. Suite at `ulimit -n 256`: 3,222 passed,
44 skipped, 4 xfailed. `ruff` and the leak check are clean.

**Known limit.** The row and the password are two transactions. A crash between them leaves a
user with no password, whom login refuses and `set_password.py` can finish.
