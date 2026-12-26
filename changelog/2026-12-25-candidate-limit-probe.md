# Candidate limit probe: is the statement being replaced cut before the correction step sees it? (2026-12-25)

Branch `cc/candidate-limit-probe` from `cc/correction-step-probe` (`d452495`). Lyle's yes, to measure only: no fix, no production code
or default changed, nothing the model reads is changed.

**Why:** the correction step is offered the 12 newest of the person's statements from the retrieved records. The statement a new
message replaces is an old one, and one case of four was cut that way.

**What was added:** `scripts/candidate_limit_probe.py`. 22 cases (four from the recency probe, the retrieval corpus's three corrected
facts, fifteen new messages about facts in that corpus), each on stores of 6, 12, 25 and all 55 invented conversations, five
draws, with the same store owned by two people and by one: 880 stores. Production's own `retrieval.search()` and
`corrections.candidates()` run on each. Ordering by search rank, and limits of 16, 20, 24, 32 and none, are worked out beside them
from the same pool, and production's list is checked against that pool every time.

**Fixed before the run, pinned by fingerprint:** the cases, sizes, draws, limits and how the counts are read. Expected: more is cut as
the store grows, with one person rather than two, and later in a conversation; ordering by rank offers nearly all that search found.

**Implementation choices, not Lyle's:** the fifteen messages, the sizes and draws, conversations a day apart in a random order, and
in the rank order the current conversation coming first.

**Limits known beforehand:** invented text; the largest store is about 55 conversations; the chat model is not run, so nothing here
says whether the step would judge a longer or differently chosen list as well.

**Tested:** `tests/test_candidate_limit_probe.py`, with a fake embedder.

**Result** (code `8fb88f4`; descriptive). Search found the old statement in 880 of 880 stores, 799 times in the first record. The limit then cut it in
100 of 440 with two people (23%) and 254 of 440 with one (58%). It did not keep growing with the store: seven records hold that many
statements already at 6 conversations. Chosen by search rank it was cut in 0 of 880, at the same prompt size.
