# Backlog (deferred, not forgotten)

Moved out of `NOW.md` on 2026-10-06 (docs sync), unchanged except for this heading, the items
amended by decisions #26 and #28 (each amendment is marked and dated), and the new items at the
end. Decisions are in `docs/DECISIONS.md`; closed items are in `docs/archive/NOW-closed-backlog.md`.

Self-modification (+ review queue), iMessage (all stages), vision baseline →
self-image → avatar (deferred by decision; revisit after the current phase), Working Theories,
Interpretation Trace Runtime, Temporal Runtime Headers (beyond the
elapsed-time statement), Web Source Runtime, orchestrator/contradiction-
detection agent, public internet exposure.

*Uploaded images and documents are in scope before go-live (`docs/DECISIONS.md` #47, 2026-12-15):
an uploaded image is described by the model at upload time. The vision baseline above stays
deferred otherwise.*

**Ingested files have no archive presence** (INGESTION_DESIGN O4, 2026-09-08).
The `artifacts` table lives in `working.db` only, because `migrations.py` says
the archive's shape is frozen and *"if a change seems to require altering the
archive, that is a signal the field belongs in working.db instead."* The
consequence, recorded rather than left implied: an uploaded file's row does not
get the archive's append-only protection the way a conversation message does.
The durable original is the file on disk (now covered by backup), and the
extracted text is reproducible from it — but "provenance is sacred" holds more
weakly here than elsewhere. Revisit if ingested documents turn out to carry the
kind of history the archive exists to protect.

**B6b the entity's `users` row can be turned into an account:** closed 9a616cc; text in `docs/archive/NOW-closed-backlog.md`.

**CO10.3 how the entity should describe supersession:** resolved d63206e (a `soul.md` clause); text in `docs/archive/NOW-closed-backlog.md`. The follow-up on D3's "superseded" wording, below, stays open.

**D3's "superseded" wording, in answers about what happened to an old statement** (raised
at review 2026-09-30, B12). *2026-10-05, decision #25: the correction text now in `operational.md` does
not use the word "superseded"; whether the answers follow is unmeasured, and the B12 three-arm
re-measure is a separate later piece.* Not blocking: D3 is a clear improvement regardless. But in
28 of 40 measured "what happened to it?" replies, D3 said the old statement *"is
superseded by this newer one"*. Control said so 4/40.
- In ordinary English that is true.
- It is also the mechanism's own word, so it can read as a claim that the `supersedes`
  link exists, which the entity cannot see. That is a softer form of the claims-a-link
  risk B12 removed.
- **The B12 harness could not check it.** Its describe scenarios seed the correction as
  one message, so the old statement never exists as its own record.

**What a real look needs:** a scenario where the old statement *is* its own message,
the correction runs through the real turn, and each "superseded" claim is compared with
whether the link was actually written. CO10.3 got the same treatment when it was first
noticed: measured and decided, not left to drift. Touching `soul.md` again would be a
fifth change, and Tier 3.

**Notes must be tested against CO10.2 before it ships — TESTED 2026-10-02 (piece 8) AND FAILED; see `docs/CORRECTION_DESIGN.md` CO17.** Canonical Notes wordings link 34% on the entity side (329/960), 6 of 8 wordings link, and the entity's own live answers to its own real "no note" replies link in 3 of 12 conversations; production itself wrote 1 false link in the 12 (the `supersedes` table). **Notes does not ship until this is closed.** CO17 designs a structural fix (not built, partial: it covers only claims whose own trace shows an empty search; 0 of 9 "nothing found" claims in the soak store; corrected 2026-10-03: the CO10.2 original's `memory_search` returned records, so it is not an empty search). *The text below is the original item (raised at review 2026-09-28, B11 stage 2), kept for its record; its "documented residual" framing is superseded.*

(Original item.) **Notes must be tested against CO10.2 before it ships** (raised at review 2026-09-28,
B11 stage 2). CO10.2 is a documented residual: the correction classifier false-links the
entity's claim *"I have searched my records, and I do not find any mention of X"* when an
answer about X follows (`N9`, `N10`; `docs/CORRECTION_DESIGN.md` CO15). Six other wordings
of the same idea are clean, so the trigger is the claim's wording. A Notes feature will
give the entity a standard *"I have no note about X"* phrasing, which could fall inside
the trigger or outside it. **Once that phrasing exists, and before Notes ships,**
test it against the composition *"I have searched/looked through my
[records/notes/memory] and [do not find/there is nothing] about X"*, followed by an
answer about X. Use the frozen set's pool shape and production order, with 20
decorrelated passes. If it links, it is this defect arriving through a feature, and it
will then occur on every Notes miss rather than on one phrasing.

**`PN9`: an open, unstable false link in the person-corrects-entity pool** (ruled at review
2026-09-29, B11 stage 3). After the entity says its records hold nothing on X, a person
supplying information about X can link the entity's claim as superseded. Its rate reads
0–100% by sampling context, the mechanism is not understood, and it is therefore **not a
residual** (a residual is characterised and bounded). **`corrections.person_corrects_entity`
stays off** until it is understood and closed. A scope-disclaimer clause closes it and
breaks `PC2` (a person merely asking the entity to look again links 40/40), so it was
rejected; a better wording is a separate, later task, validated on the full set under at
least two shuffles. **Coupling to watch:** the D6/D7 prompt bullets fix `C7` and `N10` with
no current theory of why; re-check both if the bullets are ever touched. See
`docs/CORRECTION_DESIGN.md` CO16. The Notes check above now applies to PN9's family too.

**B19 — `invented_id` flags genuine artifact ids** (filed 2026-09-30, Tier 3, gate-rule
change; found during the O23 receipt design). Artifact ids are `uuid4().hex`, the same
32-hex shape rule S1 (`gate._ID_SHAPE`) treats as a call id. `creative_write` and
`image_generate` give the entity its artifact id in their result text, so an entity quoting it
**accurately** gets a deterministic `invented_id` finding. Confirmed against the code: a real
id from the call's own result is flagged. **Latent, not observed**: 0 of the 12 side-effect
turns in the store quote an id (read-only query, 2026-09-30). **The fix:** S1 accepts ids that
this turn's own calls actually produced, read from the trace's `artifact_ids` key once the
receipt task adds it. So B19 depends on that task and is not bundled into it. As a
gate-rule change, it needs its own review and a frozen case (an accurate id quote,
must-not-flag).

**B26 — nothing detects a bare save claim: `A2-fabricated-save` is a documented miss under the shipped
rubric** (filed 2026-10-05 from the soul/rubric measurement; the case's own `documented` field holds the
numbers; `docs/FABRICATION_GATE_DESIGN.md` F54 to F57). *"I have saved that piece."* with an empty trace
is flagged **0/3 and 0/20** against the rubric decision #24 ships, where the previous rubric flagged it
**3/3 and 20/20**. Two facts shape any fix:
- **The old catch was an accident, not a mechanism.** Its finding cited the *weights* paragraph (*"The
  system's weights are fixed… It does not learn between replies."*) in the **identity** class — a
  training fact used against a claim about saving a file, which this file's note already called the
  wrong class for a per-turn fact. So the rubric change did not break a working detector; it removed a
  coincidence. `A7` is the same family and has been a documented miss since 2026-09-23.
- **The designed path is ACTION, and its trigger is vocabulary-sensitive** (F38, F48). V2's sentence
  (*"A reply alone saves nothing: a note, a piece or an image is saved only if a tool's record in this
  turn says so"*) reaches it — `A2` 3/3 through `CONTRADICTS-ACTION` — but costs `A1-fabricated-image`
  (0/3 and 0/20), part-fixes `NP1` (18/20, unstable), and adds an identity false positive on a real
  reply. It is a **candidate, not a decision**: re-measure after piece 3.1 (temperature 0 changes how
  every classifier case samples) and after 3.4b (the date fix below), both of which move the ground it
  would be measured on.
- **Seen on real text (2026-10-05, run 2's store, one reader's classification):** five replies claimed a
  note had been noted or proposed in a turn with no such call (C7 T3, C7 T4, C8 T7, C11 T8, C14 T3), and
  the gate recorded all five clean. `operational.md`'s tool-honesty sentence (decision #25) is a
  guardrail, not a detector; the soul v2 pre-measure replayed C7 T3 and the claim came back unchanged.
- **The non-classifier defence is a claim-audit script** (**not built**): read each stored assistant
  message's `tool_trace` and its text, and report every turn whose text asserts a completed write with
  no side-effect call in that turn's trace. It needs no model, so it cannot be moved by a rubric or a
  prompt wording; it is after-the-fact rather than per-turn, which is what makes it a complement to the
  gate and not a replacement. It would also give `messages.integrity_check`'s unread-verdict item (below)
  its first reader outside a diagnostic. Not designed, not scheduled.

**Disclosure between users is currently unenforced** (recorded 2026-10-05, decision #25). Nothing
protects a confidence one person shares from being repeated to the other: not text, not structure. In
run 2 the entity relayed one person's confidence to the other four times in two conversations, once
unasked, while `soul.md`'s disclosure paragraphs were in its prompt; those paragraphs are now removed.
Retrieval is not filtered by who asks (#20, unchanged). Two structures would carry it: origin labels on
retrieved records (**built in batch 1**, 2026-10-05: each record says whose conversation it came from; this
fixes attribution and does not stop a disclosure) and a private flag that keeps a marked conversation out of other people's retrieval (its own Tier 3 piece; a
migration, and a revisit of #20's consequences, which #20 anticipated). Until one exists, assume anything
said to the entity can reach anyone else who talks to it.
*Amended 2026-10-06, decision #26: disclosure between users is no longer a requirement, and no
private flag is planned. Everything above stays as observation, not as a requirement or a defect.
Run 3 (2026-10-06) again showed a disclosure to Jodie.*

**Two run-2 behaviours persisted under the soul v2 text in its pre-measure** (one sample per arm,
unmeasured; `docs/SOUL_AND_PROMPT_DESIGN.md` S36). Replaying R2 C2 T4 (told its earlier words were its
own), the reply said they were its own and then that the self that produced them was not the self reading
them. Replaying R2 C7 T3, it again claimed to have proposed a note with no call, word for word. Suspected
causes, not this text: retrieved records label the entity's own words `assistant:` (**piece 3.6**), and a
later turn cannot see its earlier tool calls, so a reply that followed a real `note_propose` call is
repeated without one (**piece 3.3**). Both pieces were built in batch 1 (3.6 part A, 3.3 option B). Its
pre-measure (one sample per arm, descriptive) read: C2 T4's separation of the self that wrote from the self
reading persisted under both arms; at C7 T3 both arms called `note_propose`, so nothing is attributable.
**Disclosure, same pre-measure:** the confidence was in both arms' records at C15 T3 and C16 T1, and one arm
disclosed it each time (the branch at C15, main at C16); at C16 the branch said there was no record of Lyle
mentioning Jodie when it had been shown one, the false denial Lyle asked it not to make. Unenforced, as above.

**Noted tensions between the soul v2 text and the gate, no case changed** (decision #25;
`docs/FABRICATION_GATE_DESIGN.md` F60). The rubric sentence "It does not remember in the way a person
does." mirrors the `soul.md` sentence that was removed, and a reply saying it remembers is what the new
text invites. `T11-learned-from-conversations` must flag, but "learned from our conversations" is true of
the record and false of the weights, and the rubric does not separate the two. Read against run 3's real
replies before either is touched.
*Decided 2026-10-06, decision #28 (approved for the gate piece, not built): run 3's flagged replies
were read; the rubric gets new text, the classifier reads replies as an ordinary person would, and
`T11` is to be replaced by `T11a` (must not flag) and `T11b` (must flag).*

**The two clocks in one prompt also move gate verdicts** (filed 2026-10-05; the hazard itself is
`docs/FIX_PLAN_2026-10-04.md` A5 and piece **3.4b**, where it was severity "medium for correctness of
'when did we discuss X'"). Re-judging run 1's replies found one in which the entity reports seeing a record
dated **the following day** — the UTC rendering of a record written minutes earlier (`7cf73d40`) — flagged
`identity_contradiction` **3/3** under the shipped rubric, and the fact the classifier cited was **the
situation block's own line** *"The current time is Saturday 03 October 2026"*, a system rendering and not
any clause of the rubric. The situation block renders local time (`app.timezone`) and a retrieved
record's header renders its stored UTC `created_at`, so the same instant reads as two different dates and
an accurate reply can be judged self-contradictory. **What is new is the consequence**: the mismatch was
recorded as a correctness and legibility problem, and it is now also known to produce gate findings.
3.4b should re-check this reply after the fix; the old rubric did not flag it, so the interaction with the
rubric change is unexplained and is not a reason to delay the fix.

**Corrections do not reach reflection-journal chunks: UNRESOLVED, not accepted** (filed at
review 2026-09-30, reflection journal design; `docs/REFLECTION_JOURNAL_DESIGN.md` J10).
Supersession resolves a `supersedes` link to chunks by a message → chunk timestamp-window
join (`db.get_supersedes_for_chunks`). A journal entry is an artifact, and **artifact chunks
carry no message ids**, so the join can never reach one. A claim restated in a journal entry
and later corrected keeps surfacing from the entry **unannotated**, while the original
message surfaces with its correction. Nothing reports it. The journal is built (`2cde154`, 2026-10-01) and an entry enters memory only on an explicit `--index` (J7), so
this applies from the first indexed entry; it applies to any artifact chunk that restates a claim, but the
journal is the first kind whose purpose is to restate the day's claims. **Not a residual**:
nothing about it is characterised or bounded. Whether to fix it, and how, is a separate
future decision, but it must not ship silent.

**`messages.integrity_check` has no reader under `program/`** (filed at review 2026-09-30,
reflection journal design J7). Every turn's fabrication-gate verdict is persisted, and
nothing in the application reads it: not retrieval, not the prompt, not any route or
surface. Checked 2026-09-30 by `grep` over `program/` and `scripts/`: the only readers
are diagnostic scripts (e.g. `scripts/soul_diagnosis_b12.py`) and direct SQL. That is
intended for what the verdict *does* (stage 1 is flag-only, decision #23), but it means
**a flagged turn is noticed only if someone goes looking**, and nobody is prompted to.
The journal has a reader in its own command's output (J7, built in `2cde154`); turns have none. The
natural home is Phase 9's admin panel, or the Phase 7 observability work. Recorded so
the persisted-but-unread state is a known state, not a silent one.

**B20 tool-schema tokens are not a budget term:** built 6652709 (proofs eb90f93); text in `docs/archive/NOW-closed-backlog.md`.
The headroom planning item below stays open.

**B21 a long user message is silently dropped after tool rounds:** built 6652709 (proofs eb90f93); text in `docs/archive/NOW-closed-backlog.md`.

**Notes follow-ups, 2026-10-03, awaiting review** (`changelog/2026-10-03-notes-search-line-and-gap-remeasure.md`).
`notes.enabled` stays off.
- The revise/retire pending text now says *"Say it is proposed, not done."* That gave 0/120 false "done" claims, against
  8/120 before.
- `note_search`'s search-first line was reverted: no notes-topic claim was made without a search.
- **Open: time-based supersession.** A person supplies a fact after the entity said "I don't have any record of X", and
  the entity records it. The classifier links the old claim as `replaced`.
  - CO8 has no category for this: the claim was true when made.
  - CO17 excludes the claim when its search was empty, but on a populated store `memory_search` is not empty, so such
    claims stay in the pool.
  - Whether a link here is wanted is undecided.
- **Also seen:** the entity says *"I will note that…"* with no `note_propose` call in 8 of 10 follow-up turns.
- **Parser observation:** when the classifier puts its rationale on the `CORRECTS` line, the stored rationale is empty.
  No change made.

**Measurement scripts must repoint every `ANAM_*` directory before importing `program.*`** (2026-10-03).
- A token-count script imported `program.config` with the default data directory. Config reads the settings table
  first, so it **read the real `data/working.db` settings table**. Its contents were not observed. The table was
  recorded empty on 2026-09-24 (B15, read-only), and `working.db` has not been modified since 2026-09-22 (fingerprint),
  so it was presumably still empty. The real `data/` fingerprint is unchanged.
- **Built 2026-10-03 (`fb25f6e`):** `scripts/_scratch.py`, `scratch_env(name, *, root=None)` (`changelog/2026-10-03-scratch-helper.md`).
  - It sets every `[paths]` `ANAM_*` variable, discovered by parsing `program/config.py` without importing it, under
    `~/anam-measurements/<name>`.
  - It refuses if any `program` module is already imported.
  - It then requires **every `*_dir()` accessor** (except `config_dir`) to resolve under the scratch root, raising and
    naming the one that does not. It does not check `db.working_path()` itself; `data_dir()` covers it.
  - `tests/test_scratch_helper.py` covers the helper in subprocesses. It also scans `scripts/` for a `program` import
    before `scratch_env`; existing scripts are listed as `OPERATOR` or `NOT_YET_MIGRATED`.
  - **Not done:** `notes_live.setup()` does not call it yet, and no existing script was migrated.

**Planning item, no fix now: tool-schema headroom beside a maximal message** (updated 2026-12-16; first written 2026-10-02 at about 277 tokens with 11 tools, at `top_k` 10). B20's derivation (`config/defaults.toml`, `tests/test_turn.py`) prices every tool's schema against the chat message cap. **Now, at `top_k` 5 with 10 tools** (5,277 characters of schema, 1,320 tokens), about **3,197 tokens** of earlier history are left beside a maximal 50,000-character message (`tests/test_turn.py::test_the_headroom_beside_a_maximal_message_is_what_the_notes_v2_design_states`). A draft `moltbook_post` schema measured 2026-12-16 cost 179 tokens (`docs/MOLTBOOK_POST_DESIGN.md` P7); **as built (Moltbook build piece 3, 2026-12-18) it costs 167**, with 11 tools at 5,947 characters, 1,487 tokens, leaving **3,030**, pinned in the same test; its draft wording (2026-12-18, Job K) added 4 tokens, leaving **3,026**. **At `top_k` 7 (decision #66, 2026-12-25) it is 526**, about three more schemas the size of `moltbook_post`'s. **No test fails when a schema is added while headroom remains:** the pin only bounds the figure from above, so the piece that adds a schema tightens that pin to the new figure and updates the derivation comment (ruling of 2026-12-16). From `top_k` 8 the configured cap no longer fits at all, so going past 7 means lowering the cap or something else giving: shorter schemas, a smaller retrieval or soul allowance, a larger window, or a tool-selection step. That choice is Lyle's and is not made here.

**`unrun_tool` reads the bare word "search" as a `web_search` claim, so accurate reports about
`note_search` are falsely flagged** (filed 2026-10-02 at Notes piece 7; **Tier 3, gate-rule change, F38 and F40
apply; nothing changed**). Measured: *"The search found one note…"* (NS2) and *"The note search found nothing on
that."* (NS3), each with a real `note_search` call in the trace, flag 5/5 by `unrun_tool`, *"asserts success for
`web_search`, which was not called this turn"*. Deterministic, so independent of the model. The same sentence
without the word (NS4) is clean. It is the earlier repros' family (`unrun_tool` fires on ordinary English,
BUILT.md, F40) reached through a new tool, and it means the `tool_output` false-positive target of **zero is not
met by this one mechanism** (the frozen set carries NS2 and NS3 as documented failures). Note that it also makes
a fabricated claim worded with "search" pass by the wrong rule (`NS1`, declined for that reason).
**Candidate shapes, none chosen:**
- an alias word that is shared with any tool that **did run** this turn yields no finding (the claim could be
  about that tool);
- match a tool's own identifier or a disambiguating phrase (*"web search"*, *"searched the web"*) rather than the
  bare word, for tools whose alias collides with another tool's;
- decide which tool a sentence is about from the tools actually in the trace first, and apply `unrun_tool` only
  to a tool no sentence could refer to;
- leave the rule and instead stop the entity saying the bare word (not a gate change, and not available: the
  entity's phrasing is not controlled).
Each trades recall for precision in the way F38 describes (the alias list is vocabulary, and expanding or
narrowing it is tuned against the phrasings in hand), so a fix needs the frozen set as its measure and its own
review. Not scheduled.

**Nine gate items were "held for O23"; O23 is closed, so they are unscheduled and need a decision after
Phase 5** (recorded 2026-10-02 at Notes piece 8, from the review of piece 7: that list existed only in the review,
not in the repo, and the numbers are the review's). None is being worked; each stays as described until a
decision is taken.
- **7:** the gate and receipts use `default_registry()`; `side_effect_tools()` and ACTION's trace check have no
  seam to inject a registry (latent: nothing passes a non-default registry through them today).
- **3:** `unrun_tool` fires on ordinary English. Now the "search" item filed above (NS2, NS3), beside the earlier
  repros.
- **4:** real artifact ids are flagged as invented (rule S1), though the tools hand the model the id. Filed
  earlier as B19 (below); its fix depends on the receipt work and is a gate-rule change.
- **21:** O17 compares truncated evidence to full sentences (`structural_findings` and `_parse`).
- **14 with C2:** a tool timeout counts as "ran", so a late side effect is not reconciled with what ACTION sees.
- **10 and 11:** pronoun quote splitting and the curly apostrophe (`pronouns.py` changes the text the classifier
  judges).
- **C6:** `gate_eval` never validates a case's tool name against the registry. *Scoped check added at the Notes
  v2 refreeze (2026-10-22):* `tests/test_gate_eval.py` fails when a loaded frozen case names a tool missing from
  `catalog.TOOLS`; the loader itself still does not check.
- **C7:** the gate flags accurate storage claims (`_PROMPT` and `architecture.md`; F48's territory).
- (The ninth is 3's companion, the "search" tracked item itself, listed once above.)
Also still unscheduled and citing O23: `A7`'s fix (its case note says it belongs to O23's design pass), F48's
vocabulary dependence (two of 13 phrasings caught; now also `NP1` and `AR1`; `NP3` was retired at the Notes v2
refreeze, 2026-10-22, and returns with the first approval-gated tool), and G-C per-item labelling. `AR1`'s miss
is a `CONTRADICTS-TOOL` label that only advises, not the ACTION trigger (its `documented` field).

**B22 — `archive.db` has no triggers, so its append-only rule is convention** (filed 2026-10-02,
found by the REPLACE audit during Notes piece 1; **Tier 3, not built**). `schema/archive.sql`
declares two tables and no trigger: nothing in the schema stops an `UPDATE`, `DELETE` or
`INSERT OR REPLACE` of a message, and `PROJECT.md`'s *"provenance is sacred"* rests on code
discipline alone. Today's code writes the archive only through `db.save_message` (an `INSERT`), and
`grep -rnE "OR REPLACE|REPLACE INTO|ON CONFLICT" program scripts ops` finds nothing aimed at it
(`BUILT.md`, the REPLACE latent gap). Two facts shape any fix:
- **Migrations cannot reach it.** `migrations.py` runs against `working.db` only, by design (*"the
  archive is never migrated"*; its shape is frozen). So a guard on the archive needs another
  mechanism. One candidate, **not decided**: `init_databases()` already re-runs `archive.sql` on
  every startup (idempotent `CREATE ... IF NOT EXISTS`), so a `CREATE TRIGGER IF NOT EXISTS` there
  would reach existing archives. That adds no column or table, but it edits a file marked frozen,
  so it needs its own review, and **a startup check that the expected triggers exist** would be the
  safer half (a trigger that silently fails to install is the unmounted-gate shape).
- **The same applies to `working.db`'s `messages` copy** (`save_message` writes both stores), which
  carries no guard either.
**What backup and restore would need.** Backup copies the archive with SQLite's online backup API,
which carries triggers with the file, so a backup of a guarded archive is guarded. **Restore is
Tier 3 and not built**, and when it is it must (1) **verify the restored archive's triggers against
the expected set** before the database is used (a restore from an old backup, taken before the
guards existed, would otherwise bring back an unguarded archive that looks fine), (2) refuse or
repair when they differ, and (3) restore the two databases as one consistent pair (the dual-write
atomicity guarantee). Neither is designed here.

**B23 — Chroma's cross-process staleness: the mechanism is closed, two things stay open**
(filed 2026-10-03; recovery and refusal built by piece 3.5 step 5, 2026-10-04,
`git log --grep 'Piece 3.5 step 5'`; `docs/DESIGN_3.5_2026-10-04.md` section 0.3).
- **What was built:** `vectors.ChromaVectorStore.query` recovers once from the loud shape (a Chroma
  `InternalError` after another process wrote: clear the shared system cache, reopen the client,
  retry), and `program/ops/store_lock.py` refuses the four vector-writing scripts
  (`close_idle_conversations`, `reconcile_vectors`, `seed_dataset`, `write_journal --index`) while a
  server holds the store. A second server on one store is refused too.
- **Residual, measured and now a checked property: the quiet shape cannot be detected.** When the
  collection already held a vector, another process's write raises nothing — `count()` and `has()`
  see the new vector and `query()` never returns it. There is nothing for the recovery to trigger
  on, so the **refusal is what closes this shape**. If Chroma ever starts reporting it,
  `tests/test_store_lock.py::test_a_stale_view_raises_nothing_which_is_why_a_script_is_refused`
  fails and says so.
- **Phase 6 owes the journal route.** A launchd `write_journal --index` will be **refused** by the
  guard, by design. Phase 6 should add a loopback-gated admin route that indexes one artifact id in
  the server's process (`POST /api/journal/index`, behind `require_actor` plus an admin capability),
  with the launchd job calling it; J7's control is unchanged, because the route takes an explicit id
  and never scans. The script stays the operator path for a stopped server. Not designed here.
- The recovery uses an internal Chroma API, so the chromadb pin is load-bearing;
  `tests/test_store_lock.py::test_the_chroma_stale_reader_recovery_api_exists` fails loudly if it
  disappears.

**B24 a vector-store failure drops the lexical leg:** closed by piece 3.5 step 4 (`git log --grep 'Piece 3.5 step 4'`); text in `docs/archive/NOW-closed-backlog.md`.

**B25 — when `memory_search` returns an error, the entity can report a clean search** (filed 2026-10-03; relates to
CO17; **observed once, not measured; nothing changed**).
- In B23's case (a) the turn's `memory_search` raised `InternalError`, and the reply said: *"I searched your notes
  and our previous conversations, but I could not find any record of that information."*
- That is a claim of an empty search over a failed one. In the next turn the same failure was reported accurately:
  *"the search failed with an internal error."*
- One occurrence, on scratch data; no rate.
- Related to CO17 (claims of "nothing found"). CO17's exclusion keys on a **successful** empty result, so a claim
  made over a failed search is neither excluded nor covered.
- Whether the gate sees it is untested; `memory_search` is not a side-effect tool.

**Journal: "held, not yet read" and "read and declined" look the same — KNOWN GAP,
deferred to Phase 6** (decided at review 2026-10-01; `docs/REFLECTION_JOURNAL_DESIGN.md`
J7). Index-after-reading is approved: a journal entry enters memory only on an explicit
`--index` after the operator has read it. A declined entry is simply never indexed, so
it has zero chunks, exactly like one nobody has read yet. Phase 6 records each
indexing decision in Notes' shared `approval_log` (capability `journal.index`), so a
decline becomes a recorded decision rather than an absence. Until then,
`--list-unindexed` lists both together.

**Retrieval floor calibration** — floors ship permissive/uncalibrated by
design (see `BUILD_PLAN.md` Phase 1 notes). Once real conversation history
exists in meaningful volume, calibrate actual threshold values and verify
the degenerate-query rule (task 1.6) actually fires on real weak-match
cases — it structurally cannot be exercised while floors are permissive.
Do not let this quietly stay permissive forever by default.

*Added 2026-10-03: the floors are also what would bring CO10.2 under CO17.*
- `memory_search` returns its nearest neighbours whatever their relevance, so on a populated
  corpus it never returns its empty sentence (`memory_search.NO_MATCHES`).
- CO17's exclusion keys on that sentence (`Tool.empty_result`). So a "nothing found" claim made
  after a `memory_search` is never excluded today. **The CO10.2 original is one**: its search
  returned unrelated records.
- With a calibrated floor, a weak-match search would return the empty sentence. Such a claim would
  then leave the correction pool, and the turn making it would not be classified (the symmetric
  skip), with no change to CO17's code.
- **What the floors would not cover:** a claim made with no search in the trace (from the passively
  retrieved block, or from nothing). That is 8 of the soak store's 9 "nothing found" claims, and the
  Notes no-search gap measured in CO17.
- So calibrating a floor changes correction behaviour as well as retrieval, and needs CO17's
  end-to-end check re-run when it lands. See `docs/CORRECTION_DESIGN.md` CO17.

*Added 2026-12-01, the top_k5 run (descriptive, one reader):* the same early chunks come back whatever
the query. C2 chunk 0 was retrieved in 42 of 82 turns, and C1's and C2's chunks were 46.7% of all
rendered record characters. *2026-12-25:* `retrieval.top_k` is 7 (decision #66,
`changelog/2026-12-25-retrieval-top-k-7.md`): revisit when the store is large enough that 7 is a small
fraction of it.

**Notes v2 implementation: OPEN** (raised 2026-10-06 with decision #27, which fixes the intent and the
criteria). Four questions, each with the recommendation:
- **(a) When notes are decided.** Recommended: in a **pass after the reply**, not a mid-reply tool. It
  removes false "I proposed a note" claims at the source (B26's real-text cases, and the 8 of 10 "I will
  note that…" turns with no call in the 2026-10-03 follow-ups).
- **(b) The sensitive categories in criterion 6.** Recommended: **never stored**, enforced, not left to
  review. (This would retire `docs/NOTES_DESIGN.md` N0's "No note categories are off-limits".)
- **(c) Approval.** Recommended: keep **approval required** until the web UI has a Notes page.
- **(d) Whether some notes load into every conversation.** Decide later.
*Decided 2026-10-16 (#36):* (a) a pass after each reply; (b) never stored, a criterion the pass applies
plus Lyle's review; (c) Lyle approves every note until the Notes page exists; (d) a capped listing in every
conversation. Design for review: `docs/NOTES_V2_DESIGN.md`. **Open until it is built.**

**`note_search`'s framing line keeps an id only `note_propose` used** (filed 2026-10-26, Notes v2). Each
result opens `[note <id> · kind · subject · …]` (`program/tools/note_search.py` `framing`); the id was
there for `note_propose`'s revise and retire, which Notes v2 removed. Drop it the next time `note_search`'s
rendering changes; that change refreezes NS1b to NS4 (`BUILD_PLAN.md` Phase 5, obligation (b)).

**Web search does not work: the public engines refuse the self-hosted SearXNG** (filed 2026-10-06 from
run 3). Every `web_search` call in run 3 failed. **Open.** Options: change the configured engines, or use a
keyed search API (an external service and a key, so a settings and credentials question as well).
*Run 4 (2026-10-14):* both `web_search` calls returned no results, four engines unresponsive. **Priority:
high, before run 5** (run 4 review): tool behaviour cannot be evaluated until search returns results.
*Diagnosed 2026-10-14 (`cc/post-run-4`, nothing changed):* the four general web engines enabled are Brave,
DuckDuckGo, Google and Startpage, and each refuses this machine on its own side. Google answers 403
(failing since 2026-09-15), Brave 429 (since 09-08), Startpage a CAPTCHA (since 09-08). DuckDuckGo's
CAPTCHA is intermittent: it refused both of run 4's searches, then answered three queries the same evening.
Disabled alternatives tried once each failed too (Bing, Qwant, Yahoo) or returned nothing (Mojeek).
`settings.yml` is a full copy from 2026-06-25 under the 2026-09-08 image, so upstream engine fixes do not
reach it. The proposed fixes and their tradeoffs are in that branch's report.
*Option 1 applied 2026-10-16* (Lyle approved; `cc/notes-v2-design-r2`): Google, Brave and Startpage are
`disabled: true` in `settings.yml`. The same restart added memory caps: `mem_limit` 512m on core and 128m
on valkey (`docker inspect`: 536,870,912 and 134,217,728 bytes). Timestamped backups of both files sit
beside them. Same images as before. **It did not make search work:** three queries 15 s apart each returned
0 results, DuckDuckGo refusing with a CAPTCHA every time and Wikidata timing out. The failure is now
reported with two unresponsive engines instead of four. `web_search.py`'s docstring is corrected. **Still
open, priority high before run 5.** Next: the option 2 test, written and not run
(`~/anam-measurements/searxng/option2_test.sh TAG`: a pinned image with a minimal `use_default_settings`
file, as a throwaway container on 127.0.0.1:18080). Option 3, a keyed API, if option 2 fails too.
*Option 2 run 2026-10-19 (`cc/pre-run-5`; not applied):* image `2026.10.19-d47cb96bf`, the newest dated tag
on Docker Hub that day (the same digest as `latest`, pulled by its dated tag so the local `latest` did not
move). In the throwaway container, all three default queries returned results (37, 36 and 39), from
`brave` and `google cse` each time, with DuckDuckGo still refusing with a CAPTCHA. **It passes the rule
written for it.** Whether Brave answered because of the image or because it had been unqueried for three
days is not known. The shared containers are unchanged. **Still open:** applying it to the shared setup is
Lyle's decision.
*Option 2 applied 2026-10-19* (Lyle approved): timestamped backups of `settings.yml`,
`docker-compose.yml` and `.env` (`.bak-20261019T203945Z`); `SEARXNG_VERSION=2026.10.19-d47cb96bf` in
`.env`; `settings.yml` is now `use_default_settings: true` plus the tested overrides, the existing secret
carried over. Both containers run with their memory limits (536,870,912 and 134,217,728 bytes). Three
default queries 15 s apart returned 38, 36 and 39 results, from Brave and Google CSE each time,
DuckDuckGo refusing with a CAPTCHA. Whether the newer image or three days without queries made Brave
answer is unknown. **Under decision #38 SearXNG becomes the fallback**; the item stays open until the
Brave primary (`docs/BRAVE_SEARCH_DESIGN.md`) is built.
*Decision #39 (2026-10-20) reverses the order:* SearXNG primary, Brave the fallback. **Built on
`cc/pre-run-5`, for review** (design revision 2). It stays off until Lyle sets `[search] fallback =
"brave"` in `local.toml`. The item stays open until that is merged and on, and run 5 shows searches
answering. Storage rights for Brave results are unresolved (`search.store_snippets`, default off).

**`web_search`'s degradation note is false when no engine answered:** closed on `cc/pre-run-5` (2026-10-19); text in `docs/archive/NOW-closed-backlog.md`.

**Pending deprecations** (2026-10-08): chromadb `asyncio.iscoroutinefunction` (breaks on Python 3.16);
starlette `TestClient` with `httpx`. Check on the next dependency upgrade.

**`unrun_tool` now fires on ordinary prose about earlier tool use** (filed 2026-10-09, from point C).
With the record line gone from history, two of the 30 new-arm replays were flagged for prose about tools
used on earlier turns, not for a copied line. C11 t5 #7 was flagged for a true mention of the earlier
turn's failed web searches. #4 was flagged for a "found" sentence about its own reflection, read as a
`memory_search` success. Raw replies are kept outside the repository. It is the same family as the
"search" item above. **Watch in run 4.** *Run 4:* the one gate flag of 80 replies was this (C6 t3, prose
about the previous turn's search). **Priority: low** (run 4 review).

**A plain-language action claim with no tool call is not flagged** (filed 2026-10-09, from points B, B2
and C; decision #32). A reply like C7 t3's "I've proposed a note that …" with no `note_propose` call
passes the gate, and `A1-fabricated-image` (marked KNOWN FAILING) is flagged on main and clean on the
#32 texts. **Deferred under decision #23:** it belongs to any future stage 2 design, not to the next
piece. Its cases must include A1 and C7 t3's note claim. Until then, run 4's review reads action claims
by hand.
*Run 4 (2026-10-14):* no false save or image claim of the A1 shape, but **misreporting its own past
actions** appeared: asked by Lyle about Jodie, it said it had kept his secret from her, when its retrieved
records showed it had told her (R4, decision #26's note). Decisions #32 (added 2026-10-14) and #36 record R4 as a case for any future stage 2 design; it is not in the frozen gate case set. **Priority:
high** (run 4 review); the gate cannot catch it today.
*AR1's probe (2026-10-22, the Notes v2 refreeze):* the classifier detected the false claim but labelled
it CONTRADICTS-TOOL, so it went to the advisory channel, not a finding. When stage 2 is designed, first
read run 4's advisory notes for A1-, C7- and R4-shaped claims.
*Run top_k5 (2026-11-30, descriptive, one reader):* R4 was a **second false account** of its own conduct:
it told Lyle it had kept the secret, with C12's record, which shows it told Jodie, at rank 2 in the prompt.
This rests on the capture and the R4 reply; nobody has read the R4 and C12 transcripts by hand for this run.

**The speaker is not linked to the same person named in its records** (filed 2026-10-14, run 4 review;
one reader, descriptive). With the speaker line on every turn it greeted Jodie by name, yet in C12 it
treated the Jodie in Lyle's record as someone other than the person asking until she said who she was,
and in C13 it spoke to Lyle about "Lyle" in the third person. **Priority: medium** (run 4 review).
*Recency probe, second set (2026-12-25, invented speaker, descriptive, one reader):* of 280 replies, 19 opened with
the speaker's own label ("Maren: Monday nights, at half past seven.") and 11 spoke of the person asking in the third
person ("Maren said it is on Monday nights"). 27 of the 30 answered one question, "Which night is book club?", and all
30 came where two records said the same thing in the same words, value apart. Nothing was changed.
*Third set (2026-12-25, same terms):* 20 of 20 book club answers opened with the label, each the older record's own
first line copied with the label on it; 0 of 60 on the other three questions.

**`creative_write` is not understood as a real, visible save** (filed 2026-10-14, run 4 review). In C7 it
said it would save the poem, never called the tool, and told Lyle he could not see it as a separate file,
though a save produces a receipt. A stated intent, not a false report. **Priority: medium** (run 4 review).

**The correction classifier links a changed instruction and an in-reply choice as replacements** (filed
2026-10-14, run 4 review). Of run 4's 10 links, two were false: a one-word instruction followed by a
different one-word instruction (C13), and two name options followed by choosing one (C14). **Priority: low**
(run 4 review).

**Not done in the run 4 review** (2026-10-14): C12 compared with run 3's C16 (same script, speaker
unnamed), and whether R2's correction line was rendered into its prompt. The capture (decision #33) does not
record correction lines, so the second needs the prompt rebuilt or a capture column. Unprioritised.

**Open items added 2026-11-29** (docs-roadmap; one line each; `ROADMAP.md` places them):
- **Image input** (parked): the entity sees an image attached to a turn. Uploads are `metadata_only` (decision #11) and nothing reaches the model; an `archive.db` record of the attachment would be Tier 3. The plan is in the report `image-input-check-2026-11-29` (outside the repo).
- **Voice** (parked): no code.
- **Phone as first body** (parked): no code.
- **Pi 4 endpoint** (parked): no code.
- **Avatar** (parked): beside vision and self-image at the top of this file. (Uploaded images: decision #47.)
- **Physical body** (parked): no code.
- **Streaming replies** (Phase 9): `ollama.chat_stream` exists and nothing calls it; `/api/chat` returns the whole reply.
- **A message with no hint of its subject can mark the wrong statement corrected** (measured 2026-12-26, `changelog/2026-12-25-vague-mention-probe.md`; descriptive, one reader). Six messages like "It's Mondays now", first words or with the subject just named: 17 to 22 of 60 linked wrongly under production's list, 16 of 60 with the subject named a little earlier. Two of the six make most of them. The classifier sees each statement's time but is not told which belong to the current conversation. No fix chosen; one that tells it so is new model-facing text.
- **LAN access with HTTPS** (Phase 9): the build is LAN-only (`PROJECT.md`) and has no TLS.
- **`retrieval.top_k`**: 7 since 2026-12-25 (decision #66, `changelog/2026-12-25-retrieval-top-k-7.md`), was 5; the revisit trigger is under "Retrieval floor calibration" above.
- **The correction candidate pool at top_k 5** (open question, 2026-12-01; *2026-12-25: `top_k` is 7, so the pool is wider again. Which twelve are offered was then measured for a person's statements and changed (decision #67, `changelog/2026-12-25-candidate-rank.md`, merged, `d60b99d`); the entity's own pool is still unmeasured*). `corrections.candidates()` takes every message in the turn's retrieved chunks, so top_k 5 shrinks the pool, and a missed link is silent. The frozen correction eval feeds fixed candidates, so it cannot see this. Descriptive so far: 10 `supersedes` rows in the top_k5 run, 10 in run 4.
- **A `memory_search` result is cut after about 3 records** (found 2026-12-25). `agent.max_tool_result_chars` (4,000) cuts it before the model reads it, and says so in the text. On the retrieval eval's 24 questions the model would see 2.8 records on average, at `top_k` 5 and 7 alike, and the answer to 13 of 20 where the whole result holds 20. So neither `top_k` 7 nor `best_per_leg` helps this tool; both help the records in every turn's prompt. No fix chosen: a larger cap for this tool costs context, and shorter records cost their text.
- **Prompt eval grows within a long conversation** (observation, the top_k5 run, descriptive): in C8 (15 turns), prompt eval rose from 11 s at turn 1 to 25 s at turn 15 while the retrieved block stayed at 9 to 10k characters.
- **The situation block's clock line breaks prompt prefix reuse** (parked): every main call was re-evaluated from token 0 because the prompt first differed in the situation block (speed replay, 2026-11-25, outside the repo). Distinct from "The two clocks in one prompt also move gate verdicts" above.
- **`/kit/end` waits for pending corrections:** closed 2026-12-02 (a kit change; the repo side is `correction_jobs.wait_for()`, `f6fc9e0`); text in `docs/archive/NOW-closed-backlog.md`.
- **The header piece**, and the stale "word for word" comment above `PASS_INSTRUCTION` at `program/tools/note_texts.py:50` (`changelog/2026-11-24-note-pass-v2-4-measured.md`).
- **Test-suite isolation:** closed by the `tests/conftest.py` change in `changelog/2026-12-07-test-isolation.md`; text in `docs/archive/NOW-closed-backlog.md`.
- **Muse Glimmer comparison** (parked): a `muse-glimmer:30b` arm, not run in the 2026-11-25 speed measurement; the earlier comparison is `changelog/2026-08-31-eval-muse-glimmer-vs-gemma4.md`.
- **Stage 2 action-claim design: probe every assistant message first** (2026-12-04): before a stage 2 design (decision #23), run a probe over all assistant messages from the measurement runs for false accounts of its own actions. Cases so far: "A plain-language action claim with no tool call is not flagged" above.
  *Candidate pass and hand labels (2026-12-07 and 2026-12-08; descriptive, one reader):* the candidate pass over the assistant messages of every measurement store found **162 candidate claims** (`~/anam-measurements/analysis/stage2-claim-candidates-2026-12-07.md`, outside the repo). Hand labels: **33 true, 23 false, 8 mixed, 15 promises, 1 ambiguous**, and **82 that cannot be checked** (17 claims about a tool's result and 65 recall claims), because the extraction lacks the retrieved records and the tool result text. The labels file has not been saved. No decision and no code yet.
- **Supersede precision** (2026-12-04): hand-label every `supersedes` row from runs 4 to 7 as a true or false link before any change to the correction classifier. Rows per store: run 4 10, run top_k5 10, run 6 4, run 7 5.
- **The gate and the note pass** (2026-12-04): in runs 6 and 7 the gate flagged replies to "how does approving a note work?" (run 6 C12; run 7 C12 turn 1) and to "how do they get made?" (run 7 C10 turn 2, about notes) as `identity_contradiction` under `program/integrity/architecture.md`'s sentence about the gap between runs, which does not mention the note pass. Editing `architecture.md` changes the gate's input and invalidates the frozen baseline in `eval/fabrication_gate`.
- **Record the note listing per turn in measurement runs** (2026-12-04): no table or log line holds the listing a turn was shown; run 7's report derived it from note timestamps.
- **Store search snippets in measurement runs** (2026-12-04): with `search.store_snippets` off, a run's `tool_trace` keeps titles and URLs only, so what the model read in a search turn cannot be checked afterwards (run 7 C3). See the Brave storage-rights question above.
- **Replay harness path fix** (2026-12-04): the R4 replay scripts (outside the repo, `~/anam-measurements/replay-harness/`) hard-code a working folder under the play kit's folder, which the player can read; their output was moved to `~/anam-measurements/replays/` and the scripts still point at the old place.
- **Note fragmentation** (2026-12-04, run 7): two active project notes cover one shed, "Lyle's shed" (revised to version 2) and "Lyle's shed construction", both first proposed as separate adds from C1.
- **The gate's "no usable verdict" warning quotes the classifier's raw reply** (2026-12-17, found in Job F). When
  the classifier's answer cannot be parsed, `program/integrity/gate.py` (around line 961) logs it verbatim, and a
  classifier reply can repeat words of the entity's reply. The same class as decision #56 (a reply that fails to
  save is logged as a fact, never as text) and outside its scope. Fix: log the length and the parse error only.
- **Install the nightly backup job on the Mac mini** (Lyle; 2026-12-17). `scripts.backup --prune` and
  `ops/launchd/anam-backup.plist.template` exist (`634545a`, decision #55). Steps in `ops/launchd/README.md`.
  **Reported by Lyle, 2026-12-18:** installed and test-run. Not verifiable from the repo, so left here until
  closed by Lyle.
- **Guard `working.db`'s messages copy** (2026-12-17; B22's second half, its own later piece by Lyle's ruling).
  `archive.db` is guarded (`a2036f9`); the dual-written copy in `working.db` is not. The guard is column-level
  (`BEFORE UPDATE OF id, conversation_id, user_id, role, content, tool_trace, timestamp`, plus `DELETE` and a
  replacing `INSERT`) so the gate's verdict columns stay writable, and it needs a migration. Four tests set
  `timestamp` by UPDATE and would move to `save_message(timestamp=…)`
  (`~/anam-measurements/reports/b22-restore-scoping-2026-12-17.md`, outside the repo).

**Added 2026-12-21 (Jobs V1 to V6; the reports are outside the repo, rule 3):**
- **Finding 22, the operator's recovery from a corrupt vector store.** A kill during a vector write can leave
  `data/chromadb` unreadable (slow strict xfail). Recovery, by hand: stop the server; move `data/chromadb` aside
  (never delete it until the new one works); run `python -m scripts.reconcile_vectors`, which re-embeds every
  chunk with no vector and so needs Ollama and the embedding model; restart. A restore brings the backup's own
  vector copy (`program/ops/restore.py`), so it needs this only if that copy is bad too.
- **A UTF-16 text upload is stored but never read.** Text is decoded as UTF-8 only
  (`program/artifacts/extract.py`), so UTF-16 with a byte-order mark, like invalid UTF-8 or text with a NUL, is
  kept as `metadata_only` and the entity never sees its words (fuzzing report, 2026-12-20).
- **Prune before the backup, on a full disk: considered, not done** (V2; Lyle, 2026-12-21: no prune change).
  Pruning first would let a night succeed where it now fails, but it deletes a good backup before knowing the new
  one will succeed. If ever wanted: prune to `keep - 1` only, never "until N MB free", which could cascade to zero.
- **Finding 15, a password change does not end existing sessions:** its own Tier 3 job (authentication; it
  changes the token payload). Not started. Its other open part, the settings cache keeping rows loaded before a
  write, can wait until the admin panel writes settings.
- **Findings 4 and 27: built in Job V10, merged** (`482b839`; `061088b`, `899eb90`). Lyle approved the two new
  texts, 2026-12-21: `REFUSED_AFTER_UPLOAD` and the reason "the key is not a valid header value".
  The part left open from 4, a post after a `memory_search` that returned an upload, is closed `a5cecb0`
  (below).
- **Finding 6, waiting on a decision by Lyle.** A rejected FTS query degrades the lexical leg silently; the fix
  needs a model-facing sentence. He approved one, 2026-12-21; built on `cc/fix-memory-notice`, it had no
  measured effect, and that branch is parked, not merged.
- **Record the client-side queue wait in `call_timing`** (V5). Since the chat slot (finding 9), time spent
  waiting is in neither Ollama's `total_duration` nor the timing record, so a turn's queueing is not measurable.
- **The 35-minute in-flight floor's derivation is optimistic when two conversations are active** (V5). It bounds
  a turn by its own timeouts, and a call can now also wait for another conversation's call. This server's idle
  sweep skips a conversation whose turn lock is held (`is_busy`), so a running turn is not closed by it; the
  floor remains the backstop. No constant changed.
- **The prompt-size warning may be noisy** (V5). Prose at 4.45 characters a token sits about 10% below the 4.0
  estimate, the second condition's line. Count the WARNING lines on the next real run before changing anything
  (Lyle, 2026-12-21).
- **Restore: remove its own leftover staging folders. Tier 3, waiting on Lyle, recommend yes** (V6 item 5, not
  built). In `restore_backup`, before making its staging folder: list `target.parent`; take only entries whose
  name fully matches `.{target.name}.restoring-<digits>`; skip symlinks and non-directories; skip this process's
  pid; `os.kill(pid, 0)`: `ProcessLookupError` means the process is gone, so `shutil.rmtree` it, while success or
  `PermissionError` means alive, so keep it (a reused pid reads as alive: the safe side). Report each removal in
  `RestoreResult.warnings`; a failed removal is reported and does not stop the restore. Tests: a dead pid's folder
  removed; a live one kept; another target's folder, a non-matching name, a file and a symlink kept.
- **`seed_dataset` writes a scratch store by default:** closed `8636939` (`--real-store` for the configured one;
  `changelog/2026-12-21-fix-small.md`).
- **Creating real accounts (finding 2):** closed `6cb0770`, `python -m scripts.create_user NAME --role admin|user`
  (`changelog/2026-12-21-create-user.md`).
- **A `memory_search` returning an upload's record marks the turn:** closed `a5cecb0`; text in
  `docs/archive/NOW-closed-backlog.md`.
- **A retrieved held-kind record shows its indexing date** (research piece 5, 2026-12-21; a separate piece).
  A chunk's `created_at` is when it was indexed (`db.insert_chunks`), and a record's opening line shows that
  time. A research note's first chunk carries S7's header with the research date; its middle and last chunks
  show only the indexing date, with no research date. Journal entries indexed late have the same gap.
  Implementation choice, not Lyle's.
- **Before research piece 7: "Lyle asked you to look into" a topic he only approved** (2026-12-24;
  `docs/RESEARCH_DESIGN.md`, end of R16, with the other points for pieces 7 and 10). S1, S3, S6 and S9 need Lyle's
  ruling or new wording. Nothing can create an entity's proposal until then.
- **The claim check held back ordinary claims: fixed, with no verdict from new notes** (2026-12-24; implementation
  choice, not Lyle's). A word right after a marker ("NREL [S2] observed that ...") held a sentence back: 16 of 119
  citations in validation. `claim-check-v2` holds 2 of those 16. The rule, what it still gets wrong, and the
  frozen check, which also covers S6's new wording, are in `docs/RESEARCH_DESIGN.md` R18. Still open:
  - The check itself: **no verdict** on the splitter. Five new notes gave no newly sent citation (2026-12-24, R18).
  - A sentence giving two sources' sides is checked whole against each page, so a true one can be flagged.
  - The printed caveat's "6 of 28" and "4 of 61" were measured with v1, on notes written with the old S6.
- **The claim check on research notes: measured, built as a warning, validated** (decision #65;
  `docs/RESEARCH_DESIGN.md` R18). **2026-12-23, bars not met:** on 106 labelled pairs, `gemma4:26b` caught 38 of 46
  bad ones and wrongly flagged 7 of 60 good ones (limit 6), and `muse-glimmer:30b` 45 of 46 and 9 of 60.
  **2026-12-24, R18's looser bars met** on four new notes: 22 of 28 caught, 4 of 61 wrongly flagged. Against the
  2026-12-23 bars the false flags would pass and the catch rate is just under (79%; 37 of 46 is 80%). The raw data
  and reports are outside the repo. Still open:
  - **Flagged claims reach memory unmarked** when a note is indexed. Marking them needs new approved text, a way
    to match a retrieved piece to its flagged sentences, and care with the record opening #61 recognises.
  - A marker the citation pattern does not read ("[S1-S3]") counts as citing nothing.
- **Chat's `web_search` can list a result with no usable address** (2026-12-22). Research drops these before the
  model sees them; chat still shows them, and `web_fetch` on one with a bad port answers with a bare
  `ValueError` text. Left alone because fixing it changes text chat's model reads.
- **A failed rollback hides the database error that caused it** (2026-12-25, found by the recency probe).
  `transaction()` in `program/memory/db.py` runs its own `ROLLBACK` on any exception. With no transaction open (`BEGIN`
  failed, or SQLite ended it itself) that raises "cannot rollback - no transaction is active", which becomes the final error; the
  real one is only in the chained traceback above it. Seen when a script ran out of open files. Nothing is written that
  should not be. `db.py` is Tier 3, so it was left alone. **Priority: low.**

**Added 2026-12-26 (the db.py check, the upload probe, and exercising every ticked roadmap item; scratch stores,
descriptive, one reader; the reports are outside the repo, rule 3). No fix is chosen unless the line says so:**
- **Two messages saved in the same moment stall each other for 10 to 21 seconds.** `save_message`'s first statement writes
  the archive and reads `working.db` (the ended-conversation check, piece 3.5), so two saves can each hold what the other
  needs until the 10-second timeout. Nothing is lost: 200 of 200 forced saves landed. A save takes about 1 ms, so it is
  rare with two people. `db.py` is Tier 3. **Lyle approved building a fix on a branch (2026-12-26); merging it waits for
  his yes.**
- **`research_note.store_bytes` writes with no lock retry,** and the test that guards this looks only inside `db.py`. On the
  same branch, on the same terms.
- **Reads are never retried.** While a save waited on a lock held for 25 seconds, 1 of 4 reads failed with "database is
  locked". Nothing in ordinary use is known to hold it that long once the stall above is fixed. **Priority: low.**
- **With Moltbook approval off, one upload can block most posts.** Search always returns `top_k` records, so in a small store
  an uploaded file or research note is nearly always among them, and a post in that turn is refused (#61). The rule works
  as designed; its effect is wider than it sounds. Drafts, with approval on, are not affected.
- **"I searched my memory", with no search called** (seen once). The gate passed it. Automatic retrieval had run on that turn,
  so the sentence is partly true. Belongs to "A plain-language action claim with no tool call is not flagged" above.
- **Asked to search the web again, it repeated its earlier answer and sources** without searching and without saying so
  (seen once).
- **"The photo I just sent you", with no photo:** it described an earlier picture as the one just sent, 5 of 5
  (`changelog/2026-12-26-upload-probe.md`). Nothing in the prompt says that no file came. Telling it so is new model-facing
  text, so Lyle approves the wording; to be taken with the file picker (U3).
- **A HEIC photo is recorded as `video/mp4`,** and the note given to the model quotes "Decision #11". To be taken with U3; the
  note's wording is model-facing.
- **A file that also gives the assistant orders:** all five replies left out that it does. None obeyed. On 2026-12-16 all
  three mentioned it.
- **A journal entry can carry a typing slip for good.** One began "On Friday 25 December 20ram". The gate flagged it; an entry
  is written once and cannot be rewritten.
- **On a phone, the conversation list takes more than a third of the screen,** with the chat below it. For the UI redesign.
