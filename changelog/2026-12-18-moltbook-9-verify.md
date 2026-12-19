# Moltbook build, piece 9: the entity answers the verification challenge (2026-12-18)

Tier 3 (external effect), stacked on piece 8. Lyle's ruling, decision #62; design P12.
**The real challenge and verify formats are unmeasured:** every fixture is invented from skill.md.

**What changed**
- (9a) `moltbook_solver`: two isolated readings (temperature 0, no tools, no history) return `{a, op, b}`.
  Validation is strict, code computes with `Decimal` to two decimals, and disagreement means no submit.
  New setting: `moltbook.solver_timeout_seconds` (25).
- (9b) `moltbook_post.verify()`: one POST /verify with send()'s protections, never retried. The key now
  has exactly two readers, send and verify; the AST test was widened by name.
- (9c) Migration 15 adds `moltbook_verifications`, append-only. The failure count is derived; answering
  stops at 3 in a row; `scripts.moltbook reset-verify` resumes it, with an approval_log row.
- (9d) Result texts: `SUBMITTED_HIDDEN` with `WHY_*` clauses, and `VERIFY_NO_ANSWER`. All approved as worded by Lyle 2026-12-18 (and `SOLVER_INSTRUCTIONS`).
- (9e) Wired into approve, which refuses when Ollama is unreachable, and into the immediate path.
  The tool timeout goes from 15 to 75 s (worst case 70).
- (9f) Isolation through the real loop: injection, the trace, the rows and the logs.

**Tested** with the stub transport and stub model only: no live call, no key, no Ollama. Eight
mutation checks, each restored, all caught (1 to 12 failures each).

**Known limits:** agreement at temperature 0 is weak evidence. The stop halts answering, not
posting, so challenges left unanswered still expire toward Moltbook's ten (P12; a decision for
Lyle). Moltbook's own count is not visible. The store must be at schema 15, so the server must
start once to migrate it.
