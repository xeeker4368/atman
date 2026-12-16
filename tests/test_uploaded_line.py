"""The uploaded-this-turn line (decision #47, U2, item 4).

Built by ``turn.py``, placed in the system prompt after the speaker line, never inside a
message, and never saying a file's text is in the records when it is not.
"""

from __future__ import annotations

import pytest

from program import config
from program.engine import prompt, turn
from program.settings.permissions import Actor, Role
from tests.test_attached_records import doc_chunks

LYLE = Actor(user_id="u-lyle", name="Lyle", role=Role.ADMIN)


@pytest.fixture(autouse=True)
def _fresh_config(isolated_data_dir):
    config.reload()


def row(**overrides):
    base = {"id": "a1", "filename": "plan.txt", "artifact_type": "upload",
            "extraction_status": "extracted", "extracted_text": "some text",
            "extraction_note": None}
    return {**base, **overrides}


def test_the_approved_texts_are_exact():
    assert turn.UPLOADED_IMAGE == (
        '{person} attached an image to this message: "{filename}". '
        "You can see it with this message.")
    assert turn.UPLOADED_READ == (
        '{person} uploaded a file with this message: "{filename}". '
        "Its text is in the records below.")


def test_the_variants_awaiting_review_are_exact():
    assert turn.UPLOADED_CUT == (
        '{person} uploaded a file with this message: "{filename}". '
        "Part of its text is in the records below.")
    assert turn.UPLOADED_NOT_READ == (
        '{person} uploaded a file with this message: "{filename}". '
        "It could not be read: {extraction_note}.")


def test_each_kind_of_file_gets_its_line():
    image = turn._uploaded_line(LYLE, row(artifact_type="uploaded_image",
                                          filename="cat.png"), 0)
    assert image.whole == image.for_records(prompt.AttachedRecords()) == (
        'Lyle attached an image to this message: "cat.png". You can see it with this message.')

    read = turn._uploaded_line(LYLE, row(), 3)
    assert read.whole == ('Lyle uploaded a file with this message: "plan.txt". '
                          "Its text is in the records below.")
    assert read.cut == ('Lyle uploaded a file with this message: "plan.txt". '
                        "Part of its text is in the records below.")

    scan = turn._uploaded_line(LYLE, row(
        filename="scan.pdf", extraction_status="metadata_only", extracted_text=None,
        extraction_note="the PDF has 2 page(s) but no text layer."), 0)
    assert scan.whole == ('Lyle uploaded a file with this message: "scan.pdf". '
                          "It could not be read: the PDF has 2 page(s) but no text layer.")


def test_a_file_cut_at_upload_never_says_all_its_text_is_there():
    cut = turn._uploaded_line(LYLE, row(extraction_note="text truncated at 1000000 characters."),
                              3)
    assert cut.whole == cut.cut and "Part of its text" in cut.whole


def test_a_read_file_with_no_chunks_says_it_was_not_indexed():
    line = turn._uploaded_line(LYLE, row(), 0)
    assert line.whole.endswith(f"It could not be read: {turn.NOT_INDEXED_NOTE}.")
    assert "records below" not in line.whole


def test_a_missing_note_and_a_long_note_are_handled():
    none = turn._uploaded_line(LYLE, row(extraction_status="failed", extracted_text=None), 0)
    assert none.whole.endswith(f"It could not be read: {turn.NO_NOTE}.")
    long = turn._uploaded_line(LYLE, row(extraction_status="failed", extracted_text=None,
                                         extraction_note="x" * 1000), 0)
    note = long.whole.split("It could not be read: ", 1)[1]
    assert len(note) == turn.UPLOADED_NOTE_MAX_CHARS + 1 and note.endswith("….")


def test_the_line_goes_through_the_authored_text_check():
    with pytest.raises(prompt.EntityNamingError):
        turn._uploaded_line(Actor(user_id="u", name="Tír", role=Role.USER), row(), 1)


def test_the_line_sits_after_the_speaker_line_and_in_no_message():
    line = turn._uploaded_line(LYLE, row(), 2)
    assembled = prompt.assemble_turn(
        [{"role": "user", "content": "read this"}], "", speaker="Lyle",
        attached_records=doc_chunks(2), uploaded=line, current_turn_start=0)
    assert "You are talking with Lyle.\n\n" + line.whole in assembled.system
    assert all(line.whole not in m["content"] for m in assembled.messages)
    assert (assembled.soul_chars + assembled.operational_chars + assembled.situation_chars
            + assembled.speaker_chars + assembled.uploaded_chars + assembled.attached_chars
            + assembled.retrieved_chars + assembled.scaffolding_chars) == len(assembled.system)
    assert assembled.uploaded_chars == len(line.whole)


def test_the_cut_form_follows_the_records_as_finally_sent(monkeypatch):
    """The turn's room, not only the cap, can cut the file: the line follows what is sent."""
    line = turn._uploaded_line(LYLE, row(), 5)
    assembled = prompt.assemble_turn(
        [{"role": "user", "content": "read this"}], "", speaker="Lyle",
        attached_records=doc_chunks(5), uploaded=line, current_turn_start=0,
        context_tokens=4500)
    assert assembled.attached.truncated
    assert line.cut in assembled.system and line.whole not in assembled.system
