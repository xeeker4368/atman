"""`scripts/candidate_arms_probe.py`: what each arm offers, whose cases it uses, and a small run.

No model and no network: the first recency probe's fake Ollama.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from program import config
from program.integrity import corrections
from scripts import candidate_arms_probe as probe
from scripts import candidate_limit_probe as limit
from scripts import candidate_order_probe as order
from tests.test_recency_probe import DRIVER

ROOT = Path(__file__).resolve().parents[1]

#: The arms, the stores, the expected readings and the order asked. **If this fails, one changed.**
#: None is edited because of what a run answered.
FROZEN = "6a6ec81c3b007ff483dd62ba168db5683c4ee79062586e95e83cbd847883db5a"


def _pool(*ids: str) -> list[corrections.Candidate]:
    """Newest first, as production orders them."""
    return [corrections.Candidate(i, "user", i, f"{99 - n:02}") for n, i in enumerate(ids)]


def _ids(arm: str, pool, place, k=60) -> list[str]:
    return [c.message_id for c in probe.arrange(arm, pool, place, k)]


#: Search put record b first, then c, then a. By time a is newest and b oldest.
POOL = _pool("now", "a1", "a2", "c1", "c2", "b1", "b2")
PLACE = {"b1": 1, "b2": 1, "c1": 2, "c2": 2, "a1": 3, "a2": 3}


def test_the_arms_are_fixed_and_offer_what_production_offers():
    assert probe.cases_sha256() == FROZEN
    assert probe.OFFERED == corrections.MAX_CANDIDATES
    assert config.retrieval_rrf_k() == 60


def test_newest_and_rank_are_as_the_limit_probe_has_them():
    assert _ids("newest", POOL, PLACE) == ["now", "a1", "a2", "c1", "c2", "b1", "b2"]
    assert _ids("rank", POOL, PLACE) == ["now", "b1", "b2", "c1", "c2", "a1", "a2"]


def test_split_takes_turn_about_and_nothing_twice():
    assert _ids("split", POOL, PLACE) == ["now", "a1", "b1", "a2", "b2", "c1", "c2"]
    # The newest statement is also the best ranked: each side then takes its next.
    assert _ids("split", _pool("x", "y", "z"), {"x": 1, "y": 2, "z": 2}) == ["x", "y", "z"]
    long = _pool(*(f"m{n:02}" for n in range(30)))
    place = {c.message_id: 7 - n // 5 for n, c in enumerate(long)}  # the oldest are the best
    twelve = _ids("split", long, place)[:12]
    # Six newest, and six by rank: the five of the best record, then the newest of the next.
    assert sorted(twelve) == ["m00", "m01", "m02", "m03", "m04", "m05",
                              "m20", "m25", "m26", "m27", "m28", "m29"]


def test_fused_is_reciprocal_rank_fusion_with_a_records_place_shared():
    time = {"a1": 1, "a2": 2, "c1": 3, "c2": 4, "b1": 5, "b2": 6}
    for k in (60, 1):
        by_hand = sorted(time, key=lambda i: (-(1 / (k + time[i]) + 1 / (k + PLACE[i])), time[i]))
        assert _ids("fused", POOL, PLACE, k) == ["now", *by_hand]
    assert _ids("fused", POOL, PLACE, 60) != _ids("fused", POOL, PLACE, 1)
    # An exact tie, places (1, 2) against (2, 1), goes to the newer.
    assert _ids("fused", _pool("new", "old"), {"new": 2, "old": 1}) == ["new", "old"]


def test_fused_level_counts_the_statements_ahead():
    level = {"b1": 1, "b2": 1, "c1": 3, "c2": 3, "a1": 5, "a2": 5}
    assert _ids("fused-level", POOL, PLACE) == _ids("fused", POOL, level)
    with pytest.raises(ValueError):
        probe.arrange("other", POOL, PLACE, 60)


def test_the_committed_messages_are_asked_as_they_stand_and_ages_are_set():
    asked = probe.stores_to_ask(limit.talks())
    assert Counter(group for group, *_ in asked) == {
        "replace": 66, "nothing": 72, "vague": 36, "vague-recent": 36, "vague-old": 36}
    crowd = limit.talks()
    committed = [(g, k, c, n) for g, k, c in order.cases() for n in range(1, order.DRAWS + 1)]
    assert [(g, k, c, n) for g, k, c, n, _ in asked if "-" not in g] == committed
    drawn = {(c.id, n): chosen for g, _, c, n, chosen in asked if g == "vague"}
    for group, _, case, number, chosen in asked:
        if "-" not in group:
            assert chosen == limit.draw(case, 0, number, crowd)
            continue
        before = drawn[case.id, number]
        at = [t.key for t in chosen].index(case.old)
        after = len(chosen) - 1 - at
        assert (after if group == "vague-recent" else at) == 2 * number - 1
        assert [t for t in chosen if t.key != case.old] == [t for t in before if t.key != case.old]


def test_equal_lists_are_asked_about_once_and_no_message_twice_running():
    one, two = [{"message_id": "1"}], [{"message_id": "2"}]
    built = [{"store": f"s{n}", "case": f"c{n % 4}", "newest": one, "rank": two, "split": two,
              "fused": one if n % 2 else [{"message_id": "3"}]} for n in range(20)]
    asked = probe.schedule(built)
    assert Counter(arms for _, arms in asked) == {
        ("newest", "fused"): 10, ("rank", "split"): 20, ("newest",): 10, ("fused",): 10}
    cases = [store["case"] for store, _ in asked]
    assert all(a != b for a, b in zip(cases, cases[1:]))


def test_only_the_arms_named_are_asked_and_counted():
    one, two = [{"message_id": "1"}], [{"message_id": "2"}]
    built = [{"store": f"s{n}", "case": f"c{n}", "group": "replace", "kind": "k",
              "household": "one", "found": True, "old": ["1"], "newest": one,
              "rank": two, "split": two, "fused": [{"message_id": "3"}]} for n in range(3)]
    asked = probe.schedule(built, ("newest", "rank"))
    assert Counter(arms for _, arms in asked) == {("newest",): 3, ("rank",): 3}
    text = probe.summary(built, [{"store": s["store"], "arms": a, "outcome": "none"}
                                 for s, a in asked], ("newest", "rank"))
    assert any("| newest | 3 of 3 (100%) |" in line for line in text)
    assert not any("| split |" in line for line in text)


@pytest.fixture
def run(tmp_path):
    out, log = tmp_path / "out", tmp_path / "chat.jsonl"
    driver = DRIVER.replace(
        "from scripts import recency_probe\n",
        "from scripts import recency_probe\n"
        "from scripts import candidate_arms_probe as c\n"
        "c.DRAWS = c.order.DRAWS = 1\n"
        "c.SIZES = (6, 0)\n"
        "some, more = c.limit.cases, c.order.cases\n"
        "c.limit.cases = lambda: some()[3:5]\n"
        "c.order.cases = lambda: tuple(x for x in more() if x[2].id in (\n"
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
    offline = run("--offline")
    assert offline.returncode == 0, offline.stderr
    assert not run.log.exists() and not run.trap.exists()  # no classifier call yet
    records, built = _lines(run.out / "offline.jsonl"), _lines(run.out / "lists.jsonl")
    assert len(records) == 2 * 2 * 2 and len(built) == 5 * 2
    for r in records:
        for earlier in ("0", "3", "7"):
            places = r["places"][earlier]
            assert set(places) == set(probe.OFFLINE_ARMS)
            assert all((p is None) == (not r["found"]) for p in places.values())
            if r["found"]:  # what was just said comes first in every arm
                assert all(p == r["places"]["0"][a] + int(earlier) for a, p in places.items())
    for store in built:
        size = min(probe.OFFERED, store["statements"])
        for arm in probe.ARMS:
            assert len({c["message_id"] for c in store[arm]}) == len(store[arm]) == size
            times = [c["timestamp"] for c in store[arm]]
            assert times == sorted(times, reverse=True)  # shown newest first, whatever the arm
    assert any(len({json.dumps(s[a]) for a in probe.ARMS}) == 4 for s in built)

    stopped = run(PROBE_TEST_FAIL_AT="4")
    assert stopped.returncode != 0
    kept = _lines(run.out / "verdicts.jsonl")
    assert len(kept) == 3
    done = run()
    assert done.returncode == 0, done.stderr
    verdicts = _lines(run.out / "verdicts.jsonl")
    assert verdicts[:3] == kept and len(verdicts) == len(probe.schedule(built))
    sent, by_store = _lines(run.log), {s["store"]: s for s in built}
    assert len(sent) == len(verdicts)
    for request, verdict in zip(sent, verdicts):  # each arm's own list is what was sent
        shown = [corrections.Candidate(**c) for c in by_store[verdict["store"]][verdict["arms"][0]]]
        assert corrections._render(shown, "Imre").replace("(Imre, ", "(") in \
            request["messages"][0]["content"].replace("(Imre, ", "(").replace("(Tamsin, ", "(")
    assert {(v["store"], a) for v in verdicts for a in v["arms"]} == {
        (s["store"], a) for s in built for a in probe.ARMS}
    text = (run.out / "summary.md").read_text()
    assert "| replace | one | 1 | 1 | fused |" in text
    for _, _, case in order.cases():
        assert case.new_message[:30] not in text


def test_it_refuses_a_folder_inside_the_repository(run):
    done = run(out_dir=ROOT / "arms-out")
    assert done.returncode == 2 and "outside the repository" in done.stderr
    assert not (ROOT / "arms-out").exists()
