# The idle sweep reads only open conversations' messages (2026-12-26)

Branch `cc/per-turn-work`. Review finding 20, one part (approved by Lyle, 2026-12-26). Tier 2: one read query in `db.py`; no lock,
write, schema or setting changed.

**Before.** The sweep runs before and after every turn. Its query grouped every message ever stored, to look at the one or two
conversations still open.

**Now** it starts from the open conversations. Same rows, same order, same rule for two messages with one timestamp.

**Measured** on a scratch store, median of 7: 0.6 → 0.5 ms at 1,000 messages, 2.9 → 0.5 ms at 10,000, 31 → 0.5 ms at 100,000.

**Also measured, not changed:** the time since the person's last message (12 ms at 100,000 messages) needs an index, which is a schema
change. The word search on a very long paste (6,000 random words) takes 0.8 s at 10,000 messages and 7 s at 100,000; limiting its
words would change what is found. The other queries of a turn do not grow, or stay under 5 ms.

**Tests:** two in `tests/test_idle.py`. The one on how the query runs fails on the old code; the other checks its answer.
