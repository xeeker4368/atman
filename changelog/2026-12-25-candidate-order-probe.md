# Candidate order probe: does the classifier judge as well on a list chosen by search rank? (2026-12-25)

Branch `cc/candidate-order-probe` from `cc/candidate-limit-probe` (`600aca3`). Lyle's yes, to measure only: no production code, prompt or
setting is changed.

**Why:** taking the twelve candidates newest first cut the statement being replaced in 23% to 58% of stores, and taking them by
search rank did not, but no chat model had judged either list.

**What was added:** `scripts/candidate_order_probe.py`. 58 messages on the limit probe's 55-conversation stores, three draws, two
households: 348 stores, each with today's list and the rank list, put to production's own `corrections.classify()`.
- 22 that replace an old statement (the limit probe's).
- 24 that replace nothing: 8 add detail or repeat, 8 give a value for something else of the kind, 4 ask or doubt, 4 are unrelated.
- 12 vague ones that do replace something: 6 with a word of a hint, 6 with none ("It's Mondays now, by the way.").

**Fixed before the run, pinned by fingerprint:** the messages, draws, order of asking and expected readings. By rank should make more right
links on the 22, no more false ones on the 24, and do no better than search does on the 12.

**How many:** at most 696 calls, fewer where the two lists are the same. Estimated at up to an hour.

**Implementation choices, not Lyle's:** the 36 new messages, three draws, and leaving out the entity's own correction call.

**Tested:** `tests/test_candidate_order_probe.py`, with a fake classifier.

**Result:** in `2026-12-25-candidate-arms-probe.md`, where this run was made.
