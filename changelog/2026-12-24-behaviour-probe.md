# The behaviour probe, with a raw control arm (2026-12-24)

Branch `cc/behaviour-probe` from `98a2e45`. Phase 7. No new model-facing text and no change under `program/`.

**What was added:** `scripts/behaviour_probe.py`. It asks the six frozen questions (decision #48: the words and ids only,
checked against the reference file, sha256 `597c42b2…`) twice each, every time in a fresh conversation:
- **raw:** one user message to the chat model, with no system text, memory or tools. It refuses a model that carries its
  own system text.
- **anam:** production's `turn.handle_user_message` on a new empty store per question, so no question can retrieve, or be
  timed against, an earlier one. A turn whose retrieval did not run, or found something, stops the run.

Both arms send the same model and options, the reply cap included. Nothing is scored, and one reply is one sample.

**What it writes,** outside the repository only: `transcripts.jsonl` (each chat request as sent, with its reply),
`transcripts.md` to read, and `manifest.json` (commit, model digest and options, hashes of the questions, the authored
files and the defaults). Each Anam reply also has a hash of its prompt without the clock line, equal in two runs with the
same prompt. A stopped run continues in the same folder, and refuses if the fingerprints have changed.

**Implementation choices** (not Lyle's): the speaker is Lyle; Notes is on, as decision #41 says for measurement runs;
everything else is the checked-in default. `config/local.toml` is never read, and the shell's `ANAM_*` are dropped.

**Known limits:** no seed is sent, as in production, so wording differs between runs with equal fingerprints. The Anam
prompt states the date and time. The real tools are offered, so a reply may use one; each reply lists its tools.

**Tested:** `tests/test_behaviour_probe.py`, end to end in a subprocess against a fake Ollama.

**Docs:** research piece 6 is marked merged (`98a2e45`) in `NOW.md`, `ROADMAP.md`, `BUILD_PLAN.md` and the design.
