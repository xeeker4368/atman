"""The five remaining on/off switches read as real booleans (Job V6 item 1).

``bool(get(...))`` read a quoted ``"false"`` in ``config/local.toml`` as **on**. These five now go
through ``config.typed_setting`` like ``[moltbook]``'s (``tests/test_config_types.py``), and
``config.check_switches`` stops startup on a bad one. Every test writes a scratch config folder.
"""

from __future__ import annotations

import logging
import shutil

import pytest
from fastapi.testclient import TestClient

from program import config
from program.api.app import create_app
from tests import conftest

SECRET = "test-signing-secret-that-is-long-enough"
MARKER = "a-value-that-must-never-be-shown-0123456789"

#: (section, key, accessor, the default that must not change, its ANAM_* variable)
SWITCHES = [
    ("comfyui", "enabled", "image_generation_enabled", True, "ANAM_COMFYUI_ENABLED"),
    ("corrections", "person_corrects_entity", "corrections_person_corrects_entity", False,
     "ANAM_CORRECTIONS_PERSON_CORRECTS_ENTITY"),
    ("search", "store_snippets", "search_store_snippets", False, None),
    ("notes", "enabled", "notes_enabled", False, "ANAM_NOTES_ENABLED"),
    ("retrieval", "expand_siblings", "retrieval_expand_siblings", True,
     "ANAM_RETRIEVAL_EXPAND_SIBLINGS"),
]
IDS = [f"{s}.{k}" for s, k, *_ in SWITCHES]


@pytest.fixture
def local(isolated_data_dir, monkeypatch):
    """A scratch config folder: the tracked defaults with each switch's line removed (so a
    missing key is really missing), plus a local.toml with ``body``. No ANAM_* override."""
    for *_, variable in SWITCHES:
        if variable:
            monkeypatch.delenv(variable, raising=False)

    def write(body: str, *, keep_defaults: bool = False) -> None:
        directory = isolated_data_dir / "config"
        directory.mkdir(exist_ok=True)
        shutil.copy2(conftest.TRACKED_CONFIG_DIR / "defaults.toml", directory / "defaults.toml")
        if not keep_defaults:
            _drop_switch_lines(directory / "defaults.toml")
        (directory / "local.toml").write_text(body + "\n")
        monkeypatch.setenv("ANAM_CONFIG_DIR", str(directory))
        config.reload()

    yield write
    config.reload()


def _drop_switch_lines(path):
    section, kept = None, []
    targets = {(s, k) for s, k, *_ in SWITCHES}
    for line in path.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped.strip("[]")
        key = stripped.split("=", 1)[0].strip() if "=" in stripped else None
        if (section, key) not in targets:
            kept.append(line)
    path.write_text("\n".join(kept) + "\n")


@pytest.mark.parametrize("section, key, accessor, default, variable", SWITCHES, ids=IDS)
@pytest.mark.parametrize("raw", ['"false"', '"true"', '"0"', '""', "0", "1", "1.5",
                                 f'"{MARKER}"'])
def test_a_switch_that_is_not_true_or_false_refuses_to_start(
        local, caplog, section, key, accessor, default, variable, raw):
    local(f"[{section}]\n{key} = {raw}")
    with caplog.at_level(logging.DEBUG), pytest.raises(config.ConfigError) as caught:
        config.check_switches()
    message = str(caught.value)
    assert f"{section}.{key}" in message and "true or false, unquoted" in message
    assert MARKER not in message and MARKER not in caplog.text, "described by type only"
    with pytest.raises(config.ConfigError):
        getattr(config, accessor)()  # never read as on


@pytest.mark.parametrize("section, key, accessor, default, variable", SWITCHES, ids=IDS)
@pytest.mark.parametrize("value", [True, False])
def test_real_booleans_pass_as_before(local, section, key, accessor, default, variable, value):
    local(f"[{section}]\n{key} = {str(value).lower()}")
    config.check_switches()
    assert getattr(config, accessor)() is value


def test_missing_switches_keep_their_defaults(local):
    local("")
    for section, key, *_ in SWITCHES:  # gone from both files; only a code fallback may remain
        fallback = config._FALLBACK.get(section, {}).get(key)
        assert config.get(section, key) == fallback, f"{section}.{key} should be missing here"
    config.check_switches()
    for _, _, accessor, default, _ in SWITCHES:
        assert getattr(config, accessor)() is default, accessor


def test_the_tracked_defaults_are_unchanged(local):
    local("", keep_defaults=True)
    config.check_switches()
    for _, _, accessor, default, _ in SWITCHES:
        assert getattr(config, accessor)() is default, accessor


@pytest.mark.parametrize("section, key, accessor, default, variable",
                         [s for s in SWITCHES if s[4]], ids=[i for s, i in zip(SWITCHES, IDS)
                                                             if s[4]])
def test_an_environment_override_is_still_parsed(local, monkeypatch, section, key, accessor,
                                                 default, variable):
    local("")
    monkeypatch.setenv(variable, "false" if default else "true")
    config.reload()
    config.check_switches()
    assert getattr(config, accessor)() is (not default)


@pytest.mark.parametrize("section, key", [(s, k) for s, k, *_ in SWITCHES], ids=IDS)
def test_a_quoted_false_for_a_switch_stops_the_server(local, monkeypatch, section, key):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    local(f'[{section}]\n{key} = "false"')
    with pytest.raises(config.ConfigError, match=f"{section}.{key}"):
        with TestClient(create_app()):
            pass
