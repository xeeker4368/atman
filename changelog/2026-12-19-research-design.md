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
