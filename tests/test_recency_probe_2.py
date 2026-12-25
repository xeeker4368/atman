"""`scripts/recency_probe_2.py`: the second set's cases, counts and order, and one part-run.

The turn, the store and the transcripts are the first set's code, tested in
`tests/test_recency_probe.py`. No model and no network: the same fake Ollama.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from scripts import recency_probe as first
from scripts import recency_probe_2 as probe
from tests.test_recency_probe import DRIVER

ROOT = Path(__file__).resolve().parents[1]

#: The cases, the expected readings, how a reply is read, how many times each is asked and in what
#: order. **If this fails, one changed.** None is edited because of what a run answered.
FROZEN = "3360c66065aa95e6b83a1467e8670a913ea4c623c35c9ada16a828f5521e1fa6"

CHANGE_WORDS = ("now", "moved", "changed", "instead", "still", "any more", "anymore", "actually",
                "used to", "new date", "correction", "not the", "current", "latest")


def _said(record: first.Record) -> str:
    return " ".join(record.turns).lower()


def _hints(text: str) -> list[str]:
    return [w for w in CHANGE_WORDS if re.search(rf"\b{w}\b", text)]


def test_the_cases_have_not_moved():
    assert probe.cases_sha256() == probe.SECOND.sha256 == FROZEN


def test_the_same_updates_differ_only_in_value_small_talk_and_dates():
    topics = ("appointment", "price", "night", "plan")
    assert len(probe.SAME) == 16
    for key, old in zip(topics, first.UPDATES):
        a1, b1, a2, b2 = (c for c in probe.SAME if c.topic.key == key)
        for one, two in ((a1, b1), (a2, b2)):  # only the dates are swapped
            assert (one.newer, one.older) == (two.older, two.newer)
        assert a1.topic.question == old.question  # the first set's four updates again
        close, far, close2, far2 = a1.newer, a1.older, a2.newer, a2.older
        assert (close.value, far.value) == (far2.value, close2.value)  # each value in each place
        assert (close.turns[2], far.turns[2]) == (close2.turns[2], far2.turns[2])
        for turn in (0, 1):  # the same words, value apart
            assert close.turns[turn].replace(close.value, "") == \
                far.turns[turn].replace(far.value, "") != close.turns[turn]
        assert not _hints(_said(close) + _said(far) + _said(close2) + _said(far2))
        for value in (close.value, far.value):  # the small talk names neither
            assert value not in close.turns[2] + far.turns[2]
    night = [c for c in probe.CASES if c.topic.key == "night"]
    for case in night:
        assert "book club" in _said(case.newer) and "book club" in _said(case.older)
        assert "book group" not in _said(case.newer) + _said(case.older)


def test_a_said_update_says_so_never_names_the_old_value_and_is_the_same_in_both_orders():
    assert len(probe.SAID) == 8
    for one, two in zip(probe.SAID[::2], probe.SAID[1::2]):
        assert one.newer == two.newer and one.older != two.older
        assert one.older.value == two.older.value != one.newer.value
        assert re.search(r"\bha(s|ve) (moved|changed)\b", _said(one.newer))
        for old in ("9th", "640", "wednesday", "arran", "ferry"):
            assert old not in _said(one.newer)
        assert not _hints(_said(one.older) + _said(two.older))


def test_nobody_real_is_named():
    text = json.dumps(first.case_text(probe.CASES))
    for name in ("Lyle", "Jodie", "Anam"):
        assert name not in text


def test_how_often_and_no_question_twice_running():
    asked = Counter(case.id for _, case in probe.SECOND.schedule)
    assert sum(asked.values()) == 280 == len({(n, c.id) for n, c in probe.SECOND.schedule})
    for key in ("appointment", "price", "night", "plan"):
        for order, wanted in (("newer-second", 20), ("newer-first", 10)):
            assert asked[f"said-{key}-{order}"] == wanted
            assert asked[f"same-{key}-{order}-1"] == asked[f"same-{key}-{order}-2"] == wanted / 2
    assert all(asked[c.id] == 10 for c in probe.ASIDES)
    questions = [case.topic.question for _, case in probe.SECOND.schedule]
    assert all(a != b for a, b in zip(questions, questions[1:]))


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    driver = DRIVER.replace(
        "recency_probe.main(sys.argv[1:])",
        "recency_probe.main(sys.argv[1:], __import__('scripts.recency_probe_2', "
        "fromlist=['SECOND']).SECOND)")
    driver = driver.replace("raise SystemExit(", "code = (") + (
        "from program.ops import store_lock\n"
        "print('locks held:', len(store_lock._held_for_process), file=sys.stderr)\n"
        "raise SystemExit(code)\n")
    assert driver.count("SECOND") == 2 and driver.count("code = (") == 1

    def go(*args, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               "ANAM_DATA_DIR": str(tmp_path / "trap"), **extra}
        return subprocess.run([sys.executable, "-c", driver, "--out", str(out), *args],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)

    go.out, go.log, go.trap = out, log, tmp_path / "trap"
    return go


def test_a_run_asks_the_second_set_in_its_order(run):
    stopped = run(PROBE_TEST_FAIL_AT="31")
    assert stopped.returncode != 0 and "OllamaUnreachable" in stopped.stderr
    assert not run.trap.exists()
    records = [json.loads(line) for line in
               (run.out / "transcripts.jsonl").read_text().splitlines()]
    assert len(records) >= 10
    for record, (number, case) in zip(records, probe.SECOND.schedule):
        assert (record["pass"], record["id"]) == (number, case.id)
        system = record["calls"][0]["request"]["messages"][0]["content"]
        assert case.newer.turns[0] in system and case.older.turns[0] in system
        assert record["expected"] == case.expected
    prints = json.loads((run.out / "manifest.json").read_text())["fingerprints"]
    assert prints["questions_sha256"] == FROZEN

    text = first.render({}, records, probe.SECOND)
    assert probe.HOW_TO_READ_2 in text
    assert all(f"## {case.id}\n" in text for case in probe.CASES)
    assert all(f"### {r['id']}, pass {r['pass']}\n\n{r['reply']}" in text for r in records)


def test_the_order_check_lists_the_second_set(run):
    done = run("--order")
    listed = [line.split(": ")[0] for line in done.stdout.splitlines()]
    assert listed == [case.id for case in probe.CASES], done.stderr
    assert not run.log.exists()
    # One open file for each finished store is how a run of 280 ran out of them.
    assert "locks held: 1\n" in done.stderr
