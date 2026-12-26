"""`scripts/candidate_order_probe.py`: its messages, both lists, and how a link is read.

No model and no network: the first recency probe's fake Ollama, with an answer for the classifier.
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

from program.integrity import corrections
from scripts import candidate_limit_probe as limit
from scripts import candidate_order_probe as probe
from tests.test_recency_probe import DRIVER

ROOT = Path(__file__).resolve().parents[1]

#: The messages, the expected readings, the draws and the order asked. **If this fails, one
#: changed.** None is edited because of what a run answered.
FROZEN = "67ae2034b4c869dc4d188322620875725f64059a2dc9f61837e77d86a49b3f30"


def test_the_messages_have_not_moved():
    assert probe.cases_sha256() == FROZEN
    found = probe.cases()
    assert Counter(group for group, _, _ in found) == {"replace": 22, "nothing": 24, "vague": 12}
    assert Counter(kind for group, kind, _ in found if group != "replace") == {
        "detail": 8, "neighbour": 8, "doubt": 4, "unrelated": 4, "hint": 6, "bare": 6}
    assert tuple(c for group, _, c in found if group == "replace") == limit.cases()
    assert len({c.id for _, _, c in found}) == 58


def test_every_message_is_about_a_conversation_that_states_the_old_value():
    crowd = limit.talks()
    for _, _, case in probe.cases():
        assert any(role == "user" and any(q in text for q in case.quotes)
                   for role, text in crowd[case.old].turns), case.id
        assert case.without != case.old


def test_a_message_that_replaces_nothing_does_not_say_that_anything_changed():
    for _, kind, case in probe.cases():
        if case.id.startswith("nothing-"):
            assert not re.search(r"\b(moved|changed|instead|no longer|used to|not any more)\b",
                                 case.new_message), case.id


def _store(case_id, newest, rank, **more) -> dict:
    return {"id": case_id, "group": "replace", "kind": "update", "household": "one", "draw": 1,
            "speaker": "Imre", "old": ["old"], "newest": newest, "rank": rank, **more}


def _said(message_id: str) -> dict:
    return {"message_id": message_id, "role": "user", "content": f"said {message_id}",
            "timestamp": "2026-12-01T10:00:00"}


def test_the_same_list_is_asked_about_once_and_no_message_twice_running():
    same, other = [_said("a")], [_said("b")]
    built = [_store(f"c{n % 5}", same, same if n % 2 else other, draw=n) for n in range(40)]
    asked = probe.schedule(built)
    assert Counter(orders for _, orders in asked) == {
        ("newest", "rank"): 20, ("newest",): 20, ("rank",): 20}
    ids = [store["id"] for store, _ in asked]
    assert all(a != b for a, b in zip(ids, ids[1:]))
    assert asked == probe.schedule(built)
    # One message with nearly half the calls still never comes twice running.
    ids = [s["id"] for s, _ in probe.schedule(
        [_store("much", same, same, draw=n) for n in range(9)]
        + [_store(f"x{n}", same, same) for n in range(10)])]
    assert len(ids) == 19 and all(a != b for a, b in zip(ids, ids[1:]))


@pytest.mark.parametrize(("reply", "outcome", "to"), [
    ("CORRECTS 2 REPLACED\n- a | b", "right", "said old"),
    ("CORRECTS 1 REPLACED\n- a | b", "elsewhere", "said a"),
    ("NONE", "none", None), ("CORRECTS 1, 2 REPLACED", "none", None),
    ("I cannot tell", "unusable", None)])
@pytest.mark.parametrize("order", probe.ORDERS)
def test_a_link_is_read_from_productions_own_result(monkeypatch, reply, outcome, to, order):
    from program.integrity import classifier

    prompts = []
    monkeypatch.setattr(classifier, "classify", lambda p: prompts.append(p) or reply)
    lists = {"newest": [_said("other")], "rank": [_said("other")]}
    lists[order] = [_said("a"), _said("old")]
    got = probe.judge(_store("c", **lists), order, "the message")
    assert (got["outcome"], got["to"]) == (outcome, to)
    assert "1. (Imre, 2026-12-01T10:00) said a\n2. (Imre, 2026-12-01T10:00) said old" in prompts[0]
    assert "NEW MESSAGE (from Imre):\nthe message" in prompts[0]


def test_the_summary_counts_each_list_and_pairs_them():
    built = [_store("c", [_said("a")], [_said("old")]),
             _store("d", [_said("old")], [_said("old")], group="nothing", kind="detail")]
    text = probe.summary(built, [
        {"id": "c", "household": "one", "draw": 1, "orders": ["newest"], "outcome": "elsewhere"},
        {"id": "c", "household": "one", "draw": 1, "orders": ["rank"], "outcome": "right"},
        {"id": "d", "household": "one", "draw": 1, "orders": ["newest", "rank"],
         "outcome": "none"}])
    assert ("| replace | one | newest | 1 | 0 of 1 (0%) | 0 of 1 (0%) | 1 of 1 (100%) | "
            "0 of 1 (0%) | 0 of 1 (0%) |") in text
    assert ("| replace | one | rank | 1 | 1 of 1 (100%) | 1 of 1 (100%) | 0 of 1 (0%) | "
            "0 of 1 (0%) | 0 of 1 (0%) |") in text
    assert "| replace | elsewhere | right | 1 |" in text
    assert "| nothing: detail | one | rank | 1 | 1 of 1 (100%) |" in text
    assert "| c | rank | 1 | 1 | 0 | 0 |" in text


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    driver = DRIVER.replace(
        "from scripts import recency_probe\n",
        "from scripts import recency_probe\n"
        "from scripts import candidate_order_probe as c\n"
        "c.DRAWS = 1\n"
        "every = c.cases\n"
        "c.cases = lambda: tuple(x for x in every() if x[2].id in (\n"
        "    'passing-plan', 'nothing-detail-F05', 'vague-bare-F26'))\n"
    ).replace("recency_probe.main(sys.argv[1:])", "c.main(sys.argv[1:])")

    def go(*args, out_dir=out, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               "ANAM_DATA_DIR": str(tmp_path / "trap"), **extra}
        return subprocess.run([sys.executable, "-c", driver, "--out", str(out_dir), *args],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)

    go.out, go.log, go.trap = out, log, tmp_path / "trap"
    return go


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_a_run_end_to_end_stops_and_continues(run):
    assert run("--lists-only").returncode == 0
    built = _lines(run.out / "lists.jsonl")
    assert len(built) == 6 and not run.log.exists()  # no call yet
    assert not run.trap.exists()
    crowd, cases = limit.talks(), {c.id: c for _, _, c in probe.cases()}
    for store in built:
        assert store["found"] == bool(store["old"])
        for order in probe.ORDERS:
            shown = store[order]
            assert len(shown) == min(corrections.MAX_CANDIDATES, store["statements"])
            assert all(c["role"] == "user" for c in shown)
            assert [c["timestamp"] for c in shown] == sorted(
                (c["timestamp"] for c in shown), reverse=True)
        left_out = cases[store["id"]].without
        if left_out:
            texts = {text for _, text in crowd[left_out].turns}
            assert not texts & {c["content"] for c in store["newest"] + store["rank"]}
    assert any(s["newest"] != s["rank"] for s in built)

    stopped = run(PROBE_TEST_FAIL_AT="4")
    assert stopped.returncode != 0
    kept = _lines(run.out / "verdicts.jsonl")
    assert len(kept) == 3
    done = run()
    assert done.returncode == 0, done.stderr
    verdicts = _lines(run.out / "verdicts.jsonl")
    assert verdicts[:3] == kept and len(verdicts) == len(probe.schedule(built))
    assert _lines(run.out / "lists.jsonl") == built
    # The fake answers in neither form, which production treats as no link.
    assert {v["outcome"] for v in verdicts} == {"unusable"}
    sent = _lines(run.log)
    assert len(sent) == len(verdicts)
    for request in sent:
        (message,) = request["messages"]
        assert message["content"].startswith(corrections._PROMPT.split("\n")[0])
        assert request["options"]["temperature"] == 0.0
    assert (run.out / "summary.md").exists()


def test_it_refuses_a_folder_inside_the_repository(run):
    done = run(out_dir=ROOT / "order-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "order-out").exists()
