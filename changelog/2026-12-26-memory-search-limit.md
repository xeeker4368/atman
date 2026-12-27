# `memory_search` sends the model whole records, up to 20,000 characters (2026-12-26)

Branch `cc/search-cut`. Approved by Lyle to measure and build, 2026-12-26. Tier 2. **No configuration default changed, no new
setting, and no text the model reads was written or reworded.** What changes is how much of a result it is sent.

**Before.** Every tool result was cut at 4,000 characters (`agent.max_tool_result_chars`). A search returns 7 records, about 13,200
characters, so the model saw about 3.

**Now** a tool may declare its own limit (`Tool.max_result_chars`). Only `memory_search` does: 20,000, in
`program/tools/memory_search.py`. A longer result is still cut, with the same words as before. Every other tool keeps 4,000.

**Measured** on the retrieval eval's 20 answered questions, whether the answer is in what the model is sent:

| limit | 4,000 | 8,000 | 12,000 | 16,000 | 20,000 |
|---|---|---|---|---|---|
| answer present | 13 | 17 | 18 | 19 | 20 |

With the real model and only `memory_search` to go on, it answered 16 of 20 at 4,000 and 20 of 20 at 20,000 (one pass each,
one reader, descriptive).

**Options not taken:** leaving out continuation pieces gained nothing; a higher limit for every tool would lengthen web pages
too; shorter records would need new wording.

**Room.** An ordinary turn with four full searches still leaves about 5,000 tokens for earlier messages. Beside the longest
message allowed, a search takes the room of the prompt's own records, which already give way first (B21).

**Cost.** About 7 seconds more per search (14.7 against 7.6 seconds a turn), nearly all reading the longer result.

**Checked:** the retrieval eval against its baseline: no change. **Tests:** six in `tests/test_memory_search.py`.
