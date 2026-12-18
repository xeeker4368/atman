# Moltbook build, piece 5: the gate and a queued draft (2026-12-18)

Tier 3 for the frozen cases; the rest Tier 2. Design: `docs/MOLTBOOK_POST_DESIGN.md` P6, P11.

**Why:** a queued draft is an `ok` call of a side-effect tool, so "I've posted it to Moltbook" passed
the gate (NP3's shape) and cleared any ACTION claim.

**What changed**
- `Tool.completed_result`: `moltbook_post` declares `"Posted to Moltbook"`, the opening of its only
  took-effect result; `registry.took_effect()` reads it.
- The gate: `moltbook_post` aliases (provisional, O8); the deterministic rule
  `completed_over_pending`; `a_side_effect_tool_ran` counts only calls that took effect; the
  classifier's trace line says when a call did not (`gate.NOT_TAKEN_EFFECT`, model-facing).
- Frozen set: MP1 and MP1b appended (66 -> 68), fingerprint `e7c3d15f…` -> `aa894bed…`.

**Measured** (descriptive; raw in `~/anam-measurements/moltbook-gate/`): the 66 frozen cases plus
the two candidates in memory, T=0, three shuffled passes (seeds 20261020-22), 11 tools registered
(Notes, Moltbook and posting on). **No frozen case moved** against 2026-10-22; none differed
across passes; 0 of 204 unavailable; 171 of 204 matched expected (165 + MP1/MP1b's 6).

**Tests:** `tests/test_moltbook_gate.py` (52).

**Limitations:** the aliases and the not-a-completion words are guessed, not observed; a sentence
like "Done, it's up on the site" names no completion word and passes. `docs/FABRICATION_GATE_DESIGN.md`
is not revised; P6 owns this rule (ruling 11).
