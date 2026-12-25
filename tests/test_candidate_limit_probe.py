"""`scripts/candidate_limit_probe.py`: its cases, that it measures production's own list, and that
the other orders and limits are worked out correctly. No model and no network: a fake embedder.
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
from scripts import candidate_limit_probe as probe
from scripts import retrieval_eval as corpus
from tests.test_recency_probe import DRIVER

ROOT = Path(__file__).resolve().parents[1]

#: The cases, sizes, draws, limits, orders and how it is read. **If this fails, one changed.** None
#: is edited because of what a run found.
FROZEN = "501f59733748c49ece7d9f5325969ca3a94537d554481fb53d1f2fa1d51d14cb"


def test_the_cases_have_not_moved():
    assert probe.cases_sha256() == FROZEN
    assert Counter(c.id.split("-")[0] for c in probe.cases()) == {
        "passing": 4, "corpus": 3, "update": 15}
    assert probe.LIMITS[0] == corrections.MAX_CANDIDATES  # production's is the one compared with


def test_each_old_statement_is_a_persons_and_is_shown_whole_enough():
    crowd = probe.talks()
    assert len(crowd) == 55
    for case in probe.cases():
        stated = [(role, text) for role, text in crowd[case.old].turns
                  if any(q in text for q in case.quotes)]
        assert stated and all(role == "user" for role, _ in stated), case.id
        for _, text in stated:  # the value is inside what a candidate shows
            assert min(text.find(q) + len(q) for q in case.quotes if q in text) \
                <= corrections.CANDIDATE_CHARS, case.id


def test_a_new_message_says_nothing_changed_and_only_the_corpuss_own_leave_a_conversation_out():
    hints = ("now", "moved", "changed", "instead", "still", "any more", "actually", "used to",
             "no longer", "rather than", "not the")
    loaded = corpus.load_set()
    for case in probe.cases():
        assert bool(case.without) == case.id.startswith("corpus-")
        if case.id.startswith("update-"):
            value_part = case.new_message.lower()
            assert not [h for h in hints if h != "still" and re.search(rf"\b{h}\b", value_part)]
            quotes = loaded.facts[case.id.split("-")[1]].evidence[0].quotes
            assert not any(q in case.new_message for q in quotes)


def test_a_draw_is_repeatable_holds_the_old_conversation_and_grows():
    crowd = probe.talks()
    for case in probe.cases():
        for size in probe.SIZES:
            one = probe.draw(case, size, 1, crowd)
            assert one == probe.draw(case, size, 1, crowd)
            keys = [t.key for t in one]
            assert keys.count(case.old) == 1 and case.without not in keys
            assert len(set(keys)) == len(keys) == (size or 55 - bool(case.without))
    ages = {probe.draw(probe.cases()[0], 25, n, crowd).index(crowd["passing-appointment"])
            for n in range(1, 6)}
    assert len(ages) > 2  # the old statement is not always the oldest, or the newest


def test_by_rank_keeps_the_current_conversation_first_then_follows_search(monkeypatch):
    from program.memory import db

    held = {"best": ["a1", "a2"], "worst": ["b1", "b2"]}
    monkeypatch.setattr(db, "get_messages_in_chunks",
                        lambda ids: [{"id": m} for m in held[ids[0]]])
    pool = [corrections.Candidate(i, "user", i, t) for i, t in (
        ("now", "9"), ("b2", "8"), ("b1", "7"), ("a2", "2"), ("a1", "1"))]
    assert [c.message_id for c in probe.by_rank(pool, ["best", "worst"])] == [
        "now", "a2", "a1", "b2", "b1"]


def test_the_prompt_is_productions_and_is_shown_newest_first(monkeypatch):
    pool = [corrections.Candidate("1", "user", "older words", "2026-01-01T10:00:00"),
            corrections.Candidate("2", "user", "newer words", "2026-02-01T10:00:00")]
    shown = []
    render = corrections._render
    monkeypatch.setattr(corrections, "_render", lambda p, name: shown.append(p) or render(p, name))
    size = probe.prompt_chars(pool, "said", "Imre")
    assert [c.message_id for c in shown[0]] == ["2", "1"]
    assert size == len(corrections._PROMPT.format(
        candidates="1. (Imre, 2026-02-01T10:00) newer words\n"
                   "2. (Imre, 2026-01-01T10:00) older words",
        speaker="Imre", new_message="said"))
    assert probe.prompt_chars([], "said", "Imre") == 0


def _record(place, rank_place, *, found=True, **more) -> dict:
    order = {"person_chars": [3300] * 6, "entity_chars": [0] * 6}
    return {"id": "c", "size": 6, "household": "one", "draw": 1, "chunks": 9, "conversations": 6,
            "newer_conversations": 5, "rank": 1 if found else None, "said": [
                {"earlier": e, "statements": 20, "offered": found and place <= 12,
                 "newest": {**order, "place": place if found else None},
                 "rank": {**order, "place": rank_place if found else None}}
                for e in probe.EARLIER], **more}


def test_the_summary_counts_a_cut_apart_from_a_statement_search_did_not_find():
    text = probe.summary([_record(12, 1), _record(13, 2), _record(0, 0, found=False)])
    assert "| 6 | 9 to 9 | one | 3 | 1 | 1 of 2 (50%) | mean 20.0, most 20 |" in text
    assert "| newest | 0 | 1 of 2 (50%) | 0 of 2 (0%) |" in text
    assert "| rank | 0 | 0 of 2 (0%) |" in text
    assert "| c | one | 1 | 1 of 2 (50%) | 0 of 2 (0%) |" in text
    assert "3,300, 3,300 | 1,000, 1,000 |" in text


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    driver = DRIVER.replace(
        "from scripts import recency_probe\n",
        "from scripts import recency_probe\n"
        "from scripts import candidate_limit_probe as c\n"
        "c.SIZES, c.DRAWS = (6, 0), 1\n"
        "every = c.cases\n"
        "c.cases = lambda: (every()[3], every()[4])\n"
        "if os.environ.get('OTHER_LIST'):\n"
        "    real_pool = c.whole_pool\n"
        "    c.whole_pool = lambda *a: real_pool(*a)[1:]\n"
    ).replace("recency_probe.main(sys.argv[1:])", "c.main(sys.argv[1:])")

    def go(*args, out_dir=out, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PROBE_TEST_LOG": str(log),
               "ANAM_DATA_DIR": str(tmp_path / "trap"), **extra}
        return subprocess.run([sys.executable, "-c", driver, "--out", str(out_dir), *args],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)

    go.out, go.log, go.trap = out, log, tmp_path / "trap"
    return go


def test_a_run_end_to_end_calls_no_chat_model_and_continues(run):
    done = run()
    assert done.returncode == 0, done.stderr
    assert not run.log.exists() and not run.trap.exists()  # no chat call; never the shell's store
    assert not list((run.out / "stores").iterdir())  # each store is removed once measured
    path = run.out / "results.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    assert len(records) == 2 * 2 * 2
    for r in records:
        assert r["conversations"] == (r["size"] or (55 if r["id"].startswith("passing") else 54))
        assert r["top_k"] == 7
        assert [s["earlier"] for s in r["said"]] == list(probe.EARLIER)
        first, *later = r["said"]
        for s in r["said"]:
            newest, rank = s["newest"], s["rank"]
            assert s["offered"] == (newest["place"] is not None and newest["place"] <= 12)
            assert (newest["place"] is None) == (rank["place"] is None) == (r["rank"] is None)
            # What was just said comes first in both orders, so it pushes everything down.
            assert s["statements"] == first["statements"] + s["earlier"]
            if r["rank"] is not None:
                assert newest["place"] == first["newest"]["place"] + s["earlier"]
                assert rank["place"] == first["rank"]["place"] + s["earlier"]
            sizes = newest["person_chars"]
            assert sizes == sorted(sizes)  # the last is no limit
            assert (sizes[-1] > sizes[0]) == (s["statements"] > corrections.MAX_CANDIDATES)
    crowded = [r["said"][0] for r in records if r["rank"] and r["said"][0]["statements"] > 12]
    assert crowded and any(s["rank"]["place"] != s["newest"]["place"] for s in crowded)
    # The corpus's own words are in no output file.
    written = path.read_text() + (run.out / "summary.md").read_text()
    for case in probe.cases():
        assert case.new_message[:40] not in written
        assert not any(q in written for q in case.quotes)

    before = path.read_text()
    assert run().returncode == 0 and path.read_text() == before


def test_a_list_that_is_not_productions_stops_the_run(run):
    done = run(OTHER_LIST="1")
    assert done.returncode != 0 and "production offered other statements" in done.stderr


def test_it_refuses_a_folder_inside_the_repository(run):
    done = run(out_dir=ROOT / "candidate-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "candidate-out").exists()
