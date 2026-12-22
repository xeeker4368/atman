"""Chat's ``web_fetch`` output, pinned byte for byte (research page-limit fix).

The research executor renders pages with its own per-page limit (``Bounds.page_chars``). Chat's
``web_fetch`` must not move by a byte: it keeps ``render_page``'s own cap
(``web_fetch.max_text_chars`` within ``agent.max_tool_result_chars``).
``tests/fixtures/web_fetch_pinned.json`` was captured from ``fetch_url`` **before** the fix
(commit order on ``cc/research-page-limit``: this test and its fixture first), across HTML short
and long, a redirect, plain text, JSON, a PDF, an image, an empty page and a capped download.
On ``cc/research-fetch-fixes`` three more captures were taken the same way, before that branch
changed any code: a PDF whose text can be read (chat still only describes it), the same PDF served
with another content type, and the error text chat's model reads for each URL it cannot fetch.

Regenerate only on purpose: ``PIN_WEB_FETCH=write`` rewrites the fixture from the code as it is.
"""

from __future__ import annotations

import json
import os
import pathlib

import pytest

from program.tools import web_fetch
from program.tools.registry import ToolRegistry
from tests.test_ingestion import make_pdf

PINNED = pathlib.Path(__file__).parent / "fixtures" / "web_fetch_pinned.json"
LONG = " ".join(f"word{i}" for i in range(3000))


def _page(kind: str) -> web_fetch.FetchedPage:
    url = "https://example.org/article"
    html = "text/html; charset=utf-8"
    short = b"<html><head><title>Short</title></head><body><p>Hello.</p></body></html>"
    long_ = f"<html><head><title>Long</title></head><body><p>{LONG}</p></body></html>".encode()
    moved = b"<html><head><title>R</title></head><body>Moved here.</body></html>"
    pages = {
        "html_short": (html, short, url, [], False),
        "html_long": (html, long_, url, [], False),
        "html_redirect": (html, moved, "https://example.org/final", ["https://example.org/final"],
                          False),
        "plain_long": ("text/plain", LONG.encode(), url, [], False),
        "json": ("application/json", b'{"a": 1, "b": [1, 2, 3]}', url, [], False),
        "pdf": ("application/pdf", b"%PDF-1.4 " + b"x" * 5000, url, [], False),
        "pdf_readable": ("application/pdf", make_pdf("Readable words"), url, [], False),
        "pdf_mislabelled": ("application/octet-stream", make_pdf("Readable words"), url, [], False),
        "image": ("image/png", b"\x89PNG" + b"x" * 300, url, [], False),
        "empty_html": (html, b"<html><body></body></html>", url, [], False),
        "capped_download": (html, f"<html><body><p>{LONG}</p></body></html>".encode(), url, [],
                            True),
    }
    mime, body, final, hops, capped = pages[kind]
    return web_fetch.FetchedPage(url=url, final_url=final, status_code=200, content_type=mime,
                                 body=body, hops=hops, truncated_download=capped)


KINDS = ["html_short", "html_long", "html_redirect", "plain_long", "json", "pdf", "pdf_readable",
         "pdf_mislabelled", "image", "empty_html", "capped_download"]
#: URLs chat cannot fetch, refused before any request. The error keeps its type name.
BAD_URLS = ["http:///go/v1/x", "https://a.example:99999/x", "https://a.example:abc/", "http://[bad/",
            "ftp://a.example/x", "//a.example/x"]


@pytest.mark.parametrize("kind", KINDS)
def test_chat_web_fetch_output_is_byte_identical_to_the_pinned_capture(kind, monkeypatch):
    monkeypatch.setattr(web_fetch, "fetch", lambda url: _page(kind))
    got = web_fetch.fetch_url("https://example.org/article")
    if os.environ.get("PIN_WEB_FETCH") == "write":
        pinned = json.loads(PINNED.read_text()) if PINNED.exists() else {}
        pinned[kind] = got
        PINNED.write_text(json.dumps(pinned, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        pytest.skip("fixture written")
    assert got == json.loads(PINNED.read_text())[kind]


@pytest.mark.parametrize("url", BAD_URLS)
def test_chats_error_for_a_url_it_cannot_fetch_is_the_pinned_one(url):
    got = ToolRegistry([web_fetch.WEB_FETCH]).dispatch("web_fetch", {"url": url}).error
    key = f"error {url}"
    if os.environ.get("PIN_WEB_FETCH") == "write":
        pinned = json.loads(PINNED.read_text())
        pinned[key] = got
        PINNED.write_text(json.dumps(pinned, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        pytest.skip("fixture written")
    assert got == json.loads(PINNED.read_text())[key]


def test_every_kind_is_pinned_and_nothing_else_is():
    assert set(json.loads(PINNED.read_text())) == set(KINDS) | {f"error {u}" for u in BAD_URLS}
