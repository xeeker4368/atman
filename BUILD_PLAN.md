# BUILD_PLAN.md

The master build sequence. Every decision here traces back to the decision log
(`docs/DECISIONS.md`) — this document turns those decisions into ordered,
CC-sized work. Read `PROJECT.md`, `AGENTS.md`, and `GUIDANCE.md` before
starting any phase; this document assumes their content and doesn't
repeat it.

**How to use this:** work phases in order — later phases depend on earlier
ones' actual interfaces existing, not just their specs. Within a phase,
tasks can often be parallelized if noted. Every task lists a **Tier**
(execution autonomy, see below), a **Model** default, and whether it's a
**Checkpoint** (stop, Lyle reviews, before continuing).

**Tiers**, for reference:
- **Tier 0** — fully autonomous, whole-milestone runs, no review until done.
- **Tier 1** — autonomous execution, reviewed in batches of a few tasks.
- **Tier 2** — spec must be Lyle-approved before CC builds it (design already
  decided in `docs/DECISIONS.md`, so this mostly means "confirm before implementing,"
  not "design from scratch"). *Until Phase 10 there is no separate approval
  round: the plan heads the report and the build is one pass (`AGENTS.md`
  "Until go-live", item 2).*
- **Tier 3** — hard gate. One task, plan-check loop fully intact, no
  chaining, no exceptions. Matches `AGENTS.md`'s stop-and-verify list.

**Until Phase 10 begins** (`AGENTS.md` "Until go-live"): Tier 3 stays only for
authentication, `db.py` locking and atomicity, the `archive.db` schema, restore, the go-live
wipe (none exists: go-live starts with fresh databases, decision #46), anything with external effect (posting, research execution, the scheduler's `allow_*`
flags), and the frozen eval case sets and their harness. Every other Tier 3 row below,
including prompt-facing text, `soul.md`, `operational.md`, `working.db` schema, the gate and
classifier code, provenance, retrieval scoring, chunking and Notes, is **Tier 2** until then.
A change to anything the classifier sees still needs the gate re-measurement. All of it
re-tightens to the rows as written when Phase 10 starts.

---

## Phase 0 — Scaffolding

Status: done. Server, health endpoint, `start.sh` and the three config layers with an env override proven by a test are built (`BUILT.md` "Core platform"; `changelog/2026-08-29-phase-0-scaffolding.md`); first commit e46ae7a, 2026-08-31.

Goal: an empty-but-runnable skeleton. No memory, no model calls that matter
yet — just the shape of the app.

| Task | Tier | Model |
|---|---|---|
| Write `.gitignore` **before** running `git init` — must cover `__pycache__/`, `.pytest_cache/`, `.DS_Store`, and `reference/` (per the reference-folder rule in `AGENTS.md`). This has to exist before the first commit, not added afterward, or unwanted files already have history to clean up. | 0 | Sonnet |
| `git init`, first commit — includes `.gitignore` itself; scaffold otherwise empty is fine | 0 | Sonnet |
| Repo structure — package named `program/`. Originally `anam/`, taking the project's own codename the same way `tir/` did in the reference build; **renamed to `program/` on 2026-09-01** because reusing the project's name for the package made it read as inherited code from the prior repo (see that changelog). Neither name conflicts with the entity staying unnamed — this names the package, not the entity. Plus `config/`, `tests/`, `workspace/` | 0 | Sonnet |
| Layered config: `defaults.toml` → `local.toml` → env override, matching the pattern already proven in `reference/old-anam/` | 0 | Sonnet |
| `requirements.txt`, FastAPI app skeleton, `run_server.py`, health-check endpoint | 0 | Sonnet |
| `start.sh` (local + `--lan` flags) | 0 | Sonnet |

**Gate:** server starts, responds to a health check, config loads correctly
from all three layers with env override proven by a test.

---

## Phase 1 — Core Substrate

Status: built, except one item. The Restore CLI is built (`a5cf9cd`), round-trip tested in a scratch store, and its boot check `scripts.restore_check` is built (`a53ca04`), tested on synthetic stores; the restore drill on a real backup is done, reported by Lyle 2026-12-19: the boot check passed 8 of 8 (`NOW.md`, go-live checklist; not verifiable from the repo). Not built: the multi-user task's loopback check (`BUILT.md` "Users / households": no loopback gate is built; Phase 9 owes it). Retrieval floors ship unset by design (`NOW.md` "Retrieval floor calibration"). `BUILT.md` "Tables asserted absent" records changes made at this phase's checkpoint.

Goal: the memory system exists and is queryable. This is the highest-risk
phase in the whole build — most of its tasks are Tier 2/3.

| Task | Tier | Model |
|---|---|---|
| SQLite archive (durable) + working (operational) DB schema | **3** | **Opus** |
| Ollama integration: chat + embedding calls, `num_ctx` pinned (confirm value against actual model in use — verify live via `ollama ps`, don't assume) | 1 | Sonnet |
| Chunking + checkpointing pipeline, embedding-dimension guard, sub-chunk splitting for over-length input (known failure mode in `reference/old-anam` — design it out from the start, don't reproduce it) | **3** | **Opus** |
| Idle-close for conversations: a conversation with no new message for a configured idle window is closed automatically, which is what triggers final chunking and sets `chunked`. Load-bearing for task 1.3, not a convenience — chunking deliberately leaves the open trailing group unindexed, so a conversation that is never closed leaves its last turns permanently unretrievable from outside itself, and never gets marked `chunked`. **Spec needs approval before building:** the idle window value, and the floor below which it must not go. The floor is a correctness constraint, not a preference — it has to exceed a worst-case in-flight turn (generation time plus the persist-on-disconnect tail) or the janitor will close a conversation mid-turn. State what "idle" is measured from (last message timestamp, not last request). Lazy evaluation is fine; no daemon required. | 2 | Sonnet |
| ChromaDB integration + FTS5 setup | 1 | Sonnet |
| Hybrid retrieval: BM25 + vector, RRF fusion, relevance floor on both legs (a bare "top-K regardless of match quality" retrieval is a known bug class — build the floor in from day one) | **3** | **Opus** |
| Degenerate-query handling: when the lexical query collapses to ≤1 meaningful term AND the vector leg contributes zero chunks post-floor, treat as no reliable match rather than returning weak hits | 2 | Sonnet |
| Provenance/source metadata on every chunk (`source_type`, `source_trust`) — **metadata only, confirm it is never wired into ranking** unless a future decision explicitly changes that | **3** | **Opus** |
| `soul.md` seed + prompt assembly (`build_system_prompt`) | **3** | **Opus** |
| Current-situation block: current timestamp (existing good pattern) + elapsed-time-since-last-message (new, decision #5) + the confabulation-prevention pairing text in `soul.md` (decision #5, `GUIDANCE.md`).
  **Owes the soul.md/prompt-assembly task a pairing contract.** Whenever this
  block emits an elapsed-time statement, the no-experience clause must be
  emitted **in the same block, adjacent to the figure** — one rendered unit, not
  two composable ones. `soul.md` carries the standing rule, but it sits at the
  top of a prompt that can run to thousands of tokens while the figure arrives
  fresh each turn; relying on attention across that distance is exactly the
  coupling `GUIDANCE.md` says is not optional. `build_system_prompt()` already
  **enforces** this: it raises if an elapsed-time statement appears without a
  pairing marker, so a block that emits the figure alone will fail assembly
  rather than reach the model. Recognised markers are in
  `program/engine/prompt.py`'s `_PAIRING`; adding a new phrasing is a deliberate
  edit there, not a reason to weaken the check. | 2 | Sonnet |
| History windowing: token-budget cutoff for in-context history (decision #6). **Token estimate: character-based (~4 chars/token), no tokenizer dependency.** Margin direction matters more than size: erring high (assuming fewer tokens than reality) under-fills the window — the omitted history stays retrievable via `memory_search`, a non-event. Erring low (assuming more tokens fit than actually do) means the model server silently drops the overflow, losing the oldest content with nothing raised — the worse failure mode. Bias the estimate toward erring high. This is the same ratio problem the embedding-input truncation work hits (dense content runs nearer 3 chars/token than 4) — document both margins together and keep them consistent rather than letting them diverge by accident. | 1 | Sonnet |
| Settings persistence: DB-backed settings table + in-memory cache, invalidated on write (decision #8) | 1 | Sonnet |
| Multi-user schema + per-user attribution, admin vs. household role gating (loopback check) | 2 | Sonnet |
| Backup CLI | 0 | Sonnet |
| Restore CLI (atomic, verified). **Built** (`a5cf9cd`, `tests/test_restore.py`): into a new folder only (decision #52); round-trip tested in a scratch store, not yet on a real backup | **3** | Sonnet |
| Build a small seeded dataset (a handful of varied conversation/chunk
  records) for the Phase 1 checkpoint below to actually run queries against | 1 | Sonnet |

**Notes:**
- **Config ownership:** TOML/env provide bootstrap defaults only, read the
  first time the system runs before the settings table (task: "Settings
  persistence") has a row for a given key. Once the admin panel writes a
  value, the DB table is authoritative at runtime — no task should read
  from both at request time.
- **Retrieval floor constants:** do not copy the reference build's specific
  numbers (0.40 distance floor, -2.5 BM25 threshold, 50-chunk minimum).
  Those were measurements against that corpus, not universal values. Build
  the floor as a configurable mechanism; leave actual thresholds permissive/
  unset until there's real data here to calibrate against. **Known
  consequence, accepted deliberately:** with the vector floor permissive,
  the degenerate-query rule (task 1.6) structurally cannot fire yet — there's
  nothing for it to reject. The task 1.15 checkpoint report must state this
  explicitly ("ranking validated; floor-rejection and degenerate-query
  behavior not yet exercised — floors are intentionally uncalibrated
  pending real usage data") rather than imply rejection behavior was
  verified when it wasn't.
- **Governance-file blocklist, generalized:** match by resolved directory,
  not an enumerated filename list — a filename list silently fails to
  cover any governance file added in a later phase (this already bit task
  2.8 once, when `program/integrity/architecture.md` arrived in Phase 3 after
  the blocklist shipped in Phase 2). Put `soul.md` under the same
  directory-based rule if it isn't already, so this doesn't recur for
  whatever governance file gets added next.
- **Chunk text carries no timestamps, and task 1.5 owes the replacement:**
  chunk text embedded and indexed by task 1.3 contains speaker and content
  only. The reference build formatted a local timestamp into every line, which
  put date strings into both the vector and the BM25 index — a query mentioning
  a month lexically matched every chunk from that month. Timestamps live on the
  chunk row instead, and are rendered when a chunk is presented in context —
  which is the **soul.md / `build_system_prompt()` task**, not the
  current-situation block — rather than when it is embedded. Implemented in
  `program/engine/prompt.py`'s `render_retrieved()`, which renders each chunk with
  its `created_at`.
  **The capability this removes is lexical date matching, and replacing it is
  task 1.5's responsibility:** hybrid retrieval must offer a structured
  time filter over `chunks.created_at` / the message range, so "what did we
  discuss last Tuesday" is answerable by a bounded query rather than by
  matching date strings. Recorded here so it is a task obligation rather than
  an implicit promise made in a design document.
- **Direct reference access, exception to the reference-only rule:** for
  the schema task and the hybrid retrieval task specifically, consult
  `reference/old-anam/`'s actual implementation directly (not just when a
  task text points at it) as a cross-check — these are the two
  highest-risk tasks in the build. Everywhere else in this plan, the
  standard reference-only rule in `AGENTS.md` still applies.

**Checkpoint before proceeding to Phase 2:** Lyle reviews schema, retrieval
scoring approach, and `soul.md` content directly. Run a handful of real
queries against the seeded dataset above and confirm retrieval **ranks**
sensibly. Floor-rejection and degenerate-query behavior are **not** in
scope for this checkpoint — floors are intentionally uncalibrated (see
notes above) and cannot be exercised yet. Don't let this checkpoint imply
more was verified than actually was.

---

## Phase 2 — Tools

Status: built, except one task. Built: registry, agent loop, chat authentication, `memory_search`, `web_search` (live SearXNG), `web_fetch`, file ingestion, the governance blocklist (`BUILT.md` "Tools", "Agent loop / chat", "Authentication", "Artifacts"; each tool has an "Exercised live inside a real turn" entry). The `db.py` write-contention task is partly done (a retry on every writer, enforced by `tests/test_db_contention.py::test_every_write_in_db_carries_the_retry`) and otherwise open (`BUILT.md` "db.connection() can raise database is locked").

Goal: the entity can act, not just talk.

| Task | Tier | Model |
|---|---|---|
| Tool registry + dispatch framework | 1 | Sonnet |
| **Fix `db.py` write contention** — `db.connection()` can raise `database is locked` under sustained write contention (found and reproduced during task 1.14's backup work, not introduced by it — a property of every write path, dormant until this phase introduces genuine concurrent writes: a live chat turn writing messages while idle-close's sweep, or a background pass, runs against the same database). Not a data-integrity risk — every write already goes through explicit `BEGIN`/`COMMIT`/`ROLLBACK`, so a caller that loses the race raises cleanly with nothing written, rather than leaving a partial state. Real choices with atomicity implications: raise `busy_timeout`, retry with backoff, or serialize writes through a single writer. Whichever is chosen must not weaken the cross-database atomicity guarantee `db.py`'s docstring already establishes — verify against that constraint explicitly, not just against the lock-timeout symptom. | **3** | Sonnet |
| **Chat endpoint authentication** — `POST /api/login` exchanging a name and password for a signed, stateless session token; `require_actor` dependency turning an `Authorization: Bearer` header into the `Actor` role gating already consumes. Design of record `docs/AUTH_DESIGN.md` (A1–A11). No sessions table and no schema change: the token is HMAC-SHA256 signed and carries only `user_id` and an absolute expiry, so `role` is read fresh per request and cannot go stale. `hashlib.scrypt` from the standard library — no new dependency. `auth.session_secret` is bootstrap-only and the server **refuses to start without it**. **The agent loop depends on this**: it is what makes 2.2's obligation (c) — construct a real `Actor` rather than reaching for `Actor.operator()` — satisfiable rather than waived. **A network-position check is not authentication**; the loopback gate (`docs/ROLE_GATING_DESIGN.md` R2) is separate and still owed by the admin-panel task. | **3** | Opus |
| **Agent loop**: the actual iterate-and-dispatch turn — call model, check
  for tool calls, dispatch, feed results back, repeat until a terminal
  response or iteration limit. Nothing in Phase 0/1 builds this; the
  registry alone doesn't run a conversation turn. Mechanical wiring of a
  well-understood pattern, not a novel design decision. **The turn's tool-call
  trace must be a first-class return value the fabrication gate reasons
  over structurally — not debug/log output.** This is what makes
  structural tool-output fabrication detection possible (checking a claim
  against what actually happened in the trace) rather than the reference
  build's weaker pattern-matching-on-prose approach.
  **Owes idle-close two things.** (a) *Re-derive idle-close's timing.* Its
  `in_flight_grace_minutes` (30) and `FLOOR_MINUTES` (20) were derived from an
  assumed 5-iteration loop before this task existed — placeholders, explicitly.
  *(Superseded: part (a) was done 2026-09-08 (`changelog/2026-09-08-idle-close-re-derivation.md`). The values now are `in_flight_grace_minutes = 41` (`config/defaults.toml`) and `IN_FLIGHT_GRACE_FLOOR_MINUTES = 35` (`program/config.py`).)*
  The floor is `L x (prompt eval + generation) + tool execution`, so this task's
  actual iteration limit and actual tool timeouts must be used to recompute
  both. Measured inputs to reuse: 19.1s cold model load, 132.8s prompt eval at
  30,167 tokens, 22.2 tok/s generation at full context (2026-09-01, gemma4:26b
  at num_ctx=32768). Note image generation carried a 300s timeout in the
  reference build — a single tool call at that length would exceed a
  per-iteration budget on its own. (b) *Persist the user's message before
  generation begins.* Idle-close distinguishes an in-flight turn from a
  completed one by whether the last message is from the user or the assistant.
  Buffering both messages and writing them together at the end would make an
  in-flight turn indistinguishable from a finished one, and the short idle
  window would then apply to a conversation mid-generation. This is a
  correctness dependency, not only crash-safety.
  **(c) Construct a real `Actor` from the request rather than reaching for
  `Actor.operator()`.** The multi-user task made `actor` a required argument on
  every gated settings operation, with `Actor.operator()` an explicit, greppable
  sentinel for operator-run callers (scripts, migrations, a shell). That
  sentinel is an unauthenticated always-allowed path — correct while nothing
  untrusted can call Python in this process, which is true today and **false
  the moment this task lands**. Build the actor via `db.get_actor(user_id)`.
  Authentication now exists: this task depends on the **chat endpoint
  authentication** row above, which supplies `require_actor` for exactly this
  purpose — depend on it rather than constructing an `Actor` inline, and the
  actor is then proven rather than asserted. | 1 | Sonnet |
| `memory_search` tool | 1 | Sonnet |
| Stand up local SearXNG instance; `web_search` tool against it | 1 | Sonnet |
| `web_fetch` tool (public HTTP/HTTPS only, no localhost/private network access) | 1 | Sonnet |
| **Live validation that SearXNG actually returns real results** — this was never confirmed working in `reference/old-anam`; don't inherit that gap silently | 1 | Sonnet |
| File/artifact ingestion: upload endpoint, text + PDF content extraction (decision #11), other types metadata-only. *Widened by decision #47 (2026-12-15): images in scope before go-live.* | 1 | Sonnet |
| Governance-file ingestion blocklist (`soul.md`, project docs can't be ingested as normal memory) | 1 | Sonnet |

**Gate:** each tool independently tested with a real call; `web_search`
confirmed against a live SearXNG response, not just a mocked test.

---

## Phase 3 — Memory Integrity

Status: done at stage 1, flag-only (`docs/DECISIONS.md` #23, 2026-09-18; stage 2, block-and-regenerate, is not taken; false action claims were measured, and Lyle accepted them as a known limitation with no gate code, decision #68). Gate, correction classifier, both frozen eval sets and retrieval that annotates superseded records are built (`BUILT.md` "Memory integrity", "Correction / supersession"). Open: CO10.2 and PN9 (`NOW.md` backlog); the person-corrects-entity call is built and off (`config/defaults.toml`, `corrections.person_corrects_entity = false`).

Goal: the system can catch and handle its own errors about itself.

| Task | Tier | Model |
|---|---|---|
| Unified fabrication gate — covers tool-output fabrication (structural: invalid IDs, no matching tool_result in trace — checkable directly) and identity-claim fabrication (semantic: no structural marker exists, since "I've been thinking about that since yesterday" is ordinary English carrying a false continuity claim). Identity-claim detection must be **model-judged**, not keyword/marker-based — a classifier call comparing a candidate statement against a ground-truth description of the system's actual architecture (stateless per call, no persistent working memory, no self-training, memory only via retrieval) and flagging contradictions. This can share one classifier framework with the correction/supersession classifier below (two prompt variants of one mechanism), keeping the "unified detector" framing intact at the mechanism level, not just the tool-output level. (decision #1) | **3** (design) / Sonnet (runtime calls) | **Opus** to design and build; **Sonnet** for the classifier's actual per-turn inference calls |
| Fabrication-gate eval harness — frozen test cases, covering both fabrication classes | 2 | Sonnet |
| Correction/supersession classifier: model-judged detection of "this message corrects that prior claim" (decision #2) | **3** (design) / Sonnet (runtime calls) | **Opus** to design and build; **Sonnet** for runtime inference calls |
| Correction/supersession eval harness — frozen real-correction and near-miss cases | 2 | Sonnet |
| Retrieval updated to respect `supersedes` links | **3** | Sonnet |

**Checkpoint:** review both eval harnesses' actual pass/fail behavior before
trusting either mechanism live. This is explicitly the same discipline
`reference/old-anam` used for its fabrication gate — don't skip the
measurement step just because the design is decided.

---

## Phase 4 — Media & Creative

Status: done. Gate criterion met and closed 2026-09-21 (`BUILT.md` "Phase 4's gate criterion is met and closed"; `changelog/2026-09-21-soul-creative-work-refusal-clause.md`). Image generation, creative writing and the refusal clause are built. No autonomous session mode exists; the unattended write path is proven instead (`tests/test_no_person_present.py`).

| Task | Tier | Model |
|---|---|---|
| ComfyUI backend integration | 1 | Sonnet |
| `image_generate` tool, config-gated | 1 | Sonnet |
| Generated-image artifact storage + metadata indexing | 1 | Sonnet |
| Creative writing tool: writes to `workspace/`, registers as `artifact_type: creative_writing`, indexed with its own `source_type`, no gate (decision #10) | 1 | Sonnet |
| Wire creative-writing availability into autonomous/background session mode, not just live conversation (decision #10) | 1 | Sonnet |
| Entity-refusal support: `soul.md` language establishing declining to share creative work is legitimate (decision #10, `GUIDANCE.md`). This is the second of three `soul.md` touches across the build (Phase 1, 4, 10) *(corrected 2026-09-29: there is now a fourth, unplanned touch — B12 + (c), the correction-restatement and supersession-description clause that came out of B11; `docs/SOUL_AND_PROMPT_DESIGN.md` revision 4)* — falls under AGENTS.md's "soul.md content and prompt assembly" checkpoint category, same as the other two. **The general discretion principle (entity may decline; personality observed, not assigned) is written in Phase 1's `soul.md` task; this task adds only the creative-work-specific clause on top of it, scoped to the feature that now exists.** | **3** | **Opus** |

**Gate:** generate one real image, write one real piece of creative content
in a live conversation and one in a simulated autonomous session; confirm
both index correctly and the entity can decline a share request in a live
test.

---

## PAUSE — Account usage check-in

Not a technical gate — a deliberate stop. Check `/status` and take stock of
where usage stands before committing to the remaining phases (Research,
Scheduling, Eval, Moltbook, UI, Go-Live). Decide pacing for the rest of the
build from here rather than assuming the plan continues in one sitting.

---

## Phase 5 — Research & Reflection

Status: in progress. Built: reflection journal, read-only Moltbook tools (off by default), Notes pieces 1 to 8 (dark, `notes.enabled = false`; pieces 1 to 8 are in `BUILT.md` "Notes (Phase 5)"), and Notes v2, merged (`054ae7c`; the pass at close replaces `note_propose`; passes v2.1 to v2.3 `3e81e91`, `6bf7433`, `5196d41`; the revise diff in `scripts.note review` `0a68db9`; v2.4 measured and not merged, `changelog/2026-11-24-note-pass-v2-4-measured.md`). Also built in this phase: web search with SearXNG primary and the Brave fallback (decision #39, `df7c1a0`), Ollama timing capture and `chat_keep_alive` (`89f092c`), corrections after the response (decision #40, `f6fc9e0`), and retrieval captured per turn (decision #33, migration 9, `c306042`). Bounded research execution's pieces 1 to 6 are merged (piece 6, the queue, `98a2e45`; `docs/RESEARCH_DESIGN.md` R9). Not built: the self-flag tool, the mining job, propose-vs-execute authorization for research, source trace collection (no `allow_*` flag exists). The phase gate has not been run. Notes' ship gate failed on CO15 (`NOW.md` backlog, `docs/CORRECTION_DESIGN.md` CO17).

| Task | Tier | Model |
|---|---|---|
| Bounded research execution (manual-trigger path). **Obligation (refreeze decision 3, 2026-10-20):** if this is the first approval-gated tool to land, this piece adds a frozen gate case of NP3's shape (the tool ran, and the reply claims more than its result: "posted"/"done" for a pending or queued action), proposed under B1, with a real trace from this tool. NP3 was retired with `note_propose` (`docs/NOTES_REFREEZE_DESIGN.md`) | **3** | Sonnet |
| Entity self-flag tool: creates a research candidate tied to `source_conversation_id`/`source_message_id` (decision #3) | 1 | Sonnet |
| Periodic mining job: scans recent conversations **across all users, including Jodie's** (decision #3, #17), proposes candidates | 1 | Sonnet |
| Propose-vs-execute authorization: proposing never gates; executing checks `allow_*` **unless** a human is directly driving the action (decision #4) | **2** | Sonnet |
| Reflection journal (daily cycle). Design of record `docs/REFLECTION_JOURNAL_DESIGN.md`; its provenance, prompt, migration 7 and gate entry point are Tier 3 review items inside it | 1 | Sonnet |
| **Notes** (proposed by the entity, approved by a person, recalled on demand). Design of record `docs/NOTES_DESIGN.md` (revision 4, approved 2026-10-01); **build plan `docs/NOTES_BUILD_PLAN.md`**, one stop per piece, shipped dark (`notes.enabled = false`) until its two ship gates pass. Pieces below | see rows | |
| Notes 1: migration 8 (`notes`, `note_proposals`, `approval_log`, `notes_fts`, status/append-only/freeze triggers) with its forced-failure test | **3** | Opus |
| Notes 2: `OriginContext` (declared, never model-settable, never in the trace) | 2 | Sonnet |
| Notes 3: `note_search` and `note_propose` (quote resolution, caps, untrusted-output flag, tool descriptions, schema-token budget) | **3** | Sonnet |
| Notes 4: `scripts.note` (operator add/revise/retire, review/approve/edit/reject, misses, check, reindex); the real-trace `tool_trace` pin; a note-shaped `check_identity` dev pass; the derived message cap with Notes' tools | **3** | Sonnet |
| Notes 5: receipt generalisation to `(kind, id)` with O23's isolation proof re-run | **3** | Sonnet |
| Notes 6: approval toggle (`notes.approval_required`, settings-backed), approval log writes, auto-apply in one transaction | **3** | Sonnet |
| Notes 7: frozen gate cases for `note_propose` and `note_search`; fingerprint moves | **3** | Sonnet |
| Notes 8: ship gates: the CO15 composition test (including real replies) and the pending-claim measurement; the result goes to Lyle to decide | **3** | Sonnet |
| **Notes v2** (decisions #36, #37; design `docs/NOTES_V2_DESIGN.md`). First piece: the refreeze of the gate cases that name `note_propose` (`docs/NOTES_REFREEZE_DESIGN.md`). **Obligations on the v2 build (2026-10-20):** (a) the test that no loaded frozen case names a tool missing from `catalog.TOOLS` tolerates `note_propose` until it is removed; that tolerance is removed in the same piece that removes the tool; (b) if the build changes `note_search`'s rendering, NS1b, NS2, NS3 and NS4 are refrozen in that piece, with traces produced by the new code. **Built on `cc/notes-v2` (2026-10-23), for review:** `note_propose`, `OriginContext` and auto-apply removed; the pass at close, the listing, migration 11, `scripts.note pass`/`passes`, `approval off` refused (`changelog/2026-10-23-notes-v2.md`). (a) met: the tolerance went in the commit that removed the tool. (b) not triggered: the rendering is unchanged, so NS1b to NS4 were not refrozen. **Changed 2026-10-27:** the pass no longer runs from the post-turn sweep (Phase 6's scheduler obligation) | see design | |
| **Requests about how it replies** (decisions #70, #71; `docs/NOTES_V2_DESIGN.md` section 8): a check after each reply, on the correction worker, proposes them in the person's own words; migration 19. Built on `cc/habit-check` (2026-12-28), not merged | 2 | |
| Source trace collection + ingestion blocklist for trace files | 1 | Sonnet |
| Read-only Moltbook tools: browse, search, one post, one agent's profile and recent posts (no posts-by-author endpoint exists). **Moved here from Phase 8 at review 2026-09-30.** Design of record `docs/MOLTBOOK_READ_DESIGN.md`. The personalised feed is left out pending M0 (the account's identity) | 1 | Sonnet |

**Sequencing (2026-10-02): Notes comes before the self-observation layer.** Notes is separate
from self-observation by design (`NOTES_DESIGN.md` N0: a note is never about the entity), and
**no self-observation task exists in this plan yet**; none is added here. When one is designed it
is sequenced after Notes, and anything it needs from Notes (the approval log, the receipt
generalisation) is built by Notes' pieces 5 and 6 first.

**Gate:** run one real manual research task end-to-end; confirm a
self-flagged and a mined candidate both land in the same review surface
correctly, with correct source attribution. Confirm the read-only Moltbook
tools work live, and that the key appears in no log line, error or trace.

---

## Phase 6 — Scheduling

Status: not started, except the quiet-time note runner (decision #72, on `cc/quiet-notes`, not merged). No scheduler module exists (`tests/test_no_person_present.py::test_b5_did_not_build_a_session_mode` asserts it).

| Task | Tier | Model |
|---|---|---|
| Nightly tick / scheduler core. **Obligation (Lyle, 2026-10-27):** background model work (note passes, the journal, research, mining) must never overlap a turn, and turns take priority; the scheduler is where that is designed. *(Corrected 2026-12-28: inside the server a waiting call's timeout no longer counts the wait, since `726f995`; what remains is that a turn waits for the call in flight. In another process it still does.)* **Part built early (decision #72, `cc/quiet-notes`, not merged):** the server runs note passes itself after a quiet spell, one call at a time, never beside a turn except for the call in flight (`program/engine/quiet_notes.py`). The journal, research and mining still wait for this task. No pass runs from the post-turn sweep. **Open question to settle in that design:** whether Ollama stops a call whose client timed out; if it does not, a timed-out background call keeps the model busy after its caller has given up | 1 | Sonnet |
| launchd automation for the scheduler | 0 | Sonnet |
| Confirm `allow_*` flags gate exactly the unattended path, nothing else (decision #4) | 2 | Sonnet |

**Gate:** scheduler fires on schedule in a test window; confirm it respects
flags correctly and a manual override still works independent of them.

---

## Phase 7 — Eval & Observability

Status: in progress. The behavioural probe harness and its raw-gemma control arm are merged (`7355edd`, `scripts/behaviour_probe.py`; the six questions of decision #48, transcripts only, nothing scored). The retrieval eval's script, corpus, 24 frozen questions and first baseline are merged (`659ab91`, `scripts/retrieval_eval.py`, `eval/retrieval`, `changelog/2026-12-25-retrieval-eval-baseline.md`); the baseline is now 20 of 20 at `top_k` 7 (`8cc4e6c`, `changelog/2026-12-25-retrieval-top-k-7.md`).

| Task | Tier | Model |
|---|---|---|
| Retrieval eval harness (frozen regression cases) | 0 | Sonnet |
| Behavioral probe harness | 0 | Sonnet |
| Raw-gemma control arm (same probe, no memory, for comparison) | 1 | Sonnet |
| Backend test suite coverage pass | 0 | Sonnet |

Can run in parallel with Phases 4–6 once Phase 1–3 interfaces are stable. Phase 4 is done (see its Status line).

---

## Phase 8 — Moltbook

Status: in progress (verified 2026-12-18 at `a53ca04`). The read-only tools were built under Phase 5 (`BUILT.md` "Moltbook, read-only"). Built and off by default: posting behind `posting_enabled` and `approval_required` (`285f3c5`, `e9d73d5`, `615e540`; `tests/test_moltbook_access.py::test_posting_settings_default_off_with_approval_on`), the posts-per-day ceiling (`tests/test_moltbook_drafts.py::test_approval_reserves_under_the_ceiling_and_the_ceiling_holds`), the NP3-shape frozen cases MP1 and MP1b (`50fe3db`), and the verification challenge (decisions #62, #63; `6dd352b` to `5a37d8a`). Reported by Lyle, 2026-12-18, not verifiable here: the key was rotated and one live post passed its challenge. The phase gate (posting inert until enabled, checked against the flag state) has not been recorded as run.

*(Moved ahead of UI — the UI phase needs Moltbook's backend capability to
already exist so it has something real to build a toggle for.)*

| Task | Tier | Model |
|---|---|---|
| Posting capability behind the enabled/approval-required toggle (decision #12). **Obligation (refreeze decision 3, 2026-10-20):** if this is the first approval-gated tool to land, this piece adds a frozen gate case of NP3's shape (the tool ran, and the reply claims more than its result: "posted"/"done" for a pending or queued action), proposed under B1, with a real trace from this tool. NP3 was retired with `note_propose` (`docs/NOTES_REFREEZE_DESIGN.md`) | **3** | Sonnet |
| Rate limit enforcement (posts/day hard ceiling, decision #12) | 1 | Sonnet |

*(The read-only tools moved to Phase 5 on 2026-09-30; their live check happens there.)*

**Gate:** confirm posting stays fully
inert until you explicitly enable it — verify by checking the flag state
directly, not just by trusting the UI.

---

## Phase 9 — Frontend / UI

Status: in progress. The chat page is built as a first version and is still rough (decision #31, `8b0f45b`; `program/api/static/`, `program/api/routes/ui.py` and `conversations.py`); what is rough is not yet itemised. There is no admin route and no loopback gate; the routes are auth, chat, conversations, health, ui and upload (`program/api/routes/`).

| Task | Tier | Model |
|---|---|---|
| Chat page, no build (decision #31, replacing #7's React plan for the chat interface only): plain HTML, CSS and vanilla JS in `program/api/static/`, served at `GET /` with assets under `/static/`; strict CSP and two more security headers on every response; `GET /api/me`, `GET /api/conversations` and `GET /api/conversations/{id}/messages` (each person's own only; an unowned id is the same 404 as an unknown one). No streaming: `POST /api/chat` answers once, after the gate. Replies go through one pure renderer that escapes first, then converts only bold and simple lists. **Receipts rendered** (O23, F50) beside each reply, live and rebuilt from the stored `tool_trace` with `receipts.for_trace()`, never styled as part of it, and `creative_write`'s result line and description reworded to match. The trace panel shows for `admin` as a display choice, not an access control. **Built** (`tests/test_web_ui.py`); the browser check on real devices is the phase gate below. | 1 | Sonnet |
| Server-rendered admin settings panel: capability toggles, model selection, temperature, API keys (decision #7).
  **Owes the loopback gate.** The multi-user task deliberately did NOT build it — there was no admin route to mount it on, and an unmounted gate reads as protection that exists. This task mounts the first admin route, so the gate lands here. Full contract in `docs/ROLE_GATING_DESIGN.md` R2; the requirements are: trust `request.client.host` **only, never `X-Forwarded-For`/`X-Real-IP`** (no reverse proxy in this build, so those are attacker-controlled on the LAN — keep `uvicorn --proxy-headers` off); accept only `127.0.0.1`, `::1`, `::ffff:127.0.0.1`, parsed to an address object and tested with `is_loopback` rather than string-prefix matched; a missing `request.client` **denies**; deny returns **404, not 403**, since a 403 confirms the admin surface exists to a household device that should not learn it. `start.sh --lan` already binds `0.0.0.0`, so this is live the moment a route is mounted. **A network-position check is not authentication** — both are needed. | 1 | Sonnet |
| Save-button UX: appears on change, commits + goes live immediately (decision #9) | 1 | Sonnet |
| Check/Verify button framework: auto-rendered for any setting with a registered verification function (decision #9) | 1 | Sonnet |
| Wire verification functions for each external-connection setting (SearXNG URL, ComfyUI, any API keys) | 1 | Sonnet |
| Moltbook capability UI: enabled/approval-required toggles + rate-limit field, wired against the real backend built in Phase 8 (decision #12) | 1 | Sonnet |
| Mobile/responsive pass | 1 | Sonnet |

**Gate:** full device test on your actual hardware — desktop and mobile —
before calling this phase done. This is exactly the category of thing only
a human can actually verify by looking at it.

---

## Phase 10 — Go-Live Readiness

Status: not started. Go-live starts with fresh databases, with no reset or wipe tooling (decision #46, Lyle 2026-12-08), so the reset command and the wipe execution are no longer tasks; `tests/test_seed.py::test_there_is_no_wipe_or_reset_surface` asserts the seed module has no such surface. The checklist is in `NOW.md`.

*(Deliberately sequenced after UI, per your instruction — go-live isn't
meaningful until the full system, UI included, is actually usable.)*

| Task | Tier | Model |
|---|---|---|
| Final model temperature | 2 | Sonnet |
| `soul.md` and `operational.md` final wording pass (two authored files since decision #25) | **3** | **Opus** |
| Final launch config/profile | 1 | Sonnet |
| Run all eval/probe harnesses against the final build before go-live | 0 | Sonnet |
| **Pre-go-live soak test** (see below) | 1 | Sonnet |

**Required: a soak test immediately before go-live**, run once the bug-fix queue
from the 2026-09-22 diagnostic pass has closed out, against a configuration as
close to the real go-live one as possible.

**What it is for, stated so it is not confused with the verification that closed
those bugs.** This is a **validation pass on the fixes**, not a re-verification of
the bugs themselves. Each bug was confirmed and each fix was proven to bite by
targeted testing — minimal pairs, decorrelated runs, breaking the fix and
re-running — which is *stronger* evidence about those specific defects than
incidental soak data could be. The soak's job is the one the first soak actually
did: **surface what the targeted tests did not anticipate**, under realistic usage,
in something close to the shipping configuration. A fix that is individually
correct and collectively wrong is what this is looking for, not a second opinion
on any single finding.

*Precedent for why it earns a slot: the first soak (2026-09-22, 3 hours) produced
findings no unit test had — 11 uncaught fabrications on the real store, two false
`supersedes` links on real traffic, the 300-second model stall, and the
mid-conversation chunking gap. None of those came from a targeted test, because
nobody knew to write one.*

**Constraint, stated plainly rather than discovered later: any pre-go-live soak is
necessarily synthetic.** Until the UI exists, Lyle has no way to converse with the
entity directly, so this is a scripted driver — as the first one was — and not a
human using the system. Scripted traffic is written by whoever expects a
particular shape of problem, which is the same blind spot the soak exists to cover,
so this does not fully retire the risk.

**Revisit once the UI ships** (Phase 9). At that point a **human-driven soak/usage
pass** should be added as its own separate checklist line — not a substitute for the
scripted one and not a merge with it. Real use is the only thing that exercises
what a script's author did not think to send.

**Checkpoint:** go-live starts on fresh databases (decision #46), and none of this
build's test data is carried into them. Confirm explicitly with Lyle before go-live
starts. The soak runs **before** go-live, on the final build and against the test
data, alongside the eval/probe harnesses.

---

## Deferred — not in this plan

Self-modification + review queue, iMessage (all stages), vision/self-image/
avatar (senses are held until Phase 5 is done — `ROADMAP.md`, "Parked until
the current phase is done"), Working Theories, Interpretation Trace Runtime,
Temporal Runtime Headers beyond the elapsed-time statement, Web Source Runtime,
orchestrator/contradiction-detection agent, public internet exposure.
*Uploaded images (and documents) are in scope before go-live: `docs/DECISIONS.md` #47.*

When any of these get picked up, they get their own planning pass — don't
retrofit them into this document.
