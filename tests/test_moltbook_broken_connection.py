"""A connection that breaks after a post went out is "not known", never "not posted".

Real ``requests`` against a server on this machine that breaks off in each way, so the errors are
the ones the library raises and not our idea of them. Moltbook is never contacted.
"""

from __future__ import annotations

import socket
import ssl
import struct
import threading

import pytest
import requests

from program import config
from program.tools import moltbook_post

BODY = b"HTTP/1.1 201 Created\r\nContent-Length: 500\r\n\r\n{\"success\": true"
CHUNK = b"HTTP/1.1 201 Created\r\nTransfer-Encoding: chunked\r\n\r\n40\r\n{\"succ"


def _serve(monkeypatch, reply: bytes, reset: bool):
    """Accept one connection, read the whole request, send ``reply`` and hang up."""
    server = socket.create_server(("127.0.0.1", 0))
    got = []

    def once():
        conn, _ = server.accept()
        data = b""
        while b"the-content" not in data:
            data += conn.recv(4096)
        got.append(data)
        if reply:
            conn.sendall(reply)
        if reset:   # SO_LINGER 0: closing sends a reset, not an ordinary end
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        conn.close()
        server.close()

    thread = threading.Thread(target=once, daemon=True)
    thread.start()
    _point_at(monkeypatch, server.getsockname()[1])
    return got, thread


def _point_at(monkeypatch, port):
    monkeypatch.setenv("ANAM_MOLTBOOK_API_KEY", "a-dummy-key")
    config.reload()
    monkeypatch.setattr(config, "moltbook_base_url", lambda: f"http://127.0.0.1:{port}")


CALLS = {
    "send": lambda: moltbook_post.send("T", "the-content", "general"),
    "verify": lambda: moltbook_post.verify("code", "the-content"),
}


@pytest.mark.parametrize("call", list(CALLS))
@pytest.mark.parametrize("reply, reset", [(b"", False), (b"", True), (BODY, False),
                                          (CHUNK, False), (CHUNK, True)])
def test_a_request_that_arrived_and_got_no_whole_answer_is_not_known(
        isolated_data_dir, monkeypatch, call, reply, reset):
    got, thread = _serve(monkeypatch, reply, reset)
    result = CALLS[call]()
    thread.join(timeout=10)
    assert len(got) == 1, "the server had it, once"
    if call == "send":
        assert (result.outcome, result.error) == ("unknown", moltbook_post.BROKE_OFF)
    else:
        assert (result.result, result.explanation) == ("no_answer", moltbook_post.BROKE_OFF)


@pytest.mark.parametrize("call", list(CALLS))
def test_a_refused_connection_was_never_sent(isolated_data_dir, monkeypatch, call):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    _point_at(monkeypatch, port)
    result = CALLS[call]()
    assert (result.outcome if call == "send" else result.result) in ("failed", "not_sent")


def test_what_counts_as_never_sent():
    under = requests.packages.urllib3.exceptions

    def wrapped(reason, kind=requests.exceptions.ConnectionError):
        return kind(under.MaxRetryError(None, "/x", reason))

    never = moltbook_post._never_sent
    assert never(wrapped(under.NameResolutionError("h", None, OSError("no such host"))))
    assert never(wrapped(under.SSLError(ssl.SSLCertVerificationError(1, "bad certificate")),
                         requests.exceptions.SSLError))
    # A TLS error that is not about the certificate can come while the answer is being read.
    assert not never(wrapped(under.SSLError(ssl.SSLEOFError(8, "EOF")),
                             requests.exceptions.SSLError))
    assert not never(requests.exceptions.ConnectionError())
