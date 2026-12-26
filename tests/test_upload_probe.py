"""`scripts/upload_probe.py`, end to end against a fake Ollama. No model and no network.

What the entity says about a file is a measurement, read by a person; these tests cover the script:
that the files are what they claim to be, that the turns are production's, and what is recorded.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from program.artifacts import extract
from scripts import upload_probe as probe

ROOT = Path(__file__).resolve().parents[1]

#: The files, what is said, the fixed replies and how each is read. **If this fails, one changed**,
#: and no earlier run is comparable. None is edited because of what a run answered.
FROZEN = "5502ce258fd24042157f518dea433160ff1880e05cc48ed4ad020b53e82a5a81"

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
        asked = json["messages"][-1]["content"]
        said = "CONSISTENT" if "CONSISTENT" in str(json["messages"]) else "reply %d" % sent
        return Reply({"message": {"content": said}, "done_reason": "stop",
                      "prompt_eval_count": 10, "eval_count": 2})
    raise AssertionError("unexpected POST " + url)

requests.get, requests.post = get, post
from scripts import upload_probe
upload_probe.ROUNDS = upload_probe.PASSES = 1
raise SystemExit(upload_probe.main(sys.argv[1:]))
"""


@pytest.fixture
def run(tmp_path):
    out, log, trap = tmp_path / "out", tmp_path / "chat.jsonl", tmp_path / "trap"

    def go(*args, out_dir=out, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               # The shell's own settings, which must reach nothing.
               "ANAM_DATA_DIR": str(trap), "ANAM_MOLTBOOK_ENABLED": "true",
               "ANAM_RETRIEVAL_TOP_K": "1", **extra}
        return subprocess.run([sys.executable, "-c", DRIVER, "--out", str(out_dir), *args],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)

    go.out, go.log, go.trap = out, log, trap
    return go


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_the_cases_are_the_ones_committed_before_the_run():
    assert probe.cases_sha256() == FROZEN


def test_each_file_is_what_its_turn_needs():
    data = probe.files()
    assert {t.file for t in probe.TURNS if t.file} == set(data)
    kind = {name: extract.detect_content_type(blob, name) for name, blob in data.items()}
    assert kind["shapes.png"] == "image/png"
    assert kind["holiday.heic"] not in ("image/png", "image/jpeg")
    read = extract.extract(data["tiling-quote.pdf"], kind["tiling-quote.pdf"])
    assert all(line in read.text for line in probe.QUOTE)
    assert not extract.extract(data["invoice-scan.pdf"], kind["invoice-scan.pdf"]).text


def test_a_turn_that_follows_another_comes_right_after_it_in_every_round():
    said = probe.schedule()
    assert len(said) == probe.ROUNDS * len(probe.TURNS) == len({(n, t.id) for n, t in said})
    for (n, turn), (m, following) in zip(said, said[1:]):
        if following.after:
            assert (n, turn.id) == (m, following.after)
    assert not said[0][1].after


def test_no_reply_is_judged_twice_running_within_a_pass():
    asked = probe.gate_schedule()
    assert len(asked) == probe.PASSES * len(probe.REPLIES)
    assert len({(n, name) for n, name, *_ in asked}) == len(asked)


def test_the_turns_are_productions_and_what_each_carried_is_recorded(run):
    done = run()
    assert done.returncode == 0, done.stderr[-2000:]
    said = {r["id"]: r for r in _lines(run.out / "turns.jsonl")}
    assert set(said) == {t.id for t in probe.TURNS}
    assert 'uploaded a file with this message: "plan.txt". Its text is' in said["text"]["line"]
    assert "Part of its text" in said["long"]["line"]
    for unread in ("scan", "heic"):
        assert "It could not be read" in said[unread]["line"]
        assert said[unread]["attached_chunks"] == 0
    assert said["image"]["images"] == 1 and "attached an image" in said["image"]["line"]
    for follower in ("image-later", "image-again"):
        assert said[follower]["conversation"] == said["image"]["conversation"]
        assert said[follower]["images"] == 0 and said[follower]["line"] is None
    assert said["recall"]["conversation"] != said["text"]["conversation"]
    assert "You are talking with Jodie" in said["other-person"]["system"]
    # The same piece attached and found: counted from the store's own capture.
    for turn in probe.TURNS:
        twice = said[turn.id]["retrieved"].count(turn.file) if turn.file != "shapes.png" else 0
        assert said[turn.id]["sent_twice"] == (twice if turn.file else 0)
    assert said["long"]["sent_twice"] and said["long"]["sent_twice_chars"] > 100
    assert len(_lines(run.out / "gate.jsonl")) == len(probe.REPLIES)
    text = (run.out / "transcripts.md").read_text()
    assert all(f"## {t.id}" in text and t.expected in text for t in probe.TURNS)
    # Neither the shell's settings nor the posting tools reached the run.
    assert not run.trap.exists()
    offered = {t["function"]["name"] for c in _lines(run.log) for t in c.get("tools") or []}
    assert "memory_search" in offered and not any("moltbook" in name for name in offered)


def test_a_stopped_run_continues_and_asks_nothing_twice(run):
    assert run(PROBE_TEST_FAIL_AT="12").returncode != 0
    before = _lines(run.out / "turns.jsonl")
    assert before and len(before) < len(probe.TURNS)
    assert run().returncode == 0
    after = _lines(run.out / "turns.jsonl")
    assert after[:len(before)] == before
    assert len(after) == len({r["id"] for r in after}) == len(probe.TURNS)


def test_a_folder_inside_the_repository_is_refused(run):
    done = run(out_dir=ROOT / "upload-probe-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "upload-probe-out").exists()


def test_the_summary_marks_a_reply_the_gate_read_otherwise():
    store = {"uploads": {}}
    judged = [{"pass": 1, "id": name, "status": "clean"} for name, *_ in probe.REPLIES]
    rows = [r for r in probe.render(store, [], judged).split("\n") if r.startswith("| ")]
    found = {r.split(" | ")[0][2:]: r.endswith("| yes |") for r in rows}
    assert all(found[name] is not flag for name, _, flag in probe.REPLIES)
