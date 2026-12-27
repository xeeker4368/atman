"""`scripts/retrieval_eval.py` and its corpus, with a stub embedder. No model and no network.

What retrieval scores on the real questions is a measurement, taken by hand; these tests cover the
harness: what the files must hold, how a rank is counted, and what each exit status means.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from program import config
from program.engine import ollama
from program.memory import db, retrieval
from program.ops import seed
from scripts import retrieval_eval as ev

ROOT = Path(__file__).resolve().parents[1]


def bag_of_words(text: str) -> list[float]:
    """Texts sharing words are near each other, so ranking on the stub means something."""
    vector = [0.001] * 768
    for word in re.findall(r"\w+", text.lower()):
        vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 768] += 1.0
    return vector


@pytest.fixture
def stub_embedder(isolated_data_dir, monkeypatch):
    monkeypatch.setattr(ollama, "embed", lambda text, **kwargs: bag_of_words(text))


# --- the shipped corpus, facts and questions --------------------------------------

#: The frozen set: corpus, quotations and questions. **If this fails, an input changed**, and no
#: run before it is comparable. A question is not edited because retrieval missed its answer; a
#: change or a new one is reviewed first (AGENTS.md B1), and this is re-pinned in the same commit.
FROZEN_FINGERPRINT = "03124033f77af788acd629ab0e668ff90b04a22d506b3deebffa003b28cd28a6"


def test_the_frozen_set_has_not_moved():
    loaded = ev.load_set()
    assert ev.fingerprint(loaded) == FROZEN_FINGERPRINT
    count = {kind: sum(c.kind == kind for c in loaded.cases) for kind in ev.KINDS}
    assert count == {"direct": 4, "paraphrase": 4, "rare_term": 4, "neighbour": 4,
                     "corrected": 2, "long_message": 2, "no_answer": 4}


def test_the_baseline_is_a_usable_run_of_the_frozen_set():
    """It is a run's `results.json`, unedited, and is replaced only by a reviewed run."""
    baseline = json.loads((ev.EVAL_DIR / "baseline.json").read_text(encoding="utf-8"))
    assert baseline["fingerprint"] == FROZEN_FINGERPRINT
    assert list(baseline["cases"]) == [c.id for c in ev.load_set().cases]
    assert ev.compare(baseline, baseline) == ([], [])  # refused if it is marked unstable


@pytest.fixture(scope="module")
def shipped():
    return ev.load_set(with_cases=False)  # the loader checks every quotation and absent topic


def test_the_corpus_names_nobody_real(shipped):
    text = (ev.EVAL_DIR / "corpus.toml").read_text(encoding="utf-8")
    assert {name for name, _ in shipped.users} == {"Imre", "Tamsin"}
    for name in ("Lyle", "Jodie", "Anam"):
        assert not re.search(rf"\b{name}\b", text)


def test_the_corpus_is_big_enough_for_a_leg_to_miss_a_chunk(shipped, stub_embedder):
    """The vector leg returns its nearest `candidates_per_leg`; in a store no bigger than that,
    every chunk gets a vector rank and a miss cannot happen."""
    db.init_databases()
    chunks = ev.write_corpus(shipped)
    total = sum(map(len, chunks.values()))
    assert total > config.retrieval_candidates_per_leg()
    assert config.retrieval_top_k() / total < 0.12  # 7 of 63; 0.10 while top_k was 5
    assert not chunks["window-boxes"], "a conversation left open is not indexed"
    firsts = [row["first_message_id"] for row in chunks["letters"]]
    assert len(firsts) != len(set(firsts)), "one message is over the embedding limit"
    for fact in shipped.facts.values():
        assert all(ev.accepted_chunks(fact, chunks)), fact.id


def test_there_are_facts_to_spare_for_every_kind(shipped):
    """The question writer chooses: 4 each, 2 corrected and 2 long, and 4 absent topics."""
    count = {kind: sum(f.kind == kind for f in shipped.facts.values()) for kind in ev.KINDS}
    assert all(count[k] > 4 for k in ("direct", "paraphrase", "rare_term", "neighbour"))
    assert count["corrected"] > 2 and count["long_message"] > 2 and len(shipped.absent) > 4


def test_the_fact_list_does_not_pass_on_the_corpus_wording(shipped):
    listed = ev.fact_list(shipped)
    said = {c.key: " ".join(text for _, text in c.turns) for c in shipped.conversations}
    for fact in shipped.facts.values():
        # A name, a number or the rare term itself may be shared; nothing else.
        plain = {w for w in re.findall(r"\w+", fact.gist) if w == w.lower() and not w.isdigit()}
        quoted = ev.words(" ".join(q for e in fact.evidence for q in e.quotes))
        if fact.kind == "paraphrase":  # the whole conversation: any shared word helps BM25
            quoted = ev.words(said[fact.evidence[0].conversation])
        term = ev.words(fact.term or "")
        assert not (plain & quoted) - shipped.common - term, fact.id
        assert fact.gist in listed
        assert not any(q in listed for e in fact.evidence for q in e.quotes)


# --- a small set, for the loader and the run --------------------------------------

CORPUS = """
[[user]]
name = "Imre"
role = "admin"

[[conversation]]
key = "bread"
speaker = "Imre"
topic = "bread"
text = '''
U: The loaf needs forty minutes in a hot oven.
A: Noted, forty minutes.
'''

[[conversation]]
key = "boat"
speaker = "Imre"
topic = "boat"
text = '''
U: The boat is moored at berth K-19 by the old crane.
A: Noted.
'''

[[conversation]]
key = "boat-moved"
speaker = "Imre"
topic = "boat moved"
text = '''
U: The boat has been shifted to the north quay now.
A: Noted, the north quay.
'''
"""
FACTS = """
common_words = "the is at in a what where"

[[fact]]
id = "F1"
kind = "direct"
gist = "baking time"
evidence = [{ in = "bread", any = ["forty minutes in a hot oven"] }]

[[fact]]
id = "F2"
kind = "rare_term"
term = "K-19"
gist = "K-19: a place"
evidence = [{ in = "boat", any = ["moored at berth K-19"] }]

[[fact]]
id = "F3"
kind = "corrected"
gist = "where it floats"
evidence = [{ in = "boat", any = ["moored at berth"] }, { in = "boat-moved", any = ["shifted to"] }]

[[absent]]
id = "N1"
topic = "chess"
terms = ["chess"]
"""
CASES = """
[[case]]
id = "C1"
kind = "direct"
query = "how long does the loaf need in the oven?"
fact = "F1"

[[case]]
id = "C2"
kind = "corrected"
query = "where is the boat?"
fact = "F3"

[[case]]
id = "C3"
kind = "no_answer"
query = "who won at chess?"
fact = "N1"
"""


def write_set(folder: Path, corpus=CORPUS, facts=FACTS, cases=CASES) -> Path:
    folder.mkdir(exist_ok=True)
    (folder / "corpus.toml").write_text(corpus)
    (folder / "facts.toml").write_text(facts)
    if cases is not None:
        (folder / "cases.toml").write_text(cases)
    return folder


def one_case(kind: str, fact: str, query: str) -> str:
    return f'[[case]]\nid = "C"\nkind = "{kind}"\nquery = "{query}"\nfact = "{fact}"\n'


@pytest.mark.parametrize("change, message", [
    (dict(facts=FACTS.replace("forty minutes in a hot oven", "fifty minutes")), "no conversation"),
    (dict(facts=FACTS.replace("forty minutes in a hot oven", "Noted")), "should be only in bread"),
    (dict(facts=FACTS.replace('terms = ["chess"]', 'terms = ["crane"]')), "'crane' is in boat"),
    (dict(facts=FACTS.replace('term = "K-19"', 'term = "Noted"')), "the term 'Noted' is in"),
    (dict(facts=FACTS.replace('term = "K-19"\n', "")), "names its term"),
    (dict(facts=FACTS.replace('kind = "corrected"', 'kind = "direct"')), "needs two records"),
    (dict(facts=FACTS.replace('id = "F2"', 'id = "F1"')), "used twice: F1"),
    (dict(corpus=CORPUS.replace('speaker = "Imre"', 'speaker = "Ann"', 1)), "no [[user]]: Ann"),
    (dict(cases=None), "no questions yet"),
    (dict(cases=""), "holds no [[case]]"),
    (dict(cases=one_case("direct", "F9", "x")), "there is no fact 'F9'"),
    (dict(cases=one_case("no_answer", "F1", "x")), "not an absent topic"),
    (dict(cases=one_case("neighbour", "F1", "x")), "F1 is not a neighbour fact"),
    (dict(cases=one_case("direct", "F3", "x")), "F3 is a corrected fact"),
    (dict(cases=one_case("rare_term", "F2", "which berth?")), "must contain 'K-19'"),
    (dict(cases=one_case("long_message", "F1", "short")), "at least 600"),
    (dict(cases=one_case("paraphrase", "F1", "is it hot in the oven?")), "shares hot, oven"),
    (dict(cases=CASES.replace("fact =", "answer =")), "missing fact"),
])
def test_a_malformed_set_is_refused_never_skipped(tmp_path, change, message):
    with pytest.raises(ev.Refused, match=re.escape(message)):
        ev.load_set(write_set(tmp_path, **change))


def test_a_paraphrase_may_share_common_words(tmp_path):
    folder = write_set(tmp_path, cases=one_case("paraphrase", "F1", "what is the baking time?"))
    assert ev.load_set(folder).cases[0].kind == "paraphrase"


def test_the_fingerprint_covers_what_a_case_measures_and_nothing_else(tmp_path):
    def of(**change):
        return ev.fingerprint(ev.load_set(write_set(tmp_path, **change)))

    frozen = of()
    assert of(facts=FACTS.replace("baking time", "time to bake")) == frozen
    assert of(cases=CASES + '\nnote = "why"') == frozen
    assert of(cases=CASES.replace("who won", "who lost")) != frozen
    assert of(facts=FACTS.replace("in a hot oven", "in a hot")) != frozen
    assert of(corpus=CORPUS.replace("old crane", "new crane")) != frozen


def test_seed_writes_only_the_corpus_it_is_given(tmp_path, stub_embedder):
    db.init_databases()
    chunks = ev.write_corpus(ev.load_set(write_set(tmp_path / "set")))
    assert set(chunks) == {"bread", "boat", "boat-moved"}
    assert [row["name"] for row in db.list_users() if row["name"] in ("Imre", "Lyle")] == ["Imre"]
    assert db.count_messages() == (6, 6)
    assert len(seed.CONVERSATIONS) == 8  # its own corpus is still the default


# --- ranks ------------------------------------------------------------------------


def place(legs, *accepted, limit=5, best=0):
    return ev.worst_rank(legs, set(accepted), 60, limit, best)


@pytest.mark.parametrize("answer, other", [("a", "z"), ("z", "a")])
def test_a_tie_counts_against_the_answer_whichever_way_the_ids_fall(answer, other):
    legs = [["m", answer, other], ["m", other, answer]]
    assert place(legs, answer) == 3
    assert place(legs, answer, other) == 2, "its own pieces do not count against it"
    assert place(legs, "absent") is None


def test_a_tie_at_the_edge_leaves_the_answer_out():
    legs = [["m", "a", "z"], ["m", "z", "a"]]
    assert place(legs, "a", limit=2) == 3


def test_a_record_kept_by_its_place_ranks_where_it_is_returned():
    middling = list("bcdefgh")
    legs = [["lex", *middling], ["vec", *middling]]
    assert place(legs, "vec") == 9, "last of two tied behind seven"
    assert place(legs, "vec", best=1) == 5
    assert place(legs, "e", best=0) == 4
    assert place(legs, "e", best=1) == 6, "pushed out, so after the five that are returned"


def test_each_legs_order_is_read_back_from_the_hits():
    hits = [SimpleNamespace(chunk_id=i, bm25_rank=b, vector_rank=v)
            for i, b, v in (("a", 2, 1), ("b", 1, None), ("c", None, 2))]
    assert ev.leg_orders(hits) == [["b", "a"], ["a", "c"]]


def test_ranks_that_are_not_an_ordinary_searchs_are_refused(tmp_path, stub_embedder, monkeypatch):
    loaded = ev.load_set(write_set(tmp_path / "set"))
    db.init_databases()
    chunks = ev.write_corpus(loaded)
    real = retrieval.search

    def reordered(query, **kwargs):
        result = real(query, **kwargs)
        if not kwargs:
            result.results.reverse()
        return result

    monkeypatch.setattr(retrieval, "search", reordered)
    with pytest.raises(ev.Refused, match="not what an ordinary search returns"):
        ev.measure(loaded, chunks)


def test_a_missing_leg_is_refused(tmp_path, stub_embedder, monkeypatch):
    loaded = ev.load_set(write_set(tmp_path / "set"))
    db.init_databases()
    chunks = ev.write_corpus(loaded)

    def down(text, **kwargs):
        raise ollama.OllamaUnreachable("stopped")

    monkeypatch.setattr(ollama, "embed", down)
    with pytest.raises(ev.Refused, match="the vector leg did not run"):
        ev.measure(loaded, chunks)


def test_measuring_puts_the_setting_back(tmp_path, stub_embedder):
    loaded = ev.load_set(write_set(tmp_path / "set"))
    db.init_databases()
    result = ev.measure(loaded, ev.write_corpus(loaded))
    assert config.retrieval_top_k() == result["top_k"] == 7
    assert "ANAM_RETRIEVAL_TOP_K" not in os.environ
    assert result["cases"]["C1"]["rank"] == 1 and result["cases"]["C1"]["returned_at"]["1"]
    corrected = result["cases"]["C2"]
    assert corrected["returned_at"] == {"1": False, "3": True, "5": True, "7": True, "10": True}
    assert corrected["rank"] == max(corrected["ranks"]) == 2, "both records must be found"
    assert "rank" not in result["cases"]["C3"] and "best_distance" in result["cases"]["C3"]


def test_builds_that_differ_at_any_reported_size_are_unstable():
    def build(ranks, at_3):
        return {"cases": {"A": {"ranks": ranks, "returned_at": {"3": at_3}}, "N": {}}}

    assert ev.unstable(build([4], False), build([4], False)) == []
    assert ev.unstable(build([4], False), build([5], False)) == ["A"]
    assert ev.unstable(build([4], False), build([4], True)) == ["A"]


# --- comparing --------------------------------------------------------------------


def results(top_k=5, *, stable=True, fingerprint="f", settings=None, **ranks):
    return {"top_k": top_k, "stable": stable, "fingerprint": fingerprint,
            "settings": settings or {"retrieval": {"top_k": top_k}},
            "cases": {i: {"kind": "direct", "rank": r} for i, r in ranks.items()}
            | {"N": {"kind": "no_answer"}}}


@pytest.mark.parametrize("before, after, lost", [
    (5, 6, True), (1, None, True), (1, 5, False), (6, 9, False), (None, None, False), (9, 1, False),
])
def test_a_regression_is_leaving_the_top_k(before, after, lost):
    regressions, notes = ev.compare(results(A=before), results(A=after))
    assert bool(regressions) is lost
    assert bool(notes) is (not lost and before != after)


def test_a_smaller_top_k_is_judged_by_its_own_size_and_named():
    regressions, notes = ev.compare(results(5, A=4), results(3, A=4))
    assert regressions == ["A (direct): 4 -> 4"]
    assert notes == ["setting differs: retrieval: {'top_k': 5} -> {'top_k': 3}"]


@pytest.mark.parametrize("baseline", [results(stable=False, A=1), results(fingerprint="g", A=1)])
def test_an_unusable_baseline_is_refused(baseline):
    with pytest.raises(ev.Refused):
        ev.compare(baseline, results(A=1))


# --- the command, in a subprocess, because it calls scratch_env -------------------

DRIVER = """
import hashlib, os, re, sys
from pathlib import Path
import requests

class Reply:
    status_code, text = 200, ""
    def __init__(self, body): self.body = body
    def json(self): return self.body

def get(url, **kwargs):
    assert url.endswith("/api/tags"), url
    return Reply({"models": [{"name": "nomic-embed-text:latest", "digest": "d1"}]})

def post(url, json=None, **kwargs):
    assert url.endswith("/api/embed"), "only the embedder may be called, not " + url
    if os.environ.get("EVAL_TEST_DOWN"):
        raise requests.exceptions.ConnectionError("stopped")
    vector = [0.001] * 768
    for word in re.findall(r"\\w+", json["input"].lower()):
        vector[int(hashlib.sha256(word.encode()).hexdigest(), 16) % 768] += 1.0
    return Reply({"embeddings": [vector]})

requests.get, requests.post = get, post
from scripts import retrieval_eval
retrieval_eval.EVAL_DIR = Path(os.environ["EVAL_TEST_SET"])
if os.environ.get("EVAL_TEST_UNSTABLE"):
    retrieval_eval.unstable = lambda first, second: ["C1"]
raise SystemExit(retrieval_eval.main(sys.argv[1:]))
"""


@pytest.fixture
def command(tmp_path):
    folder = write_set(tmp_path / "set")
    trap = tmp_path / "trap"

    def go(*args, **extra):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "EVAL_TEST_SET": str(folder),
               "ANAM_DATA_DIR": str(trap), "ANAM_RETRIEVAL_TOP_K": "1", **extra}
        return subprocess.run([sys.executable, "-c", DRIVER, *map(str, args)], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=180)

    go.folder, go.trap, go.tmp = folder, trap, tmp_path
    return go


def test_a_run_a_clean_comparison_and_a_regression(command):
    first = command.tmp / "first"
    done = command("--out", first)
    assert done.returncode == 0, done.stderr
    assert not command.trap.exists(), "the shell's ANAM_DATA_DIR was used"
    result = json.loads((first / "results.json").read_text())
    assert result["stable"] and result["top_k"] == 7  # the default, not the shell's 1
    assert result["settings"]["embedding_digest"] == "d1"
    assert sorted(p.name for p in (first / "stores").iterdir()) == ["build-1", "build-2"]

    same = command("--out", command.tmp / "same", "--compare", first / "results.json")
    assert same.returncode == 0 and "no change" in same.stdout, same.stderr

    trial = command("--out", command.tmp / "trial", "--top-k", "2", "--best-per-leg", "0")
    tried = json.loads((command.tmp / "trial" / "results.json").read_text())
    assert trial.returncode == 0 and (tried["top_k"], tried["best_per_leg"]) == (2, 0)
    assert tried["settings"]["retrieval"]["best_per_leg"] == 0

    # A move inside the top_k is listed, not failed.
    result["cases"]["C2"]["rank"] = 1
    (command.tmp / "base.json").write_text(json.dumps(result))
    moved = command("--out", command.tmp / "moved", "--compare", command.tmp / "base.json")
    assert moved.returncode == 0 and "moved: C2 (corrected): 1 -> 2" in moved.stdout

    changed = CORPUS.replace("The loaf needs forty minutes in a hot oven.",
                             "It wants forty minutes in a hot oven.")
    write_set(command.folder, corpus=changed)
    other = command("--out", command.tmp / "other", "--compare", first / "results.json")
    assert other.returncode == 2 and "another corpus or case set" in other.stderr
    assert not (command.tmp / "other").exists(), "refused before anything is written or embedded"


def test_a_regression_exits_1(command):
    """The exit status itself, with the comparison's own rule covered above."""
    first = command.tmp / "first"
    assert command("--out", first).returncode == 0
    result = json.loads((first / "results.json").read_text())
    # The same ranks, judged by a top_k of 1: C2's second record is no longer inside it.
    driver = DRIVER.replace("raise SystemExit(", (
        "real = retrieval_eval.measure\n"
        "retrieval_eval.measure = lambda *a: {**real(*a), 'top_k': 1}\n"
        "raise SystemExit("))
    done = subprocess.run(
        [sys.executable, "-c", driver, "--out", str(command.tmp / "cut"),
         "--compare", str(first / "results.json")],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "EVAL_TEST_SET": str(command.folder)})
    assert result["cases"]["C2"]["rank"] == 2
    assert done.returncode == 1 and "REGRESSION: C2 (corrected): 2 -> 2" in done.stdout


@pytest.mark.parametrize("args, extra, message", [
    ((), {}, "--out is required"),
    (("--out", ROOT / "eval-out"), {}, "outside the repository"),
    (("--out", "{new}", "--compare", "/nowhere/baseline.json"), {}, "FileNotFoundError"),
    (("--out", "{new}"), {"EVAL_TEST_DOWN": "1"}, "Ollama"),
    (("--out", "{new}"), {"EVAL_TEST_UNSTABLE": "1"}, "ranked these differently: C1"),
])
def test_everything_but_a_regression_exits_2(command, args, extra, message):
    args = [command.tmp / "new" if a == "{new}" else a for a in args]
    done = command(*args, **extra)
    assert done.returncode == 2 and message in done.stderr
    assert not (ROOT / "eval-out").exists()


def test_a_used_folder_is_refused_and_left_alone(command):
    used = command.tmp / "used"
    used.mkdir()
    (used / "keep").write_text("x")
    done = command("--out", used)
    assert done.returncode == 2 and "not empty" in done.stderr
    assert [p.name for p in used.iterdir()] == ["keep"]


def test_check_and_fact_list_need_no_model_and_write_nothing(command):
    before = sorted(command.tmp.rglob("*"))
    checked = command("--check", EVAL_TEST_DOWN="1")
    assert checked.returncode == 0, checked.stderr
    assert ("C1 direct F1: shares oven; elsewhere in its conversation: loaf"
            in checked.stdout)
    listed = command("--fact-list", EVAL_TEST_DOWN="1")
    assert "- **F1** baking time" in listed.stdout and "hot oven" not in listed.stdout
    (command.folder / "cases.toml").unlink()
    assert command("--check").returncode == 2
    assert command("--fact-list").returncode == 0
    shutil.copyfile(command.folder / "corpus.toml", command.folder / "cases.toml")
    assert sorted(command.tmp.rglob("*")) == before


# --- questions asked in the middle of a conversation (review finding 19) ----------------------

FROZEN_CURRENT = "f0ba4a4bd35a2e7435646802388bcfa887a907159df6cf73ccf65e6f2c5d3aaa"


def test_the_questions_asked_in_a_conversation_have_not_moved(shipped):
    talks, cases = ev.load_current(shipped)
    assert ev.current_fingerprint(shipped, talks, cases) == FROZEN_CURRENT
    assert [c.id for c in cases] == [f"RC{n}" for n in range(1, 8)]
    # The answer is somewhere else, or the question would not measure anything.
    assert not {t.key for t in talks} & {e.conversation for c in cases
                                         for e in shipped.facts[c.fact].evidence}


def test_an_open_conversation_that_holds_the_answer_is_refused(shipped, tmp_path):
    text = (ev.EVAL_DIR / "current.toml").read_text(encoding="utf-8")
    quote = shipped.facts["F03"].evidence[0].quotes[0]
    (tmp_path / "current.toml").write_text(
        text.replace('text = """\nU: ', f'text = """\nU: {quote}\nA: Yes.\nU: ', 1),
        encoding="utf-8")
    with pytest.raises(ev.Refused, match="holds the answer"):
        ev.load_current(shipped, tmp_path)


def test_a_question_is_asked_with_its_conversation_partly_chunked(
        shipped, tmp_path, stub_embedder):
    db.init_databases()
    chunks = ev.write_corpus(shipped)
    talks, cases = ev.load_current(shipped)
    here = ev.add_current(talks)
    for talk in talks:
        assert len(db.get_conversation_chunks(here[talk.key])) >= 2, "too short to measure"
        assert db.get_conversation(here[talk.key])["ended_at"] is None
    measured = ev.measure_current(shipped, chunks, here, cases)["cases"]
    assert set(measured) == {c.id for c in cases}
    assert all(0 <= r["own"] <= r["returned"] for r in measured.values())
