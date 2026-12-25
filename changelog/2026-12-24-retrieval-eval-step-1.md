# Retrieval eval, steps 1 and 2: the harness, its corpus and its questions (2026-12-24)

Branch `cc/retrieval-eval` from `7355edd`. Phase 7, Tier 3 (a frozen case set and its harness). No new model-facing text.
The run and its baseline are step 3 (`changelog/2026-12-25-retrieval-eval-baseline.md`).

**What was added**
- `scripts/retrieval_eval.py`: writes a corpus into a new scratch store through the real pipeline, asks each question of
  `retrieval.search()`, and reports the rank of the record that answers it, by kind, with both legs' ranks. It loads the
  embedding model only. Exit 1 means a regression against a baseline and nothing else; 2 is any refusal or failure.
- `eval/retrieval/corpus.toml`: 38 invented conversations between two invented people, about 94,000 characters, 63 chunks.
- `eval/retrieval/facts.toml`: 31 facts it answers, each placed by quotation, and 6 topics it does not.
- `eval/retrieval/cases.toml` (step 2): 24 questions, written by the planning side from the fact list alone and added word
  for word. None was refused. The planning side reworded `RT16` before any run, to name which cat it means. The whole
  set is pinned by fingerprint (`03124033…`).
- `program/ops/seed.py`: `seed()` takes optional `conversations` and `users`. Its own corpus is still the default.

**Rules built in** (implementation choices, not Lyle's)
- A record's rank counts every chunk tied with it as ahead of it. RRF ties are common and `search()` orders them by a
  random id, so one corpus stored twice can come back in two orders. The store is built twice and must agree.
- A run where one search leg did not run is refused.
- It takes the store lock on its own scratch stores, as `tests/test_store_lock.py` asks of every script that writes vectors.
- The questions' writer sees only `--fact-list`. A paraphrase that shares a content word with its evidence is refused.

**What it cannot do:** say whether a record is used well, or set a relevance floor (the text is invented).
**What it settles about `retrieval.top_k`** (Lyle's rule, 2026-12-25, set before any run): if 3 or more of the 20
answerable cases rank 6 to 10 (worst-case rank), raising it goes to Lyle as a question; otherwise 5 stays.

**Tested:** `tests/test_retrieval_eval.py`, with a stub embedder; the command itself in a subprocess.

**Docs:** the behaviour probe is marked merged (`7355edd`) in `NOW.md`, `ROADMAP.md` and `BUILD_PLAN.md`.
