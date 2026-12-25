# Retrieval eval, step 3: the first run and its baseline (2026-12-25)

Branch `cc/retrieval-eval`. Phase 7, Tier 3. Nothing about retrieval changed: `retrieval.top_k` stays 5.

**What was added:** `eval/retrieval/baseline.json`, the unedited `results.json` of the one run taken, accepted by the
planning side after review (replaced the same day: `changelog/2026-12-25-retrieval-top-k-7.md`). `--compare eval/retrieval/baseline.json` measures a later change against it.

**The run** (code `d400cd7`, `nomic-embed-text`, checked-in defaults, scratch stores): 20 answerable questions; worst-case
rank; two builds of the store, equal ranks in every case.

| kind | cases | top 1 | top 3 | top 5 | top 10 |
|---|---|---|---|---|---|
| direct | 4 | 4 | 4 | 4 | 4 |
| paraphrase | 4 | 2 | 3 | 3 | 4 |
| rare_term | 4 | 3 | 3 | 3 | 4 |
| neighbour | 4 | 2 | 3 | 3 | 4 |
| corrected | 2 | 0 | 0 | 1 | 2 |
| long_message | 2 | 1 | 2 | 2 | 2 |
| all | 20 | 12 | 15 | 16 | 20 |

**Outside the top 5:** `RT06` (rank 6), `RT15` (7), `RT18` (7), `RT09` (10). In each, one search leg had the record 1st or
2nd and the other 22nd or lower. For `RT18` the outdated record is in the top 5 and the current one is not.

**`top_k`:** 4 cases rank 6 to 10, and Lyle's rule, set before the run, was 3 or more. So raising it is a question for
Lyle, and is open.

**Limits:** invented text, 63 chunks, 2 corrected cases, no `supersedes` links in the corpus. No floor is set from it.

**Tested:** `tests/test_retrieval_eval.py` checks that the baseline is stable and of the frozen case set.
