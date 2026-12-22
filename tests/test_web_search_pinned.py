"""Chat's ``web_search`` output, pinned byte for byte (research piece 2, decision 1).

Research piece 2 moved the fallback decision out of ``search_web`` into ``web_search.find()`` so
the research executor can read the results as data. What a chat turn reads must not move by a
byte. ``tests/fixtures/web_search_pinned.json`` was captured from ``search_web`` **before** that
change (commit order on ``cc/research-2``: this test and its fixture first, the refactor after),
across every path: SearXNG ok, partial, capped, empty, empty with engines down; the Brave fallback
answering, answering empty and unavailable; SearXNG failing with and without the fallback; and
``search.store_snippets`` on and off, with the stored form compared too.

Regenerate only on purpose: ``PIN_WEB_SEARCH=write`` rewrites the fixture from the code as it is.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from program import config
from program.tools import brave, web_search
from program.tools.registry import StoredText
from program.tools.web_search import WebSearchError

PINNED = pathlib.Path(__file__).parent / "fixtures" / "web_search_pinned.json"
CAPTURED = pathlib.Path(__file__).parent / "fixtures" / "searxng_response.json"


def _brave_results(n: int) -> list[dict]:
    return [{"title": f"Brave title {i}", "url": f"https://brave.example/{i}",
             "content": f"Brave snippet {i} " + "x" * (40 * i)} for i in range(1, n + 1)]


def _payload(name: str) -> dict:
    captured = json.loads(CAPTURED.read_text())
    if name == "captured":
        return captured
    if name == "healthy":
        return {"results": captured["results"][:3], "unresponsive_engines": []}
    if name == "empty":
        return {"results": [], "unresponsive_engines": []}
    if name == "empty_down":
        return {"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"],
                                                         ["startpage", "timeout"]]}
    if name == "no_results_key":
        return {"error": "No query"}
    raise KeyError(name)


#: (name, searxng: payload name or "error", fallback, brave: n results / "unavailable" / None,
#:  store_snippets)
SCENARIOS = [
    ("searxng_captured_snippets_off", "captured", "none", None, False),
    ("searxng_captured_snippets_on", "captured", "none", None, True),
    ("searxng_healthy", "healthy", "none", None, False),
    ("searxng_empty", "empty", "none", None, False),
    ("searxng_empty_down_no_fallback", "empty_down", "none", None, False),
    ("searxng_healthy_fallback_on", "healthy", "brave", 3, False),
    ("searxng_empty_fallback_on_not_asked", "empty", "brave", 3, False),
    ("empty_down_brave_answers", "empty_down", "brave", 3, False),
    ("empty_down_brave_answers_snippets_on", "empty_down", "brave", 2, True),
    ("empty_down_brave_empty", "empty_down", "brave", 0, False),
    ("empty_down_brave_unavailable", "empty_down", "brave", "unavailable", False),
    ("searxng_error_no_fallback", "error", "none", None, False),
    ("searxng_error_brave_answers", "error", "brave", 3, False),
    ("searxng_error_brave_empty", "error", "brave", 0, False),
    ("searxng_error_brave_unavailable", "error", "brave", "unavailable", False),
    ("no_results_key_no_fallback", "no_results_key", "none", None, False),
    ("no_results_key_brave_answers", "no_results_key", "brave", 1, False),
    ("brave_more_than_the_cap", "error", "brave", 9, False),
]


def _run(monkeypatch, searxng, fallback, brave_answer, snippets) -> dict:
    monkeypatch.setattr(config, "search_fallback", lambda: fallback)
    monkeypatch.setattr(config, "search_store_snippets", lambda: snippets)
    monkeypatch.setattr(config, "searxng_max_results", lambda: 6)

    def fake_fetch(query):
        if searxng == "error":
            raise WebSearchError("SearXNG is down (operator text)",
                                 reason="it could not be reached")
        return _payload(searxng)

    def fake_brave(query, count):
        if brave_answer is None:
            raise AssertionError("Brave must not be asked here")
        if brave_answer == "unavailable":
            raise brave.BraveUnavailable("was not used: it is switched off")
        return _brave_results(brave_answer)

    monkeypatch.setattr(web_search, "fetch", fake_fetch)
    monkeypatch.setattr(brave, "search", fake_brave)
    try:
        value = web_search.search_web("espresso grind size")
    except WebSearchError as exc:
        return {"raises": type(exc).__name__, "message": str(exc), "reason": exc.reason}
    return {"text": str(value), "stored_text": isinstance(value, StoredText),
            "stored": value.stored if isinstance(value, StoredText) else None}


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s[0] for s in SCENARIOS])
def test_chat_web_search_output_is_byte_identical_to_the_pinned_capture(scenario, monkeypatch):
    name, *args = scenario
    got = _run(monkeypatch, *args)
    if os.environ.get("PIN_WEB_SEARCH") == "write":
        pinned = json.loads(PINNED.read_text()) if PINNED.exists() else {}
        pinned[name] = got
        PINNED.write_text(json.dumps(pinned, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        pytest.skip("fixture written")
    assert got == json.loads(PINNED.read_text())[name]


def test_every_scenario_is_pinned_and_nothing_else_is():
    assert set(json.loads(PINNED.read_text())) == {s[0] for s in SCENARIOS}
