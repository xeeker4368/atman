"""The secret-leak sweep (test plan 2026-12-20, section 3; Job U1).

Five distinct dummy secrets sit where the real ones would: the session secret, the Moltbook key,
the Brave key, a password as typed at login, and the bearer token the login returns. Every path
that touches one is driven in one scratch store, with every logger at DEBUG, and a backup is
taken. Then each dummy is searched for, raw and URL-encoded, in: the log text, every response the
client received (body and headers), every row of both databases (``iterdump``), every file under
the scratch data, artifact, workspace and backup folders (as bytes), everything the stubbed model
was sent, and what the operator commands returned. **Allowed hits are asserted exactly**: the
token in the login response's body, and each key in the outgoing request to its own stubbed host.

Two parts are their own tests, so that a known flaw cannot hide the rest of the sweep:
``config.as_dict()`` (review finding 15) and a Moltbook answer that echoes the request's
``Authorization`` header back (the plan's unpredicted case).

Offline: no real key, no network, no Ollama. Every request goes to a stub.
"""

from __future__ import annotations

import json
import logging
import shutil
import socket
import sqlite3
from pathlib import Path
from urllib.parse import quote

import pytest
import requests
from fastapi.testclient import TestClient

from program import auth, config
from program.api.app import create_app
from program.artifacts import indexing
from program.engine import loop, ollama
from program.integrity import classifier
from program.memory import db, retrieval
from program.memory import moltbook_drafts as drafts
from program.ops import backup
from program.settings.permissions import Actor, Role
from program.tools import brave, moltbook_post, registry, web_fetch
from program.tools import moltbook_texts as texts
from program.tools.registry import AttributionContext
from tests import conftest
from tests.test_brave import CREDIT_PLAN_HEADERS, brave_body
from tests.test_brave import FakeResponse as SearchResponse
from tests.test_moltbook_posting import StubResponse
from tests.test_upload_images import _embedding
from tests.test_web_fetch import PUBLIC_IP
from tests.test_web_fetch import FakeResponse as PageResponse

SESSION = "SWEEP-SESSION-" + "s" * 26          # 40 characters: the length check passes
MOLTBOOK_KEY = "SWEEP-MOLTBOOK-KEY-0001"
BRAVE_KEY = "SWEEP-BRAVE-KEY-0000000001"
PASSWORD = "SWEEP-PASSWORD-typed-0001"
WRONG_PASSWORD = "SWEEP-PASSWORD-wrong-0002"

BRAVE_HOST = "api.search.brave.com"
MOLTBOOK_HOST = "www.moltbook.com"

POST = {"title": "On fern spores", "content": "They are smaller than they look."}
CHALLENGE = "A] lO^bSt-Er S[wImS aT/ tW]eNn-Tyy mE^tE[rS aNd] SlO/wS bY^ fI[vE"
AGREE = '{"a": 20, "op": "-", "b": 5}'
PUBLISHED = {"success": True, "message": "Verification successful! Your post is now published.",
             "content_type": "post", "content_id": "post-0002"}


def _local_toml(*, session=SESSION, brave_key: str | None = BRAVE_KEY,
                brave_raw: str | None = None) -> str:
    brave_line = brave_raw if brave_raw is not None else (
        f'brave_api_key = "{brave_key}"' if brave_key is not None else "")
    session_line = f'session_secret = "{session}"' if session is not None else ""
    return (f"[auth]\n{session_line}\n\n"
            f'[search]\nfallback = "brave"\n{brave_line}\n\n'
            f"[moltbook]\nenabled = true\nposting_enabled = true\n"
            f'api_key = "{MOLTBOOK_KEY}"\nposts_per_day = 10\nmax_pending = 10\n')


def _config_dir(factory, local: str) -> Path:
    """A config folder outside the scratch data folder: it holds the keys by design."""
    directory = factory.mktemp("sweep-config")
    shutil.copy2(conftest.TRACKED_CONFIG_DIR / "defaults.toml", directory / "defaults.toml")
    (directory / "local.toml").write_text(local)
    return directory


# --- capture -----------------------------------------------------------------------------------


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.setFormatter(logging.Formatter("%(name)s %(levelname)s %(message)s"))
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(self.format(record))


@pytest.fixture
def logs():
    """Every logger at DEBUG; a handler on the root and on any logger that does not propagate."""
    capture = _Capture()
    loggers = [logging.getLogger()] + [
        logging.getLogger(name) for name in list(logging.root.manager.loggerDict)]
    saved = [(lg, lg.level) for lg in loggers]
    attached = [lg for lg in loggers if lg is logging.getLogger() or not lg.propagate]
    for lg in loggers:
        lg.setLevel(logging.DEBUG)
    for lg in attached:
        lg.addHandler(capture)
    yield capture
    for lg in attached:
        lg.removeHandler(capture)
    for lg, level in saved:
        lg.setLevel(level)


class Net:
    """Every outgoing request, routed by host and recorded: SearXNG, Brave, a web page, Moltbook.

    ``requests.get`` (web search) and ``requests.Session`` (web fetch, Moltbook) are both
    replaced; they are one module, so one router serves every caller."""

    def __init__(self):
        self.sent: list[dict] = []
        self.moltbook_answers: list = []

    # requests.get: SearXNG (failing, so Brave runs) and Brave.
    def get(self, url, params=None, headers=None, timeout=None, **_):
        self.sent.append({"method": "GET", "url": url, "params": params,
                          "headers": dict(headers or {})})
        if url.startswith(f"https://{BRAVE_HOST}"):
            return SearchResponse(body=brave_body(), headers=CREDIT_PLAN_HEADERS)
        raise requests.exceptions.Timeout("SearXNG is down in this sweep")

    def session(self, *a, **k):
        return _Session(self)


class _Session:
    def __init__(self, net: Net):
        self.net, self.trust_env = net, True

    def get(self, url, params=None, headers=None, **_):
        self.net.sent.append({"method": "GET", "url": url, "params": params,
                              "headers": dict(headers or {})})
        if MOLTBOOK_HOST in url:
            return StubResponse(200, {"success": True, "posts": []})
        return PageResponse(peer=PUBLIC_IP, headers={"Content-Type": "text/html"},
                            body=b"<html><body><p>Fern spores are small.</p></body></html>")

    def post(self, url, json=None, timeout=None, allow_redirects=True, headers=None):
        request = {"method": "POST", "url": url, "json": json, "headers": dict(headers or {})}
        self.net.sent.append(request)
        answer = self.net.moltbook_answers.pop(0) if self.net.moltbook_answers else \
            StubResponse(201, {"success": True, "post": {"id": "post-0001"}})
        if callable(answer) and not isinstance(answer, StubResponse):
            answer = answer(request)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def close(self):
        pass


class Model:
    """Every model call recorded; scripted tool calls, solver readings, an ordinary answer."""

    def __init__(self):
        self.seen: list[str] = []
        self.tool_calls: list[dict] = []
        self.solver: list[str] = []

    def chat(self, messages, *, model=None, options=None, tools=None, timeout=None, **_):
        self.seen.append(json.dumps(messages, default=str))
        if messages and messages[0].get("content") == texts.SOLVER_INSTRUCTIONS:
            return {"message": {"role": "assistant", "content": self.solver.pop(0)}}
        if tools is not None and self.tool_calls:
            calls, self.tool_calls = self.tool_calls, []
            return {"message": {"role": "assistant", "content": "", "tool_calls": calls}}
        return {"message": {"role": "assistant", "content": "Done."}}

    def classify(self, prompt, *a, **k):
        self.seen.append(str(prompt))
        return "CONSISTENT"

    def embed(self, text, **kwargs):
        self.seen.append(str(text))
        return _embedding(text)


@pytest.fixture
def sweep(isolated_data_dir, tmp_path_factory, monkeypatch, logs):
    monkeypatch.setenv("ANAM_CONFIG_DIR", str(_config_dir(tmp_path_factory, _local_toml())))
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    for name in ("ANAM_MOLTBOOK_ENABLED", "ANAM_MOLTBOOK_API_KEY", "ANAM_AUTH_SESSION_SECRET"):
        monkeypatch.delenv(name, raising=False)
    config.reload()
    registry.reset_default_registry()
    auth.throttle.reset()
    monkeypatch.setattr(brave, "_stop_logged", set())
    net, model = Net(), Model()
    monkeypatch.setattr(requests, "get", net.get)
    monkeypatch.setattr(requests, "Session", net.session)
    monkeypatch.setattr(web_fetch.socket, "getaddrinfo", lambda host, port, *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, port))])
    monkeypatch.setattr(loop.ollama, "chat", model.chat)
    monkeypatch.setattr(ollama, "is_available", lambda: True)
    monkeypatch.setattr(classifier, "classify", model.classify)
    monkeypatch.setattr(indexing.ollama, "embed", model.embed)
    monkeypatch.setattr(retrieval.ollama, "embed", model.embed)
    assert config.moltbook_api_key() == MOLTBOOK_KEY and config.brave_api_key() == BRAVE_KEY
    assert config.auth_session_secret() == SESSION
    for directory in (config.artifact_dir(), config.workspace_dir(), config.backup_dir()):
        assert Path(isolated_data_dir) in Path(directory).parents
    yield {"net": net, "model": model, "data": Path(isolated_data_dir), "logs": logs,
           "factory": tmp_path_factory, "outputs": [], "responses": []}
    registry.reset_default_registry()
    auth.throttle.reset()


# --- search ------------------------------------------------------------------------------------


def _needles(value: str) -> set[str]:
    return {value, quote(value, safe=""), quote(value, safe="/")}


def _hits(places: list[tuple[str, str | bytes]], secrets: dict[str, str]) -> set[tuple[str, str]]:
    found = set()
    for place, content in places:
        for name, value in secrets.items():
            for needle in _needles(value):
                if (needle.encode() in content) if isinstance(content, bytes) else (
                        needle in content):
                    found.add((place, name))
    return found


def _database_dumps() -> list[tuple[str, str]]:
    places = []
    for path in (db.working_path(), db.archive_path()):
        conn = sqlite3.connect(path)
        try:
            places += [(f"{path.name}: {line[:60]}", line) for line in conn.iterdump()]
        finally:
            conn.close()
    return places


def _files(root: Path) -> list[tuple[str, bytes]]:
    return [(f"file {p.relative_to(root)}", p.read_bytes())
            for p in sorted(root.rglob("*")) if p.is_file()]


def _everything(sweep) -> list[tuple[str, str | bytes]]:
    places: list[tuple[str, str | bytes]] = []
    places += [(f"log: {line[:80]}", line) for line in sweep["logs"].lines]
    for label, response in sweep["responses"]:
        places.append((f"response body: {label}", response.content))
        places.append((f"response headers: {label}", json.dumps(dict(response.headers))))
    places += _database_dumps()
    places += _files(sweep["data"])
    places += [(f"model call {i}", text) for i, text in enumerate(sweep["model"].seen)]
    places += [(f"operator output: {text[:60]}", text) for text in sweep["outputs"]]
    return places


def _outgoing(sweep, secrets) -> set[tuple[str, str]]:
    """Each outgoing request, labelled by host and the field the hit is in."""
    found = set()
    for request in sweep["net"].sent:
        host = request["url"].split("/")[2]
        for field in ("url", "params", "json"):
            for place, name in _hits([(f"{host} {field}", json.dumps(request.get(field)))],
                                     secrets):
                found.add((place, name))
        for header, value in request["headers"].items():
            for place, name in _hits([(f"{host} header {header}", str(value))], secrets):
                found.add((place, name))
    return found


# --- the drive ---------------------------------------------------------------------------------


def _call(sweep, client, label, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    sweep["responses"].append((label, response))
    return response


def _queue_draft(lyle) -> str:
    result = registry.dispatch("moltbook_post", dict(POST), actor=lyle,
                               attribution=AttributionContext(lyle.user_id),
                               tools_this_turn=frozenset({"moltbook_post"}))
    return result.records[0].id


def _created_with_challenge():
    return StubResponse(201, {"success": True, "verification_required": True,
                              "post": {"id": "post-0002", "verification_status": "pending",
                                       "verification": {"verification_code": "vc-0001",
                                                        "challenge_text": CHALLENGE,
                                                        "expires_at": "2026-12-18T12:05:00Z"}}})


def _drive(sweep, monkeypatch) -> str:
    """Every path in the plan, in one store. Returns the token."""
    net, model = sweep["net"], sweep["model"]
    with TestClient(create_app()) as client:  # the real startup, with the good config
        db.set_password_hash(db.create_user("Lyle", role="admin"), auth.hash_password(PASSWORD))
        bad = _call(sweep, client, "failed login", "POST", "/api/login",
                    json={"name": "Lyle", "password": WRONG_PASSWORD})
        assert bad.status_code == 401
        good = _call(sweep, client, "login", "POST", "/api/login",
                     json={"name": "Lyle", "password": PASSWORD})
        assert good.status_code == 200
        token = good.json()["token"]
        header = {"Authorization": f"Bearer {token}"}
        lyle_id = auth.verify_token(token)
        lyle = Actor(user_id=lyle_id, name="Lyle", role=Role.ADMIN)
        assert _call(sweep, client, "me", "GET", "/api/me", headers=header).status_code == 200

        # A turn: web_search (SearXNG down, so Brave), web_fetch, a Moltbook read, a post.
        model.tool_calls = [
            {"function": {"name": "web_search", "arguments": {"query": "fern spores"}}},
            {"function": {"name": "web_fetch", "arguments": {"url": "https://ferns.test/s"}}},
            {"function": {"name": "moltbook_browse", "arguments": {}}},
            {"function": {"name": "moltbook_post", "arguments": dict(POST)}},
        ]
        turn = _call(sweep, client, "turn with tools", "POST", "/api/chat",
                     json={"message": "Find out about fern spores and post it."}, headers=header)
        assert turn.status_code == 200, turn.text
        outcomes = [e["outcome"] for e in json.loads(json.dumps(
            _call(sweep, client, "transcript", "GET",
                  f"/api/conversations/{turn.json()['conversation_id']}/messages",
                  headers=header).json()["messages"][-1]["trace"]))]
        assert outcomes == ["ok"] * 4, outcomes
        assert any(BRAVE_HOST in r["url"] for r in net.sent), "the Brave path ran"

        # Approve: success, then 401, then a timeout.
        for answer in (StubResponse(201, {"success": True, "post": {"id": "post-0003"}}),
                       StubResponse(401, {"success": False, "error": "Invalid API key"}),
                       requests.exceptions.Timeout("no answer")):
            draft = _queue_draft(lyle)
            net.moltbook_answers = [answer]
            sweep["outputs"].append(moltbook_post.approve(draft))

        # The verification-challenge path: created hidden, two agreeing readings, published.
        draft = _queue_draft(lyle)
        net.moltbook_answers = [_created_with_challenge(), StubResponse(200, PUBLISHED)]
        model.solver = [AGREE, AGREE]
        out = moltbook_post.approve(draft)
        sweep["outputs"].append(out)
        assert "after its verification challenge was answered" in out, out
        assert any(r["url"].endswith("/verify") for r in net.sent)

        # The immediate path: approval off, a turn whose only tool is the post.
        monkeypatch.setenv("ANAM_MOLTBOOK_APPROVAL_REQUIRED", "false")
        config.reload()
        model.tool_calls = [{"function": {"name": "moltbook_post", "arguments": dict(POST)}}]
        before = len(net.sent)
        now = _call(sweep, client, "turn posting now", "POST", "/api/chat",
                    json={"message": "Post it now."}, headers=header)
        assert now.status_code == 200
        assert [r["method"] for r in net.sent[before:]] == ["POST"], "posted immediately"
        monkeypatch.delenv("ANAM_MOLTBOOK_APPROVAL_REQUIRED")
        config.reload()

        upload = _call(sweep, client, "upload", "POST", "/api/upload", headers=header,
                       files={"file": ("ferns.txt", b"Notes on ferns.", "text/plain")})
        assert upload.status_code == 200, upload.text
        malformed = _call(sweep, client, "malformed token", "GET", "/api/me",
                          headers={"Authorization": "Bearer SWEEP-not-a-token"})
        assert malformed.status_code == 401
    return token


#: Malformed values for start-up: each is a dummy too, so a message quoting it would be seen.
MALFORMED_SESSION = "SWEEP-SESSION-short"
MALFORMED_BRAVE = "SWEEP-BRAVE-KEY-0000000001!"
PLACEHOLDER_BRAVE = "SWEEP-your-brave-key-000001"

MALFORMED_STARTUPS = {
    "session secret too short": _local_toml(session=MALFORMED_SESSION),
    "session secret missing": _local_toml(session=None),
    "brave key malformed": _local_toml(brave_key=MALFORMED_BRAVE),
    "brave key a placeholder": _local_toml(brave_key=PLACEHOLDER_BRAVE),
    "brave key not a string": _local_toml(brave_raw="brave_api_key = 123456789012345678901"),
    "brave key missing": _local_toml(brave_key=None),
}


def _startup_errors(sweep, monkeypatch) -> list[str]:
    errors = []
    good = config.config_dir()
    for label, local in MALFORMED_STARTUPS.items():
        monkeypatch.setenv("ANAM_CONFIG_DIR", str(_config_dir(sweep["factory"], local)))
        config.reload()
        with pytest.raises(config.ConfigError) as caught:
            with TestClient(create_app()):
                pass
        errors.append(f"{label}: {caught.value}")
    # The Moltbook key is not checked at start-up; its one accessor's refusal, collected too.
    monkeypatch.setenv("ANAM_MOLTBOOK_API_KEY", "")
    config.reload()
    with pytest.raises(config.ConfigError) as caught:
        config.moltbook_api_key()
    errors.append(f"moltbook key blank: {caught.value}")
    monkeypatch.delenv("ANAM_MOLTBOOK_API_KEY")
    monkeypatch.setenv("ANAM_CONFIG_DIR", str(good))
    config.reload()
    return errors


SECRETS = {"session secret": SESSION, "moltbook key": MOLTBOOK_KEY, "brave key": BRAVE_KEY,
           "typed password": PASSWORD, "wrong typed password": WRONG_PASSWORD,
           "malformed session secret": MALFORMED_SESSION, "malformed brave key": MALFORMED_BRAVE,
           "placeholder brave key": PLACEHOLDER_BRAVE}


def test_no_secret_appears_anywhere_but_where_it_must(sweep, monkeypatch):
    token = _drive(sweep, monkeypatch)
    sweep["outputs"].extend(_startup_errors(sweep, monkeypatch))
    result = backup.create_backup()
    assert Path(result.directory).is_relative_to(sweep["data"]), "the backup is searched too"
    secrets = {**SECRETS, "token": token}

    stored = _hits(_everything(sweep), secrets)
    assert stored == {("response body: login", "token")}, sorted(stored)

    outgoing = _outgoing(sweep, secrets)
    assert outgoing == {(f"{BRAVE_HOST} header X-Subscription-Token", "brave key"),
                        (f"{MOLTBOOK_HOST} header Authorization", "moltbook key")}, sorted(outgoing)
    # Each key went with every request to its own host, and the token went nowhere outside.
    brave_calls = [r for r in sweep["net"].sent if BRAVE_HOST in r["url"]]
    posts = [r for r in sweep["net"].sent if r["method"] == "POST"]
    assert brave_calls and all(
        r["headers"]["X-Subscription-Token"] == BRAVE_KEY for r in brave_calls)
    assert len(posts) == 6 and all(
        r["headers"]["Authorization"] == f"Bearer {MOLTBOOK_KEY}" for r in posts)
    assert sweep["logs"].lines, "logging was captured"
    assert len(sweep["outputs"]) == 4 + len(MALFORMED_STARTUPS) + 1


def test_config_as_dict_carries_no_secret(sweep):
    """Review finding 15 (fixed in Job V3): as_dict and section replace each secret."""
    shown = repr(config.as_dict())
    assert _hits([("config.as_dict()", shown)], SECRETS) == set()
    for name in ("auth", "moltbook", "search"):
        section = repr(config.section(name))
        assert _hits([(f"config.section({name!r})", section)], SECRETS) == set()


def test_redaction_says_a_secret_is_set_and_the_accessors_still_read_it(sweep):
    assert config.as_dict()["auth"]["session_secret"] == config.REDACTED
    assert config.section("moltbook")["api_key"] == config.REDACTED
    assert config.auth_session_secret() == SESSION
    assert config.moltbook_api_key() == MOLTBOOK_KEY
    assert config.as_dict()["auth"]["session_lifetime_days"] == config.get(
        "auth", "session_lifetime_days"), "only the secrets are replaced"


def test_config_as_dict_drops_the_brave_key(sweep):
    """The half of finding 15's area that holds today."""
    assert ("config.as_dict()", "brave key") not in _hits(
        [("config.as_dict()", repr(config.as_dict()))], SECRETS)


def test_a_send_whose_answer_echoes_the_authorization_header_stores_and_shows_no_key(
        sweep, monkeypatch):
    """Plan section 3's echoed-header case, review finding 27 (a strict xfail until Job V10): a
    server that echoes the header back in its error. Rows, backups, logs, approve()'s output."""
    with TestClient(create_app()):
        lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
        draft = _queue_draft(lyle)

        def echo(request):
            said = f"Bad request; you sent Authorization: {request['headers']['Authorization']}"
            return StubResponse(400, {"success": False, "error": said, "message": said,
                                      "hint": said, "detail": said})

        sweep["net"].moltbook_answers = [echo]
        sweep["outputs"].append(moltbook_post.approve(draft))
        listing = drafts.listing(include_decided=True)
    backup.create_backup()
    assert [r["send_state"] for r in listing] == ["failed"]
    assert _hits(_everything(sweep), {"moltbook key": MOLTBOOK_KEY}) == set()


def _echo(status=400):
    """An answer repeating the request's Authorization header in every message field."""
    def answer(request):
        said = f"Bad request; you sent Authorization: {request['headers']['Authorization']}"
        return StubResponse(status, {"success": False, "error": said, "message": said,
                                     "hint": said, "detail": said, "details": [{"message": said}],
                                     said: said})
    return answer


def test_a_verify_answer_echoing_the_header_stores_and_shows_no_key(sweep, monkeypatch):
    """Finding 27 on the verify call: the detail row, the Lyle note and approve()'s output."""
    with TestClient(create_app()):
        lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
        draft = _queue_draft(lyle)
        sweep["net"].moltbook_answers = [_created_with_challenge(), _echo(400)]
        sweep["model"].solver = [AGREE, AGREE]
        out = moltbook_post.approve(draft)
        sweep["outputs"].append(out)
    assert "NOT visible" in out and moltbook_post.KEY_REMOVED in out, out
    assert any(r["url"].endswith("/verify") for r in sweep["net"].sent)
    assert _hits(_everything(sweep), {"moltbook key": MOLTBOOK_KEY}) == set()


def test_an_immediate_post_whose_answer_echoes_the_header_tells_the_model_no_key(
        sweep, monkeypatch):
    """Finding 27 on the immediate path: the tool result the model reads quotes Moltbook's words
    (``MOLTBOOK_REFUSED``), and the row keeps them."""
    monkeypatch.setenv("ANAM_MOLTBOOK_APPROVAL_REQUIRED", "false")
    config.reload()
    with TestClient(create_app()):
        lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
        sweep["net"].moltbook_answers = [_echo(400)]
        result = registry.dispatch("moltbook_post", dict(POST), actor=lyle,
                                   attribution=AttributionContext(lyle.user_id),
                                   tools_this_turn=frozenset({"moltbook_post"}))
        sweep["outputs"].append(str(result.value))
        listing = drafts.listing(include_decided=True)
    assert str(result.value).startswith("Not posted: Moltbook refused it (400: ")
    assert moltbook_post.KEY_REMOVED in str(result.value)
    assert [r["send_state"] for r in listing] == ["failed"]
    assert _hits(_everything(sweep), {"moltbook key": MOLTBOOK_KEY}) == set()


def test_a_key_that_cannot_be_a_header_is_not_quoted_anywhere(sweep, monkeypatch):
    """Finding 27's other route: ``requests`` refuses a header value with a newline in it, and its
    error quotes the whole header. The real error is raised here (``prepare_headers``), so the
    test holds the message ``requests`` really writes. Nothing is sent; the row says why."""
    def invalid(request):
        from requests.models import PreparedRequest
        PreparedRequest().prepare_headers(
            {"Authorization": request["headers"]["Authorization"] + "\n"})
        raise AssertionError("requests accepted a header with a newline")

    with TestClient(create_app()):
        lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
        draft = _queue_draft(lyle)
        sweep["net"].moltbook_answers = [invalid]
        out = moltbook_post.approve(draft)
        sweep["outputs"].append(out)
        listing = drafts.listing(include_decided=True)
    assert out.endswith(f"NOT posted ({moltbook_post.KEY_NOT_A_HEADER}). It counts toward "
                        f"today's limit."), out
    assert [r["send_state"] for r in listing] == ["failed"]
    assert _hits(_everything(sweep), {"moltbook key": MOLTBOOK_KEY}) == set()


def test_scrub_replaces_the_key_in_every_string_of_an_answer():
    key = "DUMMY-KEY-1234"
    answer = {"error": f"Bearer {key}", key: [f"x{key}y", {"message": key}, 7, None, True],
              "n": 3}
    clean = moltbook_post._scrub(answer, key)
    assert key not in json.dumps(clean)
    assert clean == {"error": f"Bearer {moltbook_post.KEY_REMOVED}",
                     moltbook_post.KEY_REMOVED: [f"x{moltbook_post.KEY_REMOVED}y",
                                                 {"message": moltbook_post.KEY_REMOVED},
                                                 7, None, True],
                     "n": 3}
