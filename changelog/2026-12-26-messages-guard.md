# `working.db`'s copy of the messages refuses changes (2026-12-26)

Branch `cc/working-guard`. B22's second half, approved by Lyle, 2026-12-26. Tier 2 until go-live. **Migration 18.** No setting, prompt
or archive change.

**Before.** `archive.db` has refused every change to a message since decision #51. The copy in `working.db`, which everything
reads, did not.

**Now** triggers refuse, on `messages` in `working.db`:
- an update of the seven columns `save_message` writes, or of the row's number;
- a delete;
- an insert that would replace a message.

The two verdict columns the gate writes afterwards stay writable. `users` is not guarded: passwords change in place.

**The migration** adds five triggers. It changes no table, column or row. It runs when the server next starts, with 17 if
that has not run yet. A backup and a restored copy carry the triggers.

**Tried on copies of two scratch stores** (77 messages at version 17, 248 at version 8): every row the same after, under 10 ms,
then save, verdict, close, backup and restore all worked.

**Replaces:** nothing in the product. Tests that re-dated or removed messages by hand now lift one trigger for that
(`tests/store_helpers.py`, `test_restore_check.py`); one archive test edits a verdict instead of a message's text; one migration
17 test now stops at 17.

**Tests:** `tests/test_messages_guard.py`, 19. Seven mutations, all caught.
