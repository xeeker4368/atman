# 2026-12-19: bounded research, manual-trigger path: design proposed (Job Q)

**Branch** `cc/research-design`. Tier 3 (research execution has an external effect). Docs only:
`docs/RESEARCH_DESIGN.md`, proposed and not approved. No code, no `ROADMAP.md` or `NOW.md` change.

**What it proposes.** `python -m scripts.research run "TOPIC"`, started by Lyle. A fixed
pipeline (plan from the topic alone, search, select by number from the listed results, fetch,
write with no tools, `check_identity`) produces one `research_note` artifact under
`workspace/research/`, attributed to the entity as author and to the operator as starter. The
run record (searches, fetches, sources cited) goes in `extraction_note`, with no new table and no
page text stored.

**Changed from the starting position, with reasons in the design:**
- It refuses while any server holds the store, not "if mid-turn". A script cannot see another
  process's turn locks, and Ollama has no busy endpoint (R5).
- A note is stored but not indexed until Lyle reads it, the journal's control (R3). Decision #61's
  refusal keys on tools run this turn, so a retrieved note carrying web text does not trigger it
  (R4). Widening #61 is its own piece, before `index` exists.

**The NP3-shaped frozen case does not apply** (R7): no tool and no approval gate is added, and
Moltbook's MP1/MP1b already met the obligation (`50fe3db`).

**Placeholders.** Every bound and all nine model-facing strings (S1 to S9) are PLACEHOLDER. R2
gives the measurement plan for the bounds, and R12 lists nine decisions for Lyle, with picks.

**Not verified:** Ollama behaviour under concurrent calls from two processes (taken from the Phase
6 row, not re-measured), and whether a fetched page can quote soul.md into a note (reasoned from
the public repository, not tried).

**Addenda, 2026-12-19 (Lyle).** (1) R13: the nightly loop is the goal and the manual run is its
first block. It covers the chain from #3, #4, #10 and #17, the executor shape `run(topic, bounds,
origin)` plus `store(result)`, the Tier 3 stages, overlap resolved by the in-server scheduler, and
building the loop before go-live as an option for Lyle, not a recommendation. (2) Research is not
run by a person: the command is a test and operator tool, R9 is restacked toward the loop (pieces
5 to 9 add the queue with `research_runs`, self-flag, mining, the flag with its daily bound, and
the scheduler). R14 adds a code-written nightly report: a dated file under `workspace/research/reports/`
plus `scripts.research report`, not indexed and not read into turns. R15 records the reason when
a topic is proposed, never reconstructs it, and shows "no reason given" when there is none.
Strings S10 to S15 and decisions j to o are added.

**Addendum 3 (Lyle): both paths, with a switch.** R16 adds `[research]` (`allow_unattended` false,
`approval_required` true, `runs_per_night` 1, placeholders), on Moltbook's file-only pattern, with
absent and invalid behaviour and the fail-closed table. The manual command ignores the switch (#4).
R9 is one 11-piece stack; pieces 1 to 9 work without the scheduler. R17 gives the go-live options A,
B and C with costs, recommending A; nothing is moved. Found while writing R16: a quoted `"false"`
turns the Moltbook settings on (`bool(get(...))`); reported, not changed.
