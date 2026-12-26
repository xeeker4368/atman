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
