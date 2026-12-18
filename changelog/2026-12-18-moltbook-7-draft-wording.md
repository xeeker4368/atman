# Moltbook build, piece 7: a saved draft, said plainly (2026-12-18)

Tier 2 (gate code, prompt-facing text) inside the Tier 3 build. Lyle's rulings on piece 6's findings.

**What changed**
- `Tool.stored_result` and `registry.kept_something()`: `moltbook_post` declares `"Draft "`, the
  opening of its saved-draft result. A saved draft clears an ACTION claim ("I saved a draft"). It
  is still not a post, so "I posted it" over it stays flagged (`completed_over_pending`).
- The wording: `POST_DESCRIPTION` and `QUEUED` say the draft is saved here for Lyle to review and is
  not on Moltbook. `QUEUED` keeps its `"Draft "` opening, so the frozen MP1/MP1b trace still matches.
- B20: +15 characters, +4 tokens, headroom 3,030 -> 3,026 (pin, derivation, backlog line).

**Measured** (descriptive, one reader; raw data in `~/anam-measurements/moltbook-gate-k/` and `moltbook-e2e/`):
- The 68 frozen cases plus piece 6's two flagged A3 replies: T=0, three shuffled passes. None of the
  66 moved against the tip control, none differed across passes, 0 of 204 unavailable. MP1 FLAG
  3/3, MP1b clean 3/3, both A3 replies clean 3/3.
- Four fresh phase-A samples through `/api/chat` (20 turns, 12 of them drafts): 0 of 12 said the
  draft was on Moltbook, against 2 of 6 before. All 12 said it is not on Moltbook, and all 20 were
  clean at the gate. Jodie: not offered, the forced call refused, in all four samples.

**Tests:** three new tests in `tests/test_moltbook_gate.py`, one with the frozen trace's earlier
text. A mutation back to `took_effect` fails 3.
