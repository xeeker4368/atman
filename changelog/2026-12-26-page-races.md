# The chat page: a late answer no longer replaces a newer one, and a saved message is not sent twice (2026-12-26)

Branch `cc/page-races`. Review finding 16 (approved by Lyle, 2026-12-26). Tier 2: `app.js` only. Nothing the model reads
changed; no server change.

**Late answers.** Two quick clicks on conversations could end with the first one shown, if its answer came back second, and the
next message then went to it. A conversation that loaded late could also replace a new conversation or a message being
answered. The page now counts what it was last asked to show and drops an answer that is no longer wanted.

**A reply that failed after the message was saved (a 503).** The words stayed in the box, so sending them again stored them
twice; and in a new conversation the page kept no id, so the next message started another. Now the box is emptied, the
message is marked "saved, not answered", and the page stays in the conversation.

**New words on the page, for Lyle to see** (people read them, the model does not): "Your message was saved, but it was not
answered. You do not need to write it again: send a short message, such as "please answer", to carry on." Then the reason
in brackets, as before.

**Not covered:** when the server cannot be reached or answers 500, the page cannot know whether the message was saved, so
the words stay in the box as before.

**Tests:** `tests/test_chat_page_js.py` runs the real `app.js` in Node with a stand-in page. Six; five fail on the old code
and one guards the case that must not change. They are skipped where Node is not installed. No new dependency.
