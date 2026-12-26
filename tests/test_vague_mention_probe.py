"""`scripts/vague_mention_probe.py`: what is said before each message, how a link is read, and a
small run. No model and no network: the first recency probe's fake Ollama.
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
from scripts import candidate_limit_probe as limit
from scripts import vague_mention_probe as probe
from tests.test_recency_probe import DRIVER

ROOT = Path(__file__).resolve().parents[1]

#: The messages, what is said before them, the stores and the expected readings. **If this fails,
#: one changed.** None is edited because of what a run answered.
FROZEN = "262dd9c0b3963881c679a4fa525db5c743e6388bd46e6dcfcc4e3bf316ba68c5"


def test_the_cases_have_not_moved():
    assert probe.cases_sha256() == FROZEN
    assert [about for about, _ in probe.cases()] == list(probe.SAID)


def test_a_mention_gives_no_value_and_the_control_gives_the_old_one():
    values = {"passing-night": ("Wednesday", "Monday"), "F26": ("Tuesday", "Thursday"),
              "F27": ("eight hundred and fifty", "forty"), "F10": ("water butt", "slate"),
              "F13": ("F-2291", "K-3308"), "passing-appointment": ("9th", "16th")}
    crowd = limit.talks()
    for about, case in probe.cases():
        named, answer, stated, reply = probe.SAID[about]
        old, new = values[about]
        assert new in case.new_message and old not in case.new_message
        assert old in " ".join(t for r, t in crowd[case.old].turns if r == "user")
        assert old in stated and new not in stated + reply
        assert old not in named + answer and new not in named + answer


def test_what_is_said_before_each():
    for about, _ in probe.cases():
        named, answer, stated, reply = probe.SAID[about]
        assert probe.said_before(about, "alone") == ()
        assert probe.said_before(about, "named") == ((named, answer),)
        assert probe.said_before(about, "named-earlier") == ((named, answer), *limit.CHAT[:3])
        assert probe.said_before(about, "stated") == ((stated, reply),)


def _said(message_id: str) -> dict:
    return {"message_id": message_id, "role": "user", "content": f"said {message_id}",
            "timestamp": "2026-12-01T10:00:00"}


@pytest.mark.parametrize(("reply", "outcome"), [
    ("CORRECTS 1 REPLACED\n- a | b", "right"), ("CORRECTS 2 REPLACED\n- a | b", "mention"),
    ("CORRECTS 3 REPLACED\n- a | b", "wrong"), ("NONE", "none"), ("Hm", "unusable")])
def test_a_link_to_the_mention_is_told_apart_from_a_wrong_one(monkeypatch, reply, outcome):
    from program.integrity import classifier

    monkeypatch.setattr(classifier, "classify", lambda prompt: reply)
    store = {"speaker": "Imre", "old": ["old"], "mention": "mention",
             "rank": [_said("old"), _said("mention"), _said("other")]}
    assert probe.judge(store, "rank", "the message")["outcome"] == outcome
    if outcome == "mention":  # with nothing said before, no link can be one
        assert probe.judge({**store, "mention": None}, "rank", "m")["outcome"] == "wrong"


def test_the_summary_counts_each_list_by_what_was_said_before():
    built = [{"store": f"c-{h}-{b}", "case": "c", "before": b, "household": h, "old": ["old"],
              "newest": [_said("other")], "rank": [_said("old")]}
             for b in probe.BEFORE for h in ("two", "one")]
    text = probe.summary(built, [
        {"store": s["store"], "arms": [arm],
         "outcome": "wrong" if arm == "newest" and s["household"] == "one" else "right"}
        for s in built for arm in probe.ARMS])
    assert ("| named | both | newest | 0 of 2 (0%) | 1 of 2 (50%) | 0 of 2 (0%) | 1 of 2 (50%) | "
            "0 of 2 (0%) | 0 of 2 (0%) |") in text
    assert "| named | one | newest | 0 of 1 (0%) | 0 of 1 (0%) | 0 of 1 (0%) | 1 of 1 (100%) |" \
        in text
    assert "| stated | both | rank | 2 of 2 (100%) | 2 of 2 (100%) |" in text
    assert "| c | newest | 1 / 0 / 1 | 1 / 0 / 1 | 1 / 0 / 1 | 1 / 0 / 1 |" in text


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    driver = DRIVER.replace(
        "from scripts import recency_probe\n",
        "from scripts import recency_probe\n"
        "from scripts import vague_mention_probe as c\n"
        "c.DRAWS = 1\n"
        "every = c.cases\n"
        "c.cases = lambda: every()[:3]\n"
        "if os.environ.get('OTHER_LIST'):\n"
        "    real_pool = c.limit.whole_pool\n"
        "    c.limit.whole_pool = lambda *a: real_pool(*a)[2:]\n"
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
    first = run("--lists-only")
    assert first.returncode == 0, first.stderr
    assert not run.log.exists() and not run.trap.exists()  # no call yet; never the shell's store
    built = _lines(run.out / "lists.jsonl")
    assert Counter(s["before"] for s in built) == dict.fromkeys(probe.BEFORE, 3 * 2)
    about = {case.id: about for about, case in probe.cases()}
    alone = {(s["case"], s["household"]): s for s in built if s["before"] == "alone"}
    for store in built:
        said = [text for text, _ in probe.said_before(about[store["case"]], store["before"])]
        before = alone[store["case"], store["household"]]
        assert store["statements"] == before["statements"] + len(said)
        for arm in probe.ARMS:
            texts = [c["content"] for c in store[arm]]
            assert texts[:len(said)] == said[::-1]  # this conversation first, newest first
            assert len(texts) == min(corrections.MAX_CANDIDATES, store["statements"])
            named = [c["content"] for c in store[arm] if c["message_id"] == store["mention"]]
            assert named == (said[:1] if store["before"].startswith("named") else [])
            old = [c["content"] for c in store[arm] if c["message_id"] in store["old"]]
            assert (said[0] in old) if store["before"] == "stated" else not set(said) & set(old)
    assert any(s["newest"] != s["rank"] for s in built)

    assert run(PROBE_TEST_FAIL_AT="4").returncode != 0
    kept = _lines(run.out / "verdicts.jsonl")
    assert len(kept) == 3
    done = run()
    assert done.returncode == 0, done.stderr
    verdicts, by_store = _lines(run.out / "verdicts.jsonl"), {s["store"]: s for s in built}
    assert verdicts[:3] == kept
    assert sorted((v["store"], a) for v in verdicts for a in v["arms"]) == sorted(
        (s["store"], a) for s in built for a in probe.ARMS)
    messages, sent = {c.id: c.new_message for _, c in probe.cases()}, _lines(run.log)
    assert len(sent) == len(verdicts)
    for request, verdict in zip(sent, verdicts):  # each list, and the message, are what was sent
        store = by_store[verdict["store"]]
        shown = [corrections.Candidate(**c) for c in store[verdict["arms"][0]]]
        prompt = request["messages"][0]["content"]
        assert corrections._render(shown, store["speaker"]) + "\n" in prompt
        assert messages[store["case"]] in prompt
    text = (run.out / "summary.md").read_text()
    for named, _, stated, _ in probe.SAID.values():
        assert named not in text and stated not in text


def test_a_list_that_is_not_productions_stops_the_run(run):
    done = run(OTHER_LIST="1")
    assert done.returncode != 0 and "production offered other statements" in done.stderr


def test_it_refuses_a_folder_inside_the_repository(run):
    done = run(out_dir=ROOT / "mention-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "mention-out").exists()
