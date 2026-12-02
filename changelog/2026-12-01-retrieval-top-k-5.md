# 2026-12-01: retrieval-top-k-5 (Tier 2)

**What changed.** `retrieval.top_k` defaults to **5** (was 10), PROVISIONAL (Lyle, 2026-12-01), in all three
places that state it: `config/defaults.toml`, `config._FALLBACK` and `config.retrieval_top_k()`'s own fallback.
- **Why:** in the top_k5 run (PLAYBOOK v3, descriptive, one reader) the retrieved block was 45% smaller than
  run 4's (mean 8,302 characters against 14,965), and no recall failure was attributable to top_k. One run,
  on a 33-chunk store.
- **Revisit:** when Phase 7's retrieval eval harness exists, or when the store is large enough that 5 is a
  small fraction of it.

**The prompt-size chain** (`defaults.toml` `[chat]`, re-derived from live config). The records cap is now
27,000 characters (52,000 at top_k 10). Beside a 50,000-character message the headroom is **6,335 tokens**
at top_k 5 and **85** at top_k 10 on current code. `chat.max_message_chars` is unchanged. The comment's
speaker term (224), schema term (1,539, 11 tools) and headroom (166) predated Notes v2 and are corrected
(525, 1,319 for 10 tools, 85 at top_k 10).

**Tests.**
- `test_retrieved_cap.py`: the pinned cap is 27,000. Its two oversized-input tests (the overflow bound,
  continuation rank order) and the two window tests in `test_history_window_b21.py` (pieces before hits,
  hits from the lowest rank) set top_k 10 in the test: they test the cap and the window's order of cuts on
  a deliberately oversized input, and at top_k 5 that input no longer overflows. Inputs unchanged.
  Mutation-checked: disabling the cap fails all four, cutting hits before pieces and not counting dropped
  hits are each caught. Dropping hits from the top rank is **not** caught (records are renumbered from 1;
  not new, the assertions are unchanged). The stale "ten ranked hits" comments are fixed.
- `test_turn.py`: the headroom bound is re-pinned to 0..6,335, so raising top_k or the listing cap moves it
  on purpose. `docs/NOTES_V2_DESIGN.md`'s 166 and 96 are as of top_k 10 and are left.
- New: `test_config.py::test_retrieval_top_k_states_one_default_in_all_three_places`, mutation-checked (each
  place set to 10 fails it).

**Open: the corrections coupling.** `corrections.candidates()` takes every message in the turn's retrieved
chunks (`retrieval_top_k()` hits, no cap of its own on that portion) plus the open group, then keeps 12
per role. top_k 5 shrinks that pool, and a missed link is silent. The frozen correction eval feeds fixed
candidates from `eval/corrections/cases.toml`, so it cannot see this change. Descriptive so far: 10
supersedes rows in the top_k5 run, 10 in run 4. `docs/BACKLOG.md` carries it.
