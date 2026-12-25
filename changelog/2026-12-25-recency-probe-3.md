# Recency probe, third set: a new value mentioned in passing (2026-12-25)

Branch `cc/recency-probe-3` from `e9f0b28`. Lyle's yes. Behaviour only: nothing the model reads is changed. The first two sets,
their runs and their fingerprints stand as they are.

**Why:** all four wrong answers so far came from the first set's `newer-second` updates, where the older record is a plain
statement close to the question and listed first, and the newer one is a passing mention in a longer message and listed second.
The second set showed that being listed second is not enough on its own.

**What was added:** `scripts/recency_probe_3.py`: those four cases word for word, except that the night case's newer record now says
"book club" where it said "book group". Expected readings, the reading rules (the second set's) and the order of asking were
fixed before this set's first run and are pinned by fingerprint in `tests/test_recency_probe_3.py`.

**How many:** 4 cases, 20 each, 80 in all, in twenty shuffled passes, no question twice running. Estimated at 22 minutes.

**Also:** two notes in `docs/BACKLOG.md`: a failed rollback in `db.py` hides the error behind it (low priority, `db.py` not
changed), and the second set's replies that opened with the speaker's label, under the existing speaker item.

**Result** (code `8c3cdc5`; descriptive: one reader; transcripts are outside the repo). The old value was given in 34 of 80 answers:
night 20 of 20, plan 14 of 20, appointment and price 0 of 20. No reply said that another value existed. "Book group" was not the cause.

**A limit of all three sets:** the records are written straight into the store, so production's correction step, which could have
linked the newer statement to the older one when it was said, never ran. They measure what happens when no link was made.
