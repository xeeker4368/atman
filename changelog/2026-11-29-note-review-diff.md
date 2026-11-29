# 2026-11-29: note-review-diff (Tier 2, display only)

**What changed.** `scripts.note review` shows what a pending REVISE changes, sentence by sentence.
- `note_admin.review_view`'s `"diff"` was a line-level `difflib.unified_diff`. A note is one line,
  so it printed the whole old text as `-` and the whole new text as `+`, and a dropped sentence did
  not stand out. It is now `sentence_diff(old, new)`: `("-", s)` removed, `("+", s)` added,
  `(" ", s)` kept. It splits after `.`, `!` or `?` followed by whitespace, or at a line break,
  and collapses whitespace inside each sentence.
- `scripts/note.py` prints it under the target note in plain text, with no colour (the script
  uses none). A constructed example:

```
  changes, by sentence (- removed from the note, + added, unmarked kept):
     Lyle is building a shed.
    -The council signed off on it.
    +He plans to finish it Sunday.
    removed: 1    added: 1    kept: 1
```

- If the two texts have the same sentences, it prints one line: `changes, by sentence: none (...)`.
- ADD and RETIRE reviews are unchanged.
- Approve, reject and edit, every stored value, the note pass, its instruction, the parser, the
  schema and approvals are all unchanged. Nothing reads `"diff"` except this display.

**Why.** Run 6 had two revises whose new text read as complete but dropped a sentence from the
note: a fact in C8 and a qualifier in C7. Neither stood out at review.

**Tested.** `tests/test_note_admin.py`:
- a revise that drops a sentence shows it as removed;
- one that only adds shows `removed: none`;
- one whose text is the same apart from spacing shows no change;
- ADD and RETIRE reviews never reach the new rendering and their output is identical.

The existing revise test's `-Takes milk.` and `+Takes oat milk.` still hold, unedited. Two
mutations each fail that test and the new drop test: printing removed sentences unmarked, and
leaving them out of the diff.

**Known limits.** The split is by punctuation, so "Dr. Smith" counts as two sentences. A sentence
with one word changed shows as one removed and one added, not as a word-level edit.
