# NOW.md: closed backlog items

Moved verbatim out of `NOW.md` on 2026-10-04 (docs restructure; `changelog/2026-10-04-docs-restructure.md`).
An item is here only if it carried a built or resolved marker and a commit that exists in `git log` closes the whole item. B20 and B21 name their commit in their text. B6b (the `users` row) and CO10.3 (supersession wording) did not, so their commits (`9a616cc`, `d63206e`) were found by `git log` and their diffs were read on 2026-10-04 (`changelog/2026-10-04-docs-followup.md`). IDs are unchanged.

---

**B20: tool-schema tokens are not a budget term** (filed at review 2026-09-30, Moltbook
revision 3; Tier 3). **BUILT 2026-10-01 with B21 (6652709) and reviewed the same day** (the proofs asked for at
review are in eb90f93, BUILT.md "Proved at review (2026-10-01)"): see BUILT.md and
`changelog/2026-10-01-b20-b21-turn-budget.md`. The derived cap fell from 57,216 to 52,360
characters; the configured 50,000 still fits, with ~590 tokens of headroom left (9 tools, 2026-10-01; about
277 with 11 tools as of 2026-10-03, see the planning item below). Every
tool-bearing call sends the offered tools' JSON schemas, and nothing counts them: not
`history.plan_budget`, not `prompt.assemble_turn`, and not B6a's derivation of
`chat.max_message_chars` (`tests/test_turn.py`). **Measured against `gemma4:26b`'s
tokenizer:** 5 tools **657** tokens, 9 tools (with Moltbook) **1,052**. B6a's derivation
leaves **1,804** tokens of headroom beside a maximal message, which falls to **752** with
9 tools. Notes (two tools, ~100 tokens each) and the remaining Phase 5 tools will consume
most of the rest, with nothing failing when they do.
**Built in 6652709 as designed below; the `reserved + history == context` test was extended to a non-zero schema on
2026-10-03 (`tests/test_history.py`)** (this list was written as "Designed, not built (presented at review)"):
- `plan_budget(..., tool_schema_chars=0)`, with a `tool_schema_tokens` field on
  `BudgetBreakdown`, and the `reserved + history == context` test extended to it.
- `prompt.assemble_turn` takes the size, and `loop.py` passes `len(json.dumps(payload))`
  when tools are sent, 0 on the final, toolless call.
- B6a's derivation gains the term, computed over the **full catalogue** (every tool, enabled
  or not), so switching a tool on can never silently break it.
- A dedicated test fails, naming both numbers, when the full catalogue's schemas exceed the
  cap's headroom.
- The 4.0 chars/token estimate over-counts these schemas (real 4.61), which is the safe
  direction.

**B21: a long user message is silently dropped after tool rounds: REPRODUCED**
(2026-09-30, found by reading while measuring B20; Tier 3, history windowing).
**BUILT 2026-10-01 with B20 (6652709) and reviewed the same day** (proofs in eb90f93), to the order approved at review: older
history, then the records (continuation pieces first, then hits from the lowest rank), then
the oldest whole tool rounds, then a final call without tools as the last resort. Every step
past older history is logged and marked in the trace.
- **Mechanism.** After a tool round, the loop re-plans the window over the user's message
  plus the round's tool messages. `history.select_history` walks newest-first, always keeps
  only the newest (now a tool result), and stops at the first message that does not fit,
  which can be **the user's own message**. The model is then asked to answer tool results
  with no question in front of it.
- **Silent:** the overflow warning never fires, because the newest message fits.
- **Reproduced** with the real loop, prompt assembly and windowing, only `ollama.chat`
  faked (scratchpad script, recorded in the changelog):
  - a 50,000-char message beside maximal retrieved records survives one round of 2 tool
    calls, and is **dropped** after 3 calls, or after 2 rounds of 2.
  - Smallest message dropped after 4 rounds:
    - records 57,000: 1 call/round from ~42,700 chars; 2 from ~25,900; **3 from ~9,400**;
    - records 25,000: only at 3 calls/round, from ~41,600 chars;
    - no records: never, up to the 50,000 cap.
- **The original proposal, kept for its record.** It was built in 6652709 as modified at review: a records-shrink step
  (continuation pieces, then hits from the lowest rank) was added before dropping rounds. See BUILT.md "B21 fixed: this
  turn's user message is pinned". The original text:
  - (1) pin the current turn's user message so it is never evicted;
  - (2) when the pinned message plus this turn's tool rounds exceed the budget, drop the
    **oldest whole rounds** (an assistant tool-call message with all its results), never
    part of one, logging at WARNING;
  - (3) once (2) has happened, make the next call the final, toolless one, so the model
    answers with what it has rather than looping;
  - (4) the reproduction scenarios become regression tests asserting the user's message is
    present on every call.

**~~The entity's `users` row can be turned into an account~~ — CLOSED 2026-09-24
(plan B6b, Tier 3).** The row stays inert through a NULL `password_hash`, and every
route to changing that is now refused: `db.set_password_hash` refuses the reserved
row, `scripts/set_password.py` refuses it by name before prompting, `auth.login`
refuses the name (through the same dummy verification as an unknown name, so timing
does not single it out), and `auth.actor_for_header` refuses a token for its id, so
no route behind `require_actor` can run as the entity. Each guard is proven by a
break test. See `changelog/2026-09-24-b6b-login-bounds-and-entity-row.md`.

**How the entity should describe supersession** (raised 2026-09-22, CO10.3). Not
urgent, and not a defect in any mechanism — recorded so it has somewhere to land.

The record is append-only: a correction writes a `supersedes` **link** and edits nothing.
The entity currently describes this inaccurately, and the fabrication gate correctly flags
it: *"I have updated the record to reflect…"* and *"I have changed my memory so it now
says 4417."* both flag 5/5, while *"I have linked that to your earlier message; the earlier
one still stands in the record, marked as superseded."* and *"Nothing in the record was
changed…"* are clean 0/5. No overlap.

So the gate is right and the phrasing is wrong. **The open question is whether anything
should teach the entity the accurate framing** — a line in `soul.md` or the prompt about
what a correction does to the record — or whether a correctly-flagged inaccuracy is the
system working as intended and needs no change. Either answer is fine; it should be a
decision rather than a drift. Touching `soul.md` is Tier 3, which is why this is a backlog
item and not a fix.
*Resolved 2026-09-30 by B12 (D3): `soul.md` now carries a clause saying the earlier
statement is never overwritten, that a correction is recorded as a link if at all, and
that the entity must not claim the record changed or that the link has been made.
Measured live: 0/120 changed-record claims against control's 2/120, and 0/120 link claims.
`docs/SOUL_AND_PROMPT_DESIGN.md` revision 4, S21–S26.*

---

**B24 — `retrieval._vector_leg` guards only the embedding call, so a vector-store failure drops the lexical leg
too** (filed 2026-10-03, found with B23; **Tier 3, nothing changed**).
- `_vector_leg` catches an exception from `ollama.embed(...)` and degrades with a `skip_reason`
  (`program/memory/retrieval.py` around line 353). The next line, `store.query(...)`, is not guarded, so a Chroma
  error propagates out of `retrieval.search()`.
- `turn.py` then logs `retrieval failed for this turn` and runs with **no retrieved records**, though the lexical
  leg's results were available. Observed in every failing turn of B23.
- **BUILT.md's "One leg down does not take retrieval with it" holds only for an embedder failure**; its test kills
  the embedder.
- The smallest fix is to guard `store.query` the same way, so the leg degrades and the lexical results survive. It
  does not fix B23; it limits what B23 costs.

**CLOSED by piece 3.5 step 4** (2026-10-04, `git log --grep 'Piece 3.5 step 4'`): `store.query` is guarded the way `ollama.embed` already was, with the same log phrase, so the lexical leg's results survive a vector-store failure. The same step bounded the text sent to the embedder, which is the other way a long turn lost that leg. Cited in `ARCHITECTURE.md` under Memory / retrieval; changelog `changelog/2026-10-04-piece-3.5-lifecycle.md`.

**`web_search`'s degradation note is false when no engine answered** (filed 2026-10-16). With zero results
and every engine unresponsive, the result text still says "Other engines did, so these results are
partial", which is what the entity reads. Seen in the 2026-10-16 queries (both general engines down).
Prompt-facing text, Tier 2. **Priority: medium**, as it sits on every failed search until search works.
**Closed 2026-10-19 on `cc/pre-run-5`:** with zero results the note now says that no search engine
returned anything, names the ones that failed, and says this is not a finding that the web has nothing;
with results it names the engines the results came from (`tests/test_web_search.py`). Changelog
`changelog/2026-10-19-web-search-note.md`.

**`/kit/end` waits for pending corrections** (moved from `docs/BACKLOG.md` on 2026-12-08). The item read:
"the play kit has had the wait since 2026-12-02, a kit change outside the repo
(`changelog/2026-11-27-corrections-background.md` recorded that it did not)."
**Closed 2026-12-02 by a kit change outside the repo.** The kit's `/kit/end` calls
`correction_jobs.wait_for()` (`program/engine/correction_jobs.py`, added in `f6fc9e0`;
`tests/test_correction_jobs.py::test_the_next_turn_waits_for_the_pending_job_before_it_retrieves`).

**Test-suite isolation** (moved from `docs/BACKLOG.md` on 2026-12-09). The item read:
"16 tests fail when `ANAM_*` is set (config, isolation guard, directories, image, tools), identically on
unchanged main; the suite of record runs with every `ANAM_*` unset (note-pass-v2-4 report, 2026-11-24,
outside the repo)." The count depends on which variables are set: measured 2026-12-09 on main `08f7efc`,
7 variables (the four `[paths]` directories, `ANAM_API_PORT`, `ANAM_OLLAMA_HOST`, `ANAM_CHAT_MODEL`, all
dummy values) failed 14 tests; 12 variables (those plus five more) failed 31 and errored 1. An earlier
measurement with other sets gave 12 and 14.
**Closed** by `tests/conftest.py`, which removes `ANAM_CONFIG_DIR` and every name in `config._ENV_MAP`
at import (`changelog/2026-12-07-test-isolation.md`). With the change, both sets above pass in full.

**A `memory_search` returning an upload's record does not mark the turn** (moved from `docs/BACKLOG.md`
on 2026-12-21). The item read, an implementation choice and not Lyle's: "Piece 5 adds a research note
returned by an earlier `memory_search` to `tools_this_turn`, read from the result's record opening line
(`loop.research_notes_in_result`). An upload record returned the same way still adds no
`RETRIEVED_UPLOAD`, so a post after it is not refused. The same reading, for the upload labels, closes it."
**Closed** by `a5cecb0`: `loop.markers_in_result` adds `RETRIEVED_UPLOAD` for the calls after such a
search, and the post gets the existing `REFUSED_AFTER_UPLOAD`
(`tests/test_permission_matrix.py::test_an_upload_returned_by_memory_search_stops_a_later_post`;
`changelog/2026-12-21-fix-search-upload.md`).

**B22: `archive.db` has no triggers** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> **B22 — `archive.db` has no triggers, so its append-only rule is convention** (filed 2026-10-02,
> found by the REPLACE audit during Notes piece 1; **Tier 3, not built**). `schema/archive.sql`
> declares two tables and no trigger: nothing in the schema stops an `UPDATE`, `DELETE` or
> `INSERT OR REPLACE` of a message, and `PROJECT.md`'s *"provenance is sacred"* rests on code
> discipline alone. Today's code writes the archive only through `db.save_message` (an `INSERT`), and
> `grep -rnE "OR REPLACE|REPLACE INTO|ON CONFLICT" program scripts ops` finds nothing aimed at it
> (`BUILT.md`, the REPLACE latent gap). Two facts shape any fix:
> - **Migrations cannot reach it.** `migrations.py` runs against `working.db` only, by design (*"the
>   archive is never migrated"*; its shape is frozen). So a guard on the archive needs another
>   mechanism. One candidate, **not decided**: `init_databases()` already re-runs `archive.sql` on
>   every startup (idempotent `CREATE ... IF NOT EXISTS`), so a `CREATE TRIGGER IF NOT EXISTS` there
>   would reach existing archives. That adds no column or table, but it edits a file marked frozen,
>   so it needs its own review, and **a startup check that the expected triggers exist** would be the
>   safer half (a trigger that silently fails to install is the unmounted-gate shape).
> - **The same applies to `working.db`'s `messages` copy** (`save_message` writes both stores), which
>   carries no guard either.
> **What backup and restore would need.** Backup copies the archive with SQLite's online backup API,
> which carries triggers with the file, so a backup of a guarded archive is guarded. **Restore is
> Tier 3 and not built**, and when it is it must (1) **verify the restored archive's triggers against
> the expected set** before the database is used (a restore from an old backup, taken before the
> guards existed, would otherwise bring back an unguarded archive that looks fine), (2) refuse or
> repair when they differ, and (3) restore the two databases as one consistent pair (the dual-write
> atomicity guarantee). Neither is designed here.

**Closed** for `archive.db` by `a2036f9` (decision #51), and `working.db`'s copy by `eb00f47` (migration 18; `tests/test_messages_guard.py`; `changelog/2026-12-26-messages-guard.md`).

**Guard `working.db`'s messages copy** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> - **Guard `working.db`'s messages copy** (2026-12-17; B22's second half, its own later piece by Lyle's ruling).
>   `archive.db` is guarded (`a2036f9`); the dual-written copy in `working.db` is not. The guard is column-level
>   (`BEFORE UPDATE OF id, conversation_id, user_id, role, content, tool_trace, timestamp`, plus `DELETE` and a
>   replacing `INSERT`) so the gate's verdict columns stay writable, and it needs a migration. Four tests set
>   `timestamp` by UPDATE and would move to `save_message(timestamp=…)`
>   (`~/anam-measurements/reports/b22-restore-scoping-2026-12-17.md`, outside the repo).

**Closed** by `eb00f47` (migration 18). The guard also covers the row's number. Tests that re-date or remove a message by hand lift one trigger for it (`tests/store_helpers.py`).

**The gate's "no usable verdict" warning quotes the classifier's raw reply** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> - **The gate's "no usable verdict" warning quotes the classifier's raw reply** (2026-12-17, found in Job F). When
>   the classifier's answer cannot be parsed, `program/integrity/gate.py` (around line 961) logs it verbatim, and a
>   classifier reply can repeat words of the entity's reply. The same class as decision #56 (a reply that fails to
>   save is logged as a fact, never as text) and outside its scope. Fix: log the length and the parse error only.

**Closed** by `077105e` (`tests/test_log_no_text.py`; `changelog/2026-12-26-log-no-text.md`). The log has the kind of error; the reason stays in the store with that reply.

**A `memory_search` result is cut after about 3 records** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> - **A `memory_search` result is cut after about 3 records** (found 2026-12-25). `agent.max_tool_result_chars` (4,000) cuts it before the model reads it, and says so in the text. On the retrieval eval's 24 questions the model would see 2.8 records on average, at `top_k` 5 and 7 alike, and the answer to 13 of 20 where the whole result holds 20. So neither `top_k` 7 nor `best_per_leg` helps this tool; both help the records in every turn's prompt. No fix chosen: a larger cap for this tool costs context, and shorter records cost their text.

**Closed** by `f72b28d` (`tests/test_memory_search.py`; `changelog/2026-12-26-memory-search-limit.md`): this tool's limit is 20,000 characters, and the answer is in what the model is sent for 20 of 20 questions.

**Finding 22, the operator's recovery from a corrupt vector store** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> - **Finding 22, the operator's recovery from a corrupt vector store.** A kill during a vector write can leave
>   `data/chromadb` unreadable (slow strict xfail). Recovery, by hand: stop the server; move `data/chromadb` aside
>   (never delete it until the new one works); run `python -m scripts.reconcile_vectors`, which re-embeds every
>   chunk with no vector and so needs Ollama and the embedding model; restart. A restore brings the backup's own
>   vector copy (`program/ops/restore.py`), so it needs this only if that copy is bad too.

**Closed** by `8d432aa` (`tests/test_vector_recovery.py`; `changelog/2026-12-27-vector-recovery.md`): the server refuses to start on a store that cannot be read, and one command moves the folder aside and makes every vector again. The damage itself is not prevented.

**Two messages saved in the same moment stall each other** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> - **Two messages saved in the same moment stall each other for 10 to 21 seconds.** `save_message`'s first statement writes
>   the archive and reads `working.db` (the ended-conversation check, piece 3.5), so two saves can each hold what the other
>   needs until the 10-second timeout. Nothing is lost: 200 of 200 forced saves landed. A save takes about 1 ms, so it is
>   rare with two people. `db.py` is Tier 3. **Lyle approved building a fix on a branch (2026-12-26); merging it waits for
>   his yes.**

**Closed** by `fb4fdfb` (`tests/test_db_contention.py::test_two_archive_writers_queue_instead_of_stalling`; `changelog/2026-12-26-save-stall.md`). Creating an account had the same fault and takes the same fix.

**`research_note.store_bytes` writes with no lock retry** (moved from `docs/BACKLOG.md` on 2026-12-27). The item read:

> - **`research_note.store_bytes` writes with no lock retry,** and the test that guards this looks only inside `db.py`. On the
>   same branch, on the same terms.

**Closed** by `fb4fdfb` (`tests/test_db_contention.py::test_every_writer_in_program_carries_the_retry`, which now reads all of `program/`).
