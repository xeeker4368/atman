# ROADMAP.md

The checkbox view of the build: one list per phase, then what is parked. `NOW.md` holds the
current state and the active task, and `BUILD_PLAN.md` holds the task tables and each phase's
"Status:" line. This file only ticks boxes against them.

How to read it:
- **Checked lines** cite the commit, test or changelog entry that shows the item is built.
- **Unchecked lines** say how they were found open: a test that asserts the absence, a search of
  `program/`, or a record that names the item as open. A line that could not be confirmed open is
  marked **(unverified)**.
- **Verified** against `main` at `0a68db9` on 2026-11-29.

## Phase 0: Scaffolding

- [x] Server, health endpoint, `start.sh`, three config layers (first commit `e46ae7a`;
  `changelog/2026-08-29-phase-0-scaffolding.md`)

## Phase 1: Core substrate

- [x] Schema, Ollama client, chunking, vector store, hybrid retrieval, history windowing, idle
  close, settings, multi-user roles, `soul.md` and prompt assembly, backup CLI
  (`changelog/2026-08-31-task-1-1-database-schema.md` to `changelog/2026-09-01-backup-cli.md`)
- [ ] **Owed:** the Restore CLI (atomic, verified), Tier 3. Not built: `program/ops/backup.py`
  says "Restore is not here and is not stubbed".
- [ ] **Owed:** the loopback check, moved to Phase 9. No admin route exists to mount it on
  (`program/api/routes/` has auth, chat, conversations, health, ui and upload).

## Phase 2: Tools

- [x] Registry, agent loop, chat authentication, `memory_search`, `web_search`, `web_fetch`,
  file ingestion, the governance blocklist (`changelog/2026-09-01-task-2-1-tool-registry.md`,
  the `2026-09-08-task-2-*` entries, `changelog/2026-09-15-governance-blocklist.md`)
- [ ] **Owed:** the `db.py` write-contention task, partly done.
  - Done: a retry on every writer (`tests/test_db_contention.py::test_every_write_in_db_carries_the_retry`).
  - The rest (unverified).

## Phase 3: Memory integrity

- [x] Fabrication gate at stage 1, flag-only (`changelog/2026-09-15-fabrication-gate.md`;
  decision #23)
- [x] Correction classifier, supersedes links, and retrieval that respects them
  (`changelog/2026-09-18-task-3-3-corrections-implementation.md`,
  `changelog/2026-09-19-task-3-5-retrieval-respects-supersedes.md`)
- [x] Both frozen eval case sets (`changelog/2026-09-15-fabrication-gate-eval-harness.md`,
  `changelog/2026-09-18-task-3-4-correction-eval-harness.md`)
- [ ] **Open:** CO10.2, a false link after a "nothing found" claim (`docs/BACKLOG.md`, "Notes must
  be tested against CO10.2").
- [ ] **Open:** PN9. `corrections.person_corrects_entity` stays `false` in
  `config/defaults.toml` (`docs/BACKLOG.md`, "`PN9`").

## Phase 4: Media and creative

- [x] Image generation, creative writing, the refusal clause, writing with nobody present
  (`changelog/2026-09-21-a2-image-generate-tool.md`, `changelog/2026-09-21-b4-creative-write-tool.md`,
  `changelog/2026-09-21-soul-creative-work-refusal-clause.md`, `tests/test_no_person_present.py`)

## Phase 5: Research and reflection (in progress)

Built:
- [x] Reflection journal (`ec4750d`, `2726531`, `2cde154`)
- [x] Read-only Moltbook tools, off by default (`6bb50be`, `49ded08`)
- [x] Notes v1, pieces 1 to 8:
  - pieces 1 to 4: `043c829`, `9e461d3`, `38e360f`, `b78e0e6`;
  - pieces 5 to 8: `c20f2f4`, `04e2639`, `006c5d6`, `d0cb358`.
- [x] The CO17 exclusion (`7bf2ba7`)
- [x] Notes v2: the pass at close, the listing in every conversation, migration 11 (`054ae7c`;
  `changelog/2026-10-23-notes-v2.md`). Also:
  - the quote check (`ad94723`);
  - passes v2.1 to v2.3 (`3e81e91`, `6bf7433`, `5196d41`);
  - the listing's approval sentence (`09c498f`);
  - `scripts.note review` with the revise sentence diff (`0a68db9`,
    `tests/test_note_admin.py::test_a_revise_that_drops_a_sentence_shows_it_as_removed`).
- [x] Web search: SearXNG is the primary and Brave the fallback, decision #39 (`df7c1a0`;
  `tests/test_brave.py`)
- [x] Ollama timing capture per call, and `ollama.chat_keep_alive` (`89f092c`;
  `tests/test_call_timing.py`)
- [x] Corrections after the response, decision #40 (`f6fc9e0`, `0db0df1`, `a377fd0`;
  `tests/test_correction_jobs.py`)
- [x] `retrieval.top_k` 5, provisional, after the top_k5 run (`41d4800`;
  `changelog/2026-12-01-retrieval-top-k-5.md`;
  `tests/test_config.py::test_retrieval_top_k_states_one_default_in_all_three_places`)

Open:
- [ ] Notes on or off by default. `notes.enabled = false` in `config/defaults.toml`; the decision is
  open in `NOW.md`, "Next, not yet ordered".
- [ ] The retrieval decision: `top_k` is 5, provisional (checked above); the relevance floor is still
  uncalibrated (`docs/BACKLOG.md`, "Retrieval floor calibration").
- [ ] Run 7. Open in `NOW.md`, "Next, not yet ordered", which also names one item of its report (the
  `supersedes` count against 10).
- [ ] The header piece, including the stale "word for word" comment above `PASS_INSTRUCTION`
  (`program/tools/note_texts.py:50`; `changelog/2026-11-24-note-pass-v2-4-measured.md`, open
  follow-ups).
- [ ] `/kit/end` waits for pending corrections. The play kit has had the wait since 2026-12-02, a kit
  change outside the repo. Not ticked: there is no commit, test or changelog entry in the repo to cite.
- [ ] Test-suite isolation: 16 tests fail when `ANAM_*` is set (`docs/BACKLOG.md`, test-suite
  isolation item).
- [ ] Misreporting its own past actions, under decision #23's stage 2 (`docs/BACKLOG.md`, "A
  plain-language action claim with no tool call is not flagged").
- [ ] Bounded research execution, the self-flag tool, the mining job. There is no research code
  in `program/`, and `tests/test_db.py::test_later_phase_tables_are_absent` asserts there is no
  `research_candidates` table.
- [ ] Propose-vs-execute authorization and the `allow_*` flags. No `allow_*` key exists in
  `config/defaults.toml` or `program/settings/permissions.py`.
- [ ] Source trace collection, and the ingestion blocklist for trace files (no code in `program/`).
- [ ] The phase gate. It needs a real research task, and none can run without research execution.

## Phase 6: Scheduling (not started)

- [ ] The scheduler core: background model work never overlaps a turn, and turns take priority.
  `tests/test_no_person_present.py::test_b5_did_not_build_a_session_mode` asserts there is no
  session mode.
- [ ] launchd automation for the scheduler (no plist or launchd code in the repo)
- [ ] Confirm the `allow_*` flags gate exactly the unattended path (no `allow_*` flag exists)

## Phase 7: Eval and observability (not started)

`eval/` holds only `fabrication_gate` and `corrections`, so these four are open:

- [ ] Retrieval eval harness
- [ ] Behavioural probe harness
- [ ] Raw-gemma control arm
- [ ] Backend test-suite coverage pass (unverified)

## Phase 8: Moltbook (not started)

- [ ] Rotate the Moltbook API key first (`NOW.md` go-live checklist, Lyle 2026-10-04)
- [ ] Posting behind the enabled and approval-required toggle, decision #12.
  `tests/test_moltbook.py::test_the_module_never_reads_the_key` shows no posting path reads a key.
- [ ] Rate limit, a hard ceiling of posts per day (no code)
- [ ] A frozen gate case of NP3's shape, if posting is the first approval-gated tool
  (`BUILD_PLAN.md` Phase 8 obligation)

## Phase 9: Frontend and UI (in progress)

- [x] Chat page, first version (`8b0f45b`; `tests/test_web_ui.py`). **Still rough**, and what is
  rough is not yet itemised.
- [ ] Admin settings panel plus the loopback gate (no admin route)
- [ ] Save button, and the check/verify button framework (no admin route)
- [ ] Moltbook capability toggles (no admin route)
- [ ] Mobile pass. `app.css` has a `max-width: 700px` rule; the device test the phase gate asks
  for has not been done (unverified).
- [ ] Notes review UI. None exists: no notes route, and the page's JS and HTML never mention
  notes. Review is `scripts.note` only.
- [ ] Streaming replies. `ollama.chat_stream` exists and nothing calls it.
- [ ] LAN access with HTTPS (no TLS code in `program/`)

## Phase 10: Go-live readiness (not started)

- [ ] Go-live reset command. `tests/test_seed.py::test_there_is_no_wipe_or_reset_surface` asserts
  there is none.
- [ ] Full database wipe, decision #16
- [ ] `soul.md` and `operational.md` final wording pass
- [ ] Final model temperature
- [ ] Final launch config
- [ ] All eval and probe harnesses against the final pre-wipe build
- [ ] Scripted soak test, then a human-driven soak
- [ ] B22: `archive.db` has no triggers (`docs/BACKLOG.md`, "B22")
- [ ] A tested restore (the Restore CLI is not built)
- [ ] Moltbook key rotation (the same item as Phase 8's first line)
- [x] Docker memory cap for SearXNG, done 2026-10-16 (recorded in `NOW.md` by `aa4fa1c`; confirmed
  by Lyle with `docker inspect`)

## Parked until the current phase is done

None of these is built.
- **Without code:** none of them has code in `program/`.
- **With a backlog line:** the ones with a `docs/BACKLOG.md` line say so.
- **Lyle's list only:** the rest are from Lyle's list and have no other record in the repo.

- [ ] Image input: the entity sees an image attached to a turn (`docs/BACKLOG.md`)
- [ ] Voice (`docs/BACKLOG.md`)
- [ ] Camera (Lyle's list)
- [ ] Avatar (`docs/BACKLOG.md`)
- [ ] Phone as first body (`docs/BACKLOG.md`)
- [ ] Pi 4 endpoint (`docs/BACKLOG.md`)
- [ ] Physical body (`docs/BACKLOG.md`)
- [ ] Self-modification: first decide which kind (decisions #14 and #15; `PROJECT.md`)
- [ ] iMessage (decision #13)
- [ ] Hardware purchase, undecided (Lyle's list)
- [ ] Muse Glimmer comparison arm (`docs/BACKLOG.md`; earlier comparison
  `changelog/2026-08-31-eval-muse-glimmer-vs-gemma4.md`)
- [ ] The situation block's clock line breaks prompt prefix reuse (`docs/BACKLOG.md`)
- [ ] The prompt-cache update cost growing across runs (Lyle's list; the measurement is outside
  the repo)
- [ ] Prove-need items: Working Theories, Interpretation Trace Runtime, Temporal Runtime Headers,
  Web Source Runtime, the orchestrator agent (`PROJECT.md`)
- [ ] Public internet exposure (`PROJECT.md`: LAN-only for this build)
