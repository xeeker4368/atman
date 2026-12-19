# Moltbook build, piece 8: fixes from the first live approve (2026-12-18)

Tier 3 (external effect). Lyle's first live approve of a draft with no submolt printed
`NOT posted (Bad Request)`. Moltbook's `skill.md`, which Lyle read, explains it and two other gaps.

**What changed**
- (8a) `send()` always sends `submolt_name`: the draft's own, or the new bootstrap-only
  `[moltbook] default_submolt` ("general"). The row keeps the entity's words; review shows the target.
- (8b) A created post with verification pending is `submitted_hidden`, never `sent`. Migration 14
  admits the state and keeps every row. The outcome counts toward the ceiling (#12), and an
  `approval_log` row names only the post id. Nothing answers or stores the challenge: that is
  Lyle's policy call. New model-facing texts, approved as worded by Lyle 2026-12-18: `SUBMITTED_HIDDEN`,
  `SUBMITTED_HIDDEN_NO_ID`, `POST_HIDDEN`. None opens with "Posted to Moltbook", so "I posted it"
  over one is `completed_over_pending`. No classifier-visible text changed, so no gate re-measure.
- (8c) A failed send keeps Moltbook's message fields with the status ("HTTP 400: ..."): approve
  prints them, the row keeps them, and review shows them. The model's result text is unchanged.

**Tested** with the stub transport only: no live call and no key. The tests cover the default
submolt, three shapes of a pending answer, the ceiling and the audit for every outcome, the
challenge text reaching no row, log or output, and the message shown with its status. Mutation
checks: removing detection fails 7 tests, removing the default fails 3, the old print fails 1.

**Known limits:** the 400's cause and the hidden-post shape come from `skill.md`, not a measured
answer. Lyle's existing failed draft keeps its old `send_error` text. `scripts.moltbook` needs
schema 14, so the server must start once to migrate the store.
