"""The chat page's own ordering (review finding 16), by running the real ``app.js`` in Node.

``tests/js/chat_page.mjs`` stands in for the browser and the server, so an answer can be held back
and released after a later one. Skipped where Node is not installed: nothing else here needs it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def run(scenario: str) -> dict:
    out = subprocess.run(
        [NODE, str(ROOT / "tests" / "js" / "chat_page.mjs"),
         str(ROOT / "program" / "api" / "static" / "app.js"), scenario],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_two_quick_clicks_show_the_last_one_clicked():
    seen = run("clicks_answered_out_of_order")
    assert "BEE" in seen["pane"] and "AYE" not in seen["pane"]
    assert [m["conversation_id"] for m in seen["sent"]] == ["b"], "the message went elsewhere"


def test_a_conversation_that_loads_late_does_not_replace_a_new_one():
    assert "AYE" not in run("new_conversation_while_one_loads")["pane"]


def test_a_conversation_that_loads_late_does_not_replace_a_message_being_answered():
    seen = run("a_message_sent_while_one_loads")
    assert "hello" in seen["pane"] and "AYE" not in seen["pane"]


def test_a_late_error_is_not_shown_over_the_conversation_now_open():
    seen = run("a_late_error_for_a_conversation_no_longer_wanted")
    assert "BEE" in seen["pane"] and seen["error"] == ""


def test_a_message_saved_but_not_answered_is_not_offered_for_sending_again():
    seen = run("saved_but_not_answered_in_a_new_conversation")
    after = seen["after"]
    assert after["box"] == "", "pressing Send again would store the same message twice"
    assert "was saved, but it was not answered" in after["error"]
    assert "the model is down" in after["error"]
    assert "saved, not answered" in after["pane"]
    assert [m["conversation_id"] for m in seen["sent"]] == [None, "new"], (
        "the next message must go to the conversation the first one started")


def test_a_message_that_was_not_saved_stays_in_the_box():
    seen = run("not_saved_so_the_words_stay")
    assert seen["box"] == "remember the milk"
    assert seen["error"] == "a reply is already being written"
