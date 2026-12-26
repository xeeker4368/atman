# Vague mention probe: does a message with no hint of its subject mark the wrong statement corrected? (2026-12-25)

Branch `cc/vague-mention-probe` from `cc/candidate-rank` (`d60b99d`). Lyle's yes, to measure only: nothing is fixed and no production code,
prompt or setting is changed.

**Why:** the arms probe said six such messages as the first words of a conversation. Search never found the old statement, and 31% to 42%
were linked to a wrong one. People have usually mentioned the subject first.

**What was added:** `scripts/vague_mention_probe.py`. The same six messages, on the same kind of store (55 conversations, two households, five
draws), each said four ways: with nothing before it; just after the subject was named without a value; the same with three ordinary messages
between; and, as a control, just after the old value was stated. 240 conversations, each with the old list (newest twelve) and production's.

**How a link is read:** right, to the message that only named the subject, to any other statement (wrong), or none.

**Fixed before the run, pinned by fingerprint:** the messages, what is said before them, the draws and the expected readings. Expected: fewer
wrong links once the subject is named, but not none; nearly all right in the control; little difference between the lists.

**Implementation choices, not Lyle's:** the wording of what is said before, five draws, three messages between, and the control.

**How many:** at most 480 calls, about 40 minutes.

**Tested:** `tests/test_vague_mention_probe.py`, with a fake classifier; 11 mutations, all caught.

**Result, 2026-12-26** (399 calls, one stop at 01:40 and a restart; descriptive, one reader; nothing fixed). Wrong links of 60, old list and
production's: nothing said before, 18 and 22; subject just named, 17 and 17; named a little earlier, 10 and 16; old value just stated, 9 and 10.
Links to the message that named the subject: 3 and 6, then 2 and 9. Right links in the control: 41 and 39. Search never found the old statement.
**Against the expected readings:** naming the subject hardly helped, and the control was not nearly all right. Two of the six messages (`F26`,
`passing-appointment`) made 57 of production's 65 wrong links; `F26` went to a wrong statement in the control too, 10 of 10.
