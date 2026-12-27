# Two saves in the same moment no longer stall each other (2026-12-26)

Branch `cc/save-stall`. Tier 3 (`db.py` locking). Approved by Lyle, 2026-12-26. No schema, setting or prompt changed.

**The fault.** `save_message`'s first statement writes the archive and reads `working.db`, so two saves could each hold what the
other was waiting for. Both then waited out the 10-second timeout: 10 to 21 seconds each. Nothing was lost.

**What changed**
1. `transaction(write_first=True)` takes the write lock on both stores before the first statement (`BEGIN IMMEDIATE`).
   `save_message` uses it, and so does `create_user`. The approved plan named only `save_message`; with that alone, a new
   user and a save could stall each other in the same way, because `create_user` writes the archive first.
2. `transaction()` rolls back only when a transaction is open. A lock refused at `BEGIN` now reaches the retry as a lock error.
3. Storing a research note retries on a lock, in `research_note._insert_and_link`, so its file is still written once.

**Replaces:** the plain `BEGIN` in those two functions; the unconditional `ROLLBACK`; the reason `save_message` gave for its
ended-conversation check being safe (the check is unchanged and now runs under the lock). No check is removed.

**Not changed:** `BEGIN IMMEDIATE` is not the default. Tried everywhere, it broke 65 tests, because a body that writes through a
second connection waits on itself. Reads are still not retried.

**Tests**, in `tests/test_db_contention.py`: the four orders of two archive writers; every archive writer takes the lock first;
every writer in `program/` retries or is listed with a reason; two on the rollback; one on the note. The test comparing the
note's column list now reads the function the insert moved to. Five mutations, all caught.

**Measured on the built code:** `research-real-1/save-stall-1/`, outside the repo.
