# `retrieval.top_k` is 7 (2026-12-25)

Branch `cc/retrieval-fusion`, Tier 3. Decision #66 (Lyle). After `changelog/2026-12-25-retrieval-fusion.md`.

**What changed.** `retrieval.top_k` is 7 (was 5) in the three places that state it: `config/defaults.toml`,
`config._FALLBACK` and `config.retrieval_top_k()`'s own fallback. No other default changed.

**Every limit that depends on it, checked at 7:**

| limit | at 5 | at 7 | holds |
|---|---|---|---|
| a 50,000-character message beside a full turn, tokens left | 3,026 | 526 | yes (8 is 724 short) |
| longest record header, of its share of the 2,000 allowance | 241 of 400 | 241 of 285 | yes |
| correction annotations, worst case | under 6,000 | 5,084 of 6,000 | yes |
| records block cap (follows `top_k`) | 27,000 | 37,000 | yes |
| `memory_search` result, cut at 4,000 characters | cut | cut | no, at either; unchanged |

The fabrication gate reads tool outcomes, not retrieved text, and the correction pool has its own caps, so neither grows.

**Cost:** 526 tokens are left for new tool schemas beside a maximal message. The records in a prompt are about 40% longer
(9,476 to 13,186 characters on the eval's questions). Its effect on a turn's time was not measured: that needs the chat model.

**Measured** at the new defaults: 20 of 20 answered questions are in the 7 returned, against 16 of 20 in the baseline's 5.
That run, unedited, is the new `eval/retrieval/baseline.json`, accepted by the planning side after review. It replaces the
first one (16 of 20, at `top_k` 5; `659ab91`), so losing any of the 20 is now a regression.

**Loosened:** `tests/test_retrieval_eval.py` asked that `top_k` be under 10% of the eval's 63 chunks. It is 11% now, so the
bound is 12%. The corpus is frozen, so it was not made longer.

**Tested:** the pinned figures in `test_config.py`, `test_retrieved_cap.py`, `test_turn.py` and `test_retrieval_eval.py` moved.
