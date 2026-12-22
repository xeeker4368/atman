# Research fetch: unusable results dropped, PDF text read (2026-12-22)

Branch `cc/research-fetch-fixes` from `a8aacc8`. Both came from the first three real runs (scratch store,
2026-12-22). Implementation choices, not Lyle's. No new model-facing text, dependency, migration or config key.

**What changed**
- **Results with no usable address.** The executor drops a search result whose URL has no host, a bad port,
  a bad IPv6 host or a scheme other than http(s) before the select call sees the list. The run record
  counts them per search with the engine that sent them, and the report lists them. Before, one with no
  host lost a fetch, and one with a bad port, if chosen, ended the run as `failed` / `unexpected`.
- `web_fetch.validate_url` is unchanged: chat's model reads its error's type and text, so the bad port is
  caught in the executor.
- **PDF text.** The research fetch reads a PDF with `extract.extract_pdf` (pypdf, as uploads), stopping at
  the page that passes the 15,000-character limit, in `render_page`'s existing header and truncation line.
  `Bounds.pdf_bytes` (10 MB, in code) replaces the 2 MB cap for PDFs only; over it, `too_large` and no text.
  The record gives the reason for an unread PDF. The dispatch allows 35 s, not 25.
- The extractor logs a failure's type only: pypdf's message can quote the file.

**Tested**: 45 new tests. Chat's `web_fetch` is pinned by captures taken before any code changed: a readable
PDF, the same PDF mislabelled, and six bad URLs' error texts. 24 mutations: 23 caught at first, and the
missed one (a cut landing exactly on a page end) after a test was added. Stubs only.

**Limitations**: no OCR. A long PDF's first 15,000 characters may be mostly front matter. A PDF sent with
another content type keeps the 2 MB cap. A dropped result is not replaced. A PDF that takes too long is
abandoned at 35 s, and its thread runs on until it finishes. No real PDF or search was tried.

**Follow-up**: the claim check, planned and not built, and chat's own bad links (`docs/BACKLOG.md`).
