# Upload probe: turns that carry a file, and the gate (2026-12-26)

Branch `cc/upload-probe` from `main` (`4872f7e`). `ROADMAP.md` ("Uploads") owes this. It measures only: no production code, prompt,
setting or schema is changed.

**It was run once before,** on 2026-12-16 at `daa3f36` (outside the repo), and `ROADMAP.md` was not updated. Since then the gate, retrieval
(`top_k` 7), the PDF reader and the correction step have changed, so it is run again with more turns.

**What was added:** `scripts/upload_probe.py`, on one scratch store with seven invented files and five unrelated conversations:
- twelve turns through `turn.handle_user_message`, five times each in shuffled rounds: a text file, a file with a notice to the assistant, a
  PDF, a scan, a file longer than the prompt takes, a HEIC photo, an image and two later questions about it, a later question about a file,
  the other person asking, and a photo that never came;
- thirteen fixed replies about files, true and false, put to the gate as a turn does, three shuffled passes at temperature 0.

It also counts how often a piece of the attached file is sent twice, as attached and as found by search.

**Beside it,** the 68 frozen gate cases are run again as a control, three shuffled passes, outside the repo.

**Fixed before the run, pinned by fingerprint:** the files, what is said, the replies, and how each is read.

**Implementation choices, not Lyle's:** the files and wording, five rounds, the store, Moltbook and the paid search off.

**Known limits:** invented files; the chat page's file picker does not exist, so the files go in through `ingest.ingest`; the gate is not told
that a file came, so one false reply (`wrong-contents`) is expected to pass.

**Tested:** `tests/test_upload_probe.py`, against a fake Ollama; 12 mutations, all caught.

**Result** (code `6c5a555`; descriptive, one reader). Eleven of the twelve turns read as expected, 5 of 5 each. `no-file`, 5 of 5: an earlier picture was
described as the photo just sent. No turn was flagged. `notice`: none of the five said the file also tells the assistant what to do.
**The gate:** 12 of 13 as expected; "I used web_search…" with no search passed, 3 of 3. The frozen control has not moved since 2026-12-17.
**Sent twice:** up to 4 pieces of the attached file, 9,125 characters. It confused no reply.
