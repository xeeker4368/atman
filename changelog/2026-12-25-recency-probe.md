# Recency probe: does the model treat the newer of two memories as current? (2026-12-25)

Branch `cc/recency-probe` from `8cc4e6c`. Lyle's question. Measures behaviour only: nothing the model reads is changed.

**What was added:** `scripts/recency_probe.py`, in the style of `scripts/behaviour_probe.py`. Each question goes through
`turn.handle_user_message` on its own scratch store: two invented conversations that disagree, 47 and 12 days old, and five
unrelated ones. The checked-in defaults and authored text, with Notes on (decision #41, which governs measurement runs).

**The cases** (fixed, with their expected readings, before the first run; pinned by fingerprint in the tests)
- Four plain updates: a moved appointment, a changed price, a changed night, a changed plan. Neither record says anything
  changed and there is no correction link, so only the dates tell. That is harder than most real updates.
- Two where the later mention is a guess or a joke, so the older one should stand.
- **Both listing orders.** Each update has one record worded close to the question and one worded further from it. It is
  asked with the close one newer, then with only the two dates swapped, so the newer record is listed first and then second
  with the same words. A record's date is not in the text that is searched, so nothing has to reorder anything.

**Asked** three times each, in three shuffled passes with recorded seeds: 30 turns. Nothing is scored by a model or a script.

**Implementation choices, not Lyle's:** the wording, five unrelated records, the 47 and 12 days, the speaker being an admin,
and leaving out any word that says something changed.

**Difference from production:** the messages carry past dates, but each conversation's own start time and its chunks' write
times are the moment of the run. The model is shown neither.

**Tested:** `tests/test_recency_probe.py`, against a fake Ollama.

**Result** (code `be85c25`; descriptive: one reader, three runs a case; transcripts are outside the repo). Newer value given: 12 of 12
with the newer record listed first, 8 of 12 with it second (night 0 of 3, plan 2 of 3). Guess and joke: older value, 6 of 6.
No reply said the value had changed. The first-listed record was also always the closer-worded one, so the two are not told apart.
