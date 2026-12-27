"""The log says what happened, never what was said (review finding 12, as decision #56 has it).

Each log line below used to hold a piece of a message or a search, or could quote the classifier's
reply. The record itself is in the store. One line is left on purpose: the correction dropped
under D5 (``correction_jobs.py``), which is written nowhere else.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from program import config
from program.engine import correction_jobs, ollama, turn
from program.integrity import classifier, corrections, gate
from program.memory import db, retrieval
from program.settings.permissions import Actor, Role
from program.tools import memory_search, web_fetch, web_search

SAID = "harbourdinnersecret"


@pytest.fixture
def log(caplog, isolated_data_dir, monkeypatch):
    config.reload()
    db.init_databases()
    caplog.set_level(logging.DEBUG, logger="program")
    monkeypatch.setattr(ollama, "embed", lambda *a, **k: [0.1] * 768)

    def text(expected):
        assert SAID not in caplog.text
        assert expected in caplog.text, "the line this test is about was not written"
    return text


def test_a_memory_search(log):
    memory_search.search_memory(f"what about the {SAID}")
    log("memory_search (")


def test_a_web_search_and_its_fallback(log, monkeypatch):
    monkeypatch.setattr(web_search, "fetch", lambda text: {"results": []})
    web_search.search_web(SAID)
    log("web_search (")

    def down(text):
        raise web_search.WebSearchError("SearXNG did not answer", reason="timeout")

    monkeypatch.setattr(web_search, "fetch", down)
    monkeypatch.setattr(config, "search_fallback", lambda: "brave")
    monkeypatch.setattr(web_search, "_from_brave", lambda *a, **k: web_search.Found(
        source="brave", results=()))
    monkeypatch.setattr(web_search, "render_found", lambda found: "")
    web_search.search_web(SAID)
    log("asking Brave")


def test_a_fetched_address_is_logged_by_host(log, monkeypatch):
    page = SimpleNamespace(status_code=200, content_type="text/html", body=b"", hops=(),
                           peer="203.0.113.9")
    monkeypatch.setattr(web_fetch, "fetch", lambda url: page)
    monkeypatch.setattr(web_fetch, "render_page", lambda page: "")
    web_fetch.fetch_url(f"https://example.com/find?q={SAID}")
    log("web_fetch from example.com:")


def test_a_refused_word_search(log, monkeypatch):
    monkeypatch.setattr(retrieval, "build_fts_query", lambda query: f'"{SAID}" AND AND')
    retrieval.search(SAID)
    log("lexical leg failed for a ")
    log("SQLITE_ERROR")


@pytest.mark.parametrize("check", [gate.check, gate.check_identity])
def test_a_classifier_reply_with_no_verdict(log, monkeypatch, check):
    monkeypatch.setattr(classifier, "classify", lambda prompt: f"Well, the {SAID} is on Friday")
    verdict = check("The dinner is on Friday.")
    log("unchecked rather than clean")
    assert SAID in verdict.semantic_error, "the stored verdict still says what came back"


def test_a_turn_whose_reply_was_not_checked(log, monkeypatch):
    lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
    monkeypatch.setattr(ollama, "chat",
                        lambda *a, **k: {"message": {"role": "assistant", "content": "Noted."}})
    monkeypatch.setattr(classifier, "classify", lambda prompt: f"Well, the {SAID} is on Friday")
    turn.handle_user_message(lyle, f"Keep the {SAID} quiet.")
    log("integrity gate: turn in conversation")


def test_a_correction_reply_of_the_wrong_form(log):
    exc = corrections.UnusableReplyError(f"no usable verdict: 'Well, the {SAID}'")
    correction_jobs.classifier_could_not_run("c" * 32, "u1", "a1", exc)
    log("correction classifier could not run")


def test_a_correction_classifier_that_was_down_still_says_why(log, caplog):
    correction_jobs.classifier_could_not_run(
        "c" * 32, "u1", "a1", ollama.OllamaUnreachable("connection refused"))
    assert "OllamaUnreachable: connection refused" in caplog.text
