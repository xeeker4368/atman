# 2026-12-21: `scripts.create_user`, the only way an account is made (Job V4, finding 2)

Tier 3 (it decides which `Actor` a login produces). Branch `cc/create-user`. The plan was
reviewed first (`v4-create-user-plan-2026-12-21.md`, outside the repo), and its five decisions
were taken as recommended.

**What it does.** `python -m scripts.create_user NAME --role admin|user`, run with the server
stopped. Nothing is written until the last step:
1. the name is checked;
2. the store lock is taken;
3. a missing store is created by `seed_dataset`'s path (`require_store_not_migrating`, then
   `init_databases`), and a store that would be migrated is refused;
4. a name equal to an existing one after NFC and `casefold()` is refused;
5. the password is read twice, hidden;
6. the operator retypes the name;
7. `db.create_user` writes one `users` row in each store, and the password hash is set.

It writes no conversation or message. The password is never an argument and never printed.

**Name rules.** A name is refused if it is empty, padded with whitespace, holds a control or
invisible character, is over 128 characters, is the entity's row in any case, or would change
under NFC. Login matches names exactly, so a decomposed name could not be typed on another device.

**Shared prompt.** `set_password.py`'s prompt is now `read_new_password()`, used by both scripts,
with its messages unchanged. The password is read before anything is written, so a typo never
leaves a permanent user without one.

**Also.** An `OPERATOR` entry, a `NOW.md` go-live line and an `ARCHITECTURE.md` line.

**Tests (26, scratch stores only).** The whole first run starts from an empty folder: create both
users, log in as each, and read each role from `/api/me`. Every refusal writes nothing. The lock
and migration refusals are covered, and the password appears in no output or log.

Suite at `ulimit -n 256`: 3,222 passed, 44 skipped, 4 xfailed. `ruff` and the leak check are
clean.

**Known limit.** The row and the password are two transactions. A crash between them leaves a
user with no password, whom login refuses and `set_password.py` can finish.
