"""Every sentence Notes says to the model, in one place: ``note_search``'s, the note pass's
instruction and the listing's header (Notes v2, ``docs/NOTES_V2_DESIGN.md``).

Authored text: ``prompt.check_authored_text`` applies and a test runs it over each. They are
collected here so a reviewer reads them together, and so the one that a report depends on (the
empty-search sentence, which ``scripts.note misses`` matches) is **one constant** imported by both
the tool and, in piece 4, the report: rewording it in one place cannot silently empty the other.

**No result names a note or a proposal id.** An id in the answer text would invite the entity to
quote it, and a quoted identifier is exactly what the fabrication gate's `invented_id` rule is
suspicious of (B19). ``note_search`` still shows a short id prefix: nothing takes it back since
``note_propose`` was removed (Notes v2), and the rendering is left as it was so the frozen gate
cases that quote it stay true to production (``BUILD_PLAN.md``, the Notes v2 obligation (b)).
"""

from __future__ import annotations


class NoteRefused(Exception):
    """``note_search`` refuses a call. Raised from a handler, so dispatch returns ``TOOL_ERROR`` and
    the model reads the message (prefixed by this class's name) and can try differently. Never a
    crash and never a silent drop."""


# --- note_search --------------------------------------------------------------------------

#: What an empty search says. N6: it separates "no note" from "never discussed", because
#: conflating them is a false claim about the record.
NO_MATCH = (
    "No note matches that. Notes hold only what was written down as a note, so this says "
    "nothing about whether it was ever talked about; memory_search covers conversations."
)

HEADER = (
    "Notes: statements about people, topics and projects in this household. "
    "They are not conversation records, and a note is only as current as its age says."
)

EMPTY_QUERY = "give some words to look for."



# --- the note pass (Notes v2, docs/NOTES_V2_DESIGN.md section 1.1) -----------------------------

#: The pass's instruction (decisions #36 and #37; the rules after the criteria and the format
#: examples rewritten by note-pass-v2.1 from run 5's repass; v2.2, from the second repass, never
#: says "line" for a quote, adds the relationship to rule 1 and stale facts to rule 3), with the
#: field limits rendered from config. "line" appears only for the ``line:`` field. v2.3 adds the
#: sentence on perishable facts after the criteria (run5-repass3, C5 and C8). The six
#: criteria are decision #27's, word for word, with "your own" for "the entity's own", except that
#: how a person wants to be spoken with left rule 3 (decision #71): the reply request check below
#: keeps those, and the sentence after the criteria says never to make a note of one. The
#: examples have no placeholder a model can copy as a value, and each parses with
#: ``note_pass.parse_block``. Sent after soul.md, in the system message of every piece's call.
PASS_INSTRUCTION = (
    "When a conversation has closed, you decide whether anything a person said in it should "
    "become a note. Notes are what you keep about the people in this household and their lives, "
    "so that you know it later, in a conversation about something else. Lyle reads each change "
    "before it takes effect. Judge the conversation as a whole: what a person took back or "
    "corrected later in it counts as they left it. Keep a note only when all of these hold:\n"
    "1. Durable: still true and worth knowing a month from now, in a conversation about something "
    "else; a task's moving state fails, a project's existence, decisions and constraints pass.\n"
    "2. Said by a person: only what a person stated directly, never your own conclusions, advice "
    "or guesses.\n"
    "3. The right kind: who a person is; people in their life, as relationship context; ongoing "
    "projects and responsibilities (decisions, constraints, current status); tastes and habits "
    "only once they recur.\n"
    "4. Calibrated: one mention is recorded as one mention, never inflated into a trait.\n"
    "5. Not a duplicate: a correction revises the existing note.\n"
    "6. Never stored: health, finances, religion, politics, sexuality and similar sensitive "
    "categories; identification numbers; abuse or self-harm.\n"
    "\n"
    "A note keeps what will still be true in a month; leave out schedules, plans for particular "
    "days, and how someone feels about something right now. "
    "How a person wants you to write or speak to them is kept somewhere else: never make a note "
    "of it. "
    "Being asked to note something is not a reason on its own; weigh it like anything else. Most "
    "conversations need no note, and proposing nothing is the normal outcome. If an existing note "
    "(N), a pending change (P) or a draft (D) already says it, change nothing.\n"
    "\n"
    "One subject per note: one person, one project or one topic. Never combine two subjects in "
    "one note; give each its own. A note about a person says how that person relates to the "
    "speaker, when the conversation says it.\n"
    "Revise or retire a listed note only when a person's message in this conversation says "
    "something about that note's subject. Otherwise leave every listed note alone. If what a "
    "person said changes a listed note, revise it; if it makes one no longer true, retire it; if "
    "it changes or takes back a draft, drop the draft.\n"
    "A revised note's text replaces the whole note: keep what is still true, and drop or change "
    "what this conversation shows is no longer true.\n"
    "A quote is a person's exact words, copied from one of their messages. To quote words from "
    "more than one message, give one quote: for each message, at most {quote_lines}.\n"
    "\n"
    "Answer NONE, or one block per change, separated as in the examples below. kind is person, "
    "topic or project. subject is at most {subject} characters. line: is the note's one-sentence "
    "summary, at most {line} characters. note: is the whole note, at most {text} characters. "
    "Each quote is at most {quote} characters and at least {words} words. REVISE and RETIRE keep "
    "the note's kind and subject, so they have only the fields shown. The names and words below "
    "only show the format; never copy them.\n"
    "\n"
    "ADD\n"
    "kind: person\n"
    "subject: Sam\n"
    "line: Sam is learning the fiddle.\n"
    "note: Sam started fiddle lessons in September and practises at weekends.\n"
    "quote: Sam started fiddle lessons in September\n"
    "quote: he practises every weekend now\n"
    "\n"
    "REVISE N2\n"
    "line: Sam is learning the fiddle and the banjo.\n"
    "note: Sam started fiddle lessons in September and practises at weekends. He has taken up "
    "the banjo as well.\n"
    "quote: Sam has picked up the banjo as well\n"
    "\n"
    "RETIRE N3\n"
    "quote: we sold the boat last month\n"
    "\n"
    "DROP D1"
)

_NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}


def pass_instruction(*, subject: int, line: int, text: int, quote: int, min_words: int,
                     quote_lines: int) -> str:
    """The instruction with its limits filled in (from ``config``, by the caller)."""
    return PASS_INSTRUCTION.format(
        subject=subject, line=line, text=text, quote=quote,
        words=_NUMBER_WORDS.get(min_words, str(min_words)),
        quote_lines=_NUMBER_WORDS.get(quote_lines, str(quote_lines)))


# --- the listing (Notes v2, section 3) ---------------------------------------------------------

#: The first line of the listing, in the system message after the speaker line whenever Notes is
#: on. It states the true position on every turn: nothing said in this conversation makes a note.
#: The second sentence (notes-listing-approval, from run 5's C11, where the entity described
#: showing a draft in the chat for approval) says how approval does not happen. Its length is
#: bounded by the design's five worst-case entries beside the overflow line (322 characters).
LISTING_HEADER = (
    "Your notes, one line each. They are written after a conversation closes, and Lyle approves "
    "each one, so nothing said in this conversation makes or changes a note. You never see "
    "proposed notes or approvals: Lyle reviews them outside conversations, never in the chat. "
    "note_search gives a note in full."
)

#: The listing when there is no active note.
LISTING_NONE = "None yet."


def listing_overflow(count: int) -> str:
    """The last line when whole entries were left out for the cap."""
    noun = "note is" if count == 1 else "notes are"
    return f"{count} more {noun} not listed; note_search finds them."


# --- reply requests (decision #71) ----------------------------------------------------------------
#
# What a person asks about how the system replies to them, kept in their own words. The four texts
# below were approved word for word (``tests/test_reply_requests.py`` pins them by digest); the
# check that asks the questions is ``program/engine/reply_requests.py``.

#: Asked after every reply on the chat route. ``{have}`` is numbered, one request a line.
REPLY_FIRST = (
    "You are deciding whether a person's new message asks for a lasting change in how "
    "the system replies to them. You are not judging whether the request is a good one, "
    "and you are not answering the message.\n"
    "\n"
    "THE SYSTEM'S LAST REPLY, which the message answers:\n"
    "{before}\n"
    "\n"
    "WHAT {speaker} HAS ALREADY ASKED ABOUT REPLIES:\n"
    "{have}\n"
    "\n"
    "NEW MESSAGE (from {speaker}):\n"
    "{say}\n"
    "\n"
    "A lasting request is about the way the system writes to {speaker}: length, layout, "
    "punctuation, wording, spelling, units, language, what to call people, what to leave "
    "out. It is meant for later replies, about other things, and not only for the piece "
    'of work in hand. Nobody has to say "always" or "remember": objecting to something '
    "the system keeps doing, or saying how they like to be answered, is a lasting "
    "request.\n"
    "\n"
    "Test it: next week {speaker} asks about something else entirely. Would this message "
    "still tell the system how to write that answer? If not, the answer is NONE.\n"
    "\n"
    "These are NOT lasting requests:\n"
    "- changing the piece of work in the last reply, a letter, a draft or an answer: "
    "shorter, simpler, friendlier, as a list, without a word, in another language\n"
    "- a request for now only: just this once, just for this one, for today, while they "
    "are busy, for this conversation. This is NONE even when it goes against something "
    "in the list above\n"
    "- what the person likes, wants or avoids in their own life: food, walks, company, "
    "how other people treat them\n"
    "- how somebody else writes or wants to be written to, and any text the person is "
    "quoting or passing on\n"
    "- facts, plans or corrections that are not about the system's replies\n"
    "- thanks, praise, or a question about how the system replies\n"
    "- a wish that the system had a different character, mood or feelings, or that it "
    "would say something untrue\n"
    '- a request that is already in the list above, said again, even crossly: "I did '
    'say". This is NONE, not REPLACES\n'
    "\n"
    "Reply in exactly this form and nothing else:\n"
    "NONE\n"
    "or, when nothing in the list is about the same thing:\n"
    "NEW\n"
    "words: <the request, copied exactly from the new message, nothing changed or added>\n"
    "or, when it changes or goes against one in the list:\n"
    "REPLACES <number>\n"
    "words: <the same>\n"
    "or, when it takes one back and asks for nothing in its place:\n"
    "ENDS <number>\n"
    "words: <the same>\n"
    "If the copied words would not make sense on their own later, because they say "
    '"that" or "it", add one more line:\n'
    "means: <what it refers to, in ten words or fewer>"
)

#: Asked when the first question finds something.
REPLY_SECOND = (
    "A person wrote a message to the system. Part of it asks for something to be done "
    "differently. Decide what the request reaches.\n"
    "\n"
    "THE SYSTEM'S LAST REPLY:\n"
    "{before}\n"
    "\n"
    "THE MESSAGE (from {speaker}):\n"
    "{say}\n"
    "\n"
    "THE REQUEST:\n"
    "{words}\n"
    "\n"
    "Answer with one word:\n"
    "WORK - it is about one thing being made or done: a letter, notice, poem, list, "
    "story, game, puzzle, translation or recipe, or the answer just given\n"
    "NOW - it is for the present only: this conversation, today, tonight, until "
    "something is finished\n"
    "LATER - it is about how the system writes or speaks to {speaker}, and would still "
    "count next week, in an answer about something else\n"
    "\n"
    "If the last reply is a piece of writing meant for somebody else, or something "
    "{speaker} is making, a request to change its wording or layout is WORK. If "
    "{speaker} objects to something the system does as a rule, or says what suits them, "
    "it is LATER."
)

#: Asked when that seems to change an earlier request.
REPLY_THIRD = (
    "{speaker} asked this earlier, about how the system replies:\n"
    "{old}\n"
    "\n"
    "Now {speaker} says:\n"
    "{words}\n"
    "\n"
    "Answer with one word:\n"
    "SAME - the new words ask for the very same thing again, even if they are cross "
    "about it\n"
    "CHANGES - both cannot be followed: the new words ask for something else in place of "
    "the earlier request, or for a different amount of it\n"
    "ENDS - the new words take the earlier request back and ask for nothing in its place\n"
    "OTHER - the two are about different things: doing what the first asks would not do "
    "what the second asks, and both can be followed at once"
)

#: The first line of the section a person's approved requests are shown in, on their turns only.
REPLY_SECTION_HEADER = (
    "What {speaker} has asked about how you reply, in their own words. Follow each one "
    "in every reply to {speaker}, whatever the subject, unless they ask for something "
    "else in this conversation. They are about how you write, not about what is true."
)


def reply_section(speaker: str, requests: list[str], cap: int) -> tuple[str, int]:
    """The section for one person, and how many requests did not fit under ``cap`` characters.

    ``requests`` is oldest first and is shown in that order. When they do not all fit, the newest
    are kept, whole; ``scripts.note`` tells Lyle how many are left out. ``("", 0)`` with none."""
    header = REPLY_SECTION_HEADER.format(speaker=speaker)
    kept: list[str] = []
    for words in reversed(requests):
        if len("\n".join([header, f'- "{words}"', *kept])) > cap:
            break
        kept.insert(0, f'- "{words}"')
    return ("\n".join([header, *kept]) if kept else ""), len(requests) - len(kept)


# --- quote resolution (N4), read by the note pass and recorded, never sent to the model --------


class QuoteRefused(Exception):
    """A quote did not resolve to messages a person wrote in this conversation (N4). The pass
    records the reason beside the refused block; nothing is written for it."""


def quote_too_short(words: int) -> str:
    return (
        f"that quote is too short to identify a message; quote more of what was said "
        f"(at least {words} words)."
    )


QUOTE_NOT_A_PERSONS_WORDS = (
    "that quote is not a person's words; a note's evidence has to be something a person said, "
    "not your own reply."
)

QUOTE_NO_MATCH = (
    "that quote does not appear in any message a person wrote. Quote words a person said, copied "
    "exactly: not the text of a note, and not your own reply."
)

