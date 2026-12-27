# The log no longer holds what was said (2026-12-26)

Branch `cc/log-no-text`. Review finding 12 (approved by Lyle, 2026-12-26), and the backlog's "no usable verdict" entry, which
is the same fault. Tier 2. Log lines only: nothing the model reads, no stored record and no setting changed.

**Before.** These lines held a piece of a message or a search: every `memory_search` and `web_search` (first 80
characters), every `web_fetch` (first 120 of the address), a word search FTS5 refused (the person's whole message as
words), and the gate and correction step when the classifier's reply could not be used (up to 120 characters of it).

**Now** they give the length of the query, the host of the address, SQLite's error name, or the error's type. Why a
reply was not checked is still in the store with that reply. A correction step that was down still logs its full reason.
The phrases the play kit watches for are unchanged.

**Replaces:** the logged text above. What was searched is still in the reply's stored tool record.

**Left on purpose:** the correction dropped under rule D5 is logged with both reasons, since it is written nowhere else; it
can only happen with `corrections.person_corrects_entity` on. Names of uploaded files and names tried at login are
still logged.

**Tests:** `tests/test_log_no_text.py`, nine; eight of them fail on the old code.
