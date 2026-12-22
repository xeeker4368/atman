# Research: each page at the run's own limit, not chat's cap (2026-12-21)

Branch `cc/research-page-limit`, Tier 2. Design: `docs/RESEARCH_DESIGN.md` R2 (`PAGE_CHARS`).

**Problem.** The executor rendered pages with chat's `web_fetch` cap (`web_fetch.max_text_chars`
within `agent.max_tool_result_chars`, about 3,500 characters). That cap fits a chat tool result,
so a research note read only each page's opening.

**What changed.**
- `Bounds.page_chars`, 15,000 characters, a placeholder like the other bounds. It is recorded in
  the run's `bounds.values` and passed to `web_fetch.render_page(limit=...)`. It is not a config key.
- A page past the limit carries `render_page`'s own truncation line, the only marker. No new text
  reaches the model, and no dependency was added.
- Chat's `web_fetch` is unchanged. Its output for nine page kinds is pinned byte for byte,
  captured from main's code in the first commit.

**Worst case for the write call.** Four full pages, each with 2,000-character URLs and a redirect,
the longest topic, and `soul.md` and `operational.md` at their ceilings: 91,236 characters.

| chars a token | prompt + output | of `num_ctx` 32,768 | seconds (19.1 load, 227.2 and 22.2 tokens/s) | of timeout 300 |
|---|---|---|---|---|
| 4.0 | 22,809 + 2,048 = 24,857 | 7,911 spare | 19.1 + 100.4 + 92.3 = 211.8 | 88.2 spare |
| 3.0 | 30,412 + 2,048 = 32,460 | 308 spare | 19.1 + 133.9 + 92.3 = 245.2 | 54.8 spare |

The tests recompute both from the live config.

**Tested.** 22 new tests (12 for the page limit, 10 for the pin). 10 mutations, all caught against a
green baseline. Full suite: 3,530 passed, 44 skipped, at `ulimit -n 256`; `ruff` clean.

**Limitations.** At 3.0 characters a token the spare room (308) is below `history.safety_margin_tokens`
(512). That case needs 2,000-character URLs, which nothing caps before `render_page`'s header.
