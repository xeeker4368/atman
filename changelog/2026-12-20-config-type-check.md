# 2026-12-20: Moltbook settings are type-checked at startup (Job R)

**Branch** `cc/config-type-check`. Tier 3 (external effect: whether posting is on).

**The defect** (found 2026-12-19 while writing `docs/RESEARCH_DESIGN.md` R16, confirmed on a
scratch config). TOML keeps a quoted `"false"` as text, and the accessors read the switches with
`bool(get(...))`, so `enabled = "false"` and `posting_enabled = "false"` in `config/local.toml`
turned Moltbook reading and posting **on**. `int(get(...))` similarly accepted `"3"`, `1.5` (as 1)
and `true` (as 1) for the ceilings.

**The fix.**
- `config.typed_setting(section, key, default, bool|int)`, one shared helper (R16's `[research]`
  settings are meant to reuse it). It never converts. A non-boolean, or a non-integer (bool, text
  and decimals included), raises `ConfigError` naming the setting and the type expected, and
  describes the configured value by its type only, never its text.
- **Replaced:** `bool(get(...))` in `moltbook_enabled`, `moltbook_posting_enabled` and
  `moltbook_approval_required`, and `int(get(...))` in `moltbook_posts_per_day` and
  `moltbook_max_pending`, each by `typed_setting`. The minimum-1 checks are unchanged. Nothing
  removed.
- `config.check_moltbook()` checks all five keys, each on its own, so `posting_enabled` is checked
  while `enabled` is off. It runs at startup in `lifespan`, after `check_search`. It does not read
  `api_key`.
- A missing key keeps its default (off; `approval_required` true; 1; 3). `ANAM_*` values parse as
  before.

**Tests:** `tests/test_config_types.py` (53). The order pin in `tests/test_store_lock.py` gains
`check_moltbook` at position 2, an intended change. Four mutations, each caught.

**Docs:** one status line each in `docs/MOLTBOOK_POST_DESIGN.md`, `config/defaults.toml`,
`config/local.example.toml`, and an invariant in `ARCHITECTURE.md`.

**Not fixed (adjacent):** five other switches still use `bool(get(...))`: `comfyui.enabled`, `corrections.person_corrects_entity`, `search.store_snippets`, `notes.enabled`, `retrieval.expand_siblings`.
