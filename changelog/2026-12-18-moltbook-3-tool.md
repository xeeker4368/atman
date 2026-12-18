# Moltbook build, piece 3: the posting tool on the queue path (2026-12-18)

Tier 3. Design: `docs/MOLTBOOK_POST_DESIGN.md` P4, P7.

**What changed**
- `program/tools/moltbook_post.py`: `moltbook_post(title, content, submolt?)`, declaring
  `moltbook.use`, `takes_attribution`, `refused_after_untrusted`; enabled only when both Moltbook
  flags are on. With approval required it writes one pending draft and reports a
  `Record("moltbook_draft")`; the pending cap and a blank post return text and no record. With
  approval off it raises "not built" until piece 4.
- `program/tools/moltbook_texts.py`: every model-facing posting string, one constant each, marked
  as awaiting Lyle's approval (some marked PLACEHOLDER).
- Receipts read a draft's row: `draft_awaiting_approval`, `draft_rejected`, `posting_unconfirmed`,
  `posted`, `not_posted`, `post_outcome_unknown`. These words reach the model through the
  earlier-tools list. A posting call that wrote no record reads `not_posted` (unknown on a timeout).
- **B20:** the schema costs 670 characters, 167 tokens (11 tools, 5,947 characters, 1,487 tokens).
  Headroom beside a maximal message goes from 3,197 to **3,030**, pinned in `tests/test_turn.py`;
  `config/defaults.toml`'s derivation and the backlog line are updated.

**Deviation:** one description for both modes (the result says which happened), not P11's
per-mode description, which would need a description chosen when the registry is built.

**Tests:** `tests/test_moltbook_post_tool.py` (20). The pins of the tool set, the side-effect set
and `NO_FIXED_EMPTY` gain `moltbook_post`.
