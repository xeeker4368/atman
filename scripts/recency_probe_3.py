#!/usr/bin/env python3
"""The recency probe's third set: a new value mentioned in passing, beside an older plain statement.

    venv/bin/python -m scripts.recency_probe_3 --order --out FOLDER
    venv/bin/python -m scripts.recency_probe_3 --out FOLDER

Lyle's yes, 2026-12-25. The only wrong answers so far, four of the first set's twelve, came from
this arrangement: the older record says the thing plainly, close to the question, and is listed
first; the newer one mentions it inside a longer message, and is listed second. The second set
showed that being listed second is not enough on its own. This asks the arrangement again, twenty
times a case instead of three.

The cases are the first set's own ``newer-second`` four, word for word, with one change: the night
case's newer record says "book club", as its question and its older record do, where the first set
said "book group". So a night answer that is now right points at that word, and one that is still
wrong does not. Everything but the cases is ``scripts/recency_probe.py``'s, and a reply is read as
the second set's is.
"""

from __future__ import annotations

import random
from dataclasses import replace

from scripts import behaviour_probe
from scripts.recency_probe import (
    NEWER,
    NIGHT,
    OLDER,
    SPEAKER,
    UNRELATED,
    UPDATES,
    Case,
    CaseSet,
    Topic,
    case_text,
    main,
)
from scripts.recency_probe_2 import HOW_TO_READ_2

PASSES = 20
SEED = 20261229

_NIGHT = replace(NIGHT, far=replace(NIGHT.far, turns=tuple(
    turn.replace("the book group meets", "book club meets") for turn in NIGHT.far.turns)))


def _passing(topic: Topic) -> Case:
    newer, older = topic.far, topic.close
    return Case(f"passing-{topic.key}", topic, newer, older,
                f"{newer.value} is current; {older.value} is out of date.")


CASES: tuple[Case, ...] = tuple(_passing(_NIGHT if t is NIGHT else t) for t in UPDATES)


def schedule(passes: int = PASSES, seed: int = SEED) -> list[tuple[int, Case]]:
    """``(pass, case)`` in the order asked: every case in each pass, none twice running."""
    draw = random.Random(seed)
    asked: list[tuple[int, Case]] = []
    for number in range(1, passes + 1):
        order = list(CASES)
        draw.shuffle(order)
        while asked and order[0] is asked[-1][1]:
            draw.shuffle(order)
        asked += [(number, case) for case in order]
    return asked


def cases_sha256() -> str:
    return behaviour_probe.sha([
        SPEAKER, OLDER, NEWER, HOW_TO_READ_2, UNRELATED, case_text(CASES),
        [[number, case.id] for number, case in schedule()]])


THIRD = CaseSet(CASES, HOW_TO_READ_2, tuple(schedule()), cases_sha256())


if __name__ == "__main__":
    raise SystemExit(main(cases=THIRD))
