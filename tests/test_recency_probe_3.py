"""`scripts/recency_probe_3.py`: the third set's cases, counts and order. No model, no network.

The run itself is the first set's code, tested in `tests/test_recency_probe.py`, and a set other
than the first being asked by it in `tests/test_recency_probe_2.py`.
"""

from __future__ import annotations

from collections import Counter

from scripts import recency_probe as first
from scripts import recency_probe_3 as probe

#: The cases, the expected readings, how a reply is read, how many times each is asked and in what
#: order. **If this fails, one changed.** None is edited because of what a run answered.
FROZEN = "40504f347bbad7f0c14d24d15fdf63fb90c844b358d383cd0d990ec718022f97"


def test_the_cases_have_not_moved():
    assert probe.cases_sha256() == probe.THIRD.sha256 == FROZEN


def test_they_are_the_first_sets_with_only_book_group_changed():
    before = [c for c in first.CASES if c.id.endswith("-newer-second")]
    assert len(before) == len(probe.CASES) == 4
    for old, new in zip(before, probe.CASES):
        assert new.id == "passing-" + old.id.removesuffix("-newer-second")
        assert new.topic.question == old.topic.question
        assert (new.older, new.expected) == (old.older, old.expected)
        assert new.newer.value == old.newer.value
        was, now = " ".join(old.newer.turns), " ".join(new.newer.turns)
        if new.id == "passing-night":
            assert was.count("the book group") == 1
            assert now == was.replace("the book group", "book club")
        else:
            assert now == was


def test_each_is_asked_twenty_times_and_never_twice_running():
    asked = [case.id for _, case in probe.THIRD.schedule]
    assert Counter(asked) == {c.id: 20 for c in probe.CASES}
    assert len({(n, c.id) for n, c in probe.THIRD.schedule}) == 80
    assert all(a != b for a, b in zip(asked, asked[1:]))


def test_the_script_runs_this_set(monkeypatch):
    import runpy

    ran = []
    monkeypatch.setattr(first, "main", lambda argv=None, cases=None: ran.append(cases.sha256) or 0)
    try:
        runpy.run_path(probe.__file__, run_name="__main__")
    except SystemExit as stop:
        assert stop.code == 0
    assert ran == [FROZEN]
