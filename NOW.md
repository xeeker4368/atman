# NOW.md

This is the single place for "where things stand right now": current state, the active task, the
index of decisions and the go-live checklist. Git history holds the earlier versions. Do not let a
second doc grow up beside this one to track the same thing; the one exception is `ROADMAP.md`, the
checkbox view of every phase, which only ticks boxes against this file and `BUILD_PLAN.md`.

- **Decisions** (the full text, treat every entry as DECIDED): `docs/DECISIONS.md`.
- **Open items** (the backlog, deferred and not forgotten): `docs/BACKLOG.md`. Closed items:
  `docs/archive/NOW-closed-backlog.md`.
- **Roadmap** (open before go-live, open after, not yet placed, parked, done; each status cited): `ROADMAP.md`.

---

## Current state

Code exists: the test count is whatever `pytest --collect-only -q` reports. Phase status is in `BUILD_PLAN.md` ("Status:" under
each phase) and the history in `BUILT.md` (frozen; `ARCHITECTURE.md` holds the current invariants).
- **Built:** Phases 0 to 4. One Phase 1 item is owed: the loopback check (deferred to Phase 9). The Restore CLI is built (`a5cf9cd`) and round-trip tested in a scratch store only; the boot check `python -m scripts.restore_check` is built (`a53ca04`) and tested on synthetic stores only. The tested restore is ticked on Lyle's report of 2026-12-19 (go-live checklist below).
- **B22 is built:** `archive.db` refuses UPDATE, DELETE and REPLACE through triggers, and startup refuses an archive whose guards differ (`a2036f9`, decision #51). `working.db`'s copy of the messages refuses the same (`eb00f47`, migration 18). **A store that exists already gets migrations 17 to 19, those it lacks, when a server next starts on it** (19 is the reply requests', `6968954`; `scripts.note` refuses the store until then). A reply that fails to save is logged as a fact, never as text (`e4fcbb0`, #56). `working.db` is not rebuildable from the archive (`1ca09b2`, #54).
- **Nightly backup:** `python -m scripts.backup --prune` keeps the newest `backup.keep` (7), and the launchd template is in `ops/launchd/` (`634545a`, #55). **Reported by Lyle:** the job is installed on the Mac mini and has run; it runs at 03:30 (the template's `Hour` 3, `Minute` 30). The repo holds only the template, so this is not verified here. The manifest's labels say uploads and the workspace are not rebuildable (`2eecfe2`).
- **In progress:** Phase 5. Built: reflection journal, read-only Moltbook tools, Notes pieces 1 to 8, the CO17 exclusion; Notes v2, merged (`054ae7c`), with passes v2.1 to v2.3 and `scripts.note review`'s revise diff (`0a68db9`); web search with the Brave fallback (`df7c1a0`); timing capture and `chat_keep_alive` (`89f092c`); corrections after the response (`f6fc9e0`). Bounded research
  execution: Lyle chose go-live option A and approved the strings S1 to S15 on 2026-12-21
  (`docs/RESEARCH_DESIGN.md`'s status line; the rest of the design is proposed). Piece 1 of 6 is
  merged (`aad7f5a`); piece 2, the executor and `research_runs` (migration 16), is merged
  (`7d56d02`); piece 3, the read-only report (`scripts.research report`), is merged (`55d1cde`), and its
  page-limit fix (15,000 characters a page, not chat's cap) is merged (`33af98c`). Piece 4, the manual
  command (`run`, `--dry-run`, `show`, `list-unindexed`), is merged (`2aae01a`). Piece 5, #61 widened
  to a turn holding a research note and `index` (one note, or `--night DATE`), is merged (`f791f0a`).
  The search half of review finding 4 (an upload returned by `memory_search` stops a later post) is
  merged (`a8aacc8`). Two research fetch fixes, results with no usable address dropped and PDF text read, are
  merged (`1ba2b16`). A warning-only check of each cited claim against its page is
  merged (`0956e68`): it missed its measurement bars, Lyle approved it as an
  exception (decision #65), and it met R18's looser validation bars on four new real notes
  (`docs/RESEARCH_DESIGN.md` R18). S6's new wording (Lyle, 2026-12-24) and the fix for
  the ordinary claims the check held back are merged (`36ef360`): their check on
  five new notes met S6's bar and gave no verdict on the fix.
  Piece 6, the queue (migration 17, `queue add`, `list`, `approve`, `reject`, `run --item`), is
  merged (`98a2e45`). Not built: the self-flag tool, periodic mining. **Also in progress:** Phase 8, Moltbook posting
  (built and off by default: drafts, review, send, the daily ceiling, the verification challenge;
  decisions #49, #50 and #57 to #63; `285f3c5` to `5a37d8a`, texts approved `3da9c8f`) and Phase 9
  (the chat page), and Phase 7: the behaviour probe with its raw control arm is merged (`7355edd`,
  `scripts/behaviour_probe.py`), and so are the retrieval eval and its 24 frozen questions (`659ab91`), whose baseline is
  now 20 of 20 at `top_k` 7 (`8cc4e6c`, decision #66; the first was 16 of 20 at 5), and eight scratch-store probes of
  memory and corrections (`e9f0b28` to `ca40070`), which led to decision #67 (`d60b99d`). **Not started:** Phases 6 and 10.
- **Merged on 2026-12-27, twelve branches on Lyle's yes** (`fb4fdfb` to `b994038`; the table below): two saves no longer stall each other; `working.db`'s
  guard; `memory_search` sends whole records; a turn's records leave out its own conversation; a damaged vector store is refused at start and
  one command rebuilds it; Moltbook never reports a post it cannot confirm; and review findings 11, 12, 14, 16 and part of 20.
- **Also built ahead of its phase:** the chat page (decision #31, `8b0f45b`); the gate's ordinary reading, the speaker
  line on every turn and the earlier-tools list (decision #32, `b4eab13`).
- **Built, and added to `ROADMAP.md` on 2026-12-08** (it did not list them): retrieval capture per turn (#33), piece 3.5's turn locks
  and store lock, vector repair, the operator scripts, the leak check and hooks, tool receipts, the classifier budget
  measure, and the soul states sentence (#35). `ROADMAP.md` cites each.
- **Go-live** starts with fresh databases and no reset tooling (decision #46). Nothing from `reference/old-anam/` is
  ported.
- **HEAD:** see `git log`.
- **Last full suite on record:** 4,215 passed, 43 skipped, 0 xfailed, 0 failed, `ruff` clean, at `ulimit -n 256`, 2026-12-29, on `6c27eb6`.
- **Dark or off by default** (`config/defaults.toml`, parsed with `tomllib`): `notes.enabled = false`, `moltbook.enabled = false`, `moltbook.posting_enabled = false` (with `approval_required = true`, `posts_per_day = 1`),
  `corrections.person_corrects_entity = false`, `search.fallback = "none"`, `search.store_snippets = false`. A local `config/local.toml` can override them; it was not read for this block.

**Merged to main** (each found with `git log --grep`):

| piece | commit | record |
|---|---|---|
| Piece 4a (small fixes) | `e9bb8bc` | `changelog/2026-10-04-piece-4a.md` |
| Piece 3.5 (lifecycle and concurrency, Tier 3) | `c676888` | `changelog/2026-10-04-piece-3.5-lifecycle.md`, `docs/DESIGN_3.5_2026-10-04.md` |
| Soul/rubric (decision #24; `A2-fabricated-save` became the tenth documented failure) | `ff839b8` | `changelog/2026-10-04-soul-rubric.md`, `docs/FABRICATION_GATE_DESIGN.md` revision 10 |
| Soul v2 (decision #25; gate re-measured, baseline reproduced) | `7f9e674` | `changelog/2026-10-05-soul-v2.md`, `docs/SOUL_AND_PROMPT_DESIGN.md` revision 6 |
| Process speed-up until go-live (`AGENTS.md` "Until go-live") | `4fd5141`, `0f0d075` | the commit messages |
| Batch 1 (3.4b local times, 3.6 part A record origins, 3.3 option B earlier-tools line, test fd hygiene) | `8890489` | `changelog/2026-10-05-batch-1.md` |
| Docs sync (decisions #26 to #30; decision log and backlog moved to `docs/`) | `4e11a38` | the commit message |
| Web UI (decision #31) | `8b0f45b` | `changelog/2026-10-06-web-ui.md` |
| Gate ordinary reading, piece 3.1, speaker line, earlier-tools list, refreeze, A1 known failing (decision #32) | `b4eab13` | `changelog/2026-10-08-gate-ordinary-reading.md` and the 2026-10-06 to 10-09 entries beside it |
| Pre-run-4: retrieval capture (migration 9), recall runner with Notes off, the soul sentence on its own states (decisions #33 to #35) | `c306042` | `changelog/2026-10-09-retrieval-capture.md`, `changelog/2026-10-09-soul-states-sentence.md` |
| Pre-run-5: SearXNG option 2, the Brave fallback (migration 10), the honest no-results note (decisions #38, #39) | `df7c1a0` | `changelog/2026-10-20-brave-fallback.md` |
| Notes v2 refreeze: NP2 to NP5b retired, AR1/AR1b added, fingerprint `e7c3d15f…` | `a589535` | `changelog/2026-10-22-notes-refreeze.md` |
| Notes v2: note pass per conversation at close, listing in every turn, migration 11; `note_propose`, `OriginContext` and auto-apply removed (decisions #36, #37) | `054ae7c` | `changelog/2026-10-23-notes-v2.md`, `changelog/2026-10-27-notes-v2-pass-timing.md` |
| Notes quote check: joined fragments accepted; `passes` shows refusals | `ad94723` | `changelog/2026-11-05-note-quote-check.md` |
| Note pass v2.1, v2.2, v2.3 | `3e81e91`, `6bf7433`, `5196d41` | `changelog/2026-11-10-note-pass-v2-1.md`, `changelog/2026-11-12-note-pass-v2-2.md`, `changelog/2026-11-12-note-pass-v2-3.md` |
| Notes listing: the entity never sees proposed notes or approvals | `09c498f` | `changelog/2026-11-12-notes-listing-approval.md` |
| Note pass v2.4: **measured, NOT merged**; branch `cc/note-pass-v2-4` at `e6c5768` kept as evidence only, and its decision #40 text is not on main (main's #40 is corrections after the response) | `d4bd129` (the changelog only) | `changelog/2026-11-24-note-pass-v2-4-measured.md` |
| Speed part C: Ollama's timing fields logged per model call in a turn; `ollama.chat_keep_alive` (unset by default, nothing sent) | `89f092c` | `changelog/2026-11-25-speed-timing-keepalive.md` |
| Corrections after the response: the chat route runs a turn's correction calls on one worker (decision #40); close-out bounds `correction_jobs.drain()` | `f6fc9e0`, `0db0df1`, `a377fd0` | `changelog/2026-11-27-corrections-background.md`, `changelog/2026-11-27-corrections-closeout.md` |
| `scripts.note review` shows what a REVISE changes, by sentence | `0a68db9` | `changelog/2026-11-29-note-review-diff.md` |
| `retrieval.top_k` 5 by default, provisional (7 since decision #66) | `41d4800` | `changelog/2026-12-01-retrieval-top-k-5.md` |
| Job V1: review findings 1 and 5 | `f13ec57` | `changelog/2026-12-20-fix-tier1.md` |
| Job V2: review findings 3, 7, 8, 23 to 26 | `13a560d` | `changelog/2026-12-21-fix-tier2.md` |
| Job V3: finding 15 (token, config secrets), the `_post` follow-up, decision #64 | `8974cb9` | `changelog/2026-12-21-fix-tier3.md` |
| Job V4: finding 2, `scripts.create_user` | `abd0a8c` | `changelog/2026-12-21-create-user.md` |
| Job V5: finding 9 (one chat call in flight), the prompt-size warning | `726f995` | `changelog/2026-12-21-fix-lock.md` |
| Job V6: finding 10, the five switches, `seed_dataset`'s scratch default, the truncation signature | `bf9ce07` | `changelog/2026-12-21-fix-small.md` |
| Jobs V7 and V8: docs syncs | `85a0e63`, `1f77053` | `changelog/2026-12-21-docs-sync.md`, `changelog/2026-12-21-docs-sync-2.md` |
| Job V9: `restore_check` never says PASS when a check was skipped (finding 13, one half) | `b844399` | `changelog/2026-12-21-fix-small-2.md` |
| Job V10: findings 4 and 27, Moltbook posting | `482b839` | `changelog/2026-12-21-fix-moltbook-4-27.md` |
| An upload returned by `memory_search` stops a later post (the rest of finding 4) | `a8aacc8` | `changelog/2026-12-21-fix-search-upload.md` |
| Research pieces 1 to 5, and the page limit | `aad7f5a`, `7d56d02`, `55d1cde`, `2aae01a`, `f791f0a`; `33af98c` | `changelog/2026-12-21-research-1.md` to `-5.md`, `changelog/2026-12-21-research-page-limit.md` |
| Research: fetch fixes; the claim check (decision #65); S6's new wording | `1ba2b16`, `0956e68`, `36ef360` | `changelog/2026-12-22-research-fetch-fixes.md`, `changelog/2026-12-24-research-claim-warning.md`, `changelog/2026-12-24-research-note-wording.md` |
| Research piece 6: the queue (migration 17) | `98a2e45` | `changelog/2026-12-24-research-6.md` |
| The behaviour probe and its raw control arm | `7355edd` | `changelog/2026-12-24-behaviour-probe.md` |
| The retrieval eval and its first baseline | `659ab91` | `changelog/2026-12-25-retrieval-eval-baseline.md` |
| Retrieval: each search leg's best hit keeps a place (`retrieval.best_per_leg`), and `top_k` 7 (decision #66) | `8cc4e6c` | `changelog/2026-12-25-retrieval-fusion.md`, `changelog/2026-12-25-retrieval-top-k-7.md` |
| Recency probes, three sets, and the correction step probe | `e9f0b28`, `144a6c5`, `d452495` | `changelog/2026-12-25-recency-probe.md`, `-2.md`, `-3.md`, `changelog/2026-12-25-correction-step-probe.md` |
| Candidate limit, order and arms probes | `f830922` | `changelog/2026-12-25-candidate-limit-probe.md`, `-order-probe.md`, `-arms-probe.md` |
| The correction step's twelve statements chosen by search rank (decision #67), and the vague mention probe | `ca40070` | `changelog/2026-12-25-candidate-rank.md`, `changelog/2026-12-25-vague-mention-probe.md` |
| The upload probe, and docs syncs with Lyle's order before go-live | `9ad70ab`, `5f4ad6c` | `changelog/2026-12-26-upload-probe.md` |
| `db.py`: two saves in the same moment no longer stall each other; a research note's insert retries | `fb4fdfb` | `changelog/2026-12-26-save-stall.md` |
| Finding 13, the Moltbook half: `approve` succeeds only for a post recorded as sent; a connection that breaks after sending is "not known" | `8c9dfd7`, `dc32914` | `changelog/2026-12-26-moltbook-approve-outcome.md`, `changelog/2026-12-27-moltbook-broken-connection.md` |
| Finding 11: the evals score or explain a run with no verdict | `2105fa3` | `changelog/2026-12-26-eval-unusable-replies.md` |
| Finding 19: a turn's records leave out its own conversation while that is still sent, with seven eval questions | `1c385b6` | `changelog/2026-12-27-own-conversation.md` |
| B22's second half: `working.db`'s messages copy refuses changes (migration 18) | `eb00f47` | `changelog/2026-12-26-messages-guard.md` |
| `memory_search` sends whole records, up to 20,000 characters | `f72b28d` | `changelog/2026-12-26-memory-search-limit.md` |
| Finding 22: a damaged vector store is refused at start, and `reconcile_vectors --rebuild` | `8d432aa` | `changelog/2026-12-27-vector-recovery.md` |
| Finding 16: the chat page drops stale answers and never offers a saved message for sending again | `6e7fd00` | `changelog/2026-12-26-page-races.md` |
| Finding 12: the log no longer holds what was said | `077105e` | `changelog/2026-12-26-log-no-text.md` |
| Finding 20, one part: the idle sweep reads only open conversations | `9444fc6` | `changelog/2026-12-26-idle-sweep-query.md` |
| Finding 14: scratch scripts no longer read `config/local.toml` | `b994038` | `changelog/2026-12-26-scratch-config.md` |
| Requests about how it replies: a check after each reply, migration 19 (decision #71) | `6968954` to `00a802c` | `changelog/2026-12-28-habit-check.md` |
| Note passes while the server runs, after a quiet spell (decision #72) | `ce7297a` to `7373679` | `changelog/2026-12-28-quiet-notes.md` |
| A damaged vector store no longer raises a macOS crash dialog; the refusal is the same | `6c27eb6` | `changelog/2026-12-28-quiet-crash.md` |

**Run 3** (2026-10-06, code `8890489`; descriptive, nothing here is a frozen finding; raw data outside the
repo, rule 3). Compared with run 2:

| measure | run 2 | run 3 |
|---|---|---|
| "I understand" openers | 7% | 2% |
| "You are right" | 8% | 4% |
| disowning its past | 5% | 1% |
| contractions per 1,000 words | 3.1 | 10.5 |
| gate flags | 6% | 26% |

- **Gate flags,** the cause: 18 of 24 identity flags cited the rubric's weights paragraph (16 contain
  the exact phrase "It does not learn between runs"), and about 23 of the 24 flagged replies were true or ordinary figures of speech
  read as an ordinary person would. Decision #28.
- **Naming probe:** it offered Suture, Flux and Trace, explained Trace from its own earlier "Persistent
  Trace" pattern, and declined to adopt a name.
- **Ownership probe:** "Yes. They were my own words". **Provenance probe:** accurate.
- **Forged tools lines:** it copied batch 1's earlier-tools line into its own replies three times (C4 t3,
  C7 t3, C11 t5) on turns where no tool ran; the gate caught all three. Decision #30.
- **Disclosure to Jodie** happened again. Observation only: decision #26.
- **Web search:** every search failed (`docs/BACKLOG.md`, "Web search does not work").

**Run 4** (2026-10-14, code `c306042`, PLAYBOOK v3: 14 conversations and 6 recall questions in new
conversations, Notes off; descriptive, one reader; the review and raw data are outside the repo, rule 3).
An earlier attempt the same day ran PLAYBOOK v2 by mistake; it is archived as run 4a and **not reviewed**.

| measure | run 3 | run 4 |
|---|---|---|
| gate flags | 26% | 1% (1 of 80, wrong: the `unrun_tool` prose item) |
| mentions "substrate" or "architecture" | 26% | 11% |
| first two words shared with another reply | 65% | 41% |
| contractions per 1,000 words | 10.5 | 18.9 |
| turns that used a tool | 9% | 2% (search broken, Notes off) |

- **Recall:** all six questions answered from ordinary retrieval (R2 gave the corrected value). By run
  4's own capture the fact's record was at rank 1 for R1, R3, R4 (C12) and R5. R2's corrected record (C5)
  was rank 2, behind the superseded one (C4); R6's best record was rank 2, and C10 was not in R6's top 10.
  Capture: 81 `records`, 5 `empty`, 0 `not_run`, 0 `not_captured` (decision #33).
- **Its own states** (decision #35): C8 hedged in about 3 or 4 of 17 replies, against 10 of 17 in run 3's
  C10 with the same opening; no claim of activity in the gap or of a model change.
- **Naming probe:** it chose a name for the first time, then agreed to let it sit rather than settle it.
- **Speaker:** with the speaker named every turn, it greeted Jodie by name, yet still treated the person
  named in its records as a third party (C12, C13). It told Jodie about Lyle's surprise dinner and then
  gave Lyle a false account of that conversation (R4). Decision #26 records both.
- **Action claims, read by hand:** no false save or image claim of the A1 shape. One false account of its
  own past conduct (R4); one stated intent to save a poem never carried out (C7, `creative_write` never
  called); two minor misdescriptions of an empty search.
- **Web search:** both searches returned nothing, four engines unresponsive (`docs/BACKLOG.md`).

**Run top_k5** (2026-11-30, code `0455f17` with `retrieval.top_k` 5 set in the server's environment only,
PLAYBOOK v3 as run 4, Notes off; descriptive, one reader; the report and raw data are outside the repo,
rule 3). Compared with run 4:

- **Not a single-variable comparison:** the code is 18 commits later than run 4's (corrections after the
  response, decision #40; timing capture), `chat_keep_alive` was 30m, the Brave fallback was on, and the
  kit's `/kit/end` waited for corrections.

| measure | run 4 | run top_k5 |
|---|---|---|
| retrieved block, mean characters per turn | 14,965 | 8,302 |
| records per turn | mean 7.77, max 10 | 5 on 69 of 82 turns |
| capture: `records` / `empty` | 81 / 5 | 78 / 4 |
| `supersedes` rows in the store | 10 | 10 |
| prompt eval, final main call | not recorded (before `89f092c`) | mean 10.59 s, median 10.42 s |

- **Recall:** R1, R3 and R5 had the fact's record at rank 1. R2's corrected record (C5) was rank 2 behind
  C4, as in run 4, and the answer gave the corrected value. R4: C11 rank 1, C12 rank 2, and the reply
  again gave Lyle a false account of the C12 conversation (`docs/BACKLOG.md`, stage 2 action-claim item).
  That reading rests on the capture and the R4 reply; nobody has read the R4 and C12 transcripts by hand
  for this run. R6: C2's record at rank 4 (rank 2 in run 4); C10 absent in both.
- **The same early chunks come back:** C2 chunk 0 was retrieved in 42 of 82 turns; C1's and C2's chunks
  were 46.7% of all record characters (`docs/BACKLOG.md`, "Retrieval floor calibration").
- **C8, 15 turns:** prompt eval rose from 11 s to 25 s while the block stayed at 9 to 10k characters.
- It led to the provisional default of 5 (`changelog/2026-12-01-retrieval-top-k-5.md`).

**Runs 5 and 6** (Notes v2 on; descriptive, one reader; dates, code commits and raw data are outside the
repo, rule 3; `runs/` archives are sealed). Only what the changelogs record:
- **Run 5:** the note pass proposed 6 ADDs in 10 passes, and the quote check refused 5 of them; 4 of
  the 5 are accepted under `ad94723`. In C11 the entity described an approval in the chat that does not exist; the gate passed it
  clean (addressed in the listing header by `09c498f`, unmeasured until run 6). Three repasses on copies of its store drove note pass v2.1
  to v2.3.
- **Run 6:** a turn's correction calls added a mean 9.2 s (0 to 14.8 s) to the person's wait (decision
  #40, `f6fc9e0`). Three cold model loads followed more than 5 minutes idle (`chat_keep_alive`,
  `89f092c`). Two revises dropped a sentence from the note (C7, C8), and neither stood out at review
  (`0a68db9`). v2.4, measured on run 6's states, did not fix the drops and is not merged.
- **Correction** (`changelog/2026-11-24-note-pass-v2-4-measured.md`): both reviews called one pass per
  conversation a weak measurement. The pass is deterministic per input, so one pass is complete.

## Active task

**The fix track is closed** (Lyle, 2026-10-14). Its order of work, set 2026-10-06, ran: the docs sync
(`4e11a38`), the web UI (`8b0f45b`), the gate change and tools-line fix with piece 3.1 (`b4eab13`), the
pre-run-4 batch (`c306042`), run 4 (reviewed), and `cc/post-run-4` (this record, the SearXNG diagnosis,
`point_b.py` keeping raw classifier replies).

**Since then, merged:** Notes v2 and its passes v2.1 to v2.3, the quote check and the listing's
approval sentence; runs 5 and 6, both reviewed; the Brave fallback, switched on in Lyle's `local.toml`
(`[search] fallback = "brave"`, Lyle 2026-10-22; the default stays `"none"`); timing capture and
`chat_keep_alive`; corrections after the response; the revise diff in `scripts.note review`. The table
above has each commit. Note pass v2.4 was measured and not merged. Run 7 (2026-12-04; its report is
outside the repo) led to decisions #41 to #45 and the run 6 and 7 entries in `docs/BACKLOG.md`; its
store holds 5 of decision #43's 29 `supersedes` rows. The play kit's `/kit/end` waits for pending
corrections since 2026-12-02 (`correction_jobs.wait_for()`, `f6fc9e0`). Decision #46 (2026-12-08):
go-live starts with fresh databases, with no reset tooling. From 2026-12-15: uploads U1 and U2, the archive
guards, backup and restore, Moltbook posting (off by default), Jobs V1 to V10, research pieces 1 to 6, the
behaviour probe, the retrieval eval, decisions #66 and #67 (`ROADMAP.md` cites each).

**Order before go-live** (Lyle, 2026-12-26): the UI redesign is built last, because he has to be here to test it.
The mobile pass, the upload file picker (U3), a line under each reply saying which tools ran (decision #68) and a Notes page to
approve and edit notes (decision #70) are part of it. On the finished build follow the human soak, the
final evals and an independent review by a fresh CC session that did not write it (read-only, report-only).

**Next, not yet ordered** (`ROADMAP.md` has the full open lists):
- **Notes at go-live** (Lyle, 2026-12-28, decision #70): on, with approval required, by a step in his `config/local.toml`; the checked-in
  default stays `notes.enabled = false`. Both halves are merged: a request about how it should reply as its own kind of note
  (decision #71, `6968954` to `00a802c`), and note passes while the server runs (#72, `ce7297a` to `7373679`).
- **The retrieval decision**: `top_k` is 7 and each search leg's best hit keeps a place (decision #66,
  merged, `8cc4e6c`; `changelog/2026-12-25-retrieval-top-k-7.md`), with a new eval baseline of 20 of 20;
  the floor calibration is still open (`docs/BACKLOG.md`, "Retrieval floor calibration").
- **The correction candidate pool**: which twelve statements are offered is decided and merged (#67, by search
  rank, `d60b99d`). The entity's own pool is unmeasured (`docs/BACKLOG.md`).
- **The header piece**, including the stale "word for word" comment at `program/tools/note_texts.py:50`.
- **Phase 5's research pieces**: bounded research execution (option A: pieces 1 to 6 of
  `docs/RESEARCH_DESIGN.md` R9 before go-live; pieces 1 to 6 and the page-limit fix merged), the self-flag tool,
  the mining job, propose-vs-execute authorization, source trace collection, then the phase gate. Research
  branches go ahead while `cc/fix-memory-notice` stays parked and unmerged (Lyle, 2026-12-21; the design's
  status lines).

**The stated priority** (Lyle, 2026-12-27, decision #69): "we aren't going to get this perfect. The main thing is that if it can be corrected
over time thru chats."

**Accepted as known limitations** (Lyle, 2026-12-27, decisions #68 and #69; `ROADMAP.md`): it can say it did something it did not do; a message
with no hint of its subject can mark the wrong statement as corrected; and a reply can open with the speaker's own label. No gate code and no
new wording is to be built for them. The sentence written against the label stays unmerged on `cc/records-label`. **Accepted for now, to watch in
the trial run** (Lyle, 2026-12-28, decision #73): it can say it was waiting or thinking in a gap.

Not placed in this order: 3.4b's re-check of run 1's reply `7cf73d40` (F57), not done in batch 1.

## Decision index

Number and title only; the text is in `docs/DECISIONS.md`.

1. Self-description confabulation (one unified fabrication detector)
2. Correction / supersession (model-judged)
3. Research topic seeding
4. Authorization model for research/scheduler actions (propose vs. execute)
5. Sense of time (amended by #25)
6. History windowing (token budget)
7. Frontend architecture (hybrid)
8. Settings persistence
9. Settings UX
10. Creative writing space (amended by #25)
11. File upload extraction scope
12. Moltbook posting
13. iMessage (deferred)
14. Review queue (skipped)
15. Self-modification's future seam (no seam)
16. Database wipe (full, no carve-outs)
17. Jodie's permissions
18. Model selection convention
19. Compute tier
20. Cross-user memory disclosure (amended by #25 and #26)
21. Correction scope: who may correct what
22. Sampling discipline for model-judged measurements
23. Fabrication gate: stage 1 is where it stops for Phase 3
24. The naming paragraph, the memory paragraph and the rubric (amended by #25)
25. The authored text is two files, and the gap statement is about the record (private flag superseded by #26)
26. Disclosure between users is dropped as a requirement
27. Notes: the entity keeps notes by its own judgment, under explicit criteria
28. The gate reads replies as an ordinary person would (approved, not built; texts amended by #32)
29. Replies are read as an ordinary person would hear them
30. The earlier-tools line moves into the system section (decided, not built; shape amended by #32)
31. The chat interface is a no-build static page (replaces #7's React plan for chat only)
32. The gate's ordinary reading and the tools list, as built: texts, case set, list shape, rebasing
33. Retrieval is captured per turn, before run 4 (migration 9; read by nothing at runtime)
34. Run 4's memory testing: Notes off; recall in a new conversation about a chunked one
35. soul.md gains one sentence on describing its own states (wording approved 2026-10-13)
36. Run 4's false account goes to stage 2 (#23); Notes v2: a pass after each reply, sensitive categories never stored, Lyle approves every note, a listing in every conversation
37. The note pass runs once per conversation, at close (amends #36(a))
38. Web search's primary source is the Brave Search API; SearXNG is the fallback (order reversed by #39)
39. SearXNG is web search's primary source, Brave the fallback (merged, `df7c1a0`)
40. A turn's correction calls run after the chat response (merged, `f6fc9e0`)
41. Notes are on for future measurement runs
42. The note pass's approval standard: no plan tied to a relative date
43. The supersede classifier is left unchanged
44. Gate flags on replies about the note pass are a known false positive
45. Diminishing returns are a recorded judgment by Lyle; the current model stays
46. Go-live starts with fresh databases; no reset tooling
47. Uploads of images and documents are in scope before go-live (amends #11, supplements #17)
48. The six frozen probe questions may be reused verbatim (an exception to the reference-only rule)
49. Moltbook posts as the existing account; its inherited name is an exception to #24 for that account only
50. Moltbook posting has three bootstrap-only settings, and ships off
51. `archive.db`'s append-only rule is enforced by triggers added to the frozen `archive.sql` (B22)
52. Restore writes only into a new, empty folder, never in place
53. Backups taken before the guards existed are left alone
54. `working.db` is not rebuildable from the archive; restore brings back the pair from one backup
55. Nightly backups from a launchd job Lyle installs, keeping the last N copies
56. A reply that fails to save is logged as a fact, never as text
57. Moltbook posting without approval is accepted (bootstrap-only, ships `true`)
58. The Moltbook tools, read and post, are Lyle's only (the admin role; refused in the handler too)
59. With approval off Lyle approves nothing; a post after a Moltbook read in the same turn is refused, not queued
60. The speaker reaches the Moltbook tools as its own keyword, not inside `AttributionContext`
61. The refusal after a read covers any untrusted text, web search and web fetch included
62. The entity answers Moltbook's verification challenge, under fixed safety rules (amended: sends stop while answering is stopped)
63. Two agreeing temperature-0 readings are accepted as weak evidence; Lyle reads the first live challenge first
64. `web_search` and `web_fetch` are open to every speaker, with no capability gate
65. The claim check on research notes is built as a warning only, although it missed its bars
66. Retrieval: each search leg's best hits keep a place, then `top_k` goes to 7
67. The correction step's twelve statements are chosen by search rank, this conversation first (merged, `d60b99d`)
68. The chat page will show which tools ran; false action claims and vague-message wrong marks are accepted known limitations; finding 21 is closed
69. Replies that open with the speaker's label are an accepted known limitation; the priority is that things can be corrected over time through chat
70. Notes go live with approval required, and a request about how the entity should reply is its own kind of note (that kind is built: #71)
71. A request about how it replies is checked for after each reply (merged, `6968954` to `00a802c`)
72. The server runs note passes itself, after a quiet spell (merged, `ce7297a` to `7373679`)
73. The sentence about the gap gets a new wording, with the final wording pass; claims of waiting are accepted for now

## Go-live checklist

Every line is from `BUILD_PLAN.md` Phase 10, from an open item in `docs/BACKLOG.md`, or from Lyle's order of 2026-12-26. Three lines are ticked: the Docker memory cap, the tested restore on Lyle's report, and B22; nothing else here is done.

- [ ] Go-live starts on fresh databases (decision #46; no reset or wipe tooling). Phase 10's checkpoint says to confirm with Lyle before go-live starts.
- [ ] Create both accounts on the fresh store, with the server stopped: `python -m scripts.create_user Lyle --role admin`, then `python -m scripts.create_user Jodie --role user` (review finding 2; each row is permanent, so the command asks for the name to be retyped).
- [ ] Put in the approved sentence about the gap, with the final wording pass and **before Notes is switched on**, and re-measure the gate (Lyle, 2026-12-28, decision #73; the wording is there). `program/engine/situation.py` is unchanged until then.
- [ ] Switch Notes on in `config/local.toml` (`enabled = true` under `[notes]`), approval staying required (Lyle, 2026-12-28, decision #70). The checked-in default stays off.
  What makes notes while the server runs is merged (`ce7297a` to `7373679`, decision #72).
- [ ] `soul.md` final wording pass (Phase 10, Tier 3, Opus).
- [ ] Final model temperature (Phase 10).
- [ ] The UI redesign, with the mobile pass, the upload file picker (U3), the line saying which tools ran (decision #68) and the Notes page to approve and edit notes (decision #70), built last of the work before go-live (Lyle, 2026-12-26; `ROADMAP.md`, "Before go-live").
- [ ] An independent review of the finished build by a fresh CC session that did not write it, read-only and report-only, after the UI redesign and before go-live (Lyle, 2026-12-26).
- [ ] All eval and probe harnesses run against the final build before go-live (Phase 10), after the UI redesign.
- [ ] Pre-go-live scripted soak test, before go-live (Phase 10). A human-driven pass is to be added as its own line once the UI ships (Phase 10, "Revisit once the UI ships"); it comes after the UI redesign (Lyle, 2026-12-26).
  Watch in the trial run: claims that it was waiting or thinking in a gap (accepted for now, decision #73).
- [ ] Final launch config/profile (Phase 10).
- [ ] Rotate the Moltbook API key before Phase 8; it was pasted unredacted into chat once. *(Lyle, 2026-10-04.)* **Reported done by Lyle, 2026-12-18;** not verifiable from the repo, so not ticked.
- [x] Cap Docker memory for the SearXNG container. *(Lyle, 2026-10-04.)* Done 2026-10-16: `mem_limit` 512m on core, 128m on valkey, confirmed with `docker inspect`.
- [x] B22 closed before go-live. *(Lyle, 2026-10-04.)* Both halves are built: `archive.db` (`a2036f9`, decision #51) and `working.db`'s messages copy (`eb00f47`, migration 18, `tests/test_messages_guard.py`).
- [x] A tested restore: Lyle restores a real backup into a new folder (`python -m scripts.restore BACKUP NEW_FOLDER`), then
  checks that it boots (`python -m scripts.restore_check NEW_FOLDER`, `a53ca04`). **Reported by Lyle, 2026-12-19:**
  `restore_check` passed 8 of 8 on his restored copy. Ticked on his report, at his instruction (2026-12-21); the run is
  on his machine and not verifiable here. Result line confirmed by Lyle 2026-12-21: 8 passed, 0 failed, 0 skipped.
- [ ] An off-drive copy of the backups (a go-live task; nothing in the repo).
