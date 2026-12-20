# 2026-12-20: fault injection, test plan section 2 (Job U2)

**Branch** `cc/test-fault-injection`, stacked on `cc/test-permissions-secrets`. Tier 3, tests
only. No application code changed.

**New test files**
- `tests/test_fault_turn.py`: a model or embedding failure at each of a turn's 7 calls, with 5
  errors (30 cells). It checks that both stores agree, integrity holds, no reply is orphaned, no
  lock is held, the next turn answers, and the route answers 200 or 503.
- `tests/test_fault_checkpoint.py`: an embedding or vector-write failure partway through
  chunking, completed by the next checkpoint or the recovery queue; then an upload re-sent
  after its embedding failed.
- `tests/test_fault_backup.py`: ENOSPC injected at each backup stage. Slow: the nightly job on
  a full 20 MB disk image, and turns sent until the data disk fills.
- `tests/test_fault_kill.py` (slow): `SIGKILL` at a seeded random moment in loops of
  `save_message`, `finalise_conversation`, `create_backup` and restore, 200 iterations each.

**New marker:** `slow`, skipped unless `--run-slow`. One line in `pytest.ini`, and an option
plus a skip in `tests/conftest.py`, following `live`.

**Strict xfails, each expected to flip when fixed:**
- Finding 3: the piece saved before a failed second main call is named by no reply.
- A bare `RequestException` from a main call gives 500 (plan 2a).
- Finding 5: an upload re-sent after its embedding failed is never indexed.
- Finding 8: a failed backup leaves its folder at every stage.
- Finding 8, more:
  - the manifest write raises `OSError` and leaves a partial manifest (plan 2c);
  - a full backup disk ends nights 3 to 7 in an uncaught `mkdir` traceback, and prune never runs;
  - a kill can leave a 0-byte `manifest.json`.
- **Finding 22 (new):** a kill during a vector write can leave the Chroma store corrupt, and every
  process that opens it then segfaults.

**Clean:** 200 killed `save_message` loops and 200 killed restores. The data disk filling after
43 turns left both databases whole, with equal message ids.

**Tested:** full suite at `ulimit -n 256`: 3,070 passed, 32 skipped, 19 xfailed. Slow tests
run separately with `--run-slow`. `ruff` clean.
