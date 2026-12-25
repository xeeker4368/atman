# Correction step probe: is a new value mentioned in passing linked to the old one? (2026-12-25)

Branch `cc/correction-step-probe` from `cc/recency-probe-3` (`144a6c5`). Lyle's yes. Measures only: no fix, nothing the model reads
is changed, no default changed.

**Why:** the recency probe's third set gave the old value in 34 of 80 answers, but it wrote both records straight into the store, so
production's correction step never ran.

**What was added:** `scripts/correction_step_probe.py`. For each of that set's four cases, on a fresh scratch store: write only the older
record, say the newer message in a real `turn.handle_user_message` (reply, then the correction calls), end and index that
conversation, then ask the question in a new one. It records the older record's rank on that turn, each correction call as
offered and as answered, and every link with the message it points at. A record that was not retrieved is told apart from a step that declined.

**Expected, fixed with the cases before any run and pinned by fingerprint:** the person's new message linked as `replaced` to the older
record's first message, and the newer value given when asked.

**How many:** 4 cases, 10 each, in ten shuffled passes, none twice running. Two turns a run: estimated at 30 to 40 minutes.

**Implementation choices, not Lyle's:** the same five unrelated records stay in the store, as in the third set; the note pass is not run.

**Differences from the third set:** the newer message is said now, not 12 days ago (a real turn's clock cannot be set), and only its
first message is said, with the model's own reply. With six records and seven places, search returns them all.

**Tested:** `tests/test_correction_step_probe.py`, against a fake Ollama. `recency_probe.py`'s `main` and `build_store` take a few options for
it; the three earlier sets and their fingerprints are unchanged.

**Result** (code `fafeac9`; descriptive: one reader; the classifier runs at temperature 0, so this is four cases, not forty): linked to the right
message 40 of 40; the newer value given 40 of 40. In a 69-chunk store (embedding model only) the older record was still found, but in one case
of four its statement was 18th, past the 12 the step is offered.
