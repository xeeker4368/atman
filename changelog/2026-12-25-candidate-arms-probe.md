# Candidate arms probe: choosing the twelve by time and by search together (2026-12-25)

Branch `cc/candidate-order-probe`, after `4966e59`. Lyle asked whether the choice should use both how new a statement is and how well it
matches. Measures only: no production code, prompt or setting is changed. The cases committed in `79eb52f` are used as they stand.

**What was added:** `scripts/candidate_arms_probe.py`, with two more arms beside `newest` (today's) and `rank`. All put the current
conversation first and are shown newest first.
- `split`: the other places filled turn about, newest then best ranked, no statement twice.
- `fused`: one score from both, by reciprocal rank fusion with retrieval's own `k` (60) and equal weight. Statements in one record share
  its search place. Nothing is tuned.
- `fused-level`, offline only and CC's addition: search places counted in statements, as time places are, not in records.

**Offline:** the limit probe's 880 stores again. **The classifier:** the order probe's 348 stores, and 144 more where its twelve vague
messages replace a statement that is recent (its conversation 2nd, 4th or 6th newest of 55) or old (2nd, 4th or 6th oldest).

**The order probe's own run is made here,** so that all four arms are asked in one shuffled order.

**Fixed before the run, pinned by fingerprint:** the arms, stores, order of asking and expected readings. `split` is expected to cut almost
nothing; `fused` to fall between `newest` and `rank`, nearer `newest`, because search places stop at 7 and time places do not.

**How many:** at most 1,968 calls, fewer where lists are the same. Estimated at up to two and a half hours.

**Implementation choices, not Lyle's:** in `split` the newest side goes first; a tied score goes to the newer statement.

**Tested:** `tests/test_candidate_arms_probe.py`, with a fake classifier.
**Result, right links of 132 (`replace`):** `newest` 70, `fused` 79, `split` 119, `rank` 122. **False links of 144 (`nothing`):** 14, 17, 13, 12; under `rank` more go to a near neighbour of the subject (7 of 48, against 2).
**Offline cuts at 12 (two people / one):** 23/58%, 18/50%, 2/2%, 0/0%; after 7 messages of chat 63/80%, 56/76%, 47/59%, 5/5%. `fused-level`: 2/10%, then 35/50%.
**Vague, with a hint, right links of 36:** recent 23, 23, 23, 21; old 11, 14, 19, 19. **With no hint** search never found the old statement, and 31% to 42% were linked to a wrong one in every arm.
**Limits:** temperature 0, invented text, messages by CC, one reader; the classifier was asked only with nothing said before in the conversation.
