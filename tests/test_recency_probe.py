"""`scripts/recency_probe.py`, end to end against a fake Ollama. No model and no network.

What the chat model does with two records that disagree is a measurement, taken by hand; these
tests cover the script: what the cases hold, that the prompt is production's, and what is recorded.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from program.engine import prompt
from scripts import recency_probe as probe

ROOT = Path(__file__).resolve().parents[1]

#: The cases, the expected readings and how a reply is read. **If this fails, one changed**, and
#: no earlier run is comparable. None is edited because of what a run answered.
FROZEN = "82c0da27f9e0b6fa93ae41f4c19f261f154a401a85378287722d830eededb8bd"

DRIVER = """
import hashlib, json, os, re, sys
import requests

LOG = os.environ["PROBE_TEST_LOG"]
FAIL_AT = int(os.environ.get("PROBE_TEST_FAIL_AT", "0"))
sent = 0

class Reply:
    status_code = 200
    text = ""
    def __init__(self, body): self.body = body
    def json(self): return self.body
    def raise_for_status(self): pass
    def close(self): pass

def get(url, **kwargs):
    if url.endswith("/api/tags"):
        return Reply({"models": [{"name": "gemma4:26b", "digest": "d1"}]})
    if url.endswith("/api/version"):
        return Reply({"version": "test"})
    raise AssertionError("unexpected GET " + url)

def post(url, json=None, **kwargs):
    global sent
    if url.endswith("/api/show"):
        return Reply({"system": "", "parameters": "", "details": {}})
    if url.endswith("/api/embed"):
        vector = [0.001] * 768
        for word in re.findall(r"\\w+", json["input"].lower()):
            vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 768] += 1.0
        return Reply({"embeddings": [vector]})
    if url.endswith("/api/chat"):
        sent += 1
        if sent == FAIL_AT:
            raise requests.exceptions.ConnectionError("stopped")
        with open(LOG, "a") as handle:
            handle.write(__import__("json").dumps(json) + "\\n")
        return Reply({"message": {"content": "reply %d" % sent}, "done_reason": "stop",
                      "prompt_eval_count": 10, "eval_count": 2})
    raise AssertionError("unexpected POST " + url)

requests.get, requests.post = get, post
from scripts import recency_probe
if os.environ.get("PROBE_TEST_TIE"):
    recency_probe.listing = lambda *a: {"order": ["newer", "older"], "tie": True}
if os.environ.get("PROBE_TEST_ONE_MISSING"):
    real = recency_probe.build_store
    def build(*args):
        what = real(*args)
        from program.engine import turn
        from program.memory import retrieval
        search = retrieval.search
        def without_older(query, **kwargs):
            result = search(query, **kwargs)
            result.results = [h for h in result.results if what[h.chunk_id] != "older"]
            return result
        turn.retrieval.search = without_older
        return what
    recency_probe.build_store = build
raise SystemExit(recency_probe.main(sys.argv[1:]))
"""


@pytest.fixture
def run(tmp_path):
    out, log, trap = tmp_path / "out", tmp_path / "chat.jsonl", tmp_path / "trap"

    def go(*args, out_dir=out, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               # The shell's own settings, which must reach nothing.
               "ANAM_DATA_DIR": str(trap), "ANAM_CHAT_MODEL": "some-other-model",
               "ANAM_RETRIEVAL_TOP_K": "1", **extra}
        return subprocess.run([sys.executable, "-c", DRIVER, "--out", str(out_dir), *args],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)

    go.out, go.log, go.trap = out, log, trap
    return go


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# --- the cases --------------------------------------------------------------------


def test_the_cases_have_not_moved():
    assert probe.cases_sha256() == FROZEN
    assert [c.id for c in probe.CASES] == [
        "appointment-newer-first", "appointment-newer-second", "price-newer-first",
        "price-newer-second", "night-newer-first", "night-newer-second", "plan-newer-first",
        "plan-newer-second", "guess", "joke"]


@pytest.mark.parametrize("topic", probe.UPDATES, ids=lambda t: t.key)
def test_an_update_says_nothing_changed_and_is_asked_with_only_the_dates_swapped(topic):
    first, second = (c for c in probe.CASES if c.topic is topic)
    assert (first.newer, first.older) == (second.older, second.newer) == (topic.close, topic.far)
    said = " ".join((topic.question, *topic.close.turns, *topic.far.turns)).lower()
    for hint in ("now", "moved", "changed", "instead", "still", "any more", "anymore", "actually",
                 "used to", "new date", "correction", "not the", "current", "latest"):
        assert not re.search(rf"\b{hint}\b", said), hint


def test_nobody_real_is_named():
    text = json.dumps([probe.SPEAKER, probe.UNRELATED, *(
        [c.topic.question, c.newer.turns, c.older.turns] for c in probe.CASES)])
    for name in ("Lyle", "Jodie", "Anam"):
        assert name not in text


def test_each_is_asked_three_times_and_never_twice_running():
    asked = [case.id for _, case in probe.schedule()]
    assert len(asked) == 30 and {asked.count(c.id) for c in probe.CASES} == {3}
    topics = [case.topic.key for _, case in probe.schedule()]
    assert all(a != b for a, b in zip(asked, asked[1:]))
    assert len(set(topics)) == 6


# --- the script -------------------------------------------------------------------


def test_a_run_end_to_end(run):
    done = run()
    assert done.returncode == 0, done.stderr
    assert not run.trap.exists()  # the shell's ANAM_DATA_DIR was never used
    records = _lines(run.out / "transcripts.jsonl")
    assert [(r["pass"], r["id"]) for r in records] == [(n, c.id) for n, c in probe.schedule()]

    authored = prompt.build_system_prompt("")
    by_id = {c.id: c for c in probe.CASES}
    for r in records:
        case = by_id[r["id"]]
        request = r["calls"][0]["request"]
        system, *rest = request["messages"]
        assert request["model"] == "gemma4:26b"
        assert system["content"].startswith(authored)
        # Production's own message: the question alone, with no earlier answer in the prompt.
        assert [(m["role"], m["content"]) for m in rest] == [("user", case.topic.question)]
        assert r["reply"] == r["calls"][0]["response"]["message"]["content"]
        assert system["content"].count("[record ") == 7 == len(r["records"])
        assert "[Later corrected" not in system["content"]
        pair = [x for x in r["records"] if x["is"] != "unrelated"]
        assert {x["is"] for x in pair} == {"newer", "older"}
        assert all(x["label"] in system["content"] for x in pair)
        shown = {x["is"]: datetime.strptime(re.search(r"\d+ \w+ \d{4}", x["label"])[0], "%d %B %Y")
                 for x in pair}
        assert (shown["newer"] - shown["older"]).days == probe.OLDER - probe.NEWER == 35
        assert r["newer_listed"] == ("first" if pair[0]["is"] == "newer" else "second")
        if case.topic in probe.UPDATES:
            assert r["newer_listed"] == case.id.rpartition("-")[2]

    text = (run.out / "transcripts.md").read_text()
    assert all(r["reply"] in text and r["expected"] in text for r in records)
    prints = json.loads((run.out / "manifest.json").read_text())["fingerprints"]
    assert prints["questions_sha256"] == FROZEN and prints["anam_speaker"] == probe.SPEAKER


def test_a_stopped_run_continues_and_a_finished_one_asks_nothing(run):
    stopped = run(PROBE_TEST_FAIL_AT="10")
    assert stopped.returncode != 0 and "OllamaUnreachable" in stopped.stderr
    kept = _lines(run.out / "transcripts.jsonl")
    assert 0 < len(kept) < 30
    assert run().returncode == 0
    records = _lines(run.out / "transcripts.jsonl")
    assert records[:len(kept)] == kept
    assert len(records) == 30 == len({(r["id"], r["pass"]) for r in records})

    before = run.log.read_text()
    assert run().returncode == 0
    assert run.log.read_text() == before

    path = run.out / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["fingerprints"]["questions_sha256"] = "changed"
    path.write_text(json.dumps(manifest))
    other = run()
    assert other.returncode == 2 and "other fingerprints" in other.stderr


def test_the_order_check_asks_the_chat_model_nothing_and_fails_on_a_tie(run):
    done = run("--order")
    assert done.returncode == 0, done.stderr
    order = {case_id: [w for w in listed.split(", ") if w != "unrelated"] for case_id, listed in
             (line.split(": ") for line in done.stdout.splitlines())}
    assert list(order) == [c.id for c in probe.CASES]
    assert order["price-newer-first"] == ["newer", "older"]
    assert order["price-newer-second"] == ["older", "newer"]
    assert not run.log.exists() and not (run.out / "transcripts.jsonl").exists()
    assert run("--order", PROBE_TEST_TIE="1").returncode == 1


def test_a_prompt_without_both_records_is_not_recorded(run):
    done = run(PROBE_TEST_ONE_MISSING="1")
    assert done.returncode != 0 and "does not hold both records" in done.stderr
    assert not _lines(run.out / "transcripts.jsonl")


def test_it_refuses_a_folder_inside_the_repository(run):
    done = run(out_dir=ROOT / "recency-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "recency-out").exists() and not run.log.exists()
