"""The claim check (R18, decision #65): what is sent, what is recorded, and what Lyle is shown.

**Warning only**, so half of this file pins what a flag must not do. Stubs only, through
``tests/test_research_executor.py``'s ``world``; every note here is invented. No network, no model.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

import pytest

from program import config
from program.engine import ollama
from program.memory import db, retrieval
from program.research import claims, executor, report, texts
from program.research.executor import Bounds
from program.tools import memory_search
from scripts import research as cli
from tests.test_research_executor import (  # noqa: F401 (fixtures)
    NOTE,
    TOPIC,
    Model,
    Web,
    _page_text,
    artifacts,
    runs,
    world,
)
from tests.test_research_index import embed, night_of, run_cli

#: Frozen for the measurement of 2026-12-23: sha256 of S16, a NUL, S17.
MEASURED = "abaae2d69463e2cbcd5a40ebfd63f99b13589d78781baeee6e72a6f22ac3e367"
BANNED = re.compile(r"\b(clean|passed|OK)\b", re.IGNORECASE)


def answers(world, by_source):  # noqa: F811
    """The checker's answer by source number; an exception is raised, anything else SUPPORTED."""
    def chat(messages, **kwargs):
        if Model.purpose(messages) != "claim":
            return world.model(messages, **kwargs)
        world.model.calls.append(("claim", messages, kwargs))
        number = int(re.match(r"\[Source S(\d+):", messages[1]["content"])[1])
        answer = by_source.get(number, "SUPPORTED")
        if callable(answer):
            answer = answer()
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, dict) else reply(answer)
    return chat


def reply(content, counted=100):
    return {"message": {"content": content}, "done_reason": "stop", "prompt_eval_count": counted}


@pytest.fixture
def check_world(world, monkeypatch):  # noqa: F811
    """``world`` with the checker's answers set by source: ``check_world({2: "PARTLY"})``."""
    def set_answers(by_source):
        monkeypatch.setattr(ollama, "chat", answers(world, by_source))
        return world
    return set_answers


def results(record):
    return [(c["source"], c["result"], c["reason"]) for c in record["claim_check"]["citations"]]


def sent(world):  # noqa: F811
    return [messages[1]["content"] for _, messages, _ in world.model.of("claim")]


def split(text):
    return [(s.text, s.sources, s.describes_sources) for s in claims.split(text)]


# --- The texts and the settings are the measured ones ----------------------------------------

def test_the_two_texts_are_the_measured_ones_to_the_byte():
    joined = texts.S16_CLAIM_SYSTEM + "\0" + texts.S17_CLAIM
    assert hashlib.sha256(joined.encode()).hexdigest() == MEASURED


def test_each_call_is_the_measured_one(world):  # noqa: F811
    executor.run(TOPIC)
    _, write, _ = world.model.of("write")[0]
    calls = world.model.of("claim")
    assert len(calls) == 4
    for _, messages, kwargs in calls:
        assert messages[0] == {"role": "system", "content": texts.S16_CLAIM_SYSTEM}
        assert len(messages) == 2 and "tools" not in kwargs
        assert kwargs["model"] == "gemma4:26b" and kwargs["timeout"] == 120
        assert kwargs["options"] == {"think": False, "temperature": 0, "num_ctx": 32768,
                                     "num_predict": 2000}
        page, _, tail = messages[1]["content"].rpartition("\n\n")
        assert tail.startswith("Sentence from the note:\n")
        assert page in write[1]["content"]      # the page exactly as the writer saw it
    assert sent(world)[0].endswith(
        "[End of source S1]\n\nSentence from the note:\n"
        "Summary: the sources agree that finer grinds extract faster.")


def test_calls_are_grouped_by_page_in_the_notes_order(world):  # noqa: F811
    world.model.replies["write"] = "Summary: a [S2].\nB one [S1].\nC two [S2].\nD three [S1]."
    executor.run(TOPIC)
    assert [(text[8:10], text.rpartition("\n")[2]) for text in sent(world)] == [
        ("S1", "B one."), ("S1", "D three."), ("S2", "Summary: a."), ("S2", "C two.")]


def test_a_sentence_with_braces_is_sent_as_written(world):  # noqa: F811
    world.model.replies["write"] = "Summary: use {sentence} and {0} [S1]."
    assert executor.run(TOPIC).status == "written"
    assert sent(world)[0].endswith("\nSummary: use {sentence} and {0}.")


def test_the_calls_yield_to_a_waiting_chat(world, monkeypatch):  # noqa: F811
    seen = []
    chat = world.model.__call__

    def watching(messages, **kwargs):
        seen.append(ollama._background.get())
        return chat(messages, **kwargs)
    monkeypatch.setattr(ollama, "chat", watching)
    executor.run(TOPIC)
    assert seen == [True] * 7


# --- Splitting --------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("One thing [S1]. Another thing [S2].",
     [("One thing.", (1,), False), ("Another thing.", (2,), False)]),
    ("Both agree [S1, S2].", [("Both agree.", (1, 2), False)]),
    ("Fast [S1], and cheap [S2].", [("Fast, and cheap.", (1, 2), False)]),
    ("Twice [S1], twice [S1].", [("Twice, twice.", (1,), False)]),
    ("It is faster. [S1] It is cheaper. [S2]",      # a marker after the stop goes with it
     [("It is faster.", (1,), False), ("It is cheaper.", (2,), False)]),
    ("It is faster. [S1] [S2]", [("It is faster.", (1, 2), False)]),
    ("It is faster. [S1], says one.", [("It is faster., says one.", (1,), False)]),
    ("In depth. [S1] provides a table.",            # unless a lowercase word follows
     [("In depth.", (), False), ("[S1] provides a table.", (1,), True)]),
    ("Fixed it [S1]. macOS was fine [S2].",         # a stop after a marker always ends one
     [("Fixed it.", (1,), False), ("macOS was fine.", (2,), False)]),
    ("See e.g. Rev. 3 vs. J. Smith [S1]. Next.",
     [("See e.g. Rev. 3 vs. J. Smith.", (1,), False), ("Next.", (), False)]),
    ("Version 3.5 costs 2.0 [S1].", [("Version 3.5 costs 2.0.", (1,), False)]),
    ("Source [S1] provides a table.", [("Source [S1] provides a table.", (1,), True)]),
    # A word right after a marker: the marker stays, and the sentence is sent.
    ("NREL [S2] observed icing [S2].", [("NREL [S2] observed icing.", (2,), False)]),
    ("[S1] states that it is safe.", [("[S1] states that it is safe.", (1,), False)]),
    ("Both [S1] and [S2] name the cause.",
     [("Both [S1] and [S2] name the cause.", (1, 2), False)]),
    ("Fast [S1] and cheap [S2].", [("Fast [S1] and cheap.", (1, 2), False)]),
    # Only describing its source: held back, unless it goes on to say something.
    ("[S2] and [S4] focus on policy.", [("[S2] and [S4] focus on policy.", (2, 4), True)]),
    ("Source [S1] focuses on cost [S1].", [("Source [S1] focuses on cost.", (1,), True)]),
    ("NREL [S2] discusses icing.", [("NREL [S2] discusses icing.", (2,), True)]),
    ("Source [S1] focuses on cost, noting that it fell.",
     [("Source [S1] focuses on cost, noting that it fell.", (1,), False)]),
    ("NREL [S2] provides proof of a 50% gain.",
     [("NREL [S2] provides proof of a 50% gain.", (2,), False)]),
    # Known wrong (R18): a claim held back, and a description sent.
    ("The canal [S1] provides water.", [("The canal [S1] provides water.", (1,), True)]),
    ("[S1] also discusses cost.", [("[S1] also discusses cost.", (1,), False)]),
    ("[S1]", [("", (1,), True)]),                    # no words of its own: never sent
    ("## A heading\n\nText [S1].", [("Text.", (1,), False)]),
    ("## A heading [S2]\n\nText [S1].",              # a cited heading is not lost
     [("A heading", (2,), False), ("Text.", (1,), False)]),
    ("- **Cost:** It is `cheap` [S1]. It *lasts* [S2].",
     [("Cost: It is cheap.", (1,), False), ("Cost: It lasts.", (2,), False)]),
    ("1. First [S1].\n2) Second [S2].", [("First.", (1,), False), ("Second.", (2,), False)]),
    ("**Cost:** Cheap [S1]. Lasts [S2].",            # the lead-in repeats in a bullet only
     [("Cost: Cheap.", (1,), False), ("Lasts.", (2,), False)]),
])
def test_the_splitting_rules(text, expected):
    assert split(text) == expected


AWKWARD = """Summary: grinders differ. Nothing is cited here!

## Findings [S9]

* **Heat:** Burrs warm the beans [S1, S2]. Blades do too [S3]! "Quoted." [S2] Then more.
  - nested, with trailing spaces [S1]   \n
| a table | [S2] |
Source [S3] says so [S1]. In depth. [S2] provides it.
[S4]
Last line with no stop [S1]"""


def test_every_citation_is_accounted_for_and_every_position_holds_its_sentence():
    found = claims.split(AWKWARD)
    marked = [int(n) for group in claims.CITATION.findall(AWKWARD)
              for n in re.findall(r"\d+", group)]
    # No sentence here repeats a source, so each marker is exactly one citation.
    assert sorted(n for s in found for n in s.sources) == sorted(marked)
    ends = [0]
    for s in found:
        cut = AWKWARD[s.start:s.end]
        assert cut == cut.strip() and s.start >= ends[-1]
        assert all(re.search(rf"\bS{n}\b", cut) for n in s.sources)
        ends.append(s.end)


# --- Reading the answer ----------------------------------------------------------------------

@pytest.mark.parametrize("answer, label", [
    ("SUPPORTED\n\"x\"", "SUPPORTED"), ("\n\n**PARTLY**: some\n\"x\"", "PARTLY"),
    ("NOT FOUND\nNONE", "NOT FOUND"), ("\"CONTRADICTED\"", "CONTRADICTED"),
    ("SUPPORTED: the page says this", "SUPPORTED"),
    ("", None), ("  \n ", None), ("The page says SUPPORTED", None), ("supported", None),
    ("UNSUPPORTED", None), ("NOT SUPPORTED", None), ("I think so\nSUPPORTED", None),
])
def test_only_the_first_lines_label_is_read(answer, label):
    assert claims.read_label(answer) == label


# --- An unchecked sentence never looks checked -------------------------------------------------

def test_results_are_recorded_by_position_and_never_as_text(check_world, caplog):
    caplog.set_level(logging.DEBUG)
    check_world({2: 'PARTLY\n"THE-QUOTE"', 3: "NOT FOUND\nNONE"})
    result = executor.run(TOPIC)
    entry = result.record["claim_check"]
    assert results(result.record) == [
        (1, "SUPPORTED", None), (2, "PARTLY", None), (1, "SUPPORTED", None),
        (3, "NOT FOUND", None)]
    assert (entry["uncited"], entry["model_calls"], entry["error_type"]) == (0, 4, None)
    assert (entry["model"], entry["revision"]) == (claims.MODEL, claims.REVISION)
    first, second = entry["citations"][0], entry["citations"][1]
    assert NOTE[first["start"]:first["end"]] == NOTE.split("\n\n")[0]
    assert NOTE[second["start"]:second["end"]] == NOTE.split("\n\n")[1]
    executor.store(result)
    kept = runs()[0]["record"] + artifacts()[0]["extraction_note"]
    logs = "\n".join(r.getMessage() for r in caplog.records)
    for text in ("THE-QUOTE", "finer grinds", "channeling matters", _page_text(1)):
        assert text not in kept and text not in logs
    assert "claim check: 4 of 4 citations checked, 2 flagged" in logs
    # The run's own four calls are counted as before.
    assert result.record["bounds"]["used"]["model_calls"] == 4
    assert result.record["bounds"]["values"]["claim_check_seconds"] == 300


@pytest.mark.parametrize("answer, reason", [
    (reply(""), "unreadable"), (reply("I cannot tell."), "unreadable"),
    ({"message": None, "prompt_eval_count": 100}, "unreadable"),
    (reply("SUPPORTED", counted=31_130), "prompt_size"),      # 95% of the window
    (reply("SUPPORTED", counted=16_387), "prompt_size"),      # Ollama's cut-off value
    (reply("SUPPORTED", counted=None), "prompt_size"),        # it did not say
])
def test_one_bad_answer_leaves_that_citation_unchecked_and_goes_on(check_world, answer, reason):
    world_ = check_world({1: answer})
    record = executor.run(TOPIC).record
    assert results(record) == [(1, None, reason), (2, "SUPPORTED", None), (1, None, reason),
                               (3, "SUPPORTED", None)]
    assert len(world_.model.of("claim")) == 4       # no retry


def test_a_count_just_under_the_limit_is_read(check_world):
    check_world({1: reply("SUPPORTED", counted=31_129)})
    assert results(executor.run(TOPIC).record)[0] == (1, "SUPPORTED", None)


@pytest.mark.parametrize("failure, reason, error_type", [
    (ollama.OllamaUnreachable("down"), "call_failed", None),
    (ollama.OllamaTimeout("slow"), "call_failed", None),
    (KeyError("a bug"), "error", "KeyError"),
    (KeyboardInterrupt(), "interrupted", "KeyboardInterrupt"),
])
def test_a_failure_stops_the_check_and_the_note_is_kept(check_world, caplog, failure, reason,
                                                       error_type):
    caplog.set_level(logging.INFO)
    world_ = check_world({2: failure})
    result = executor.run(TOPIC)
    assert results(result.record) == [(1, "SUPPORTED", None), (2, None, reason),
                                      (1, "SUPPORTED", None), (3, None, reason)]
    assert result.record["claim_check"]["error_type"] == error_type
    assert len(world_.model.of("claim")) == 3       # S1 twice, S2 once, S3 never
    assert (result.status, result.note_body) == ("written", NOTE)
    assert result.verdict is not None and result.record["check"]["status"] == "clean"
    assert NOTE in executor.store(result).absolute_path.read_text()
    assert runs()[0]["status"] == "stored" and "a bug" not in runs()[0]["record"]
    assert ("claim check interrupted; the note is kept" in caplog.text) == (
        reason == "interrupted")


def test_an_interrupt_at_any_other_step_still_records_a_failed_run(world):  # noqa: F811
    def interrupt():
        raise KeyboardInterrupt
    world.model.on_write = interrupt
    with pytest.raises(KeyboardInterrupt):
        executor.run(TOPIC)
    assert runs()[0]["status"] == "failed" and not artifacts()


def test_the_check_has_its_own_clock(world, monkeypatch):  # noqa: F811
    now = {"t": 0.0}
    timeouts = []
    chat = world.model.__call__

    def slow(messages, **kwargs):
        if Model.purpose(messages) == "claim":
            timeouts.append(kwargs["timeout"])
            now["t"] += 100
        return chat(messages, **kwargs)
    monkeypatch.setattr(ollama, "chat", slow)
    world.model.on_write = lambda: now.update(t=10_000)     # the run's 900 s are long gone
    record = executor.run(TOPIC, clock=lambda: now["t"]).record
    assert timeouts == [120, 120, 100]
    assert results(record) == [(1, "SUPPORTED", None), (2, "SUPPORTED", None),
                               (1, "SUPPORTED", None), (3, None, "out_of_time")]
    assert record["claim_check"]["seconds"] == 300


def test_a_timeout_cut_short_by_the_time_limit_says_so(check_world):
    check_world({1: ollama.OllamaTimeout("slow")})
    record = executor.run(TOPIC, Bounds(claim_check_seconds=60)).record
    assert {reason for _, _, reason in results(record)} == {"out_of_time"}
    with pytest.raises(ValueError):
        Bounds(claim_check_seconds=0)


def test_another_chat_model_is_never_asked(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "chat_model", lambda: "another:7b")
    record = executor.run(TOPIC).record
    assert {(result, reason) for _, result, reason in results(record)} == {(None, "other_model")}
    assert world.model.of("claim") == []


def test_what_cannot_be_sent_is_recorded_with_its_reason(world):  # noqa: F811
    world.model.replies["write"] = (
        "Summary: x [S1].\nSource [S2] discusses them.\nY [S7].\nNo source.")
    record = executor.run(TOPIC).record
    assert results(record) == [(1, "SUPPORTED", None), (2, None, "describes_sources"),
                               (7, None, "no_such_page")]
    assert record["claim_check"]["uncited"] == 1 and len(sent(world)) == 1


def test_a_note_that_cannot_be_split_is_kept_and_reads_as_no_check(world, monkeypatch,  # noqa: F811
                                                                 capsys):
    def broken(body):
        raise RuntimeError("SPLIT-TEXT")
    monkeypatch.setattr(claims, "split", broken)
    code, out, err = run_cli(capsys, "run", TOPIC)
    assert code == 0 and NOTE in out and "SPLIT-TEXT" not in out + err + runs()[0]["record"]
    assert report.CLAIMS_NOT_CHECKED in out and report.CLAIMS_NO_RECORD in out


def test_a_stopped_run_has_no_check(world):  # noqa: F811
    world.model.replies["write"] = "Summary: nothing cited."
    assert executor.run(TOPIC).record["claim_check"] is None
    assert world.model.of("claim") == []


def test_only_this_steps_size_warning_is_dropped(world, monkeypatch, caplog):  # noqa: F811
    """Through the client's own size check: a count far below its estimate, as page text gives."""
    chat = world.model.__call__

    def checked(messages, **kwargs):
        data = chat(messages, **kwargs)
        if Model.purpose(messages) == "claim":
            ollama.logger.warning("another warning")
        ollama._check_prompt_size("m", {"num_ctx": 32768}, messages, None, data)
        return data
    monkeypatch.setattr(ollama, "chat", checked)
    executor.run(TOPIC)
    warned = [r.getMessage() for r in caplog.records if r.name == ollama.logger.name]
    cut = [m for m in warned if m.startswith("chat prompt may have been cut")]
    assert len(cut) == 2        # select and write still warn (the plan prompt is too short to)
    assert warned.count("another warning") == 4 and not ollama.logger.filters


# --- What Lyle is shown ----------------------------------------------------------------------

CAVEAT = ("This check is an aid to reading and is often wrong. In its test it missed 6 of 28 real "
          "problems and wrongly flagged 4 of 61 good sentences; the limit set for it was 9. It "
          "compares the note with the page, not with the facts. Nothing acts on it.")
SENTENCE_1, SENTENCE_2 = NOTE.split("\n\n")
FLAGGED_BLOCK = f"""\
Check these sentences: 1 of the 3 citations checked were not marked SUPPORTED.
  - "{SENTENCE_2}"
      [S2] PARTLY; [S1] SUPPORTED; [S3] not checked
PARTLY: the page says some of it, or only under a condition the sentence leaves out. NOT FOUND: \
the page does not say it. CONTRADICTED: the page says otherwise.
Citations checked: 3 of 4. Sentences that cite no source, never checked: 0. The Summary usually \
cites none.
Cited but NOT CHECKED:
  - "{SENTENCE_2}"
      [S3]: the model's answer could not be read
{CAVEAT}
"""


def indented(block):
    return "".join(f"   {line}\n" for line in block.splitlines())


def stored(check_world, by_source):
    check_world(by_source)
    return executor.store(executor.run(TOPIC)).artifact_id


def test_the_block_is_the_approved_text_in_every_command(check_world, capsys, monkeypatch):
    monkeypatch.setattr("program.artifacts.indexing.ollama.embed", embed)
    check_world({2: "PARTLY", 3: "?"})
    _, out, err = run_cli(capsys, "run", TOPIC)
    assert f"integrity verdict: clean\n{FLAGGED_BLOCK}bounds: " in out
    assert re.search(r"  \.\.\. research run [0-9a-f]{8}: claim check: 3 of 4 citations checked, "
                     r"1 flagged\n", err)
    note = artifacts()[0]["id"]
    assert indented(FLAGGED_BLOCK) in run_cli(capsys, "show", note)[1]
    assert indented(FLAGGED_BLOCK) in run_cli(capsys, "report", night_of(note))[1]
    _, out, _ = run_cli(capsys, "index", note)
    assert out.startswith(
        f"note {note}\nintegrity verdict: clean\n{FLAGGED_BLOCK}The note goes into memory as "
        f"written. Nothing there will show which sentences were flagged.\nindexed {note}: ")


def test_nothing_flagged_does_not_read_as_right(check_world, capsys, monkeypatch):
    monkeypatch.setattr("program.artifacts.indexing.ollama.embed", embed)
    note = stored(check_world, {})
    _, out, _ = run_cli(capsys, "index", note)
    assert out.startswith(
        f"note {note}\nintegrity verdict: clean\n"
        "Check these sentences: none flagged among the 4 citations checked. That does not make "
        "them right.\nCitations checked: 4 of 4. Sentences that cite no source, never checked: "
        f"0. The Summary usually cites none.\n{CAVEAT}\nindexed {note}: ")   # and no L9


def test_nothing_checked_says_so(check_world, capsys):
    note = stored(check_world, {1: ollama.OllamaError("down")})
    out = run_cli(capsys, "show", note)[1]
    assert ("   Check these sentences: NOT CHECKED. No sentence in this note was compared with "
            "its page.\n   Citations checked: 0 of 4.") in out
    assert out.count("the model call failed") == 4 and "none flagged" not in out
    assert "were not marked" not in out


def test_an_older_note_reads_as_not_checked(world, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(executor, "_check_claims", lambda state, body, shown:
                        state.record.pop("claim_check"))
    executor.store(executor.run(TOPIC))
    note = artifacts()[0]["id"]
    block = (f"{report.CLAIMS_NOT_CHECKED}\nThis note has no claim check on record.\n{CAVEAT}\n")
    assert indented(block) in run_cli(capsys, "show", note)[1]
    monkeypatch.setattr("builtins.input", lambda: "no")
    listing = run_cli(capsys, "index", "--night", night_of(note))[1]
    assert f"  {TOPIC[:60]}  This note has no claim check on record.\n" in listing


def test_a_night_adds_the_counts_to_each_line(check_world, capsys, monkeypatch):
    note = stored(check_world, {2: "NOT FOUND", 3: "?"})
    monkeypatch.setattr("builtins.input", lambda: "no")
    _, out, _ = run_cli(capsys, "index", "--night", night_of(note))
    assert f"  {note}  verdict clean  {TOPIC[:60]}  flagged 1, not checked 1\n" in out


def test_the_block_never_uses_a_word_that_sounds_like_a_pass(world):  # noqa: F811
    printed = [v for k, v in vars(report).items() if k.startswith("CLAIMS_")]
    printed += [*report.NOT_CHECKED_WORDS.values(), cli.NIGHT_CLAIMS]
    assert len(printed) == 20 and not [text for text in printed if BANNED.search(text)]


def test_every_reason_has_its_line_and_the_labels_agree():
    assert set(report.NOT_CHECKED_WORDS) == set(claims.REASONS)
    assert report.CLAIM_LABELS == claims.LABELS


def _run_with(citations, text):
    record = {"claim_check": {"citations": citations, "uncited": 0}}
    return report.Run({}, record, {"extracted_text": text}, 0, 0)


@pytest.mark.parametrize("start, end", [(0, 8), (900, 950), (5, 5)])
def test_a_position_that_no_longer_fits_is_not_shown_as_the_sentence(start, end):
    run = _run_with([{"start": start, "end": end, "source": 1, "result": "PARTLY",
                      "reason": None}], "header\n\nSome words here [S1].")
    assert "  - (this sentence could not be located in the stored note)" in \
        report.claim_check_lines(run)


def test_a_run_with_no_stored_note_has_no_block():
    assert report.claim_check_lines(report.Run({}, None, None, 0, 0)) == []


def test_an_unknown_result_reads_as_not_checked():
    run = _run_with([{"start": 0, "end": 11, "source": 1, "result": "FINE", "reason": None}],
                    "header\n\nWords [S1].")
    lines = report.claim_check_lines(run)
    assert lines[0] == report.CLAIMS_NOT_CHECKED
    assert "      [S1]: the check stopped on an error" in lines


def test_source_ten_is_not_taken_for_source_one():
    run = _run_with([{"start": 0, "end": 12, "source": 1, "result": "PARTLY", "reason": None}],
                    "header\n\nWords [S10].")
    assert report.CLAIMS_NOT_LOCATED in "\n".join(report.claim_check_lines(run))


def test_the_checks_seconds_are_in_the_reports_model_seconds(world, capsys,  # noqa: F811
                                                           monkeypatch):
    monkeypatch.setattr(claims, "check", lambda *a, **k: {
        "citations": [], "uncited": 0, "seconds": 41.0})
    executor.store(executor.run(TOPIC))
    out = run_cli(capsys, "report", night_of(artifacts()[0]["id"]))[1]
    assert "  model seconds 41\n" in out


# --- Nothing acts on a flag, and none of it reaches the entity ----------------------------------

def test_a_flag_changes_no_note_verdict_or_other_call(check_world):
    kept = []
    for by_source in ({}, {1: "CONTRADICTED", 2: "CONTRADICTED", 3: "CONTRADICTED"}):
        world_ = check_world(by_source)
        world_.model.calls.clear()
        result = executor.run(TOPIC)
        text = executor.store(result).absolute_path.read_text()
        others = [(p, m) for p, m, _ in world_.model.calls if p != "claim"]
        kept.append((text, result.verdict.to_json(), result.record["check"]["status"],
                     result.record["sources_used"], others))
    assert kept[0] == kept[1]


def test_flagged_notes_are_indexed_in_order_and_unmarked(check_world, capsys, monkeypatch):
    monkeypatch.setattr("program.artifacts.indexing.ollama.embed", embed)
    monkeypatch.setattr(retrieval.ollama, "embed", embed)
    flagged = stored(check_world, {1: "CONTRADICTED", 2: "CONTRADICTED", 3: "CONTRADICTED"})
    good = stored(check_world, {})
    night = night_of(flagged)
    monkeypatch.setattr("builtins.input", lambda: night)
    code, out, _ = run_cli(capsys, "index", "--night", night)
    assert code == 0 and out.index(f"indexed {flagged}: ") < out.index(f"indexed {good}: ")
    with db.connection() as conn:
        texts_ = {r["artifact_id"]: r["text"] for r in conn.execute(
            "SELECT artifact_id, text FROM chunks")}
    assert texts_[flagged] == texts_[good]
    seen = memory_search.search_memory("espresso grind extract")
    assert "finer grinds extract faster" in seen
    for word in ("CONTRADICTED", "claim_check", "Check these sentences", "SUPPORTED"):
        assert word not in seen and word not in texts_[flagged]


def test_the_record_never_reaches_the_note_file(check_world):
    check_world({2: "PARTLY"})
    text = executor.store(executor.run(TOPIC)).absolute_path.read_text()
    assert "PARTLY" not in text and "claim" not in text
    assert "claim_check" in json.loads(artifacts()[0]["extraction_note"])
