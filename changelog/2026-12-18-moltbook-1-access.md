# Moltbook build, piece 1: settings and the Lyle-only tools (2026-12-18)

Tier 3. Design: `docs/MOLTBOOK_POST_DESIGN.md` P1 and P10; decisions #50, #58, #60, #61.

**What changed**
- `[moltbook]` gains `posting_enabled` (false; no effect unless `enabled`), `approval_required`
  (true), `posts_per_day` (1) and `max_pending` (3), all bootstrap-only, with accessors and
  `ANAM_MOLTBOOK_*` overrides. `config.moltbook_api_key()` raises when the key is unset; nothing calls
  it yet.
- Capability `moltbook.use` (admin). `Tool.capability` and `Tool.refused_after_untrusted`; reserved
  keywords `actor` and `tools_this_turn`, refused in `parameters`.
- `ToolRegistry.for_actor` withholds tools the speaker may not use; the loop narrows the registry per
  speaker before any schema is sent, and `turn.py` passes the speaker as `actor`. Dispatch refuses a
  capability tool with no actor or the wrong role as a new outcome, `refused` (never run), with one
  fixed text; the Moltbook handlers check again (`moltbook.lyle_only`).
- The loop tells a `refused_after_untrusted` tool which tools were named this turn, same message
  included (used by piece 4).
- Decision #61 (web text counts for the refusal after a read) is recorded in its own commit.

**Tests:** `tests/test_moltbook_access.py` (33). Changed: `test_creative_write.py` and
`test_permissions.py` (the capability set now includes `moltbook.use`), `test_empty_result.py` and
`test_moltbook.py` (dispatch with the operator as speaker), `test_attribution.py` (docstring only).
Mutation checks: removing the offering filter fails 3; removing the dispatch check fails 5; removing
the handler check fails 8.

**Limitations:** "admin" is a role, not a person: any admin user gets the tools (P10).
