"""The ``[moltbook]`` switches and ceilings must be real booleans and whole numbers (Job R).

A quoted ``"false"`` in ``config/local.toml`` stays text under TOML, and ``bool("false")`` is
``True``, so ``bool(get(...))`` turned Moltbook reading and posting **on** (found 2026-12-19,
``docs/RESEARCH_DESIGN.md`` R16). ``config.typed_setting`` never converts: anything but the exact
type stops startup, naming the setting and the type expected, and never the value. Every config
here is a scratch directory written by the test.
"""

from __future__ import annotations

import logging
import shutil

import pytest
from fastapi.testclient import TestClient

from program import config
from program.api.app import create_app
from tests import conftest

BOOLS = ("enabled", "posting_enabled", "approval_required")
INTS = ("posts_per_day", "max_pending")
DUMMY_KEY = "moltbook_sk_" + "Z9" * 16
SECRET = "test-signing-secret-that-is-long-enough"


@pytest.fixture
def local(isolated_data_dir, monkeypatch):
    """Write a scratch local.toml beside the tracked defaults, with no ANAM_MOLTBOOK_* override
    in the way (the autouse fixture sets two, which would win over the file)."""
    monkeypatch.delenv("ANAM_MOLTBOOK_ENABLED", raising=False)
    monkeypatch.delenv("ANAM_MOLTBOOK_API_KEY", raising=False)

    def write(body: str) -> None:
        directory = isolated_data_dir / "config"
        directory.mkdir(exist_ok=True)
        shutil.copy2(conftest.TRACKED_CONFIG_DIR / "defaults.toml", directory / "defaults.toml")
        (directory / "local.toml").write_text(
            f'[moltbook]\napi_key = "{DUMMY_KEY}"\n{body}\n')
        monkeypatch.setenv("ANAM_CONFIG_DIR", str(directory))
        config.reload()

    yield write
    config.reload()


@pytest.mark.parametrize("key", BOOLS)
@pytest.mark.parametrize("raw", ['"false"', '"true"', '"0"', '""', "0", "1", "1.5"])
def test_a_boolean_that_is_not_true_or_false_refuses_to_start(local, key, raw, caplog):
    local(f"{key} = {raw}")
    with caplog.at_level(logging.DEBUG), pytest.raises(config.ConfigError) as caught:
        config.check_moltbook()
    message = str(caught.value)
    assert f"moltbook.{key}" in message
    assert "true or false, unquoted" in message
    assert DUMMY_KEY not in message and DUMMY_KEY not in caplog.text


@pytest.mark.parametrize("key", BOOLS)
def test_a_quoted_false_never_reads_as_on(local, key):
    """The fail-open itself: the accessor raises rather than returning True."""
    local(f'{key} = "false"')
    accessor = {"enabled": config.moltbook_enabled,
                "posting_enabled": lambda: config.typed_setting(
                    "moltbook", "posting_enabled", False, bool),
                "approval_required": config.moltbook_approval_required}[key]
    with pytest.raises(config.ConfigError):
        accessor()


def test_a_quoted_false_for_enabled_stops_the_server(local, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    local('enabled = "false"')
    with pytest.raises(config.ConfigError, match="moltbook.enabled"):
        with TestClient(create_app()):
            pass


def test_posting_enabled_is_checked_even_while_enabled_is_off(local):
    local('enabled = false\nposting_enabled = "false"')
    with pytest.raises(config.ConfigError, match="moltbook.posting_enabled"):
        config.check_moltbook()


@pytest.mark.parametrize("enabled", ["true", "false"])
@pytest.mark.parametrize("posting", ["true", "false"])
@pytest.mark.parametrize("approval", ["true", "false"])
def test_real_booleans_pass_as_before(local, enabled, posting, approval):
    local(f"enabled = {enabled}\nposting_enabled = {posting}\napproval_required = {approval}")
    config.check_moltbook()
    assert config.moltbook_enabled() is (enabled == "true")
    assert config.moltbook_posting_enabled() is (enabled == "true" and posting == "true")
    assert config.moltbook_approval_required() is (approval == "true")


@pytest.mark.parametrize("key", INTS)
def test_whole_numbers_pass(local, key):
    local(f"{key} = 4")
    config.check_moltbook()
    accessor = {"posts_per_day": config.moltbook_posts_per_day,
                "max_pending": config.moltbook_max_pending}[key]
    assert accessor() == 4


@pytest.mark.parametrize("key", INTS)
@pytest.mark.parametrize("raw", ['"3"', "1.5", "true", "false", '""'])
def test_a_number_that_is_not_a_whole_number_refuses_to_start(local, key, raw, caplog):
    local(f"{key} = {raw}")
    with caplog.at_level(logging.DEBUG), pytest.raises(config.ConfigError) as caught:
        config.check_moltbook()
    message = str(caught.value)
    assert f"moltbook.{key}" in message
    assert "a whole number, unquoted" in message
    assert DUMMY_KEY not in message and DUMMY_KEY not in caplog.text


@pytest.mark.parametrize("key", INTS)
def test_the_minimum_still_holds(local, key):
    local(f"{key} = 0")
    with pytest.raises(config.ConfigError, match=f"moltbook.{key} is 0"):
        config.check_moltbook()


def test_missing_keys_keep_their_defaults(local):
    local("")
    config.check_moltbook()
    assert config.moltbook_enabled() is False
    assert config.moltbook_posting_enabled() is False
    assert config.moltbook_approval_required() is True
    assert config.moltbook_posts_per_day() == 1
    assert config.moltbook_max_pending() == 3


def test_a_message_never_carries_the_configured_value(local):
    """The value is described by its type only, so a stray secret pasted into a switch never
    reaches a message."""
    local(f'enabled = "{DUMMY_KEY}"')
    with pytest.raises(config.ConfigError) as caught:
        config.check_moltbook()
    assert DUMMY_KEY not in str(caught.value)
    assert "quoted text" in str(caught.value)


def test_environment_values_still_parse_as_before(local, monkeypatch):
    local("")
    monkeypatch.setenv("ANAM_MOLTBOOK_ENABLED", "false")
    monkeypatch.setenv("ANAM_MOLTBOOK_POSTS_PER_DAY", "2")
    config.reload()
    config.check_moltbook()
    assert config.moltbook_enabled() is False
    assert config.moltbook_posts_per_day() == 2


def test_the_helper_takes_only_bool_or_int():
    with pytest.raises(TypeError):
        config.typed_setting("moltbook", "enabled", False, str)


def test_every_reader_goes_through_the_checked_accessors():
    """No module outside config.py reads these keys with get() directly."""
    import re
    from pathlib import Path

    root = Path(config.PROJECT_ROOT)
    pattern = re.compile(
        r"""get\(\s*["']moltbook["']\s*,\s*["'](enabled|posting_enabled|approval_required"""
        r"""|posts_per_day|max_pending)["']""")
    offenders = []
    for folder in ("program", "scripts"):
        for path in (root / folder).rglob("*.py"):
            if path.name == "config.py" and path.parent.name == "program":
                continue
            if pattern.search(path.read_text()):
                offenders.append(str(path.relative_to(root)))
    assert offenders == []
    source = (root / "program" / "config.py").read_text()
    assert not re.search(r"""bool\(get\(\s*["']moltbook""", source)
    assert not re.search(r"""int\(get\(\s*["']moltbook["']\s*,\s*["'](posts_per_day|max_pending)""",
                         source)
