"""Lyle's research command (piece 4): ``run``, ``--dry-run``, ``show``, ``list-unindexed``.

Design of record: ``docs/RESEARCH_DESIGN.md`` R0, R1, R3, R5, R6, R9 row 4; the reviewed plan
(2026-12-21, decisions 1 to 9). **Stubs only**, through ``tests/test_research_executor.py``'s
``world`` (scripted model, SearXNG payloads, pages, a stubbed classifier) on the scratch store of
the autouse ``isolated_data_dir``. The conftest guards fail any real Ollama or network call.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

import pytest

from program.integrity import classifier
from program.memory import db
from program.ops import store_lock
from program.research import executor
from scripts import research as cli
from tests.test_research_executor import (  # noqa: F401 (fixtures)
    NOTE,
    SENTINEL_KEY,
    TOPIC,
    Model,
    Web,
    _page_text,
    _snippet,
    artifacts,
    brave_world,
    runs,
    world,
)
from tests.test_research_report import index

HEX32 = re.compile(r"research run ([0-9a-f]{32})\n")


def working_digest() -> str:
    return hashlib.sha256(db.working_path().read_bytes()).hexdigest()


def run_cli(capsys, *argv):
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- run: stored ---------------------------------------------------------------------------

def test_a_run_prints_its_id_first_then_the_stored_note_unindexed(world, capsys):  # noqa: F811
    code, out, err = run_cli(capsys, "run", TOPIC)
    assert code == 0, err
    run_id = HEX32.search(out).group(1)
    assert out.startswith(f"research run {run_id}\ntopic: {TOPIC}\n")
    assert ("bounds: searches 3, fetches 4, 15,000 characters a page, 900 s, model calls 4\n"
            "The server must stay stopped until this finishes. Nothing is indexed by this "
            "command.\n") in out
    art = artifacts()[0]
    assert runs()[0]["id"] == run_id and runs()[0]["status"] == "stored"
    assert "--- the note, as stored ---\n" in out and NOTE in out
    assert "integrity verdict: clean" in out
    assert "bounds: searches 3 of 3, fetches 3 of 4" in out and "; stopped by: none" in out
    assert f"artifact id: {art['id']}  (stored, NOT indexed)" in out
    assert f"python -m scripts.research show {run_id}" in out
    assert (f"  - Index it once you have read it:  python -m scripts.research index {art['id']}\n"
            f"    Until then it is stored and is not in memory.") in out
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0


def test_the_id_is_printed_before_the_first_model_call(world, capsys, monkeypatch):  # noqa: F811
    seen = {}
    original = world.model.__call__

    def watching(messages, **kwargs):
        seen.setdefault("out", capsys.readouterr().out)
        return original(messages, **kwargs)
    monkeypatch.setattr("program.engine.ollama.chat", watching)
    cli.main(["run", TOPIC])
    assert HEX32.search(seen["out"])


def test_a_flagged_or_unavailable_verdict_is_printed(world, capsys, monkeypatch):  # noqa: F811
    def down(prompt_text):
        raise TimeoutError("x")
    monkeypatch.setattr(classifier, "classify", down)
    code, out, _ = run_cli(capsys, "run", TOPIC)
    assert code == 0
    assert "integrity verdict: unavailable\n  The classifier could not run. This note is " \
           "UNCHECKED, not clean:" in out
    assert "gate verdict: unavailable (TimeoutError)" in out


def test_the_models_messages_are_the_executors_own(world, capsys):  # noqa: F811
    cli.main(["run", TOPIC])
    via_cli = [(p, m) for p, m, _ in world.model.calls]
    world.model.calls.clear()
    executor.run(TOPIC)
    direct = [(p, m) for p, m, _ in world.model.calls]
    # plan, select, write, then the claim check's four citations.
    assert via_cli == direct and [p for p, _ in direct] == [
        "plan", "select", "write"] + ["claim"] * 4


# --- run: stopped, failed, interrupted, store failing -----------------------------------------

@pytest.mark.parametrize("code, setup, words", [
    ("no_queries", lambda w: w.model.replies.update(plan=""),
     "The plan gave no usable search query."),
    ("nothing_selected", lambda w: w.model.replies.update(select="none of them"),
     "The model picked no listed result."),
    ("no_citations", lambda w: w.model.replies.update(write="Summary: nothing cited."),
     "The note cited no source."),
    ("model_failed", lambda w: w.model.raise_on.update(
        write=__import__("program.engine.ollama", fromlist=["x"]).OllamaError("down")),
     "A model call failed at the write step."),
    ("output_truncated", lambda w: w.model.done_reason.update(select="length"),
     "A model reply hit the length cap at the select step."),
])
def test_a_stopped_run_prints_one_plain_line_and_stores_nothing(world, capsys,  # noqa: F811
                                                                code, setup, words):
    setup(world)
    status, out, err = run_cli(capsys, "run", TOPIC)
    run_id = HEX32.search(out).group(1)
    assert status == 1
    assert err.endswith(f"nothing stored: run {run_id} stopped: {code}. {words}\n")
    assert not artifacts() and runs()[0]["status"] == "stopped"
    assert "--- the note" not in out


def test_ollama_down_is_a_stopped_row_and_no_web_call(world, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr("program.engine.ollama.is_available", lambda: False)
    status, _, err = run_cli(capsys, "run", TOPIC)
    assert status == 1
    assert "stopped: ollama_unavailable. The model server did not answer; no web call was made." \
        in err
    assert world.web.searched == [] and world.web.fetched == []
    assert runs()[0]["stop_reason"] == "ollama_unavailable"


def test_every_stop_code_has_its_plain_line():
    from program.memory import research_runs
    assert set(cli.STOP_WORDS) == set(research_runs.STOP_REASONS)


def test_an_interrupt_is_recorded_as_failed_and_exits_130(world, capsys):  # noqa: F811
    def interrupt():
        raise KeyboardInterrupt
    world.model.on_write = interrupt
    status, out, err = run_cli(capsys, "run", TOPIC)
    run_id = HEX32.search(out).group(1)
    assert status == 130
    assert f"interrupted: run {run_id} is recorded as failed (KeyboardInterrupt). Nothing was " \
           f"stored." in err
    row = runs()[0]
    assert (row["status"], row["stop_reason"]) == ("failed", "unexpected")
    assert json.loads(row["record"])["error_type"] == "KeyboardInterrupt"
    assert not artifacts()


def test_an_unexpected_error_prints_its_type_only(world, capsys):  # noqa: F811
    def boom():
        raise RuntimeError("PAGE-TEXT-NEVER-PRINTED")
    world.model.on_write = boom
    status, _, err = run_cli(capsys, "run", TOPIC)
    assert status == 1
    assert "stopped: unexpected. An unexpected error: RuntimeError." in err
    assert "PAGE-TEXT-NEVER-PRINTED" not in err
    assert runs()[0]["status"] == "failed"


def test_a_store_failure_prints_the_note_and_leaves_the_row_written(world, capsys,  # noqa: F811
                                                                  monkeypatch):
    def full(result):
        raise OSError("disk full")
    monkeypatch.setattr(executor, "store", full)
    status, out, err = run_cli(capsys, "run", TOPIC)
    assert status == 1
    assert "was written but storing it failed: OSError: disk full" in err
    assert NOTE in out
    assert runs()[0]["status"] == "written" and not artifacts()


# --- run: refusals -------------------------------------------------------------------------

def test_a_server_holding_the_store_is_refused_before_anything(world, capsys):  # noqa: F811
    before = working_digest()
    with store_lock.hold_for_server():
        status, out, err = run_cli(capsys, "run", TOPIC)
    assert status == 1 and out == ""
    assert "refusing to run research: another process is using this store" in err
    assert "pid " in err and cli.SERVER_LINE in err
    assert world.model.calls == [] and world.web.searched == [] and runs() == []
    assert working_digest() == before


def test_a_bad_topic_is_refused_before_the_lock(world, capsys):  # noqa: F811
    with store_lock.hold_for_server():
        status, _, err = run_cli(capsys, "run", "two\nlines")
    assert status == 2 and "refused: a topic is one line" in err
    assert run_cli(capsys, "run", "x" * 301)[0] == 2
    assert runs() == [] and world.model.calls == []


def test_a_missing_store_is_refused_and_nothing_is_created(isolated_data_dir, capsys):
    data_dir = db.working_path().parent
    existed = data_dir.exists()
    status, _, err = run_cli(capsys, "run", TOPIC)
    assert status == 2 and "this command never creates one" in err
    assert not db.working_path().exists()
    assert data_dir.exists() == existed
    assert run_cli(capsys, "run", TOPIC, "--dry-run")[0] == 2


def test_a_store_that_would_migrate_is_refused(world, capsys):  # noqa: F811
    with db.transaction() as conn:
        conn.execute("DELETE FROM schema_version WHERE version = "
                     "(SELECT MAX(version) FROM schema_version)")
    status, _, err = run_cli(capsys, "run", TOPIC)
    assert status == 2 and err.startswith("refused: ")
    assert world.model.calls == []


def test_progress_lines_reach_stderr_without_page_text(world, capsys):  # noqa: F811
    _, _, err = run_cli(capsys, "run", TOPIC)
    assert "  ... research run " in err and "pages fetched with text" in err
    for i in (1, 2, 3):
        assert _page_text(i) not in err and _snippet(i) not in err
    assert not logging.getLogger(executor.__name__).handlers


def test_the_key_and_page_text_reach_no_output(world, brave_world, capsys, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    status, out, err = run_cli(capsys, "run", TOPIC)
    assert status == 0 and len(brave_world.brave_calls) == 3
    logs = "\n".join(r.getMessage() for r in caplog.records)
    for text in (out, err, logs):
        assert SENTINEL_KEY not in text
    for i in (1, 2, 3):
        assert _page_text(i) not in out + err and "SNIPPET-" not in out + err


# --- --dry-run ------------------------------------------------------------------------------

def test_a_dry_run_makes_the_plan_call_only_and_writes_nothing(world, capsys):  # noqa: F811
    before = working_digest()
    status, out, _ = run_cli(capsys, "run", TOPIC, "--dry-run")
    assert status == 0
    assert [p for p, _, _ in world.model.calls] == ["plan"]
    (_, messages, _), = world.model.calls
    assert TOPIC in messages[1]["content"] and "SNIPPET" not in json.dumps(messages)
    assert world.web.searched == [] and world.web.fetched == []
    assert runs() == [] and working_digest() == before
    assert out == (
        "dry run: one model call (the plan); no web call, nothing written\n"
        f"topic: {TOPIC}\n"
        "bounds: searches 3, fetches 4, 15,000 characters a page, 900 s, model calls 4\n"
        "search: SearXNG first; fallback none (the setting only; no key is read)\n"
        "the plan gave 3 usable queries; a run would search 3:\n"
        "  1. espresso grind size\n  2. espresso extraction time\n  3. grind channeling\n")


def test_a_dry_run_says_when_the_plan_gives_more_than_a_run_searches(world, capsys):  # noqa: F811
    world.model.replies["plan"] = "a\nb\nc\nd\ne"
    _, out, _ = run_cli(capsys, "run", TOPIC, "--dry-run")
    assert "the plan gave 5 usable queries; a run would search 3:" in out


def test_a_dry_run_is_refused_while_a_server_holds_the_store(world, capsys):  # noqa: F811
    with store_lock.hold_for_server():
        status, _, err = run_cli(capsys, "run", TOPIC, "--dry-run")
    assert status == 1 and cli.SERVER_LINE in err and world.model.calls == []


def test_a_dry_run_stop_is_printed(world, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr("program.engine.ollama.is_available", lambda: False)
    status, _, err = run_cli(capsys, "run", TOPIC, "--dry-run")
    assert status == 1 and "dry run stopped: ollama_unavailable." in err
    world.model.done_reason["plan"] = "length"
    monkeypatch.setattr("program.engine.ollama.is_available", lambda: True)
    status, _, err = run_cli(capsys, "run", TOPIC, "--dry-run")
    assert "dry run stopped: output_truncated. A model reply hit the length cap at the plan " \
           "step." in err


# --- show and list-unindexed: read-only ------------------------------------------------------

def _stored_run(capsys):
    cli.main(["run", TOPIC])
    capsys.readouterr()
    return runs()[0]["id"], artifacts()[0]


def test_show_by_run_id_and_by_artifact_id(world, capsys):  # noqa: F811
    run_id, art = _stored_run(capsys)
    before = working_digest()
    for ident in (run_id, art["id"]):
        status, out, _ = run_cli(capsys, "show", ident)
        assert status == 0
        assert out.startswith(f"run {run_id}\ntopic: {TOPIC}\n   origin: operator")
        assert "--- the note, as stored ---" in out and NOTE in out
        assert "integrity verdict: clean" in out
        assert f"artifact id: {art['id']}  (stored, NOT indexed)" in out
    assert working_digest() == before


def test_show_says_indexed_once_the_note_has_chunks(world, capsys):  # noqa: F811
    run_id, art = _stored_run(capsys)
    index(art["id"])
    _, out, _ = run_cli(capsys, "show", run_id)
    assert f"artifact id: {art['id']}  (indexed)" in out and "NOT indexed" not in out


def test_show_runs_beside_a_server(world, capsys):  # noqa: F811
    run_id, _ = _stored_run(capsys)
    store_lock.release_for_process()   # the run's process has exited
    with store_lock.hold_for_server():
        assert run_cli(capsys, "show", run_id)[0] == 0
        assert run_cli(capsys, "list-unindexed")[0] == 0


def test_show_a_stopped_run_and_an_unknown_id(world, capsys):  # noqa: F811
    world.model.replies["plan"] = ""
    cli.main(["run", TOPIC])
    capsys.readouterr()
    status, out, _ = run_cli(capsys, "show", runs()[0]["id"])
    assert status == 0 and "status stopped" in out and "--- the note" not in out
    status, _, err = run_cli(capsys, "show", "f" * 32)
    assert status == 1 and "no research run or note with id" in err


def test_show_says_when_the_file_does_not_match_its_record(world, capsys):  # noqa: F811
    run_id, art = _stored_run(capsys)
    _, out, _ = run_cli(capsys, "show", run_id)
    path = out.split("stored at: ")[1].splitlines()[0]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("tampered\n")
    _, out, _ = run_cli(capsys, "show", run_id)
    assert "this file DOES NOT MATCH the record (its sha256 differs)" in out
    assert "--- the note, as stored ---" not in out


def test_list_unindexed_lists_held_notes_only(world, capsys):  # noqa: F811
    status, out, _ = run_cli(capsys, "list-unindexed")
    assert status == 0 and out == "No unindexed research notes.\n"
    run_id, art = _stored_run(capsys)
    _, out, _ = run_cli(capsys, "list-unindexed")
    assert out.startswith("Research notes with no chunks. 'Not yet read' and 'read and "
                          "declined' look the same here.\n")
    assert f"  {art['id']}  run {run_id}  night of " in out and "verdict clean" in out
    assert TOPIC[:60] in out
    index(art["id"])   # a chunk for the note, as piece 5's index will write
    _, out, _ = run_cli(capsys, "list-unindexed")
    assert out == "No unindexed research notes.\n"


def test_read_only_commands_refuse_a_missing_store(isolated_data_dir, capsys):
    for argv in (("show", "f" * 32), ("list-unindexed",)):
        status, _, err = run_cli(capsys, *argv)
        assert status == 2 and "never creates one" in err
    assert not db.working_path().exists()


# --- run_id and plan_only in the executor ---------------------------------------------------

def test_a_given_run_id_is_used_and_a_bad_one_refused_before_any_row(world):  # noqa: F811
    result = executor.run(TOPIC, run_id="a" * 32)
    assert result.run_id == "a" * 32 and runs()[0]["id"] == "a" * 32
    for bad in ("A" * 32, "a" * 31, "g" * 32, 5):
        with pytest.raises(ValueError, match="32 lowercase hex"):
            executor.run(TOPIC, run_id=bad)
    assert len(runs()) == 1


def test_plan_only_writes_no_row_and_refuses_a_bad_topic(world):  # noqa: F811
    plan = executor.plan_only(TOPIC)
    assert plan.queries == ("espresso grind size", "espresso extraction time",
                            "grind channeling")
    assert (plan.usable, plan.stop_reason) == (3, None)
    assert runs() == []
    with pytest.raises(ValueError):
        executor.plan_only("")
