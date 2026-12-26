# The correction step's twelve statements are chosen by search rank (2026-12-25)

Branch `cc/candidate-rank` from `main` (`f830922`). Lyle approved it (decision #67). Not merged.

**What changed:** `corrections.candidates()` offers at most 12 statements of each role. It kept the newest. It now keeps the current
conversation's, then record by record as search ranked them (`corrections.by_search_rank`).

**What did not change:** the pool, the limit, the order shown (newest first), the prompt, the settings, the database. A pool of 12 or fewer
of a role gives the same list as before.

**Removed or replaced:** the rule "keep the newest". No check or validation was removed. One test limit moved: `candidates()` makes three
database reads a turn, not two, still however many records there are.

**Implementation choices, not Lyle's:** the rule covers the entity's statements too, which no probe has measured; and "the current
conversation" is its open part (at most 8 turns), so a long one cannot take every place.

**Probes:** the three candidate probes stop if production's list is not what they expect, so that check now expects the new rule. Their cases
and expected readings have not moved. `candidate_arms_probe.py` gained `--arms`.

**Tested:** six new tests in `tests/test_corrections.py`, one in `tests/test_candidate_arms_probe.py`; 15 mutations, all caught.

**Result, 2026-12-26.** The frozen correction eval (44 cases, 3 shuffled passes, temperature 0): 42 pass on this branch and 43 on `main`, with
one known failure (`N9`) on both. `N10` made a false link in one pass of three here and none there. Both sent the same prompts byte for
byte, so the change is not the cause, and the eval cannot see the change.
**The arms probe through the production code,** old rule against new: right links 71 and 124 of 132; false links 13 and 10 of 144; vague with
a hint, right of 36, 23 and 21 where the old statement is recent, 12 and 20 where it is old. Its last run gave 70 and 122, 14 and 12.
Production's list was the expected one in all 880 and 492 stores.
