# A turn's records leave out its own conversation while that is still sent (2026-12-27)

Branch `cc/own-conversation`. Review finding 19, approved by Lyle to build on a branch. Tier 2 until go-live for the search; the new eval
questions are Tier 3. No setting, schema or text the model reads was written or reworded.

**Before.** Search did not know which conversation it served. Finished parts of a long conversation came back as "records" while the
same words were still being sent as history. In the last five scripted runs, from the ninth reply on, 4.6 of 7.8 records were
that same conversation.

**Now** a turn passes the pieces of its own conversation whose every message is surely still sent, and search ranks the rest as if
those were not stored (`turn.still_sent_chunks`, `retrieval.search(leave_out=…)`). "Surely" is counted from the newest message back, in
the room history has with everything else at its largest, about 55,000 characters. In a longer conversation the older pieces are offered
as before. If this cannot be worked out, nothing is left out.

**Not changed:** `memory_search`, which has no conversation to go by. A tool result can still push the oldest messages out later in
a turn; they return as records on the next one.

**Eval, committed before any run** (`47b1328`): seven questions asked in the middle of a long conversation, in their own file
(`current.toml`), run with `--current`. The 24 frozen questions and their baseline are untouched.

| | before | after |
|---|---|---|
| answer returned | 7 of 7, all first | 7 of 7, all first |
| records that repeat the conversation | 5 of 49 | 0 of 49 |
| the 24 frozen questions | 20 of 20 | no change |

So this shows no harm and no repeats. It does not show better answers: the answers were first already.

**Tests:** `tests/test_own_conversation.py`, six, and three in `tests/test_retrieval_eval.py`. Seven mutations, all caught, two of them after
the tests were tightened.
