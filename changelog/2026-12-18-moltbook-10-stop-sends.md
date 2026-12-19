# Moltbook build, piece 10: no sends while answering is stopped (2026-12-18)

Tier 3 (external effect), stacked on piece 9. These are Lyle's rulings on Job M's decisions.

**What changed**
- (10a) While answering challenges is stopped (3 failures in a row, until `reset-verify`), sends
  are refused on both paths. `approve` refuses, the draft stays pending and it exits 1. The
  immediate handler returns `REFUSED_VERIFY_STOPPED` (new; approved as worded by Lyle 2026-12-18) and writes an
  `approval_log` row, `refused_verify_stopped`. Both refuse before anything is reserved, so the
  daily limit is not used and no failure is added. The untrusted-text refusal still comes first.
- (10b) Decision #62 is amended with ruling 1. Decision #63 records ruling 2: two agreeing
  temperature-0 readings are accepted as weak evidence, and Lyle reads the first live
  challenge's outcome before trusting the solver. P12 and ARCHITECTURE are updated.

**Tested** with the stub transport and stub model: both refusals, nothing sent, the limit unused,
reset-verify lifting the stop on both paths, and the settle() fallback. Mutation checks: removing
each check fails its tests (2 and 1).

**Known limits:** the stop check and the reservation are not one transaction. A stop reached in
between is caught by `settle()`, which attempts nothing. Lyle approved the text list as worded, 2026-12-18 ("Wording is fine").
