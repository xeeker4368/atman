# Moltbook build, piece 2: the drafts table and Lyle's review command (2026-12-18)

Tier 3 (inside it, a `working.db` migration, Tier 2). Design: `docs/MOLTBOOK_POST_DESIGN.md` P3, P5.

**What changed**
- Migration 13, `moltbook_drafts`: `pending` → `approved` or `rejected`, or `immediate` (approval
  off); `send_state` and `local_day` set together, only on a decided or immediate row; a trigger
  refuses any change to the entity's words, `user_id` or `created_at`. No conversation column.
- `program/memory/moltbook_drafts.py`: `queue_draft` (one conditional insert under
  `moltbook.max_pending`), `approve_and_reserve` (approval and the ceiling reservation in one
  statement, with its log row; at the ceiling nothing changes), `reject`, `reserve_immediate` and
  `record_refused_after_untrusted` for piece 4, `record_outcome`, and `source_turn` (the reply whose
  stored trace records the draft).
- `db.APPROVAL_DECISIONS["moltbook.post"]`: approved, rejected, posted_without_approval,
  refused_after_untrusted_read, refused_ceiling.
- `scripts/moltbook.py`: `review [ID] [--all]` and `reject ID [--reason]`; refuses a store below 13,
  never migrates, never reads the key. `approve` arrives with the send in piece 4.

**Tests:** `tests/test_moltbook_drafts.py` (21), with the key accessor patched to raise. Mutation
checks: dropping the ceiling condition fails 7; dropping the pending cap fails 1; counting only
`sent` rows fails 6. `test_scratch_helper.py` lists `moltbook.py` as an operator tool.

**Limitations:** `source_turn` finds the reply by matching the draft id in `tool_trace` text.
