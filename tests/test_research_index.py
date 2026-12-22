"""``scripts.research index``: a note Lyle has read, into memory (research piece 5).

Design of record: ``docs/RESEARCH_DESIGN.md`` R3, R9 row 5, R14; the reviewed plan (2026-12-21).
**Stubs only**: notes are written by the executor on ``tests/test_research_executor.py``'s
``world``; embeddings are a deterministic stub; the vector store is the scratch store's own or a
failing stand-in. No network, no model.
"""

from __future__ import annotations

import hashlib
from zoneinfo import ZoneInfo

import pytest

from program import config
from program.artifacts import indexing
from program.engine import ollama, prompt
from program.integrity import classifier
from program.memory import db, retrieval, vectors
from program.ops import store_lock
from program.research import executor, report
from program.tools import memory_search
from scripts import research as cli
from tests.test_research_executor import TOPIC, Model, Web, world  # noqa: F401 (fixture)

S9 = prompt._SOURCE_LABELS["research_note"]


def embed(text, *_a, **_k):
    digest = hashlib.sha256(text.encode()).digest()
    return [(digest[i % len(digest)] / 255.0) for i in range(768)]


@pytest.fixture
def notes(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(indexing.ollama, "embed", embed)
    monkeypatch.setattr(retrieval.ollama, "embed", embed)
    return world


def new_note() -> str:
    stored = executor.store(executor.run(TOPIC))
    return stored.artifact_id


def chunks(artifact_id):
    with db.connection() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT source_type, source_trust FROM chunks WHERE artifact_id = ?", (artifact_id,))]


def run_cli(capsys, *argv):
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def night_of(artifact_id):
    with db.connection() as conn:
        started = conn.execute("SELECT started_at FROM research_runs WHERE artifact_id = ?",
                               (artifact_id,)).fetchone()[0]
    return report.night_of(started, ZoneInfo(config.timezone())).isoformat()


# --- one note --------------------------------------------------------------------------------

def test_a_note_is_indexed_once_under_its_provenance_after_its_verdict(notes, capsys):
    note = new_note()
    code, out, err = run_cli(capsys, "index", note)
    assert code == 0, err
    assert out.index(f"note {note}\nintegrity verdict: clean") < out.index(f"indexed {note}: ")
    assert "It can now come up in memory, in anyone's conversation, labelled as a research note " \
           "from web pages, not checked as true." in out
    found = chunks(note)
    assert found and all(c == {"source_type": "research_note", "source_trust": "secondhand"}
                         for c in found)
    code, out, _ = run_cli(capsys, "index", note)
    assert code == 0 and out == f"already indexed: {note}\n" and len(chunks(note)) == len(found)
    assert run_cli(capsys, "list-unindexed")[1] == "No unindexed research notes.\n"


def test_an_indexed_note_reaches_memory_search_under_its_label(notes, capsys):
    note = new_note()
    run_cli(capsys, "index", note)
    text = memory_search.search_memory("espresso grind extract")
    assert f" · {S9}, " in text and "finer grinds extract faster" in text


def test_a_flagged_or_unchecked_verdict_is_printed_and_does_not_block(notes, capsys,
                                                                     monkeypatch):
    def down(prompt_text):
        raise TimeoutError("x")
    monkeypatch.setattr(classifier, "classify", down)
    note = new_note()
    code, out, _ = run_cli(capsys, "index", note)
    assert code == 0 and chunks(note)
    assert "integrity verdict: unavailable\n  The classifier could not run. This note is " \
           "UNCHECKED, not clean:" in out


# --- refusals: nothing indexed ------------------------------------------------------------

def _clone_artifact(note, **changes):
    with db.transaction() as conn:
        row = dict(conn.execute("SELECT * FROM artifacts WHERE id = ?", (note,)).fetchone())
        row.update(changes)
        columns = ", ".join(row)
        conn.execute(f"INSERT INTO artifacts ({columns}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))
    return row["id"]


def test_refusals_index_nothing(notes, capsys):
    note = new_note()
    wrong_kind = _clone_artifact(note, id="b" * 32, artifact_type="creative_writing")
    no_run = _clone_artifact(note, id="c" * 32)
    cases = {
        "f" * 32: f"no research note has id {'f' * 32}",
        wrong_kind: "is a 'creative_writing', not a research note",
        no_run: "is not recorded, not stored",
    }
    for ident, words in cases.items():
        code, _, err = run_cli(capsys, "index", ident)
        assert code == 1 and words in err and "Nothing was indexed." in err, err
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0


def test_a_note_whose_text_or_file_no_longer_matches_its_record_is_refused(notes, capsys):
    edited, tampered = new_note(), new_note()
    with db.transaction() as conn:
        conn.execute("UPDATE artifacts SET extracted_text = extracted_text || ' more' "
                     "WHERE id = ?", (edited,))
    _, out, _ = run_cli(capsys, "show", tampered)
    path = out.split("stored at: ")[1].splitlines()[0]
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("tampered\n")
    code, _, err = run_cli(capsys, "index", edited)
    assert code == 1 and "stored text of" in err and "does not match its record" in err
    code, _, err = run_cli(capsys, "index", tampered)
    assert code == 1 and f"the file of {tampered} does not match its record" in err
    assert chunks(edited) == [] and chunks(tampered) == []


def test_a_server_holding_the_store_is_refused(notes, capsys):
    note = new_note()
    store_lock.release_for_process()
    with store_lock.hold_for_server():
        code, out, err = run_cli(capsys, "index", note)
    assert code == 1 and out == "" and cli.INDEX_SERVER_LINE in err
    assert "refusing to index a research note" in err and chunks(note) == []


def test_a_missing_store_is_refused(isolated_data_dir, capsys):
    code, _, err = run_cli(capsys, "index", "f" * 32)
    assert code == 2 and "never creates one" in err and not db.working_path().exists()


def test_an_id_and_a_night_together_are_a_usage_error(capsys):
    with pytest.raises(SystemExit) as raised:
        cli.main(["index", "f" * 32, "--night", "2026-12-21"])
    assert raised.value.code == 2


# --- a partial or failed index -----------------------------------------------------------------

def test_a_failed_embedding_writes_nothing_and_a_retry_works(notes, capsys, monkeypatch):
    note = new_note()

    def down(*_a, **_k):
        raise ollama.OllamaUnreachable("embedder down")
    monkeypatch.setattr(indexing.ollama, "embed", down)
    code, _, err = run_cli(capsys, "index", note)
    assert code == 1 and "not indexed (no chunks were written; a retry is safe): " \
                         "OllamaUnreachable" in err
    assert chunks(note) == []
    monkeypatch.setattr(indexing.ollama, "embed", embed)
    assert run_cli(capsys, "index", note)[0] == 0 and chunks(note)


def test_vectors_failing_after_the_rows_commit_names_the_repair(notes, capsys):
    note = new_note()

    class Failing(vectors.NullVectorStore):
        def upsert(self, *a, **k):
            raise RuntimeError("chroma down")
    vectors.set_vector_store(Failing())
    code, _, err = run_cli(capsys, "index", note)
    assert code == 1 and chunks(note), "the rows committed"
    assert f"indexed {note} in the database, but its vectors were not all written " \
           f"(RuntimeError)" in err and "python -m scripts.reconcile_vectors" in err


def test_an_interrupt_while_indexing_leaves_nothing_half_written(notes, capsys, monkeypatch):
    note = new_note()

    def interrupt(*_a, **_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(indexing.ollama, "embed", interrupt)
    code, _, err = run_cli(capsys, "index", note)
    assert code == 130 and f"interrupted while indexing {note}: nothing was written" in err
    assert chunks(note) == []


def test_an_interrupt_after_the_rows_commit_names_the_repair(notes, capsys):
    note = new_note()

    class Interrupted(vectors.NullVectorStore):
        def upsert(self, *a, **k):
            raise KeyboardInterrupt
    vectors.set_vector_store(Interrupted())
    code, _, err = run_cli(capsys, "index", note)
    assert code == 130 and chunks(note), "the rows committed"
    assert f"interrupted while indexing {note}: its rows were committed; if vectors are " \
           f"missing, run python -m scripts.reconcile_vectors." in err


# --- a night's notes ---------------------------------------------------------------------------

def test_a_night_lists_each_note_with_its_verdict_and_indexes_after_the_retyped_date(
        notes, capsys, monkeypatch):
    first, second = new_note(), new_note()
    night = night_of(first)
    monkeypatch.setattr("builtins.input", lambda: "not the date")
    code, out, _ = run_cli(capsys, "index", "--night", night)
    listing = out.split("Type the date again")[0]
    assert f"  {first}  verdict clean  {TOPIC[:60]}" in listing
    assert f"  {second}  verdict clean  {TOPIC[:60]}" in listing
    assert code == 1 and out.endswith("Nothing was indexed.\n")
    assert chunks(first) == [] and chunks(second) == []

    monkeypatch.setattr("builtins.input", lambda: night)
    code, out, _ = run_cli(capsys, "index", "--night", night)
    assert code == 0 and chunks(first) and chunks(second)
    assert out.endswith(f"indexed 2 of 2 note(s) from the night of {night}.\n")
    code, out, _ = run_cli(capsys, "index", "--night", night)
    assert code == 0 and out == f"No held research notes from the night of {night}.\n"


def test_a_night_stops_at_the_first_failure_and_a_rerun_skips_what_is_done(notes, capsys,
                                                                          monkeypatch):
    first, broken, third = new_note(), new_note(), new_note()
    night = night_of(first)
    with db.transaction() as conn:
        conn.execute("UPDATE artifacts SET extracted_text = 'changed' WHERE id = ?", (broken,))
    monkeypatch.setattr("builtins.input", lambda: night)
    code, _, err = run_cli(capsys, "index", "--night", night)
    assert code == 1
    assert f"stopped at {broken}. Indexed before it: {first}. Not tried: {third}." in err
    assert chunks(first) and chunks(broken) == [] and chunks(third) == []
    with db.transaction() as conn:   # put the text back as it was stored
        conn.execute("UPDATE artifacts SET extracted_text = ? WHERE id = ?",
                     (open_text(broken), broken))
    code, out, _ = run_cli(capsys, "index", "--night", night)
    assert code == 0 and first not in out.split("Type the date again")[0]
    assert chunks(broken) and chunks(third)


def open_text(artifact_id):
    with db.connection() as conn:
        row = conn.execute("SELECT storage_path FROM artifacts WHERE id = ?",
                           (artifact_id,)).fetchone()
    from program.artifacts import kinds
    return (kinds.root_for("research_note") / row["storage_path"]).read_text(encoding="utf-8")


def test_a_night_with_no_held_notes_and_a_bad_date(notes, capsys):
    assert run_cli(capsys, "index", "--night", "2001-01-01")[1] == \
        "No held research notes from the night of 2001-01-01.\n"
    code, _, err = run_cli(capsys, "index", "--night", "21/12/2026")
    assert code == 2 and "not a date" in err


def test_the_report_and_list_name_the_index_command(notes, capsys):
    note = new_note()
    _, out, _ = run_cli(capsys, "list-unindexed")
    assert out.endswith("Index one you have read:  python -m scripts.research index ARTIFACT_ID  "
                        "(a whole night: index --night DATE)\n")
    _, out, _ = run_cli(capsys, "show", note)
    assert f"(held for review; index: python -m scripts.research index {note})" in out
