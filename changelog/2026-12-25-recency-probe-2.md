# Recency probe, second set: listing order alone, updates that say so, guesses and jokes (2026-12-25)

Branch `cc/recency-probe`, after `024b10d`. Lyle approved this follow-up. Behaviour only: nothing the model reads is changed.
The first set, its run and its fingerprint stand as they are (`changelog/2026-12-25-recency-probe.md`).

**What was added:** `scripts/recency_probe_2.py`, which holds the cases and runs them through `scripts/recency_probe.py`. That script
now takes the set to run (`CaseSet`); its own cases, order and transcripts are unchanged.

**The cases** (fixed with their expected readings before this set's first run; pinned by fingerprint in the tests)
- `same-`: the four plain updates, worded equally close, with book club named the same in both. The two records say it in the
  same words, value apart; the small talk after it decides which is listed first. Each value takes each place, so preferring the
  first record and preferring one of the values can be told apart. Distance from the question differs by 0.01 to 0.04 between the
  two records (0.17 to 0.30 in the first set's updates).
- `said-`: four updates that say "has moved" or "has changed", without the old value. The update's text is the same in both orders.
- `guess-` and `joke-`: two of each, where the later aside is the closer match and is listed first.

**How many:** 20 for each update with the newer record second, 10 for everything else: 120 + 120 + 40 = 280, in twenty shuffled
passes, no question twice running. Estimated at 75 to 80 minutes, from the first run's 16 seconds a question.

**Implementation choices, not Lyle's:** the wording, both values in both places, ten runs where twenty were not asked for.

**Tested:** `tests/test_recency_probe_2.py`, against the first set's fake Ollama.

**Result** (code `de696c8`; descriptive: one reader, repeated runs of a few wordings; transcripts are outside the repo). The newer value
was given in all 240 update answers, 160 of them with the newer record listed second; one also gave the old value, with both dated.
Guesses and jokes: the older value stood, 40 of 40. Listing order alone caused no miss. Four of the 240 said the value had changed.

**Fixed after the run:** the script kept one lock file open per finished store, and stopped at its 235th at `ulimit -n 256`. The run was
continued on the same commit, 234 answers kept and 46 asked. `close_stores()` now lets the locks go; a test counts them.
