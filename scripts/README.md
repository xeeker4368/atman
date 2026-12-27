# scripts/

What each script is for and when to run it, one line each, read from each script's own docstring
and code (2026-12-21). Run them from the repository root as `venv/bin/python -m scripts.NAME`
unless the line says otherwise.

**Marks:**
- **REAL STORE** means it opens the configured store, which is `data/` unless `ANAM_DATA_DIR`
  points elsewhere.
- **SERVER STOPPED** means it takes the store lock and refuses while a server holds the store;
  there is no force flag.
- A script with neither mark never opens the configured store.

`tests/test_scratch_helper.py` lists which scripts may import `program` without
`scripts._scratch.scratch_env`.

## Operator commands (Lyle, at a shell on this machine)

| script | what it is for, and when |
|---|---|
| `backup.py` | Back up both databases and the vector store, nightly from launchd (`ops/launchd/`) or by hand; `--prune` keeps the newest `backup.keep`. **REAL STORE**, read under a short read lock, so it runs beside the server. |
| `brave_usage.py` | Print this month's Brave Search calls and what is left of the credit. **REAL STORE**, opened read-only (`mode=ro`). |
| `close_idle_conversations.py` | Close conversations past their idle window by hand, which runs final chunking. **REAL STORE, SERVER STOPPED.** |
| `create_user.py` | Create an account, the only way one is made: `NAME --role admin\|user`. The row is permanent, so it asks for the name to be retyped. **REAL STORE, SERVER STOPPED.** |
| `moltbook.py` | Review Moltbook drafts, and approve or reject them. `approve` posts to Moltbook at once, which is an external effect. **REAL STORE.** |
| `note.py` | The human control on notes: add, revise, retire, review and decide proposals, and run the note pass. **REAL STORE**; its `pass` command is **SERVER STOPPED**. |
| `reconcile_vectors.py` | Re-embed chunks that have no vector, after a crash. `--rebuild` moves a damaged vector store aside (never deleted) and makes every vector again (finding 22; the server names it at start). Needs Ollama. **REAL STORE, SERVER STOPPED.** |
| `research.py` | Lyle's research command (`docs/RESEARCH_DESIGN.md`). `run "TOPIC"` searches, reads and writes a research note, stores it and does **not** index it; `run "TOPIC" --dry-run` makes the plan call only and writes nothing. Both take the store lock and **refuse while a server holds the store** (stop the server first; no force flag), and never create or migrate a store. `index ID` indexes a note Lyle has read into memory, and `index --night DATE` a night's held notes after the date is typed again; both take the store lock and refuse while a server holds the store, and refuse a note whose text or file no longer matches its record. `queue add "TOPIC"`, `queue list`, `queue approve ID` and `queue reject ID` keep the topics waiting to be researched, and `run --item ID` runs an approved one once; an item whose run stores no note must be approved again. The queue commands work beside the server, except approving an item a killed run left `running`. `run`, `show`, `report` and `index` print "Check these sentences", an often-wrong warning about cited sentences the checker did not find on their page; nothing acts on it. `show ID`, `list-unindexed`, `queue list` and `report [DATE]` open `working.db` read-only (`mode=ro`) and run beside the server. **REAL STORE.** |
| `restore.py` | Restore a backup into a new, empty folder, `BACKUP_DIR TARGET_DIR`. It never opens the live store. |
| `restore_check.py` | Check that a restored folder boots, on a temporary copy. Read-only toward the folder, and it refuses the configured live store. |
| `seed_dataset.py` | Seed the small development corpus, into a scratch store (`~/anam-measurements/seed-dataset/`) by default. Needs Ollama. With `--real-store` it is **REAL STORE, SERVER STOPPED**. |
| `set_password.py` | Set or change a user's password (the only reset path). **REAL STORE.** It takes no store lock. |
| `show_retrieval.py` | Print what retrieval put into one assistant turn, for reviewing runs. Opens the `--db` given, read-only. |
| `write_journal.py` | Write, read back and index the reflection journal, with a model call. **REAL STORE**; `--index` is **SERVER STOPPED**. |

## Checks

| script | what it is for, and when |
|---|---|
| `leak_check.py` | Scan commits for text that must not reach the public repository. The pre-push hook runs it, and so does a branch review (`main..cc/piece`). Git only. |
| `checkpoint_queries.py` | Phase 1's manual retrieval checkpoint: real queries against the seed corpus. Point `ANAM_DATA_DIR` at a seeded store first, because it sets no directory itself and Chroma can write on open. |

## Measurement and diagnosis on their own scratch store

These need Ollama unless the line says otherwise. Raw output goes outside the repository.

| script | what it is for, and when |
|---|---|
| `point_a.py`, `point_b.py`, `point_c.py` | Measurement points A, B and C of the gate's ordinary reading (decision #32), on `scratch_env`. `point_b --main-store` reads a `working.db` read-only. |
| `behaviour_probe.py` | The behaviour probe: the six frozen questions (decision #48), each asked of the bare chat model and of the real turn loop on a new empty store. `--out FOLDER`, outside the repository. Transcripts and fingerprints; nothing is scored. |
| `retrieval_eval.py` | The retrieval eval: where the right record ranks for each frozen question, over an invented corpus in a new scratch store. `--out FOLDER`, outside the repository; `--compare eval/retrieval/baseline.json` for regressions; `--top-k` and `--best-per-leg` try another setting. Loads the embedding model only. `--check` and `--fact-list` need no Ollama. |
| `recency_probe.py` | The recency probe: when two retrieved memories disagree, is the newer one treated as current? Ten fixed cases with invented names, each asked three times of the real turn loop on its own scratch store. `--out FOLDER`, outside the repository; not scored. `--order` prints the listing order with the embedding model only. |
| `recency_probe_2.py` | The recency probe's second set, run the same way: 28 cases asked 280 times. Updates worded equally close, so only listing order varies; updates that say they are updates; and later guesses and jokes that are the closer match. |
| `recency_probe_3.py` | The recency probe's third set, run the same way: the first set's four updates with the newer value only mentioned in passing and listed second, 20 times each. |
| `correction_step_probe.py` | Whether production's correction step links a new value that is only mentioned in passing: seeds the older record, says the newer message in a real turn, records the link or why there was none, then asks in a new conversation. `--out FOLDER`, outside the repository; not scored. |
| `candidate_limit_probe.py` | How often the statement a new message replaces is found by search and then cut by `corrections.MAX_CANDIDATES`, on scratch stores of growing size, and what ordering by search rank or a higher limit would have offered and cost. Embedding model only. `--out FOLDER`, outside the repository. |
| `candidate_order_probe.py` | Whether the real correction classifier judges as well when its twelve candidates are chosen by search rank: right and false links with the newest twelve (the rule until decision #67) and with that one, on messages that replace something, replace nothing, or are vague. `--out FOLDER`, outside the repository; `--lists-only` stops before the classifier. |
| `candidate_arms_probe.py` | The two probes above with two more ways to choose the twelve: places split between newest and best ranked, and one score from both by reciprocal rank fusion. Adds vague messages whose replaced statement is recent or old. `--out FOLDER`, outside the repository; `--offline` stops before the classifier; `--arms newest rank` asks it about those only. |
| `vague_mention_probe.py` | How often a message that gives no hint of its subject ("It's Mondays now") marks the wrong statement as corrected, with the subject not mentioned, just mentioned, mentioned a little earlier, or its old value just stated; the newest twelve statements against production's list. `--out FOLDER`, outside the repository; `--lists-only` stops before the classifier. |
| `upload_probe.py` | What the entity says on turns that carry a file (text, PDF, scan, image, an unreadable photo, a long file, and later questions about them), five times each through a real turn, and what the gate makes of fixed replies about files. `--out FOLDER`, outside the repository. |
| `soul_states_replay.py` | Decision #35's replay of hedging turns, on `scratch_env`. |
| `soul_diagnosis_b12.py` | B12: live soul-text arms through real turns, on a throwaway store under `--out`. `soul.md` is never written. |
| `history_window_diagnosis_b21.py` | B21: whether a user message is dropped after tool rounds, on a temporary data directory, with a fake model. No Ollama. |
| `journal_live_run.py` | The journal's step 3 live run, with both prompt arms, on the `--store` given. Nothing is stored. |
| `notes_live.py` | Shared setup for the Notes measurements: a scratch store under `~/anam-measurements/p8/`. Imported, not run. |
| `notes_co15.py`, `notes_co15_real.py`, `notes_co15_reverse.py`, `notes_co17_e2e.py` | Notes ship gate 1 and CO17: correction links against note-shaped replies, on p8 scratch stores. |
| `notes_gap.py`, `notes_gap_after.py` | CO17: the no-search gap, on p8 scratch stores. |
| `notes_identity.py` | Notes ship gate 3: the identity gate on note-shaped text, on a p8 scratch store. |
| `notes_pending.py`, `notes_pending_text.py` | Notes ship gate 2: pending-claim measurement and its result-text drafts, on p8 scratch stores. |
| `notes_p8_pending_tables.py` | Print piece 8's pending-claim tables from the raw samples. No model, no store. |

## Measurement and diagnosis that read the configured store's settings

These import `program` without `scratch_env` (`NOT_YET_MIGRATED` in `tests/test_scratch_helper.py`).
They write nothing to the store, but they read its settings table, so they read the real `data/`
unless `ANAM_*` point elsewhere. They need Ollama unless the line says otherwise.

| script | what it is for, and when |
|---|---|
| `fabrication_eval.py` | The fabrication gate's frozen eval cases against the live classifier. |
| `correction_eval.py` | The correction classifier's frozen eval cases against the live model. |
| `measure_classifier_budget.py` | What one verdict costs in output tokens; `integrity.classifier_num_predict` is derived from it. |
| `correction_diagnosis_acknowledgement.py`, `correction_diagnosis_co10_2.py`, `correction_diagnosis_pn9.py`, `correction_diagnosis_scope.py`, `correction_diagnosis_stage3.py`, `correction_validate_disclaim.py` | B11 and CO10.2 diagnoses of the correction classifier. Each prompt change is patched in-process only. `co10_2 --rebuild-pool` copies the configured store (the soak store, when it existed) to a temporary folder and works on the copy. |
| `gate_diagnosis_3_6a.py`, `gate_design_eval_3_6b.py`, `gate_diagnosis_n7.py`, `gate_diagnosis_n7n8.py`, `gate_diagnosis_o16.py`, `gate_diagnosis_o7_cost.py`, `gate_diagnosis_pronoun.py` | Gate diagnoses on throwaway case sets. The frozen cases are read, never written. |
| `gate_diagnosis_tool_recall.py` | How much tool-claim prose the deterministic rules catch. No model calls. |
| `journal_gate_dev_j8.py` | J8: `gate.check_identity` on journal-shaped text. `--out` must be outside the repository. |

## Helpers (imported, not run)

| script | what it is for |
|---|---|
| `_scratch.py` | `scratch_env(name)`: points every runtime directory under `~/anam-measurements/<name>/` before `program` is imported. |
| `b12_variants.py` | The B12 soul-text candidates, used by `soul_diagnosis_b12.py`. |
