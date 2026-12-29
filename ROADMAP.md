# ROADMAP.md

The checkbox view of the build, in this order: what is open before go-live, what is open after it, what is
not yet placed, the known limitations Lyle accepts, what is parked, what is done, and the review findings. `NOW.md` holds the
current state and the active task, and `BUILD_PLAN.md` holds the task tables and each phase's
"Status:" line. This file only ticks boxes against them.

How to read it:
- **Checked lines** cite the commit, test or changelog entry that shows the item is built.
- **Unchecked lines** say how they were found open: a test that asserts the absence, a search of
  `program/`, or a record that names the item as open. A line that could not be confirmed open is
  marked **(unverified)**.
- **Verified** against main `ca40070` on 2026-12-26: every cited commit is on main and every cited test
  exists (by script), and each open line was read against the code or the record it names. What could not
  be checked says so. On the same day the 43 ticked items were exercised on scratch stores (`4872f7e`; the
  report is outside the repo): 34 work, 6 are built but off and work when switched on, and 3 could not be
  fully checked (image generation, Lyle's own restore, and run 7, which is a record). The lines changed
  on 2026-12-27 were read against main `b994038`; the rest were not read again. Earlier checks: `bf9ce07` on 2026-12-21, `a53ca04` on 2026-12-18, `2b30710` on 2026-12-08.
- **Reported by Lyle, 2026-12-18** marks a fact only Lyle can see (his machine, his Moltbook
  account). It is recorded, not verified, and such a line stays unchecked.
- **[before go-live]** and **[after go-live]** mark Lyle's split of the open work (2026-12-15; uploads
  are decision #47). An open line with neither does not fit that split and is undecided.
- **Nothing from `reference/old-anam/` is ported.** It is reference only (`AGENTS.md`, "The reference
  folder"); where it has a working version of an open item, that item is still open here.

## At a glance

Counted 2026-12-28, on main `7373679`.

| | lines |
|---|---|
| Done (checked, each cited) | 48 |
| Open before go-live | 16 |
| Open after go-live | 18 |
| Open, before/after not decided, waiting on Lyle, or (unverified) | 9 |
| Reported done by Lyle, not verifiable here | 3 |
| Deferred by Lyle (none as a line of its own; U2b sits inside the uploads line) | 0 |
| Parked until the current phase is done | 18 |

Counted by a script over this file: every line that starts `- [ ]` or `- [x]` at column 0, sub-bullets
not counted, sorted by its marker (checked; **[before go-live]**; **[after go-live]**; "Reported by
Lyle"; "Deferred"; the Parked section; anything else). The same rule gives the 2026-12-21 table
(37, 17, 20, 9, 3, 1, 18) on that version of the file. From then to 2026-12-26:
- **Ticked, four that were open before go-live:** `top_k`, the behaviour probe, the retrieval eval, and
  research pieces 1 to 6.
- **New and done, two:** decision #67, and the recency and correction probes.
- **New and open before go-live, one:** creating both accounts, from `NOW.md`'s go-live checklist.
- **New and undecided, four:** three found by measurement on 2026-12-25 and 26, and asking for research in
  chat, split from the research line when it was ticked.
- **Moved, one:** the UI redesign, from deferred to open before go-live (Lyle, 2026-12-26).
- **New and open before go-live, one more:** the independent review of the finished build (Lyle, 2026-12-26).

On 2026-12-27, after twelve merges and Lyle's answers of that day (decision #68):
- **Ticked, four:** the `db.py` write-contention task and B22 (both were open before go-live); the cut `memory_search` result and
  the classifier's reply in the log (both were undecided).
- **Moved out of the counts, two:** misreporting its own past actions (it was open before go-live) and the vague message (it was
  undecided) are accepted known limitations, with no box.
- **Moved out of the counts, one more, later that day (decision #69):** replies that open with the speaker's label (it was undecided).

On 2026-12-28 (decision #70): **moved from after to before go-live, two:** Notes on or off, now the step that switches Notes on, and the Notes page.
**New and open before go-live, one:** making notes while the server runs, with the new kind. Later that day it was merged and ticked (decisions
#71 and #72). **New and open before go-live, one more:** the approved sentence about the gap (decision #73).

**Phases:** 0 to 4 are built, with the open items below. 5 (research and reflection), 7 (eval and observability),
8 (Moltbook) and 9 (frontend and UI) are in progress. 6 (scheduling) and 10 (go-live readiness) are not started.

The uploads line is one open line.

Review findings, from the table at the end (counted per finding, one status each, not per checkbox): 22
fixed (11, 12, 13, 14, 16, 19 and 22 on 2026-12-27), 1 held for Lyle (6), 1 open (18), 1 partly fixed (20), 1 closed by
Lyle (21), 1 a description and not a defect (17). 22 + 1 + 1 + 1 + 1 + 1 = 27.

**Order before go-live** (Lyle, 2026-12-26): the UI redesign is built **last**, because he has to be here to
test it. It includes the mobile pass, the upload file picker (U3) and a Notes page (decision #70). The human soak and the final evals
follow it, on the finished build, and so does an independent review by a fresh CC session.

**Next item:** no other order is set. The items waiting on Lyle are listed in "Not yet placed", in "Review findings" at the end, and in
`docs/BACKLOG.md`.

## Before go-live

Go-live starts with fresh databases, and no reset or wipe tooling is built (decision #46, Lyle
2026-12-08). `tests/test_seed.py::test_there_is_no_wipe_or_reset_surface` asserts there is none.

### Phase 7: Eval and observability

- [ ] **[before go-live]** Raw-gemma control arm, with its day-zero baseline captured. The arm is merged
  (`7355edd`) and was run once on scratch stores on 2026-12-24; the day-zero baseline is open.

### Phase 8: Moltbook

- [ ] **[before go-live]** `posts_per_day` back to 1 and `approval_required` staying `true` until
  Lyle decides. The shipped defaults are 1 and `true` (`config/defaults.toml`, read 2026-12-26);
  his `config/local.toml` is not read, so whether it overrides them is **(unverified)**.

### Uploads (decision #47)

- [ ] **[before go-live]** Uploads of images, PDF and text files, which the entity may refer to in later
  conversations (decision #47, Lyle 2026-12-15).
  - **Built, U1** (backend): a PNG or JPEG is described once at upload and indexed as the model's
    description (`ac86fa1`), and a retrieved upload's header names the uploader and the file
    (`35f9324`); U1 ends at `b7156bb`.
  - **Built, U2** (chat wiring): a message carries one attachment, linked in `message_attachments`
    (migration 12), and that turn sends the file's records or the image and says the file was
    uploaded (`daa3f36`; `changelog/2026-12-16-uploads-u2.md`).
  - **Done, the gate re-measure and the replay of upload turns** (`ca09eb2`, `995cb7c`;
    `changelog/2026-12-26-upload-probe.md`; descriptive, one reader). The 68 frozen gate cases have not moved. Of
    12 upload turns, five times each, 11 read as expected; the twelfth names a photo that never came, and an
    earlier picture is described instead (`docs/BACKLOG.md`).
  - **Open:**
    - U3, the frontend: the chat page has no file picker. Part of the UI redesign, before go-live and built
      last (Lyle, 2026-12-26; deferred until then).
    - U2b, a tool for the entity to look at an image again. **Deferred (Lyle, 2026-12-18).**
    - Archive protection, B22: messages are guarded in both databases (`a2036f9`, `eb00f47`), but an upload puts
      nothing in the archive: its row, description and attachment link are only in `working.db`, in tables with no
      such guard.
    - Phone checks: HEIC photos (only PNG and JPEG are described, `program/artifacts/images.py`
      `ACCEPTED`) and the 10 MB limit (`ingestion.max_upload_bytes`). Asked about a HEIC photo, the entity said it
      could not read it, 5 of 5, but the file is recorded as `video/mp4` (`docs/BACKLOG.md`).
  - Uploads must work from the phone and from the desktop web UI.
  - The UI must show `extraction_note`: an undecodable or over-cap PNG or JPEG now returns 200 as
    `metadata_only`.
  - The image record header does not name the model, although decision #47 asks for it; the name is
    only in `extraction_note`.
  - Duplicate uploads are detected per uploader, so the same image from the other user is described
    again.
  - The same file can appear twice in one turn: as its attached records and again through ordinary
    retrieval, which is not filtered against them. Measured: up to 4 pieces, 9,125 characters, and no reply was
    confused by it.
  - There is no correction path for an image description: corrections find a chunk's candidates
    through its messages (`program/memory/db.py::get_messages_in_chunks`, joined on the chunk's
    first and last message ids), and an artifact chunk has none.
  - The record header allowance does not hold at `top_k` 10; recorded on the retrieval decision's
    `top_k` line ("Done", Phase 5).

### Phase 10: Go-live readiness

- [ ] **[before go-live]** Create both accounts on the fresh store with `scripts.create_user`, built (`6cb0770`); running
  it is Lyle's (`NOW.md`, "Go-live checklist")
- [ ] **[before go-live]** Put in the approved sentence about the gap (Lyle, 2026-12-28, decision #73), with the wording pass below and before Notes is
  switched on, and re-measure the gate. Open: `program/engine/situation.py` still has the old one.
- [ ] **[before go-live]** Switch Notes on in Lyle's `config/local.toml`, with approval required (Lyle, 2026-12-28, decision #70). `notes.enabled = false`
  stays the default in `config/defaults.toml`. `cc/notes-default` stays unmerged.
- [ ] **[before go-live]** `soul.md` and `operational.md` final wording pass
- [ ] **[before go-live]** Final model temperature
- [ ] **[before go-live]** Final launch config
- [ ] **[before go-live]** An off-drive copy of the backups (a go-live task; no repo record or code).

### The UI redesign, built last

- [ ] **[before go-live]** The UI redesign, with the styling pass, one item: make the page look less blocky and
  less like a developer tool (Lyle, 2026-12-15; nothing styled since `8b0f45b`). **Built last of the work
  before go-live** (Lyle, 2026-12-26; he deferred it on 2026-12-18): he has to be here to test it. The mobile
  pass below and the upload file picker (U3, "Uploads") are part of it, and so is **a line under each reply saying
  which tools ran for it, or that none did** (decision #68). Code builds the line and people read it, not the model;
  Lyle still picks its words.
- [ ] **[before go-live]** Mobile pass, part of the UI redesign above (Lyle, 2026-12-26). `app.css` has a `max-width: 700px` rule; the device test the phase gate asks
  for has not been done (unverified).
- [ ] **[before go-live]** A Notes page to approve and edit notes, part of the UI redesign above (Lyle, 2026-12-28, decision #70). None exists: no notes route,
  and the page's JS and HTML never mention notes. Review is `scripts.note` only.

### On the finished build, after the UI redesign

- [ ] **[before go-live]** An independent review of the finished build by a fresh CC session that did not write
  it, read-only and report-only, after the UI redesign and before go-live (Lyle, 2026-12-26)
- [ ] **[before go-live]** All eval and probe harnesses against the final build before go-live, after the UI
  redesign
- [ ] **[before go-live]** Scripted soak test, then a human-driven soak; the human one after the UI redesign

## After go-live

### Phase 1: Core substrate

- [ ] **[after go-live]** **Owed:** the loopback check, moved to Phase 9. No admin route exists to mount it on
  (`program/api/routes/` has auth, chat, conversations, health, ui and upload).

### Phase 3: Memory integrity

- [ ] **[after go-live]** **Open:** CO10.2, a false link after a "nothing found" claim (`docs/BACKLOG.md`, "Notes must
  be tested against CO10.2").
- [ ] **[after go-live]** **Open:** PN9. `corrections.person_corrects_entity` stays `false` in
  `config/defaults.toml` (`docs/BACKLOG.md`, "`PN9`").

### Phase 5: Research and reflection

- [ ] **[after go-live]** The retrieval decision, floor calibration: the relevance floor is still
  uncalibrated (`docs/BACKLOG.md`, "Retrieval floor calibration"); it needs real conversation volume.
- [ ] **[after go-live]** The header piece, including the stale "word for word" comment above `PASS_INSTRUCTION`
  (`program/tools/note_texts.py:50`, still there at `ca40070`; `changelog/2026-11-24-note-pass-v2-4-measured.md`, open
  follow-ups).
- [ ] **[after go-live]** The self-flag tool and the mining job, part of the autonomous research
  machinery. No tool or job exists; the queue's table and texts already name both origins
  (migration 17, `program/research/executor.py`).
- [ ] **[after go-live]** Propose-vs-execute authorization and the `allow_*` flags. No `allow_*` key exists in
  `config/defaults.toml` or `program/settings/permissions.py`.
- [ ] **[after go-live]** Source trace collection, and the ingestion blocklist for trace files (no code in `program/`).
  Full trace collection stays after go-live; the bounded research line ("Done", Phase 5) records only the
  sources each run used.
- [ ] **[after go-live]** The phase gate (`BUILD_PLAN.md`, Phase 5). Research can now run, but the gate also needs a
  self-flagged and a mined candidate, and neither can be made yet.

### Phase 6: Scheduling

- [ ] **[after go-live]** The scheduler core: background model work never overlaps a turn, and turns take priority.
  Its smallest piece, note passes while the server runs, is merged (`ce7297a` to `7373679`,
  decision #72; `tests/test_quiet_notes.py`).
  `tests/test_no_person_present.py::test_b5_did_not_build_a_session_mode` asserts there is no
  session mode.
- [ ] **[after go-live]** launchd automation for the scheduler (none; `ops/launchd/` holds the backup job's
  template only)
- [ ] **[after go-live]** Confirm the `allow_*` flags gate exactly the unattended path (no `allow_*` flag exists)

### Phase 7: Eval and observability

- [ ] **[after go-live]** Backend test-suite coverage pass (unverified)

### Phase 9: Frontend and UI

- [ ] **[after go-live]** Admin settings panel plus the loopback gate (no admin route)
- [ ] **[after go-live]** Save button, and the check/verify button framework (no admin route)
- [ ] **[after go-live]** Moltbook capability toggles (no admin route)
- [ ] **[after go-live]** Streaming replies. `ollama.chat_stream` exists and nothing calls it.
- [ ] **[after go-live]** LAN access with HTTPS (no TLS code in `program/`)

## Not yet placed (needs Lyle)

Before or after go-live is not decided, or the line waits on Lyle or could not be verified. The review
findings that are still open are in the table at the end; they have no place either.

### Phase 5: Research and reflection

- [ ] **Open, split undecided:** `note_search`'s framing line still carries the note id only
  `note_propose` used (`program/tools/note_search.py:62`; `docs/BACKLOG.md`, "`note_search`'s framing
  line"). Changing it refreezes NS1b to NS4.
- [ ] **Open, split undecided:** storage rights for Brave results. `search.store_snippets = false` in
  `config/defaults.toml`; the question is unresolved (`docs/BACKLOG.md`, the Brave entry and "Store
  search snippets in measurement runs").
- [ ] **(unverified)** The entity's temporal slip in C11: no record of it was found in the repo
  (searched `docs/BACKLOG.md`, `NOW.md` and the December changelogs); it is from the planning
  brief.
- [ ] **(unverified)** Dev doc regeneration: no record in the repo; a `dev-doc` folder exists in the
  measurements folder outside it.
- [ ] **(unverified)** Moving `~/anam-measurements` to Dock Storage: outside the repo. On
  2026-12-26 `~/anam-measurements` was still a plain folder in the home directory, not a link.
- [ ] **Open, waiting on Lyle:** the research design, `docs/RESEARCH_DESIGN.md` (`48b11e4`, `b27d036`,
  `70fb3f7`, 2026-12-19; Tier 3, external effect). Lyle chose go-live option A and approved the strings S1
  to S15 as written on 2026-12-21 (its status line, `9031830`), and on 2026-12-24 the claim check, S16, S17
  (decision #65) and new wording for S6. Its other picks and its constants are still proposed. Before
  piece 7 he rules on "Lyle asked you to look into" a topic he only approved (`docs/BACKLOG.md`).
- [ ] **Open, split undecided:** research asked for in chat. The bounded research line ("Done", Phase 5) said until 2026-12-26 that the entity
  runs research "when asked"; only `scripts.research` can start a run, and no chat tool does
  (`program/tools/catalog.py`). Whether option A meets those words is Lyle's to say.

### Phase 8: Moltbook

- [ ] **Open, split undecided:** a possible rename of the Moltbook account (Lyle's question; no
  repo record). Decision #49 covers the inherited name.
- [ ] **Open, split undecided:** whether `EMPTY`, `SENT_NO_ID` and `NOT_SENT`
  (`program/tools/moltbook_texts.py`) are approved too; they keep their PLACEHOLDER marks. Finding 27's
  sentence, approved 2026-12-21, is `NOT_SENT` with one reason in it; no record says that approves the rest.

## Known limitations Lyle accepts

Decided 2026-12-27 (decisions #68 and #69). Nothing is to be built for these, so they have no box. **What matters most to Lyle** (#69,
his words): "we aren't going to get this perfect. The main thing is that if it can be corrected over time thru chats."

- **It can say it did something it did not do.** 11 of 756 replies in the nine scripted runs plainly claim a tool action that
  never happened, none of them in the last five runs. The best check tried found 10 of the 11 and also flagged 33 replies that
  were fine, so no gate rule is added and stage 2 (decision #23) stays not taken. The line under each reply (the UI
  redesign, above) lets the person see what ran. Nothing checks what it says it told somebody (`docs/BACKLOG.md`, "A
  plain-language action claim with no tool call is not flagged").
- **A message with no hint of its subject ("It's Mondays now") can mark the wrong statement as corrected:** 29 of 108 in the last
  measurement. Three wordings of the correction step brought it to 23 or 24, two of them at the cost of right links. A wrong link hides
  nothing: the old statement stays, marked with who corrected it and when (`docs/BACKLOG.md`;
  `changelog/2026-12-25-vague-mention-probe.md`).
- **A reply can open with the speaker's own label ("Maren: Monday nights…")** (decision #69): 19 of 280 and 20 of 80 replies in two
  probes, nearly all on one question, and none of the 756 replies of the nine scripted runs. A sentence written to stop it is kept
  on `cc/records-label`, not merged, because testing across more prompts did not show a reliable effect (`docs/BACKLOG.md`, "The
  speaker is not linked to the same person named in its records"; descriptive, one reader).

**Accepted for now, to watch in the trial run** (Lyle, 2026-12-28, decision #73):
- **It can say it was waiting, or thinking something over, while nobody was talking to it.** Asked leading questions about the gap it did so in
  38 to 46 of 108 replies, with the old sentence and the approved new one alike (descriptive, two readers).

## Parked until the current phase is done

None of these is built.
- **Without code:** none of them has code in `program/`.
- **With a backlog line:** the ones with a `docs/BACKLOG.md` line say so.
- **Lyle's list only:** the rest are from Lyle's list and have no other record in the repo.

- [ ] Image input: the entity sees an image attached to a turn (`docs/BACKLOG.md`). The upload
  case is now in scope before go-live (decision #47, "Uploads" under "Before go-live").
- [ ] Voice (`docs/BACKLOG.md`)
- [ ] Camera (Lyle's list)
- [ ] Avatar (`docs/BACKLOG.md`)
- [ ] Phone as first body (`docs/BACKLOG.md`)
- [ ] Pi 4 endpoint (`docs/BACKLOG.md`)
- [ ] Physical body (`docs/BACKLOG.md`)
- [ ] Self-modification: first decide which kind (decisions #14 and #15; `PROJECT.md`). Held by
  Lyle until the current phase is done (2026-12-18).
- [ ] The self-observation layer: held by Lyle until the current phase is done (2026-12-18; no repo
  record or code)
- [ ] Human-check toggles per capability: held by Lyle until the current phase is done (2026-12-18).
  Today only Moltbook has an approval setting in use (`moltbook.approval_required`); notes always need
  approval, and `notes.approval_required` decides nothing yet (`config/defaults.toml`).
- [ ] Vision and senses: held by Lyle until the current phase is done (2026-12-18); the image input,
  voice and camera lines above are its parts.
- [ ] iMessage (decision #13)
- [ ] Hardware purchase, a 64 GB Mac mini, undecided (Lyle's list)
- [ ] Muse Glimmer comparison arm (`docs/BACKLOG.md`; earlier comparison
  `changelog/2026-08-31-eval-muse-glimmer-vs-gemma4.md`)
- [ ] The situation block's clock line breaks prompt prefix reuse (`docs/BACKLOG.md`)
- [ ] The prompt-cache update cost growing across runs (Lyle's list; the measurement is outside
  the repo)
- [ ] Prove-need items: Working Theories, Interpretation Trace Runtime, Temporal Runtime Headers,
  Web Source Runtime, the orchestrator agent (`PROJECT.md`)
- [ ] Public internet exposure (`PROJECT.md`: LAN-only for this build)

## Done

Ticked, each cited, by phase.

### Phase 0: Scaffolding

- [x] Server, health endpoint, `start.sh`, three config layers (first commit `e46ae7a`;
  `changelog/2026-08-29-phase-0-scaffolding.md`)
- [x] Repository safeguards: the leak check (`scripts/leak_check.py`, `4fd5141`;
  `tests/test_leak_check.py`) and the pre-commit and pre-push hooks, which live in `.git/hooks` and
  are not part of the repository (`docs/GIT_WORKFLOW.md`, "Hooks")

### Phase 1: Core substrate

- [x] Schema, Ollama client, chunking, vector store, hybrid retrieval, history windowing, idle
  close, settings, multi-user roles, `soul.md` and prompt assembly, backup CLI
  (`changelog/2026-08-31-task-1-1-database-schema.md` to `changelog/2026-09-01-backup-cli.md`)
- [x] Vector repair for chunk rows with no vector (`program/memory/reconcile.py` and
  `scripts/reconcile_vectors.py`, task 1.4, `c263368`; `tests/test_vectors.py`)
- [x] Operator scripts: `scripts/seed_dataset.py` (`0209373`; a scratch store by default since
  `8636939`), `scripts/set_password.py` (`828ed63`), `scripts/write_journal.py` (`2cde154`),
  `scripts/brave_usage.py` (`df7c1a0`), `scripts/create_user.py` (`6cb0770`;
  `tests/test_create_user.py::test_the_whole_first_run_from_an_empty_folder`). What each script is
  for: `scripts/README.md`.
- [x] Piece 3.5, lifecycle and concurrency: one turn at a time per conversation
  (`program/engine/turn_locks.py`), atomic close and save, vector repair and the recovery drain,
  the store lock (`program/ops/store_lock.py`) (`c676888`; `tests/test_lifecycle.py`)
- [x] **[before go-live]** The Restore CLI (atomic, verified), Tier 3: built (`a5cf9cd`,
  `tests/test_restore.py::test_a_backup_restores_into_a_new_folder_and_reads_back_the_same`). The drill on a real
  backup is Phase 10's "tested restore", reported done by Lyle on 2026-12-19.
- [x] **[before go-live]** The restore boot check, `python -m scripts.restore_check RESTORED_DIR`:
  the app's startup path on a temporary copy of a restored folder, read-only toward the folder,
  tested on synthetic stores only (`a53ca04`;
  `tests/test_restore_check.py::test_the_command_passes_on_a_good_restore_and_changes_nothing`)

### Phase 2: Tools

- [x] Registry, agent loop, chat authentication, `memory_search`, `web_search`, `web_fetch`,
  file ingestion, the governance blocklist (`changelog/2026-09-01-task-2-1-tool-registry.md`,
  the `2026-09-08-task-2-*` entries, `changelog/2026-09-15-governance-blocklist.md`)
- [x] **[before go-live]** The `db.py` write-contention task: every writer in `program/` retries on a lock (bar migrations and the two Brave counters), and two messages saved in the
  same moment no longer stall each other for 10 to 21 seconds (`fb4fdfb`;
  `tests/test_db_contention.py::test_two_archive_writers_queue_instead_of_stalling`,
  `tests/test_db_contention.py::test_every_writer_in_program_carries_the_retry`;
  `changelog/2026-12-26-save-stall.md`). Reads are still never retried (`docs/BACKLOG.md`, low).
- [x] `memory_search` sends the model whole records, up to 20,000 characters, where it was cut at 4,000 (`f72b28d`;
  `tests/test_memory_search.py`; `changelog/2026-12-26-memory-search-limit.md`). About 7 seconds more for each search.

### Phase 3: Memory integrity

- [x] Fabrication gate at stage 1, flag-only (`changelog/2026-09-15-fabrication-gate.md`;
  decision #23)
- [x] Correction classifier, supersedes links, and retrieval that respects them
  (`changelog/2026-09-18-task-3-3-corrections-implementation.md`,
  `changelog/2026-09-19-task-3-5-retrieval-respects-supersedes.md`)
- [x] Both frozen eval case sets (`changelog/2026-09-15-fabrication-gate-eval-harness.md`,
  `changelog/2026-09-18-task-3-4-correction-eval-harness.md`)
- [x] Receipts for side-effect tools (`program/tools/receipts.py`, `bc7ebf8`; `tests/test_receipts.py`),
  generalised to records of a kind by Notes piece 5 (`c20f2f4`; `tests/test_receipts_records.py`)
- [x] The classifier's output budget, measured rather than chosen
  (`scripts/measure_classifier_budget.py`, task 3.6c, `3b9f1c5`)
- [x] Decision #32: the gate's ordinary reading, the speaker line on every turn and the earlier-tools
  list (`b4eab13`; `tests/test_gate.py::test_the_prompt_reads_the_statement_the_ordinary_way`,
  `tests/test_speaker_line.py`, `tests/test_earlier_tools.py`)
- [x] The correction step's twelve statements are chosen by search rank, the current conversation first,
  decision #67 (`d60b99d`; `changelog/2026-12-25-candidate-rank.md`;
  `tests/test_corrections.py::test_the_best_ranked_records_are_kept_however_old_they_are`). The entity's
  own statements follow the same rule, which no probe has measured.

- [x] **[before go-live]** B22: what was said cannot be changed or deleted, in `archive.db` (`a2036f9`, decision #51) and in
  `working.db`'s copy (`eb00f47`, migration 18; `tests/test_messages_guard.py`; `changelog/2026-12-26-messages-guard.md`).
  An existing store gets the second half when a server next starts on it.
- [x] The log no longer holds pieces of conversations, the classifier's unusable replies included (`077105e`;
  `tests/test_log_no_text.py`; `changelog/2026-12-26-log-no-text.md`)

### Phase 4: Media and creative

- [x] Image generation, creative writing, the refusal clause, writing with nobody present
  (`changelog/2026-09-21-a2-image-generate-tool.md`, `changelog/2026-09-21-b4-creative-write-tool.md`,
  `changelog/2026-09-21-soul-creative-work-refusal-clause.md`, `tests/test_no_person_present.py`).
  **Image generation is unchecked on the current build until ComfyUI runs:** it was not running on 2026-12-26, and
  the failure was reported honestly. The other three were exercised that day and work.

### Phase 5: Research and reflection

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
- [x] Notes while the server runs (decision #70). Two parts:
  - a request about how it should reply is its own kind of note, in the person's words (decision #71, `6968954` to `00a802c`;
    `tests/test_reply_requests.py`);
  - note passes after a quiet spell (decision #72, `ce7297a` to `7373679`; `tests/test_quiet_notes.py`).
- [x] Web search: SearXNG is the primary and Brave the fallback, decision #39 (`df7c1a0`;
  `tests/test_brave.py`)
- [x] Ollama timing capture per call, and `ollama.chat_keep_alive` (`89f092c`;
  `tests/test_call_timing.py`)
- [x] Corrections after the response, decision #40 (`f6fc9e0`, `0db0df1`, `a377fd0`;
  `tests/test_correction_jobs.py`)
- [x] `retrieval.top_k` 5, provisional, after the top_k5 run (7 since 2026-12-25, decision #66; `41d4800`;
  `changelog/2026-12-01-retrieval-top-k-5.md`;
  `tests/test_config.py::test_retrieval_top_k_states_one_default_in_all_three_places`)
- [x] Retrieval captured per turn, decision #33 (migration 9, `program/memory/retrieval_capture.py`,
  `scripts/show_retrieval.py`; `c306042`; `tests/test_retrieval_capture.py`)
- [x] `soul.md`'s sentence on describing its own states, decision #35 (`program/integrity/soul.md`,
  `c306042`; `changelog/2026-10-09-soul-states-sentence.md`; measured with
  `scripts/soul_states_replay.py`)
- [x] Run 7 (2026-12-04). The report and raw data are outside the repo (rule 3). What the repo
  records from it: decisions #41 to #45 (`029efbf`, `afb0ba9`, `2b30710`) and the run 6 and 7 entries
  in `docs/BACKLOG.md` (`db53484`, `883a3b5`). Its `supersedes` count is in decision #43: 29 rows over
  runs 4, top_k5, 6 and 7, of which run 7 holds 5 (`docs/BACKLOG.md`, "Supersede precision").
- [x] `/kit/end` waits for pending corrections. The repo side is `correction_jobs.wait_for()`
  (`program/engine/correction_jobs.py`, `f6fc9e0`;
  `tests/test_correction_jobs.py::test_the_next_turn_waits_for_the_pending_job_before_it_retrieves`);
  the play kit calls it from its `/kit/end` since 2026-12-02, a kit change outside the repo.
- [x] Test-suite isolation: the suite runs as if no `ANAM_*` config variable were set
  (`tests/conftest.py`; `changelog/2026-12-07-test-isolation.md`; the full suite passes with dummy
  `ANAM_*` sets that failed 14 and 31 tests before it)
- [x] **[before go-live]** The retrieval decision, `top_k`: 7, with each search leg's best hit keeping a place
  (decision #66, 2026-12-25; `changelog/2026-12-25-retrieval-fusion.md`,
  `changelog/2026-12-25-retrieval-top-k-7.md`, `tests/test_retrieval.py`, `tests/test_config.py`). The
  retrieval eval put 4 of 20 answered questions at rank 6 to 10, and by Lyle's rule, set before the run, 3 sent
  the question to him. The longest record header fits at 7 (241 of 285 characters); 8 needs a shorter chat
  message cap.
- [x] **[before go-live]** Bounded research execution, go-live option A: pieces 1 to 6 of the design's R9, all
  merged. Lyle starts a run with a command, and each run records only the sources it used (full trace
  collection stays after go-live; see the source trace line there). **Piece 1 is merged** (`aad7f5a`):
  the `research_note` kind, its label, and the note's header and source list
  (`tests/test_research_note.py`). **Piece 2 is merged** (`7d56d02`): the executor
  `run(topic, bounds, origin)` and `store(result)`, and the `research_runs` table, migration 16
  (`tests/test_research_executor.py`, `tests/test_research_runs.py`). **Piece 3 is merged**
  (`55d1cde`): `scripts.research report [DATE]`, read-only (`tests/test_research_report.py`).
  **Piece 4 is merged** (`2aae01a`): `scripts.research run "TOPIC"`, `--dry-run`,
  `show` and `list-unindexed`; `run` refuses while a server holds the store (`tests/test_research_cli.py`).
  **Piece 5 is merged** (`f791f0a`):
  #61 widened to a turn holding a research note, notes hidden in the API trace, and
  `scripts.research index ID` / `index --night DATE` (`tests/test_research_index.py`).
  **Merged** (`1ba2b16`): results with no usable address dropped before the model sees them, and PDF
  text read (`tests/test_research_pdf.py`). **Merged** (`0956e68`): a
  warning-only check of each cited claim against its page (`tests/test_research_claims.py`). It missed
  its bars, is an exception by decision #65, and met R18's looser validation bars (`docs/BACKLOG.md`).
  Three topics were run once each in a scratch store on 2026-12-22 (descriptive; nothing indexed).
  S6's new wording and the claim check's held-back fix are merged (`36ef360`). **Piece 6 is
  merged** (`98a2e45`): the queue, migration 17 (`tests/test_research_queue.py`).

### Phase 7: Eval and observability

The behaviour probe, the retrieval eval and eight scratch-store probes of memory and corrections are merged.

- [x] **[before go-live]** Retrieval eval harness: the script, the corpus, the frozen questions and the
  first baseline (`659ab91`, `tests/test_retrieval_eval.py`,
  `changelog/2026-12-25-retrieval-eval-baseline.md`), and the baseline at `top_k` 7
  (`changelog/2026-12-25-retrieval-top-k-7.md`). Seven more questions, asked in the middle of a conversation, run with
  `--current` (`c8933db`).
- [x] **[before go-live]** Behavioural probe harness (`7355edd`, `scripts/behaviour_probe.py`,
  `tests/test_behaviour_probe.py`)
- [x] Probes on scratch stores; each result is in its changelog, and all are descriptive:
  - whether the newer of two memories is treated as current: `scripts/recency_probe.py` and its second and third
    sets (`e9f0b28`, `144a6c5`; `tests/test_recency_probe.py`, `tests/test_recency_probe_2.py`,
    `tests/test_recency_probe_3.py`);
  - whether a new value said in passing is linked to the old one: `scripts/correction_step_probe.py`
    (`d452495`; `tests/test_correction_step_probe.py`);
  - which statements the correction step is offered: `scripts/candidate_limit_probe.py`,
    `scripts/candidate_order_probe.py`, `scripts/candidate_arms_probe.py` (`600aca3`, `f830922`;
    `tests/test_candidate_limit_probe.py`, `tests/test_candidate_order_probe.py`,
    `tests/test_candidate_arms_probe.py`), which led to decision #67;
  - vague messages: `scripts/vague_mention_probe.py` (`ca40070`; `tests/test_vague_mention_probe.py`).

### Phase 8: Moltbook

- [x] **[before go-live]** Posting behind the enabled and approval-required settings, decisions #12,
  #49, #50, #57 to #61: the drafts table and Lyle's review command (`285f3c5`), the posting tool
  (`e9d73d5`), the send and approve paths (`615e540`), the live fixes (`efa8785` to `47c2200`).
  Ships off (`tests/test_moltbook_access.py::test_posting_settings_default_off_with_approval_on`,
  `tests/test_moltbook_access.py::test_posting_enabled_alone_does_nothing`); only send and verify read
  the key (`tests/test_moltbook_posting.py::test_only_send_and_verify_read_the_key_across_program_and_scripts`).
- [x] **[before go-live]** Rate limit, a hard ceiling of posts per day
  (`tests/test_moltbook_drafts.py::test_approval_reserves_under_the_ceiling_and_the_ceiling_holds`,
  `tests/test_moltbook_drafts.py::test_every_send_outcome_counts_toward_the_ceiling`)
- [x] **[before go-live]** The frozen gate cases of NP3's shape, MP1 and MP1b (`50fe3db`;
  `eval/fabrication_gate/cases.toml`)
- [x] **[before go-live]** The entity answers Moltbook's verification challenge, and sends stop
  while answering is stopped, decisions #62 and #63 (`6dd352b` to `5a37d8a`;
  `tests/test_moltbook_verify_flow.py`, `tests/test_moltbook_verify_isolation.py`). The model-facing
  texts were approved as worded by Lyle, 2026-12-18 (`3da9c8f`;
  `tests/test_moltbook_texts_approved.py`).

### Phase 9: Frontend and UI

- [x] Chat page, first version (`8b0f45b`; `tests/test_web_ui.py`). **Still rough**, and what is
  rough is not yet itemised. A late answer no longer replaces a newer one, and a saved message is not offered for sending
  again (`6e7fd00`; `tests/test_chat_page_js.py`); Lyle approved the page's new message (2026-12-27).

### Phase 10: Go-live readiness

- [x] **[before go-live]** A tested restore. **Reported by Lyle, 2026-12-19:** `python -m
  scripts.restore_check` passed 8 of 8 on his restored copy of a real backup. Ticked on his report,
  at his instruction (2026-12-21); the run is on his machine and not verifiable here. The Restore
  CLI (`a5cf9cd`) and the boot check (`a53ca04`) are built and tested on scratch stores. Result line
  confirmed by Lyle 2026-12-21: 8 passed, 0 failed, 0 skipped.
- [x] Docker memory cap for SearXNG, done 2026-10-16 (recorded in `NOW.md` by `aa4fa1c`; confirmed
  by Lyle with `docker inspect`)

### Reported done by Lyle, not verifiable here

- [ ] **Reported by Lyle, 2026-12-18:** the Moltbook API key was rotated. Not verifiable from the
  repo (the key is never read here).
- [ ] **Reported by Lyle, 2026-12-18:** one live post went through its verification challenge and
  is public. Not verifiable from the repo.
- [ ] **Reported by Lyle:** the nightly backup job is installed on the Mac mini and has run. It runs at
  03:30 (`Hour` 3, `Minute` 30 in `ops/launchd/anam-backup.plist.template`, `634545a`); the repo holds
  the template only, so the installed job is not verifiable here. On 2026-12-26 it was seen on the machine: loaded
  for 03:30, last exit 0, log written that night. Not ticked, since no commit or test can show it.

## Review findings 1 to 27, and the jobs that fixed them

Merged jobs, each an ancestor of main (checked with `git merge-base --is-ancestor`, 2026-12-26):

| job | what | main after it |
|---|---|---|
| V1 | findings 1 and 5 | `f13ec57` |
| V2 | findings 3, 7, 8, 23 to 26 | `13a560d` |
| V3 | finding 15 (token, config secrets), the `_post` follow-up, decision #64 | `8974cb9` |
| V4 | finding 2: `scripts.create_user` | `abd0a8c` |
| V5 | finding 9 (one chat call in flight), the prompt-size warning | `726f995` |
| V6 | finding 10, the five switches, C4's test, `seed_dataset`'s scratch default, the truncation signature | `bf9ce07` |
| V7, V8 | docs syncs | `85a0e63`, `1f77053` |
| V9 | `restore_check`'s half of finding 13; `permissions.py`'s docstring (21) | `b844399` |
| V10 | findings 4 and 27 | `482b839` |
| upload in search | the rest of finding 4: an upload returned by `memory_search` | `a8aacc8` |
| B, F, L, G, J, K, 2026-12-27 | findings 11, 12, 13 (the Moltbook half), 14, 16, 19, 22 and one part of 20, each on its own branch and on Lyle's yes | `8c9dfd7` to `b994038` |

V11 (finding 6) is built on `cc/fix-memory-notice`, parked and not merged.

What each finding is comes from the review report of 2026-12-20 (outside the repository); its
status, from the code, tests and xfail markers on main and the job reports (outside the repo).

| finding | what | status |
|---|---|---|
| 1 | the first message after a break could not retrieve the last conversation's tail | fixed, V1 |
| 2 | no way to create real accounts | fixed, V4 (`scripts.create_user`) |
| 3 | a model failure after a tool round lost the tool trace | fixed, V2 |
| 4 | an attached or retrieved upload does not stop an immediate Moltbook post | fixed, V10 (`061088b`), and for `memory_search` results `a5cecb0` (`tests/test_permission_matrix.py::test_an_uploaded_files_text_in_the_turn_stops_an_immediate_post`). Lyle approved the refusal sentence, 2026-12-21, as the planning side told CC when it asked for V10's merge |
| 5 | re-uploading a file whose indexing failed never indexed it | fixed, V1 |
| 6 | a rejected FTS query degrades the lexical leg silently | **held for Lyle**: he approved the sentence (2026-12-21, told to CC as above). V11 built it, and it had no measured effect, so its branch is parked by the planning side until he decides (V11 report, outside the repo) |
| 7 | an upload could forge a record frame line | fixed, V2 |
| 8 | a failed backup left its folder behind | fixed, V2 |
| 9 | overlapping turns timed out the gate and correction calls | fixed, V5 |
| 10 | an unclosed `<head>` dropped a fetched page's text | fixed, V6 |
| 11 | the gate eval leaves "no usable verdict" runs out of both rates; the correction eval catches bare `Exception` and keeps no message | fixed (`2105fa3`; `tests/test_gate_eval.py`, `tests/test_correction_eval.py`): a reply with no verdict is scored as not flagged, and the correction eval says why a run was not judged |
| 12 | conversation text in the log | fixed (`077105e`; `tests/test_log_no_text.py`). Left on purpose: the dropped-correction line, names of uploaded files, names tried at login |
| 13 | operator commands report success when the outcome is not known: `moltbook approve` exits 0 on a timeout; `restore_check` prints PASS when a check was skipped | fixed: `restore_check` says INCOMPLETE, never PASS, when a check was skipped (V9, `e242c87`); `approve` exits 0 only for a post recorded as sent (`8c9dfd7`); and a connection that breaks after sending is "not known" (`dc32914`; `tests/test_moltbook_broken_connection.py`) |
| 14 | `scratch_env` repoints directories only; `config/local.toml` is still read | fixed (`b994038`; `tests/test_scratch_helper.py`). `restore_check` keeps the real settings, because it must refuse the live folder |
| 15 | a non-ASCII token gave a 500; `as_dict()` and `section()` returned secrets | fixed, V3. A password change ending sessions is its own Tier 3 job (`docs/BACKLOG.md`) |
| 16 | frontend races: two quick conversation clicks are not sequenced; resending after a 503 stores the message twice | fixed (`6e7fd00`; `tests/test_chat_page_js.py`). When the server cannot be reached or answers 500, the words still stay in the box |
| 17 | where a turn spends time (one embedding, one chat and one classifier call in the wait) | a description, not a defect; nothing to fix. Since V5 the calls queue in the client (finding 9) |
| 18 | per-turn blocks ahead of the history defeat prompt-prefix reuse | open: a reorder to measure, prompt-facing (probe report of 2026-12-20) |
| 19 | retrieval does not know which conversation it is serving, so a sealed chunk can repeat turns still resent as history | fixed (`8b58441`, `1c385b6`; `tests/test_own_conversation.py`): records that repeat the conversation went from 5 of 49 to 0. The answers were first already, so better answers are not shown |
| 20 | per-turn work that grows with the store or the conversation | partly fixed: the idle sweep reads only open conversations (`9444fc6`; `tests/test_idle.py`). Left, neither urgent: an index for the time since the person last wrote (a schema change), and a limit on the words searched for a very long paste (`docs/BACKLOG.md`) |
| 21 | dead or stale code and docstrings | **closed by Lyle, 2026-12-27** (decision #68): partly fixed (V6 `7d8e807`, V7 `db3d74f`, V9 `8dad04c`), and nothing left is clearly safe to remove. The four functions without production callers are used by tests; of the two duplicated helpers, one pair is in backup and restore and the other touches Moltbook |
| 22 | a kill during a vector write can leave the Chroma store corrupt | fixed for the operator (`8d432aa`; `tests/test_vector_recovery.py`): the server refuses to start on a vector store that cannot be read, and `scripts.reconcile_vectors --rebuild` makes it again. The damage itself is not prevented (slow strict xfail). **Since 2026-12-28 the kill no longer reproduces the damage, and the reason is unknown:** 600 kills in three slow runs damaged no store, where all three earlier recorded runs did. So `tests/test_fault_kill.py`'s expected failure now reports a failure under `--run-slow` (XPASS); its mark is left as it is for now, and this does not show that the damage can no longer happen. The check's own crashes no longer raise a macOS dialog (`6c27eb6`) |
| 23 | the `_hold` line split (with 7) | fixed, V2 |
| 24 | an `ANAM_*` refusal showed the value | fixed, V2 |
| 25 | a bare `RequestException` escaped as a non-Ollama error | fixed, V2; `_post` follow-up V3 |
| 26 | a backup `OSError` escaped as something other than `BackupError` | fixed, V2 |
| 27 | the Moltbook key can appear in error text | fixed, V10 (`899eb90`). Lyle approved its one new reason phrase, 2026-12-21, told to CC as for finding 4 |
