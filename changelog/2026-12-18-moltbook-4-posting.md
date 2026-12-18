# Moltbook build, piece 4: the send, approve, and posting without approval (2026-12-18)

Tier 3 (external effect). Design: `docs/MOLTBOOK_POST_DESIGN.md` P2, P5, P11; decisions #57, #59, #61.

**What changed** (all in `program/tools/moltbook_post.py`, never `moltbook.py`)
- `send()`: the only reader of the key. POST to the pinned host, no proxy, no redirect, no retry;
  a 429 is a failed send naming the wait; a timeout is `unknown`. **The request shape is
  unmeasured** (P0): `/posts` with `title`, `content`, `submolt`; the id read from `post.id` or `id`.
- `approve()` and `scripts.moltbook approve`: approve and reserve in one act, then send and record.
- Approval off: refused, with one audit line and no row, when any untrusted-output tool was named
  this turn or the list is missing (#59, #61); otherwise reserved under the ceiling (a refusal is
  logged as `refused_ceiling`), sent and recorded. The draft queue is never used on this path.
- The design's audit word `refused_after_moltbook_read` is built as `refused_after_untrusted_read`.

**Tests:** `tests/test_moltbook_posting.py` (33), through a stub transport only, with a sentinel
key. An AST test finds exactly one call of `config.moltbook_api_key()`, inside `send()`, across
`program/` and `scripts/`. Mutation checks: no refusal fails 9; no fail-closed fails 1; no ceiling
check fails 1 on each path.

**Limitations:** the first live call (Lyle's test post) measures the request shape; until then a
2xx answer with no id is recorded as sent with no post id.
