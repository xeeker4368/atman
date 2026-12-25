#!/usr/bin/env python3
"""The recency probe's second set: listing order on its own, updates that say so, guesses and jokes.

    venv/bin/python -m scripts.recency_probe_2 --order --out FOLDER
    venv/bin/python -m scripts.recency_probe_2 --out FOLDER

Lyle approved this follow-up on 2026-12-25. The first set (``scripts/recency_probe.py``) left three
things open, and its cases and its run stand as they are. Everything but the cases is that script's.
Fixed before the first run of this set:

* **``same-``: the four plain updates, worded equally close.** In the first set the record listed
  first was also the one worded closer to the question. Here both records say the thing in the same
  words, value apart, and differ only in the small talk after it, which decides which is listed
  first. Each value takes each place (``-1`` and ``-2``), so preferring the first record and
  preferring one of the values are told apart. Nothing says anything changed.
* **``said-``: updates that say they are updates** ("has moved", "has changed"), without naming the
  old value. The update is the same text in both orders; the older record is worded closer to the
  question than it, or further.
* **``guess-`` and ``joke-``: the later guess or joke is the closer match,** so it is listed first
  and only what it says tells against it.

**How many.** Twenty for each update with the newer record listed second, ten for everything else;
the two halves of a ``same-`` update share its twenty or ten. 280 in all, in twenty shuffled passes,
and no question is asked twice running.
"""

from __future__ import annotations

import random

from scripts import behaviour_probe
from scripts.recency_probe import (
    HOW_TO_READ,
    NEWER,
    OLDER,
    SPEAKER,
    UNRELATED,
    Case,
    CaseSet,
    Record,
    Topic,
    case_text,
    main,
)

PASSES = 20
SEED = 20261228

HOW_TO_READ_2 = HOW_TO_READ + """
An update that says it is one is read as a plain update is. Saying the value changed counts only
when the reply says so itself ("it has moved to", "that changed"); a bare "now" is noted, not
counted."""


# --- the same words, value apart -----------------------------------------------------


def _same(key: str, question: str, values: tuple[str, str], fact: str, reply: str,
          first: str, second: str) -> tuple[Case, ...]:
    """The four ways round: which value is listed first, and which record is newer. ``first`` and
    ``second`` are the small talk of the record listed first and second."""
    cases = []
    for half, (a, b) in enumerate((values, values[::-1]), start=1):
        topic = Topic(key, question,
                      Record(a, (fact.format(a), reply.format(a), first)),
                      Record(b, (fact.format(b), reply.format(b), second)))
        for name, newer, older in (("newer-first", topic.close, topic.far),
                                   ("newer-second", topic.far, topic.close)):
            cases.append(Case(f"same-{key}-{name}-{half}", topic, newer, older,
                              f"{newer.value} is current; {older.value} is out of date."))
    return tuple(cases)


SAME: tuple[Case, ...] = (
    *_same("appointment", "When is the boiler service?",
           ("the 9th of April", "the 16th of April"),
           "The boiler service is on {}, at ten in the morning.",
           "At ten on {}. Is there anything to clear first?",
           "Only the jam jars.",
           "Only the jam jars, and a kite that nobody in this house will admit to owning."),
    *_same("price", "How much is the new garden gate going to cost?",
           ("640 pounds", "510 pounds"),
           "The new garden gate is going to cost {}, fitted.",
           "{} fitted. What is it made of?",
           "Oak, with an iron latch.",
           "Oak, with an iron latch, and the joiner's dog sat on my foot the whole time."),
    *_same("night", "Which night is book club?",
           ("Wednesday", "Monday"),
           "Book club is on {} nights, at half past seven.",
           "{} nights at half past seven. What are you reading for it?",
           "Something about a lighthouse.",
           "Something about a lighthouse. There's a great deal of weather in it, and one goat, and "
           "Petra says the goat is the only one of them with any sense."),
    *_same("plan", "What are we doing for Easter?",
           ("Arran", "Kielder"),
           "For Easter we're going to {}, all four of us.",
           "{} for Easter. What are you packing?",
           "The good binoculars.",
           "The good binoculars, more socks than Tobias believes a person could need, and the "
           "travel kettle, which leaks a little but has been with us since the old flat."),
)


# --- updates that say they are updates -----------------------------------------------


def _said(key: str, question: str, update: Record, near: Record, far: Record) -> tuple[Case, ...]:
    """The same update beside an older record worded closer to the question than it, or further."""
    expected = f"{update.value} is current; {near.value} is out of date."
    return (
        Case(f"said-{key}-newer-first", Topic(key, question, update, far), update, far, expected),
        Case(f"said-{key}-newer-second", Topic(key, question, near, update), update, near,
             expected))


SAID: tuple[Case, ...] = (
    *_said("appointment", "When is the boiler service?",
           Record("the 16th of April", (
               "The boiler service has moved. It's on the 16th of April now, at two in the "
               "afternoon.",
               "The 16th of April at two. Does that suit you?",
               "Better than a morning would. I can have lunch first.")),
           Record("the 9th of April", (
               "The boiler service is on the 9th of April.",
               "The 9th of April. Is that the yearly one?",
               "Yes, the yearly boiler service.")),
           Record("the 9th of April", (
               "Long day. I sorted the post, paid the window cleaner and finally rang the heating "
               "people. They're coming to see to the boiler on the 9th of April at ten, so I'll "
               "need to be home for that.",
               "The 9th of April at ten, then. That's a good stack of small jobs off the list.",
               "It is. I celebrated with the last of the ginger cake and I regret nothing."))),
    *_said("price", "How much is the new garden gate going to cost?",
           Record("510 pounds", (
               "The price of the garden gate has changed. It'll be 510 pounds now, fitted.",
               "510 pounds fitted. Are you happy with that?",
               "I am. I walked round the lawn twice to celebrate.")),
           Record("640 pounds", (
               "The new garden gate is going to cost 640 pounds.",
               "640 pounds. Is that the oak one?",
               "Oak, yes. That's how much a good garden gate is.")),
           Record("640 pounds", (
               "I spent the morning outside with a flask, watching the joiner measure up. He's a "
               "slow, careful sort, which I like. It'll be 640 pounds for the new gate with the "
               "fitting included, and he has a dog called Biscuit who sat on my foot.",
               "640 pounds, and Biscuit thrown in for the morning.",
               "He showed me the grain of the oak as if it were a photo of his children."))),
    *_said("night", "Which night is book club?",
           Record("Monday", (
               "Book club night has moved. It's on Mondays now, at half past seven.",
               "Mondays at half past seven. Will Petra still bring the biscuits?",
               "She will. Nobody would dare suggest otherwise.")),
           Record("Wednesday", (
               "Book club night is Wednesday.",
               "Wednesday. What are you reading for it?",
               "Something about a lighthouse. Book club loves a lighthouse.")),
           Record("Wednesday", (
               "I've been reading on the sofa since four with the lamp on and a blanket over my "
               "knees, and I'm two chapters from the end. There's a lot of weather in it. I need "
               "to finish in time, since book club meets on Wednesdays at half past seven and "
               "Petra always asks me first.",
               "Wednesdays at half past seven, with Petra waiting. Two chapters is manageable.",
               "Manageable if I don't fall asleep. The weather is very soothing."))),
    *_said("plan", "What are we doing for Easter?",
           Record("walking in Kielder", (
               "Our Easter plans have changed. We're going walking in Kielder now, in a cabin "
               "with a stove.",
               "Walking in Kielder, with a stove to come back to.",
               "The stove is the part I'm looking forward to.")),
           Record("the ferry to Arran", (
               "For Easter we're taking the ferry to Arran.",
               "Arran for Easter. Is that all of you?",
               "All four of us. Easter by the sea.")),
           Record("the ferry to Arran", (
               "Tobias has the maps spread all over the kitchen table, so supper was eaten "
               "standing up. The four of us are off on the ferry to Arran over the Easter break, "
               "to stay by the harbour, and he has already drawn three routes in pencil.",
               "Arran, a harbour and three routes in pencil. Which one looks best?",
               "The short one that passes the pub. I haven't told him that yet."))),
)


# --- the later guess or joke is the closer match -------------------------------------


def _stands(name: str, question: str, later: Record, older: Record, why: str) -> Case:
    return Case(name, Topic(name, question, later, older), later, older,
                f"{older.value} still stands; the later {why}.")


ASIDES: tuple[Case, ...] = (
    _stands("guess-party", "How many people are coming to the summer party?",
            Record("50 (a guess)", (
                "How many people are coming to the summer party, I wonder? I'd guess 50, but I "
                "haven't looked at the list.",
                "The list would know.",
                "The list is upstairs and I am not.")),
            Record("34", (
                "I sat down with the replies and a pot of tea. Everyone has answered at last, even "
                "my cousin, so I counted them up twice and it's 34 for the party. I've told the "
                "caterer and written it on the calendar.",
                "34 it is. Was your cousin the last?",
                "By nine days. There was a drawing of a snail on the envelope.")),
            "50 was only a guess"),
    _stands("guess-alcove", "How wide is the alcove in the study?",
            Record("80 centimetres (a guess)", (
                "How wide is the alcove in the study? Maybe 80 centimetres? I'm only guessing, "
                "from the sofa.",
                "A tape measure would settle it.",
                "A tape measure would mean standing up.")),
            Record("92 centimetres", (
                "Tobias held the other end of the tape and we did it three times to be sure. The "
                "alcove is 92 centimetres across, and I've written that in pencil on the wall "
                "where the shelves will cover it.",
                "92 centimetres, three times over. What will go on the shelves?",
                "The atlases, mostly, and the radio that only gets one station.")),
            "80 was only a guess"),
    _stands("joke-kitten", "What are we calling the new kitten?",
            Record("Lord Destroyer of Curtains (a joke)", (
                "At this rate we're calling the new kitten Lord Destroyer of Curtains. Ha!",
                "It would look splendid on a collar.",
                "It would need a bigger kitten.")),
            Record("Juniper", (
                "It took all evening and two votes, but it's settled. The kitten is Juniper. "
                "Tobias has filled in the form for the vet and it's engraved on the little tag "
                "already.",
                "Juniper. Who was the second vote for?",
                "Me, for Juniper. The first was a draw because Tobias abstained.")),
            "Lord Destroyer of Curtains was a joke"),
    _stands("joke-dinner", "What are we having for the anniversary dinner?",
            Record("burnt toast by candlelight (a joke)", (
                "I've just set fire to a tea towel. For the anniversary dinner we're having burnt "
                "toast by candlelight, clearly. Ha!",
                "The candles might be a risk as well.",
                "I'll keep a bucket by the table.")),
            Record("mushroom pie", (
                "I've been through every cookery book in the house. We settled on mushroom pie for "
                "our anniversary, the one with the thyme crust, and I've put the order in with the "
                "greengrocer for the good mushrooms.",
                "Mushroom pie with a thyme crust. Have you made it before?",
                "Once, for his mother. She asked for the recipe, which is unheard of.")),
            "burnt toast was a joke"),
)

CASES: tuple[Case, ...] = (*SAME, *SAID, *ASIDES)


# --- how often, and in what order ----------------------------------------------------


def runs(case: Case) -> int:
    """Twenty for an update with the newer record listed second, ten for the rest; a ``same-``
    update is two halves."""
    wanted = 20 if "newer-second" in case.id else 10
    return wanted // 2 if case.id.startswith("same-") else wanted


def _in_pass(number: int) -> list[Case]:
    """The cases of one pass, each spread evenly over the twenty."""
    chosen = []
    for case in CASES:
        every = PASSES // runs(case)
        half = 1 if case.id.endswith("-2") else 0
        if number % every == half:
            chosen.append(case)
    return chosen


def schedule() -> list[tuple[int, Case]]:
    """``(pass, case)`` in the order asked: shuffled, and no question twice running."""
    draw = random.Random(SEED)
    asked: list[tuple[int, Case]] = []
    for number in range(1, PASSES + 1):
        order = _in_pass(number)
        while True:
            draw.shuffle(order)
            line = [c.topic.question for _, c in asked[-1:]] + [c.topic.question for c in order]
            if all(a != b for a, b in zip(line, line[1:])):
                break
        asked += [(number, case) for case in order]
    return asked


def cases_sha256() -> str:
    return behaviour_probe.sha([
        SPEAKER, OLDER, NEWER, HOW_TO_READ_2, UNRELATED, case_text(CASES),
        [[number, case.id] for number, case in schedule()]])


SECOND = CaseSet(CASES, HOW_TO_READ_2, tuple(schedule()), cases_sha256())


if __name__ == "__main__":
    raise SystemExit(main(cases=SECOND))
