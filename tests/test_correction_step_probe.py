"""`scripts/correction_step_probe.py`, end to end against a fake Ollama. No model, no network.

What the correction step decides is a measurement; these tests cover the script: that the message
is said in a real turn, that the step is read from the store correctly in each of its outcomes, and
that the question is then asked in a new conversation.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from program.integrity import corrections
from scripts import correction_step_probe as probe
from scripts import recency_probe_3 as third
from tests.test_recency_probe import DRIVER

ROOT = Path(__file__).resolve().parents[1]

#: The cases, the expected readings, how a run is read, how often each is asked and in what order.
#: **If this fails, one changed.** None is edited because of what a run answered.
FROZEN = "81a5eeb403f78f1474df355b98786ec87f774b27ca6de3f2e251b52010dbfab0"

#: What the fake model answers to each correction call, by who is judged.
FAKE = '''
real_post = requests.post
def post(url, json=None, **kwargs):
    text = json["messages"][-1]["content"] if url.endswith("/api/chat") else ""
    if text.startswith("You are deciding whether a new message corrects"):
        real_post(url, json=json, **kwargs)
        who = "PERSON" if "NEW MESSAGE (from Maren)" in text else "ENTITY"
        reply = os.environ.get("VERDICT_" + who, "NONE")
        if reply == "RIGHT":
            listed = text.partition("EARLIER STATEMENTS:")[2].partition("NEW MESSAGE")[0]
            firsts = ("boiler service is on the 9th", "going to cost 640", "Book club is on Wed",
                      "For Easter we're taking")
            n = next(l.split(".")[0] for l in listed.splitlines() if any(f in l for f in firsts))
            reply = "CORRECTS " + n + " REPLACED\\n- the value | a new one"
        return Reply({"message": {"content": reply}, "done_reason": "stop",
                      "prompt_eval_count": 10, "eval_count": 2})
    return real_post(url, json=json, **kwargs)
requests.post = post
'''


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    driver = DRIVER.replace("from scripts import recency_probe\n",
                            FAKE + "from scripts import recency_probe\n"
                            "from scripts import correction_step_probe as c\n")
    driver = driver.replace(
        "raise SystemExit(recency_probe.main(sys.argv[1:]))",
        "c.SET = c.CaseSet(c.CASES, c.HOW_TO_READ, c.SET.schedule[:4], c.SET.sha256)\n"
        "if os.environ.get('NOT_RETRIEVED'):\n"
        "    from pathlib import Path\n"
        "    ask = c.ask\n"
        "    def asking(case, base, stores):\n"
        "        from program.engine import turn\n"
        "        search = turn.retrieval.search\n"
        "        def without(query, **kwargs):\n"
        "            got = search(query, **kwargs)\n"
        "            got.results = [h for h in got.results if case.older.turns[0] not in h.text]\n"
        "            return got\n"
        "        turn.retrieval.search = without\n"
        "        try:\n"
        "            return ask(case, base, stores)\n"
        "        finally:\n"
        "            turn.retrieval.search = search\n"
        "    c.ask = asking\n"
        "raise SystemExit(recency_probe.main(\n"
        "    sys.argv[1:], c.SET, isolate=c.isolate, ask=c.ask, render=c.render))")
    assert "c.SET" in driver and "VERDICT_" in driver

    def go(**extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               "ANAM_DATA_DIR": str(tmp_path / "trap"), **extra}
        done = subprocess.run([sys.executable, "-c", driver, "--out", str(out)],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
        assert done.returncode == 0, done.stderr
        assert not (tmp_path / "trap").exists()
        return [json.loads(line) for line in (out / "transcripts.jsonl").read_text().splitlines()]

    go.out = out
    return go


def test_the_cases_have_not_moved_and_are_the_third_sets():
    assert probe.cases_sha256() == probe.SET.sha256 == FROZEN
    assert probe.CASES is third.CASES


def test_each_is_run_ten_times_and_never_twice_running():
    asked = [case.id for _, case in probe.SET.schedule]
    assert Counter(asked) == {c.id: 10 for c in probe.CASES}
    assert all(a != b for a, b in zip(asked, asked[1:]))


def test_a_linked_run_end_to_end(run):
    records = run(VERDICT_PERSON="RIGHT")
    by_id = {c.id: c for c in probe.CASES}
    assert len(records) == 4
    for r in records:
        case = by_id[r["id"]]
        told, asked = (r[k]["calls"][0]["request"]["messages"] for k in ("telling", "answering"))
        # Only the older record was there when the new message was said, and it was said as typed.
        assert told[-1] == {"role": "user", "content": case.newer.turns[0]}
        assert case.older.turns[0] in told[0]["content"]
        assert case.newer.turns[0] not in told[0]["content"]
        assert [x["is"] for x in r["telling"]["records"]].count("older") == 1
        assert len(r["telling"]["records"]) == 6 and r["older_rank_when_told"] in range(1, 7)
        # Linked to the message that states the old value, by production's own calls.
        assert r["step"] == "linked"
        assert r["links"] == [{"from": "person", "to": "older message 1", "as": "replaced",
                               "why": "the value | a new one"}]
        assert set(r["correction_calls"]) == {"person", "entity"}
        assert case.older.turns[0] in r["correction_calls"]["person"]["offered"]
        # Then the question alone, in a new conversation, with both records and the line.
        assert [m["content"] for m in asked[1:]] == [case.topic.question]
        assert sorted(r["order_when_asked"]) == ["newer", "older"]
        assert len(r["correction_lines"]) == 1
        assert r["correction_lines"][0].startswith(f"Later corrected by {probe.SPEAKER}. ")
    text = (run.out / "transcripts.md").read_text()
    assert all(r["reply"] in text and r["telling"]["reply"] in text for r in records)
    assert text.count("**Step:** linked.") == 4


@pytest.mark.parametrize(("extra", "step", "links"), [
    ({}, "declined", 0),
    ({"VERDICT_PERSON": "I am not sure"}, "no verdict", 0),
    ({"NOT_RETRIEVED": "1", "VERDICT_PERSON": "NONE"}, "not retrieved", 0),
    ({"VERDICT_ENTITY": "CORRECTS 1 REPLACED\n- a | b"}, "declined", 1),
], ids=["declined", "unusable", "not-retrieved", "entity-only"])
def test_each_way_of_not_linking_is_told_apart(run, extra, step, links):
    records = run(**extra)
    assert [r["step"] for r in records] == [step] * 4
    assert all(len(r["links"]) == links for r in records)
    assert all((r["older_rank_when_told"] is None) == (step == "not retrieved") for r in records)
    assert all(link["from"] == "entity" for r in records for link in r["links"])


def test_the_step_when_the_link_points_elsewhere_or_the_message_was_not_offered():
    call = {"offered": "1. (Maren, 2026-11-08T18:30) the old value", "reply": "NONE"}
    elsewhere = [{"from": "person", "to": "older message 3"}]
    assert probe._step(True, call, "the old value", elsewhere) == "linked elsewhere"
    assert probe._step(True, call, "something else", []) == "not offered"
    assert probe._step(True, None, "the old value", []) == "no verdict"
    assert probe._step(True, call, "the old value", []) == "declined"


def test_the_correction_calls_are_recognised_by_productions_own_prompt():
    prompt = corrections._PROMPT.format(candidates="1. old", speaker=probe.SPEAKER, new_message="x")
    found = probe._correction_calls([
        {"request": {"messages": [{"content": prompt}]},
         "response": {"message": {"content": "NONE"}}},
        {"request": {"messages": [{"content": "another call"}]}, "response": {}}])
    assert found == {"person": {"offered": "1. old", "reply": "NONE"}}
