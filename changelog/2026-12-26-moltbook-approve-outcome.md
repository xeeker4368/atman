# `scripts.moltbook approve` never reports success without a confirmed post (2026-12-26)

Branch `cc/approve-outcome`. Review finding 13, the Moltbook half (approved by Lyle, 2026-12-26). Tier 3 while it
touches posting; nothing sent, no live call, canned answers only.

**Before.** When Moltbook did not answer in time, `approve` printed "whether it was posted is not known" and exited 0,
as it does for a confirmed post. The exit status was worked out by looking for words in the message.

**Now.** The status comes from the draft's own row: 0 only when it is recorded as `sent`. Everything else is 1. The
words printed are unchanged, and so is every text the model reads.

**Replaces** the search for "NOT posted", "NOT visible" and "NOT confirmed" in the message. Those three still exit 1.

**Tests:** two added (`tests/test_moltbook_posting.py`); both fail on the old code.

**Not changed, reported:** a connection that breaks after the post was sent is recorded as `failed` ("NOT posted"),
though Moltbook may have it. Telling the two apart changes what the model is told, so it was left.
