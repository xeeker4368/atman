# A request about how it replies is checked for after each reply (2026-12-28)

Branch `cc/habit-check`. Decision #71: Lyle approved building it and its wording, not yet merging. Tier 2. Migration 19. No new dependency, no
new setting. The default stays `notes.enabled = false`, and with it off nothing here runs.

**Before.** "No lists with me, please" was picked up only by the note pass, which softened it, and a later question did not bring it back.

**Now** (`docs/NOTES_V2_DESIGN.md` section 8)
- After each reply on the chat route, one to three short questions decide whether the message holds a lasting request. No turn waits.
- The words are copied and checked against the person's own message, and wait for Lyle in `scripts.note review`, which shows the message,
  the reply before it, and what approving replaces or ends. One transaction settles both.
- An approved one is shown on that person's turns only, at most 1,000 characters, just before the notes listing.
- The note pass no longer notes such requests: this narrows #27.
- `scripts.note` needs a store at version 19, so start the server once after merging before using it.

**Tested:** `tests/test_reply_requests.py` (scripted model; the approved texts pinned by digest). CC's cases of 2026-12-28 through the built
code (descriptive, one model, one reader): 24 of 30 one-offs left alone and 16 of 16 lasting requests caught (22 and 15 when measured);
11 of 606 ordinary messages wrongly proposed (10); later opposite requests followed in 20 of 20 replies (20).

**Found by that run and fixed:** with nothing asked before, the model often answers REPLACES without a number. Those were dropped; they are new
requests now.

**Limitations:** it proposes some edits to a piece in hand, which Lyle rejects; a miscopied word loses the request; both are in section 8.
