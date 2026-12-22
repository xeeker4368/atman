# Finding 4, the search half: an upload returned by `memory_search` (2026-12-21)

Branch `cc/fix-search-upload` from `f791f0a`. Closes the `docs/BACKLOG.md` "Next" item recorded by
research piece 5 (an implementation choice, not Lyle's). No new model-facing text.

**What changed**
- `loop.markers_in_result` (replacing piece 5's `research_notes_in_result`) reads a `memory_search`
  result's record opening lines and returns `RETRIEVED_UPLOAD` for an uploaded file or an uploaded
  image's description, and `RETRIEVED_RESEARCH_NOTE` for a research note. The loop adds them for the
  calls after the search, in that message and the next. With approval off, a post after it gets the
  existing `REFUSED_AFTER_UPLOAD`; `REFUSED_AFTER_UNTRUSTED` still wins beside web, Moltbook or research
  text (`moltbook_post` unchanged).
- `prompt.record_opening_pattern` matches an upload's full opening line (uploader and filename, any
  text) as well as its label, and names the markers exactly (`record N`, `record N, continued M`,
  `attached record N`). Stored lines beginning with those are indented by `_hold`, so a forged line
  cannot match; before, any bracketed prefix (`[note · uploaded file, ...`) could. The trace view
  uses the same pattern, and every real opening line still matches.

**Tested**: 18 new tests, among them both opening-line forms for both upload kinds, an upload only
in a continuation piece, hostile filenames, six forged lines in three record kinds, and a full-stack
chat turn where the real `memory_search` finds Jodie's file or image and the post after it is refused
(the turn's own retrieval stubbed to nothing), with its control. 10 mutations, all caught.
Stubs and scratch stores only.

**Limitations**: a post written before the search in the same message is not refused (accepted for
piece 5); an upload's continuation withheld by the records cap is not seen, as it was not sent.
