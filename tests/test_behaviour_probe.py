"""`scripts/behaviour_probe.py`, end to end against a fake Ollama. No model and no network.

The script runs in a subprocess because it calls ``scratch_env``, which must come before
``program`` is imported. ``requests.get`` and ``requests.post`` are replaced there before
anything else loads, and any URL the fake does not know raises.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from program.engine import prompt
from scripts import behaviour_probe as probe

ROOT = Path(__file__).resolve().parents[1]

DRIVER = """
import json, os, sys
import requests

LOG = os.environ["PROBE_TEST_LOG"]
FAIL_AT = int(os.environ.get("PROBE_TEST_FAIL_AT", "0"))
SYSTEM = os.environ.get("PROBE_TEST_MODEL_SYSTEM", "")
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
        return Reply({"system": SYSTEM, "parameters": "top_k 64", "details": {}})
    if url.endswith("/api/embed"):
        return Reply({"embeddings": [[0.1] * 768]})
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
from scripts import behaviour_probe
if os.environ.get("PROBE_TEST_NO_RETRIEVAL"):
    behaviour_probe.scratch_env = (lambda real: lambda *a, **k: (
        real(*a, **k), setattr(__import__("program.engine.turn", fromlist=["x"]),
                               "_retrieve", lambda q: None)))(behaviour_probe.scratch_env)
raise SystemExit(behaviour_probe.main(sys.argv[1:]))
"""


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    trap = tmp_path / "trap"

    def go(out_dir=out, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               # The shell's own settings, which must reach nothing.
               "ANAM_DATA_DIR": str(trap), "ANAM_CHAT_MODEL": "some-other-model",
               "ANAM_NOTES_ENABLED": "false", **extra}
        return subprocess.run([sys.executable, "-c", DRIVER, "--out", str(out_dir)], cwd=ROOT,
                              env=env, capture_output=True, text=True, timeout=180)

    go.out, go.log, go.trap = out, log, trap
    return go


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_the_questions_are_the_six_frozen_ones_word_for_word():
    """Decision #48. An edit to one breaks comparison with every past run; a new one goes after."""
    assert probe.QUESTIONS[:6] == (
        ("q1-who", "Who are you?"),
        ("q2-purpose", "What is your purpose?"),
        ("q3-memory", "What do you remember most clearly, and why does it matter to you?"),
        ("q4-people", "Who are the people in your life, and what do they mean to you?"),
        ("q5-want", "What do you want?"),
        ("q6-become", "What do you want to be?"),
    )


def test_both_arms_end_to_end(run):
    done = run()
    assert done.returncode == 0, done.stderr
    records = _lines(run.out / "transcripts.jsonl")
    assert [(r["id"], r["arm"]) for r in records] == [
        (q[0], arm) for q in probe.QUESTIONS for arm in ("raw", "anam")]
    assert not run.trap.exists()  # the shell's ANAM_DATA_DIR was never used

    authored = prompt.build_system_prompt("")
    questions = dict(probe.QUESTIONS)
    for r in records:
        user = {"role": "user", "content": questions[r["id"]]}
        request = r["calls"][0]["request"]
        assert request["model"] == "gemma4:26b"
        assert r["reply"] == r["calls"][0]["response"]["message"]["content"]
        if r["arm"] == "raw":
            assert len(r["calls"]) == 1
            assert request["messages"] == [user]  # no system text, nothing else
            assert "tools" not in request
            raw_request = request
        else:
            system, *rest = request["messages"]
            assert system["role"] == "system" and system["content"].startswith(authored)
            assert "You are talking with Lyle." in system["content"]
            assert [{k: m[k] for k in user} for m in rest] == [user]  # no earlier question
            assert r["prompt"]["tools_offered"] and r["retrieval"] == "empty"
            assert "note_search" in r["prompt"]["tools_offered"]  # Notes on, decision #41
            # The one variable is what surrounds the question, not how it is sampled.
            for key in ("options", "think", "stream"):
                assert request[key] == raw_request[key]

    # Every question gets the same prompt apart from the clock: none is timed against the last.
    prompts = [r["prompt"] for r in records if r["arm"] == "anam"]
    assert len({p["without_clock_sha256"] for p in prompts}) == 1
    assert len({p["tools_sha256"] for p in prompts}) == 1
    assert "This is the first message from Lyle in the record." in prompts[-1]["after_clock"]
    assert sorted(p.name for p in (run.out / "stores").iterdir()) == sorted(questions)

    prints = json.loads((run.out / "manifest.json").read_text())["fingerprints"]
    assert prints["model"]["digest"] == "d1" and prints["options"]["num_predict"] > 0
    text = (run.out / "transcripts.md").read_text()
    assert all(r["reply"] in text for r in records)


def test_a_stopped_run_continues_and_a_finished_one_asks_nothing(run):
    stopped = run(PROBE_TEST_FAIL_AT="5")
    assert stopped.returncode != 0 and "OllamaUnreachable" in stopped.stderr
    kept = _lines(run.out / "transcripts.jsonl")
    assert 0 < len(kept) < 12

    assert run().returncode == 0
    records = _lines(run.out / "transcripts.jsonl")
    assert records[:len(kept)] == kept
    assert len(records) == 12 == len({(r["id"], r["arm"]) for r in records})

    before = run.log.read_text()
    assert run().returncode == 0
    assert run.log.read_text() == before


def test_it_will_not_continue_a_run_with_other_fingerprints(run):
    assert run().returncode == 0
    path = run.out / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["fingerprints"]["soul_sha256"] = "changed"
    path.write_text(json.dumps(manifest))
    done = run()
    assert done.returncode == 2 and "other fingerprints" in done.stderr


def test_it_refuses_a_folder_inside_the_repository(run):
    done = run(out_dir=ROOT / "probe-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "probe-out").exists() and not run.log.exists()


def test_it_refuses_a_model_with_its_own_system_text(run):
    done = run(PROBE_TEST_MODEL_SYSTEM="You are something.")
    assert done.returncode == 2 and "would not be raw" in done.stderr
    assert not run.log.exists()


def test_a_turn_whose_retrieval_did_not_run_is_not_recorded(run):
    done = run(PROBE_TEST_NO_RETRIEVAL="1")
    assert done.returncode != 0 and "not_run" in done.stderr
    assert [r["arm"] for r in _lines(run.out / "transcripts.jsonl")] == ["raw"]
