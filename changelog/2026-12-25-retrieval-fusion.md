# Retrieval: each leg's best hit keeps a place (2026-12-25)

Branch `cc/retrieval-fusion` from `659ab91`, Tier 3. Decision #66 (Lyle). No model-facing text.

**What changed.** `retrieval.select()` gives the best `retrieval.best_per_leg` hits of each search leg a place among the
`top_k`; the best fused scores fill the rest. New setting, default 1, 0 is off. Scores and order are as before: a hit kept
this way comes where its fused score puts it, usually last. One leg alone is weaker evidence than two agreeing, and a turn
short of room drops records from the end. The best fused hit is never pushed out.

**Measured** with the frozen eval (`nomic-embed-text`, questions and corpus unchanged). Answered questions, of 20:

| best per leg | at `top_k` 5 | at `top_k` 7 | hits kept by place alone, at 7 | mean characters at 5 / 7 |
|---|---|---|---|---|
| 0 | 16 (the baseline, reproduced) | 19 | 0 | 9,476 / 13,335 |
| 1 | 19 | 20 | 9, in 8 of 24 questions | 9,224 / 13,186 |
| 2 | 20 | 20 | 23, in 16 of 24 questions | 9,026 / 12,706 |

- Nothing in the baseline's top 5 left the results at 5 or 7. At a `top_k` of 3, which nothing uses, two did.
- At 7 the fix adds one question (`RT09`); most of its gain at 5 is also had by going to 7 without it.
- **The fix was written for the misses this eval showed,** so its gain here is not independent evidence.

**The harness** ranked from one full list, which no longer tells who is returned at a size. It now asks `select()` at each
size, and refuses if that is not what an ordinary search returns. It also reports 7, and takes `--top-k` and `--best-per-leg`.

**Not fixed, found on the way:** `agent.max_tool_result_chars` (4,000) cuts a `memory_search` result after about 3 records, so
a hit at the end reaches the model only through the records in each turn's prompt.

**Tested:** `tests/test_retrieval.py`, `tests/test_config.py`, `tests/test_retrieval_eval.py`. **Docs:** the eval is marked merged.
