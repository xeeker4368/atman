"""Layered configuration: defaults.toml -> local.toml -> ANAM_* environment.

Resolution order, lowest precedence first:

1. ``config/defaults.toml``  — checked in, the documented baseline.
2. ``config/local.toml``     — gitignored, this machine's overrides.
3. ``ANAM_*`` env vars       — highest precedence, one variable per key.

**Values are read through accessor functions, resolved at call time.** There are
no module-level constants for callers to import. This is the single most
important property of this module and it is not stylistic.

The reference build exposed its configuration as module-level constants. A
caller writing ``from config import CHROMA_DIR`` bound a *separate* name in its
own module, so patching ``config.CHROMA_DIR`` in a test never reached it and
every default kept pointing at the real store. That is the direct cause of its
test suite writing into the production store for weeks without anything failing.
Call-time resolution closes that structurally rather than by convention.

**Scope: bootstrap defaults only.** Once the settings table exists (Phase 1),
it is authoritative at runtime for any key it holds a row for. This module then
serves two things: keys the settings table never owns — data paths, ports, the
Ollama host, anything needed before the database can be opened — and the seed
value for a settings-backed key that has no row yet. Nothing should read from
both this module and the settings store at request time.
"""

from __future__ import annotations

import ipaddress
import os
import re
import tomllib
import urllib.parse
from copy import deepcopy
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Baseline used when config/defaults.toml is missing or partial. Keeping it here
# means the application still starts from a checkout with no config directory,
# and gives defaults.toml something to be diffed against.
_FALLBACK: dict[str, Any] = {
    "paths": {
        "data_dir": "data",
        "workspace_dir": "workspace",
        "backup_dir": "backups",
        "artifact_dir": "data/artifacts",
    },
    "api": {
        "host": "127.0.0.1",
        "port": 8000,
    },
    "ollama": {
        "host": "http://localhost:11434",
        "timeout_seconds": 300,
    },
    "models": {
        "chat": "gemma4:26b",
        "embedding": "nomic-embed-text",
    },
    "model_options": {
        "num_ctx": 32768,
        "temperature": 0.35,
        "think": False,
    },
    "conversations": {
        "idle_close_minutes": 15,
        "in_flight_grace_minutes": 41,
    },
    "chat": {
        "max_message_chars": 50_000,
    },
    "agent": {
        "max_iterations": 5,
        "tool_budget_seconds": 120.0,
        "max_tool_result_chars": 4000,
    },
    "tools": {
        "default_timeout_seconds": 30.0,
    },
    "searxng": {
        "url": "http://127.0.0.1:8080",
        "timeout_seconds": 10.0,
        "max_results": 6,
    },
    "moltbook": {
        # No api_key here on purpose: it is a secret with no default, set only in
        # config/local.toml or ANAM_MOLTBOOK_API_KEY. The read tools never send it.
        "enabled": False,
        "base_url": "https://www.moltbook.com/api/v1",
        "timeout_seconds": 10.0,
        "read_post_deadline_seconds": 20.0,
        "max_results": 5,
        # Posting (Phase 8; docs/MOLTBOOK_POST_DESIGN.md P1, decisions #50 and #57).
        "posting_enabled": False,
        "approval_required": True,
        "posts_per_day": 1,
        "max_pending": 3,
        # Where a post with no submolt goes (Job L: Moltbook requires one).
        "default_submolt": "general",
        # Job M: one reading of a verification challenge by the local model.
        "solver_timeout_seconds": 25.0,
    },
    "notes": {
        "enabled": False,
        "approval_required": True,  # settings-backed; the decision path ignores this seed
        "max_results": 5,
        "max_subject_chars": 60,
        "max_text_chars": 639,      # derived; see config/defaults.toml
        "min_quote_words": 4,
        "min_fragment_words": 3,
    },
    "ingestion": {
        "max_upload_bytes": 10_000_000,
        "max_extracted_chars": 1_000_000,
    },
    "web_fetch": {
        "total_timeout_seconds": 20.0,
        "max_redirects": 3,
        "max_download_bytes": 2_000_000,
        "max_text_chars": 3500,
    },
    "chunking": {
        "target_chars": 2500,
        "max_turns": 8,
    },
    "database": {
        "busy_timeout_seconds": 10,
        "write_retry_deadline_seconds": 30.0,
        "write_retry_base_delay_seconds": 0.05,
    },
    "retrieval": {
        "rrf_k": 60,
        "candidates_per_leg": 50,
        "top_k": 7,
        "best_per_leg": 1,
        # Unset by design (task 1.5, D4). None, not a low number.
        "vector_distance_floor": None,
        "lexical_score_floor": None,
        "expand_siblings": True,
        "max_siblings_per_hit": 3,
        "render_corrections": True,  # settings-backed (piece 3.1b)
    },
    "history": {
        "chars_per_token": 4.0,
        "message_overhead_tokens": 4,
        "output_reserve_tokens": 2048,
        "safety_margin_tokens": 512,
    },
    "embedding": {
        "expected_dimension": 768,
        "max_input_chars": 5000,
    },
    "auth": {
        # No session_secret here on purpose: it is bootstrap-only and has no
        # default. An absent secret must fail startup, not fall back to a
        # value every checkout of this repo would share (A1.3).
        "session_lifetime_days": 30,
        "scrypt_n": 65536,
        "scrypt_r": 8,
        "scrypt_p": 1,
        "login_max_attempts_per_minute": 5,
    },
    "app": {
        "timezone": "America/New_York",
    },
}

# Env var -> (section, key, coercion). One variable per key, named explicitly
# rather than derived, so the full set of overrides is greppable from one place.
_ENV_MAP: dict[str, tuple[str, str, str]] = {
    "ANAM_DATA_DIR": ("paths", "data_dir", "str"),
    "ANAM_WORKSPACE_DIR": ("paths", "workspace_dir", "str"),
    "ANAM_BACKUP_DIR": ("paths", "backup_dir", "str"),
    "ANAM_ARTIFACT_DIR": ("paths", "artifact_dir", "str"),
    "ANAM_INGESTION_MAX_UPLOAD_BYTES": ("ingestion", "max_upload_bytes", "int"),
    "ANAM_INGESTION_MAX_EXTRACTED_CHARS": (
        "ingestion", "max_extracted_chars", "int",
    ),
    "ANAM_CHAT_MAX_MESSAGE_CHARS": ("chat", "max_message_chars", "int"),
    "ANAM_API_HOST": ("api", "host", "str"),
    "ANAM_API_PORT": ("api", "port", "int"),
    "ANAM_COMFYUI_ENABLED": ("comfyui", "enabled", "bool"),
    "ANAM_CORRECTIONS_PERSON_CORRECTS_ENTITY": (
        "corrections", "person_corrects_entity", "bool"),
    "ANAM_COMFYUI_HOST": ("comfyui", "host", "str"),
    "ANAM_COMFYUI_TIMEOUT_SECONDS": ("comfyui", "timeout_seconds", "float"),
    "ANAM_OLLAMA_HOST": ("ollama", "host", "str"),
    "ANAM_OLLAMA_TIMEOUT_SECONDS": ("ollama", "timeout_seconds", "int"),
    "ANAM_CHAT_MODEL": ("models", "chat", "str"),
    "ANAM_EMBED_MODEL": ("models", "embedding", "str"),
    "ANAM_MODEL_NUM_CTX": ("model_options", "num_ctx", "int"),
    "ANAM_MODEL_TEMPERATURE": ("model_options", "temperature", "float"),
    "ANAM_MODEL_THINK": ("model_options", "think", "bool"),
    "ANAM_IDLE_CLOSE_MINUTES": ("conversations", "idle_close_minutes", "int"),
    "ANAM_IN_FLIGHT_GRACE_MINUTES": ("conversations", "in_flight_grace_minutes", "int"),
    "ANAM_AGENT_MAX_ITERATIONS": ("agent", "max_iterations", "int"),
    "ANAM_AGENT_TOOL_BUDGET_SECONDS": ("agent", "tool_budget_seconds", "float"),
    "ANAM_AGENT_MAX_TOOL_RESULT_CHARS": ("agent", "max_tool_result_chars", "int"),
    "ANAM_TOOL_DEFAULT_TIMEOUT_SECONDS": ("tools", "default_timeout_seconds", "float"),
    "ANAM_SEARXNG_URL": ("searxng", "url", "str"),
    "ANAM_SEARXNG_TIMEOUT_SECONDS": ("searxng", "timeout_seconds", "float"),
    "ANAM_SEARXNG_MAX_RESULTS": ("searxng", "max_results", "int"),
    "ANAM_MOLTBOOK_API_KEY": ("moltbook", "api_key", "str"),
    "ANAM_MOLTBOOK_ENABLED": ("moltbook", "enabled", "bool"),
    "ANAM_MOLTBOOK_BASE_URL": ("moltbook", "base_url", "str"),
    "ANAM_MOLTBOOK_TIMEOUT_SECONDS": ("moltbook", "timeout_seconds", "float"),
    "ANAM_MOLTBOOK_READ_POST_DEADLINE_SECONDS": (
        "moltbook", "read_post_deadline_seconds", "float",
    ),
    "ANAM_MOLTBOOK_MAX_RESULTS": ("moltbook", "max_results", "int"),
    "ANAM_MOLTBOOK_POSTING_ENABLED": ("moltbook", "posting_enabled", "bool"),
    "ANAM_MOLTBOOK_APPROVAL_REQUIRED": ("moltbook", "approval_required", "bool"),
    "ANAM_MOLTBOOK_POSTS_PER_DAY": ("moltbook", "posts_per_day", "int"),
    "ANAM_MOLTBOOK_MAX_PENDING": ("moltbook", "max_pending", "int"),
    "ANAM_MOLTBOOK_DEFAULT_SUBMOLT": ("moltbook", "default_submolt", "str"),
    "ANAM_MOLTBOOK_SOLVER_TIMEOUT_SECONDS": ("moltbook", "solver_timeout_seconds", "float"),
    "ANAM_NOTES_ENABLED": ("notes", "enabled", "bool"),
    "ANAM_WEB_FETCH_TOTAL_TIMEOUT_SECONDS": (
        "web_fetch", "total_timeout_seconds", "float",
    ),
    "ANAM_WEB_FETCH_MAX_REDIRECTS": ("web_fetch", "max_redirects", "int"),
    "ANAM_WEB_FETCH_MAX_DOWNLOAD_BYTES": ("web_fetch", "max_download_bytes", "int"),
    "ANAM_WEB_FETCH_MAX_TEXT_CHARS": ("web_fetch", "max_text_chars", "int"),
    "ANAM_CHUNK_TARGET_CHARS": ("chunking", "target_chars", "int"),
    "ANAM_CHUNK_MAX_TURNS": ("chunking", "max_turns", "int"),
    "ANAM_DB_BUSY_TIMEOUT_SECONDS": ("database", "busy_timeout_seconds", "int"),
    "ANAM_DB_WRITE_RETRY_DEADLINE_SECONDS": (
        "database", "write_retry_deadline_seconds", "float",
    ),
    "ANAM_DB_WRITE_RETRY_BASE_DELAY_SECONDS": (
        "database", "write_retry_base_delay_seconds", "float",
    ),
    "ANAM_RETRIEVAL_RRF_K": ("retrieval", "rrf_k", "int"),
    "ANAM_RETRIEVAL_TOP_K": ("retrieval", "top_k", "int"),
    "ANAM_RETRIEVAL_BEST_PER_LEG": ("retrieval", "best_per_leg", "int"),
    "ANAM_RETRIEVAL_CANDIDATES_PER_LEG": ("retrieval", "candidates_per_leg", "int"),
    "ANAM_RETRIEVAL_VECTOR_FLOOR": ("retrieval", "vector_distance_floor", "float"),
    "ANAM_RETRIEVAL_LEXICAL_FLOOR": ("retrieval", "lexical_score_floor", "float"),
    "ANAM_RETRIEVAL_EXPAND_SIBLINGS": ("retrieval", "expand_siblings", "bool"),
    "ANAM_HISTORY_CHARS_PER_TOKEN": ("history", "chars_per_token", "float"),
    "ANAM_HISTORY_OUTPUT_RESERVE_TOKENS": (
        "history", "output_reserve_tokens", "int",
    ),
    "ANAM_HISTORY_SAFETY_MARGIN_TOKENS": (
        "history", "safety_margin_tokens", "int",
    ),
    "ANAM_AUTH_SESSION_SECRET": ("auth", "session_secret", "str"),
    "ANAM_AUTH_SESSION_LIFETIME_DAYS": ("auth", "session_lifetime_days", "int"),
    "ANAM_AUTH_SCRYPT_N": ("auth", "scrypt_n", "int"),
    "ANAM_AUTH_SCRYPT_R": ("auth", "scrypt_r", "int"),
    "ANAM_AUTH_SCRYPT_P": ("auth", "scrypt_p", "int"),
    "ANAM_AUTH_LOGIN_MAX_ATTEMPTS_PER_MINUTE": (
        "auth", "login_max_attempts_per_minute", "int",
    ),
    "ANAM_TIMEZONE": ("app", "timezone", "str"),
}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(ValueError):
    """Raised when a configuration value cannot be parsed."""


def _kind_of(value: Any) -> str:
    """A value's type in plain words, for an error. Never the value itself: a message built here
    may name a setting whose neighbours are secrets, so it carries no configured text at all."""
    if isinstance(value, bool):
        return "true or false"
    if isinstance(value, int):
        return "a whole number"
    if isinstance(value, float):
        return "a decimal number"
    if isinstance(value, str):
        return "quoted text"
    return f"a {type(value).__name__}"


def typed_setting(section: str, key: str, default: Any, expected: type) -> Any:
    """One setting, required to be exactly ``expected`` (``bool`` or ``int``), or ``ConfigError``.

    TOML keeps a quoted ``"false"`` as text, and ``bool("false")`` is ``True``, so reading a switch
    with ``bool(get(...))`` turned a quoted "false" into **on** (found 2026-12-19,
    ``docs/RESEARCH_DESIGN.md`` R16). This never converts: a boolean must be ``true`` or ``false``
    unquoted, and a whole number must be an unquoted integer (not a bool, not text, not a decimal).
    Anything else raises, naming the setting and the type expected, and **never the value**. A
    missing key gives ``default``. ``ANAM_*`` values are already parsed by ``_coerce``. Shared:
    the ``[research]`` settings (R16) are meant to use it too.
    """
    value = get(section, key, default)
    if expected is bool:
        ok, wanted = isinstance(value, bool), "true or false, unquoted"
    elif expected is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
        wanted = "a whole number, unquoted (for example 3)"
    else:
        raise TypeError(f"typed_setting checks bool or int, not {expected!r}")
    if not ok:
        raise ConfigError(
            f"{section}.{key} must be {wanted}, but the configuration gives {_kind_of(value)}. "
            f"Nothing is guessed: fix the setting (config/local.toml, or its ANAM_* variable) "
            f"and restart."
        )
    return value


def config_dir() -> Path:
    """Directory holding defaults.toml and local.toml."""
    override = os.getenv("ANAM_CONFIG_DIR")
    return Path(override) if override else PROJECT_ROOT / "config"


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _refused(source: str, wanted: str) -> ConfigError:
    """An ``ANAM_*`` value that does not parse. Names the variable and the type wanted, **never
    the value** (review finding 24): a value in the wrong variable may be a key, and this message
    reaches the terminal and the log. ``typed_setting`` keeps the same rule."""
    return ConfigError(
        f"{source} must be {wanted}, but its value is not (the value is not shown). "
        f"Fix the variable and restart.")


def _parse_bool(raw: str, source: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    raise _refused(source, "a boolean")


def _coerce(raw: str, kind: str, source: str) -> Any:
    if kind == "int":
        try:
            return int(raw)
        except ValueError:
            raise _refused(source, "an integer") from None
    if kind == "float":
        try:
            return float(raw)
        except ValueError:
            raise _refused(source, "a number") from None
    if kind == "bool":
        return _parse_bool(raw, source)
    return raw


def _apply_env(config: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(config)
    for env_name, (section, key, kind) in _ENV_MAP.items():
        raw = os.getenv(env_name)
        if raw is None:
            continue
        result.setdefault(section, {})[key] = _coerce(raw, kind, env_name)
    return result


def _load() -> dict[str, Any]:
    merged = deepcopy(_FALLBACK)
    merged = _deep_merge(merged, _read_toml(config_dir() / "defaults.toml"))
    merged = _deep_merge(merged, _read_toml(config_dir() / "local.toml"))
    # The Brave key never enters the merged configuration: brave_api_key() reads it from
    # local.toml itself, so nothing that reads or dumps this dict can reach it (#38, #39).
    if isinstance(merged.get("search"), dict):
        merged["search"].pop(BRAVE_KEY_NAME, None)
    return _apply_env(merged)


_cache: dict[str, Any] | None = None


def _config() -> dict[str, Any]:
    global _cache
    if _cache is None:
        _cache = _load()
    return _cache


def reload() -> None:
    """Drop the cached configuration so the next read re-resolves all layers.

    Used by tests after changing the environment. Not a runtime hot-reload
    mechanism — that is the settings store's job from Phase 1 onward.
    """
    global _cache
    _cache = None


def get(section: str, key: str, default: Any = None) -> Any:
    """Return one configuration value, resolving all layers at call time."""
    return _config().get(section, {}).get(key, default)


#: Settings whose values are secrets, as ``(section, key)``: never in what :func:`section` or
#: :func:`as_dict` return (review finding 15). An explicit list, not a name rule: ``*token*``
#: would hide ``chars_per_token``. The Brave key is not here because it never enters the
#: merged configuration (``_load``). The accessors that need a secret
#: (``auth_session_secret``, ``moltbook_api_key``) read it through :func:`get`.
SECRET_SETTINGS = frozenset({("auth", "session_secret"), ("moltbook", "api_key")})

#: What a secret's value is replaced with: says that it is set, and nothing about it.
REDACTED = "(set; not shown)"


def _redact(name: str, values: dict[str, Any]) -> dict[str, Any]:
    """``values`` (a copy of section ``name``) with each secret's value replaced."""
    for section_name, key in SECRET_SETTINGS:
        if section_name == name and key in values:
            values[key] = REDACTED
    return values


def section(name: str) -> dict[str, Any]:
    """Return a copy of one configuration section, secrets replaced by :data:`REDACTED`."""
    value = _config().get(name, {})
    return _redact(name, deepcopy(value)) if isinstance(value, dict) else {}


def as_dict() -> dict[str, Any]:
    """Return the whole resolved configuration, secrets replaced by :data:`REDACTED`. For
    diagnostics."""
    whole = deepcopy(_config())
    return {name: _redact(name, value) if isinstance(value, dict) else value
            for name, value in whole.items()}


def _resolve_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else PROJECT_ROOT / path


def data_dir() -> Path:
    """Runtime data directory. Bootstrap-only — never settings-backed."""
    return _resolve_path(get("paths", "data_dir", "data"))


def workspace_dir() -> Path:
    """Workspace root for artifacts. Bootstrap-only."""
    return _resolve_path(get("paths", "workspace_dir", "workspace"))


def artifact_dir() -> Path:
    """Where uploaded files are stored. Separate from workspace/ on purpose.

    ``workspace/`` is the entity's own output (decision #10's creative writing);
    this holds files people hand it. Keeping them apart means the go-live wipe
    and the governance blocklist can treat them differently without unpicking
    one directory.
    """
    return _resolve_path(get("paths", "artifact_dir", "data/artifacts"))


def backup_dir() -> Path:
    """Backup destination root. Bootstrap-only."""
    return _resolve_path(get("paths", "backup_dir", "backups"))


def backup_keep() -> int:
    """How many backups ``scripts.backup --prune`` keeps (decision #55). Bootstrap-only."""
    value = int(get("backup", "keep", 7))
    if value < 1:
        raise ConfigError(f"backup.keep is {value}; it must be at least 1.")
    return value


def api_host() -> str:
    return get("api", "host", "127.0.0.1")


def api_port() -> int:
    return int(get("api", "port", 8000))


def timezone() -> str:
    return get("app", "timezone", "America/New_York")


# --- Models -----------------------------------------------------------------
#
# Seed values for settings-backed keys. From Phase 1 task 1.11 the settings
# table is authoritative at runtime for any key it holds a row for; these are
# what the system uses until it does. See the module docstring.


def _settings_first(section_name: str, key: str, default: Any = None) -> Any:
    """Resolve one key settings-table-first, falling back to the layered config.

    **This is what makes this module's "bootstrap defaults only" scope real
    rather than aspirational.** Task 1.11 (decision #8) makes the settings table
    authoritative at runtime for any key it holds a row for; every accessor
    below goes through here, so an existing caller of ``chat_model()`` picks up
    a live setting change with no restart and no code change.

    Deliberately *not* wired into ``get()`` or ``section()``. Those stay pure
    layered-config reads: the settings store calls ``get()`` for its own
    fallback, so delegating there would recurse. It also keeps the boundary
    legible — a key is settings-backed because it appears in the store's
    registry, not because of which reader happened to be used.

    The import is function-local: ``program.settings.store`` reaches
    ``program.memory.db``, which imports this module.
    """
    from program.settings import store

    return store.resolve(section_name, key, get(section_name, key, default))


def ollama_host() -> str:
    """Bootstrap-only, per this module's docstring — not settings-backed.

    Flagged rather than settled: ``docs/DECISIONS.md`` #9's Check/Verify button implies
    external-connection settings belong in the panel. See the settings
    registry's note and the task 1.11 changelog.
    """
    return get("ollama", "host", "http://localhost:11434")


def ollama_timeout_seconds() -> int:
    return int(_settings_first("ollama", "timeout_seconds", 300))


def chat_model() -> str:
    return _settings_first("models", "chat")


def chat_keep_alive() -> str | int | None:
    """``keep_alive`` for calls to the chat model, or ``None`` to send nothing.

    Absent or empty means unset: no ``keep_alive`` is sent and Ollama's own default
    applies, as before this key existed. There is no default here on purpose; the
    operator sets it in ``local.toml``. A string is passed through as Ollama reads it
    (``"30m"``, ``"-1"``); an integer is seconds (``-1`` keeps the model loaded).
    """
    raw = get("ollama", "chat_keep_alive")
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw.strip() or None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    raise ValueError(
        f"ollama.chat_keep_alive is {raw!r}; it must be a string such as \"30m\" "
        f"or a whole number of seconds."
    )


def embed_model() -> str:
    return _settings_first("models", "embedding")


def model_options() -> dict[str, Any]:
    """Options sent with a chat request.

    Each key resolves settings-table-first, so a temperature change in the admin
    panel reaches the next request without a restart.

    ``think`` is returned alongside the rest but belongs at the top level of the
    Ollama payload rather than inside ``options`` — the client separates them.
    """
    options = section("model_options")
    return {
        key: _settings_first("model_options", key, value)
        for key, value in options.items()
    }


#: Hard floor on the in-flight grace, in minutes.
#:
#: **Derived, not chosen.** 40 s to persist the user message + 300 s for the
#: retrieval embedding + 5 x 300 s of model calls + **45 s for the fabrication
#: gate's classifier call** + 120 s of tool execution + 40 s to persist the reply
#: = 2045 s = 34.1 min, rounded up. *The classifier term was 300 s — the ceiling
#: it inherited from ``ollama.timeout_seconds`` — until revision 3 gave it its
#: own derived 45 s. The floor is flat across that range: it is 2000 + T, so any
#: T up to 100 s rounds to 35.* Every term is a ceiling some other setting
#: enforces — ``database.write_retry_deadline_seconds`` plus
#: ``database.busy_timeout_seconds``, ``ollama.timeout_seconds``,
#: ``agent.max_iterations`` and ``agent.tool_budget_seconds`` — because a
#: slow-but-not-timed-out turn still has to fit underneath. The full derivation,
#: including the measured-timings cross-check, is in ``config/defaults.toml``
#: under ``[conversations]``, and ``tests/test_idle.py`` recomputes it from the
#: live values so it cannot drift from the loop's limits.
#:
#: Configuring below it raises rather than clamping: a silently clamped value
#: hides that the operator asked for something unsafe, and this is the setting
#: where unsafe means closing a conversation while the model is still answering.
IN_FLIGHT_GRACE_FLOOR_MINUTES = 35


def idle_close_minutes() -> int:
    """Idle window for a conversation whose last turn completed."""
    return int(get("conversations", "idle_close_minutes", 15))


def in_flight_grace_minutes() -> int:
    """Idle window for a conversation whose last message is unanswered.

    Raises rather than clamping when configured below the floor.
    """
    value = int(get("conversations", "in_flight_grace_minutes", 41))
    if value < IN_FLIGHT_GRACE_FLOOR_MINUTES:
        raise ConfigError(
            f"conversations.in_flight_grace_minutes is {value}, below the "
            f"{IN_FLIGHT_GRACE_FLOOR_MINUTES}-minute floor. That floor is a "
            f"correctness constraint, not a preference: a worst-case agent-loop "
            f"turn is bounded at {IN_FLIGHT_GRACE_FLOOR_MINUTES} minutes by "
            f"agent.max_iterations, ollama.timeout_seconds and "
            f"agent.tool_budget_seconds, and a shorter window would close a "
            f"conversation while the model was still answering it."
        )
    return value


# --- Agent loop (task 2.2) --------------------------------------------------
#
# BOOTSTRAP-ONLY, deliberately: none of these is registered in settings.store,
# for the reason chunking, history and idle-close values are not. The
# in-flight-grace floor above is *derived* from max_iterations and
# tool_budget_seconds, so a panel that could raise either at runtime could
# invalidate the floor without touching it — and the floor is the thing that
# stops a conversation being closed mid-turn.


def agent_max_iterations() -> int:
    """Model calls allowed in one turn, the ``L`` in the idle-close floor.

    The last of them is always made with no tools attached, so it cannot ask
    for another round: the loop is guaranteed to end in an answer rather than
    in a truncated tool call.
    """
    value = int(get("agent", "max_iterations", 5))
    if value < 1:
        raise ConfigError(
            f"agent.max_iterations is {value}; it must be at least 1. A turn "
            f"with no model call produces no answer."
        )
    return value


def classifier_model() -> str:
    """The model the integrity classifier runs on.

    Empty means *inherit* ``models.chat``. Pinning it exists because of a
    measured failure, not a hypothetical: under ``muse-glimmer:30b`` the gate
    returned empty content on 21 of 21 calls and every verdict became
    ``unavailable`` — changing the chat model silently disabled the checker.
    Bootstrap-only, like the other keys the in-flight grace floor depends on.
    """
    return str(get("integrity", "classifier_model", "") or "").strip() or chat_model()


def classifier_num_predict() -> int:
    """Output token budget for one classification call.

    **Measured, not chosen.** A budget below what a verdict costs does not
    truncate the verdict — it returns empty content, which reads as an
    unparseable reply and becomes ``unavailable``. See the task 3.6c changelog
    for the measurement this value comes from.
    """
    value = int(get("integrity", "classifier_num_predict", 120))
    if value <= 0:
        raise ConfigError(
            f"integrity.classifier_num_predict is {value}; it must be positive. "
            f"A non-positive budget makes every verdict unavailable."
        )
    return value


def classifier_timeout_seconds() -> float:
    """Ceiling on one classification call.

    Derived (revision 3, O10): 2x the worst *measured* call, 21.5 s cold from
    disk, giving 45 s. The doubling is the only judgment in the chain and covers
    a second resident model slowing the load. Bootstrap-only and deliberately
    not settings-backed: ``IN_FLIGHT_GRACE_FLOOR_MINUTES`` is derived from it,
    and a live-editable value underneath a correctness floor is how that floor
    quietly stops holding.
    """
    value = float(get("integrity", "classifier_timeout_seconds", 45.0))
    if value <= 0:
        raise ConfigError(
            f"integrity.classifier_timeout_seconds is {value}; it must be "
            f"positive."
        )
    return value


def classifier_temperature() -> float:
    """Sampling temperature for every classification call (piece 3.1, ruling of 2026-10-04).

    Pinned, so a verdict no longer depends on the chat temperature: before this the classifier
    inherited ``model_options.temperature``, a live setting, and a change made for
    conversation silently changed how every reply and correction was judged. 0 is the ruling;
    at 0 a rate is not estimated by repeating a prompt (``AGENTS.md``, "When the classifier
    runs at temperature 0"). Bootstrap-only, like the other ``integrity`` keys.
    """
    value = float(get("integrity", "classifier_temperature", 0.0))
    if value < 0:
        raise ConfigError(
            f"integrity.classifier_temperature is {value}; it must not be negative."
        )
    return value


def agent_tool_budget_seconds() -> float:
    """Total wall-clock a turn may spend waiting on tools, across all calls.

    A per-tool timeout alone does not bound a turn — a model may emit many
    calls per iteration. This is the aggregate the idle-close floor uses.
    """
    value = float(get("agent", "tool_budget_seconds", 120.0))
    if value <= 0:
        raise ConfigError(
            f"agent.tool_budget_seconds is {value}; it must be positive. Zero "
            f"would make every tool call fail as skipped, which is not the "
            f"same thing as disabling tools."
        )
    return value


def chat_max_message_chars() -> int:
    """Longest user message a chat turn accepts. Derived — see ``defaults.toml``.

    Checked before the message is persisted, so an over-long message reaches neither
    store. Bootstrap-only, like the other limits the in-flight-grace arithmetic and
    the context budget depend on.
    """
    value = int(get("chat", "max_message_chars", 50_000))
    if value < 1:
        raise ConfigError(
            f"chat.max_message_chars is {value}; it must be at least 1."
        )
    return value


def agent_max_tool_result_chars() -> int:
    """Ceiling on one tool result's text as fed back to the model.

    The full value is kept in the trace; only what re-enters the prompt is
    trimmed, and the trim is stated in the message rather than silent.
    """
    value = int(get("agent", "max_tool_result_chars", 4000))
    if value < 1:
        raise ConfigError(
            f"agent.max_tool_result_chars is {value}; it must be at least 1."
        )
    return value


def tool_default_timeout_seconds() -> float:
    """How long a turn waits on a tool that declares no timeout of its own."""
    value = float(get("tools", "default_timeout_seconds", 30.0))
    if value <= 0:
        raise ConfigError(
            f"tools.default_timeout_seconds is {value}; it must be positive. "
            f"There is no unbounded setting: an unbounded tool makes the turn "
            f"unbounded, and the idle-close floor assumes a bounded turn."
        )
    return value


# --- SearXNG (task 2.4) -----------------------------------------------------
#
# ``searxng.url`` is BOOTSTRAP-ONLY, for the same reason ``ollama.host`` is: it
# is a service endpoint, not a tuning value. It is also the setting decision #9
# describes as wanting a Check/Verify button once an admin panel exists — that
# is the panel task's to build, and it is recorded here rather than half-built.


def searxng_url() -> str:
    """Base URL of the local SearXNG instance. Loopback by design."""
    return str(get("searxng", "url", "http://127.0.0.1:8080")).rstrip("/")


def image_generation_enabled() -> bool:
    """Whether the ``image_generate`` tool exists at all right now (decision #12).

    Read at call time by ``catalog``/``default_registry()`` so a disabled capability
    is never offered to the model. Not settings-backed yet — see the note in
    ``config/defaults.toml`` about the registry cache.
    """
    return typed_setting("comfyui", "enabled", True, bool)


def corrections_person_corrects_entity() -> bool:
    """Whether a turn's third correction call runs (B11 stage 3, D1/D6).

    Bootstrap-only: it is a ship gate on a measured property (D6), not a preference,
    and a live-editable switch would let it be turned on without the measurement.
    """
    return typed_setting("corrections", "person_corrects_entity", False, bool)


def corrections_pending_wait_seconds() -> float:
    """How long the next turn, or idle close, waits for a conversation's pending job.

    Derived in ``config/defaults.toml`` from three classifier timeouts plus a stated
    margin (the job's own worst case). Bootstrap-only, like the rest of the section.
    """
    value = float(get("corrections", "pending_wait_seconds", 150))
    if value <= 0:
        raise ValueError(
            f"corrections.pending_wait_seconds is {value}; it must be positive.")
    return value


def comfyui_host() -> str:
    """Base URL of the local ComfyUI instance. Bootstrap-only.

    **The host must be an IP literal** (``http://127.0.0.1:8188``,
    ``http://[::1]:8188``), and a name such as ``localhost`` raises
    :class:`ConfigError`. This is a **shape precondition, not the security check.**
    It exists so the address ``comfyui.py`` checks is the address it connects to: a
    hostname is resolved once for the check and again by urllib for the connection,
    and could answer differently the second time (B10 C4).

    **The security boundary is ``comfyui._check_loopback``**, at the point of use,
    and it is still what refuses a routable literal such as ``192.168.0.82`` — this
    check accepts that value, because it is well-formed. `config` checks shape;
    `comfyui.py` holds the policy and its reason: ComfyUI has no authentication, so a
    LAN-reachable one is an unauthenticated execution endpoint.
    """
    host = str(get("comfyui", "host", "http://127.0.0.1:8188")).rstrip("/")
    hostname = urllib.parse.urlparse(host).hostname
    try:
        ipaddress.ip_address(hostname or "")
    except ValueError:
        raise ConfigError(
            f"comfyui.host is {host!r}; its host must be an IP literal such as "
            f"http://127.0.0.1:8188, not a name. A name is resolved once for the "
            f"loopback check and again for the connection, and the two can differ."
        ) from None
    return host


def comfyui_timeout_seconds() -> float:
    """How long one generation may take before the client abandons it.

    Derived from measurement, not chosen — see `config/defaults.toml` for the
    numbers. Nothing inside ComfyUI bounds its own generation, so the ceiling comes
    from what a turn can afford.
    """
    value = float(get("comfyui", "timeout_seconds", 110.0))
    if value <= 0:
        raise ConfigError(
            f"comfyui.timeout_seconds is {value}; it must be positive. A "
            f"generation with no timeout makes the turn unbounded, and the "
            f"in-flight-grace floor is derived from a bounded turn."
        )
    return value


def comfyui_poll_interval_seconds() -> float:
    value = float(get("comfyui", "poll_interval_seconds", 0.5))
    if value <= 0:
        raise ConfigError(
            f"comfyui.poll_interval_seconds is {value}; it must be positive. Zero "
            f"would spin on the history endpoint for the length of a generation."
        )
    return value


def comfyui_generation() -> dict[str, Any]:
    """The matched set of generation settings, validated together.

    Returned as one dict rather than six accessors because they are **not
    independent dials**: SDXL Lightning requires ``cfg 1.0`` with
    ``euler``/``sgm_uniform``, and a caller picking one without the others would be
    running a misconfigured sampler. Reading them together is what makes the
    coupling visible at the call site.
    """
    settings = {
        "checkpoint": str(get("comfyui", "checkpoint", "sd_xl_base_1.0.safetensors")),
        "lora": str(get("comfyui", "lora", "sdxl_lightning_4step_lora.safetensors")),
        "steps": int(get("comfyui", "steps", 4)),
        "cfg": float(get("comfyui", "cfg", 1.0)),
        "sampler": str(get("comfyui", "sampler", "euler")),
        "scheduler": str(get("comfyui", "scheduler", "sgm_uniform")),
        "width": int(get("comfyui", "width", 1024)),
        "height": int(get("comfyui", "height", 1024)),
    }
    if settings["steps"] < 1:
        raise ConfigError(
            f"comfyui.steps is {settings['steps']}; it must be at least 1."
        )
    if settings["cfg"] <= 0:
        raise ConfigError(f"comfyui.cfg is {settings['cfg']}; it must be positive.")
    for axis in ("width", "height"):
        if settings[axis] < 64 or settings[axis] % 8:
            raise ConfigError(
                f"comfyui.{axis} is {settings[axis]}; it must be at least 64 and a "
                f"multiple of 8, which is what the latent space requires."
            )
    if not settings["checkpoint"].strip():
        raise ConfigError("comfyui.checkpoint is empty; there is nothing to load.")
    return settings


def searxng_timeout_seconds() -> float:
    """How long one HTTP request to SearXNG may take before it is abandoned."""
    value = float(get("searxng", "timeout_seconds", 10.0))
    if value <= 0:
        raise ConfigError(
            f"searxng.timeout_seconds is {value}; it must be positive. A search "
            f"with no timeout makes the turn unbounded."
        )
    return value


def searxng_max_results() -> int:
    """How many results are rendered for the model, after our own score sort."""
    value = int(get("searxng", "max_results", 6))
    if value < 1:
        raise ConfigError(
            f"searxng.max_results is {value}; it must be at least 1. Zero would "
            f"make every search report nothing found, which is not the same "
            f"thing as disabling the tool."
        )
    return value


# --- Web search's Brave fallback (decisions #38, #39) ------------------------
#
# Every key is BOOTSTRAP-ONLY; config/defaults.toml [search] has the arithmetic.
# docs/BRAVE_SEARCH_DESIGN.md is the design.

#: The key's name in local.toml's [search] section. Never set anywhere else.
BRAVE_KEY_NAME = "brave_api_key"

#: What a Brave key may look like. Brave documents no format, so this is the shape of a
#: token that can go in an HTTP header and nothing more; a ``BSA`` prefix is not required.
_BRAVE_KEY_SHAPE = re.compile(r"[A-Za-z0-9_-]{20,128}")

#: Words that mark a value as a placeholder rather than a key.
_PLACEHOLDER_WORDS = ("your", "placeholder", "changeme", "example", "replace", "insert")

#: How many calls the credit covers but the stop withholds (defaults.toml [search]).
BRAVE_UNSEEN_CALLS = 20

SEARCH_FALLBACKS = ("none", "brave")


def search_fallback() -> str:
    """``"none"`` (SearXNG only) or ``"brave"`` (Brave when SearXNG fails, decision #39)."""
    value = str(get("search", "fallback", "none")).strip().lower()
    if value not in SEARCH_FALLBACKS:
        raise ConfigError(
            f"search.fallback is {value!r}; it must be one of {', '.join(SEARCH_FALLBACKS)}."
        )
    return value


def brave_api_key() -> str:
    """The Brave Search API key, from ``config/local.toml`` ``[search] brave_api_key`` only.

    Read from that file directly, never from the merged configuration (which drops it, see
    ``_load``), from ``defaults.toml`` (public) or from the environment (there is no
    ``ANAM_*`` variable for it). Raises :class:`ConfigError` when it is missing or malformed;
    **the message names the file and the key, never the value.** The caller must not log,
    trace or put the returned value in any message (``program/tools/brave.py``).
    """
    path = config_dir() / "local.toml"
    where = f"{path.name} [search] {BRAVE_KEY_NAME}"
    try:
        value = _read_toml(path).get("search", {}).get(BRAVE_KEY_NAME)
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        raise ConfigError(f"{where} could not be read.") from None
    if value is None:
        raise ConfigError(
            f"{where} is not set, and search.fallback is \"brave\". Set the key there, or set "
            f"search.fallback to \"none\"."
        )
    if not isinstance(value, str) or not _BRAVE_KEY_SHAPE.fullmatch(value):
        raise ConfigError(
            f"{where} is malformed: it must be 20 to 128 characters of letters, digits, "
            f"'_' or '-'. The value is not shown."
        )
    if any(word in value.lower() for word in _PLACEHOLDER_WORDS):
        raise ConfigError(f"{where} looks like a placeholder, not a key. The value is not shown.")
    return value


def brave_timeout_seconds() -> float:
    value = float(get("search", "brave_timeout_seconds", 5.0))
    if value <= 0:
        raise ConfigError(f"search.brave_timeout_seconds is {value}; it must be positive.")
    return value


def brave_credit_calls() -> int:
    """How many requests the monthly credit buys, from the two published dollar figures."""
    credit = float(get("search", "brave_credit_usd", 5.0))
    price = float(get("search", "brave_price_per_1000_usd", 5.0))
    if credit < 0 or price <= 0:
        raise ConfigError(
            f"search.brave_credit_usd ({credit}) must not be negative and "
            f"search.brave_price_per_1000_usd ({price}) must be positive."
        )
    return int(credit / price * 1000)


def brave_stop_monthly() -> int:
    """Brave calls a month after which none is made. Never above the credit's calls."""
    value = int(get("search", "brave_stop_monthly", 980))
    credit_calls = brave_credit_calls()
    if not 0 <= value <= credit_calls:
        raise ConfigError(
            f"search.brave_stop_monthly is {value}; it must be between 0 and {credit_calls}, "
            f"the calls the monthly credit buys. Above that the credit runs out silently."
        )
    return value


def brave_warn_monthly() -> int:
    value = int(get("search", "brave_warn_monthly", 900))
    if not 0 <= value <= brave_stop_monthly():
        raise ConfigError(
            f"search.brave_warn_monthly is {value}; it must be between 0 and "
            f"search.brave_stop_monthly ({brave_stop_monthly()})."
        )
    return value


def brave_max_per_turn() -> int:
    value = int(get("search", "brave_max_per_turn", 3))
    if value < 0:
        raise ConfigError(f"search.brave_max_per_turn is {value}; it must not be negative.")
    return value


def search_store_snippets() -> bool:
    """Whether a stored trace keeps web_search snippets (decision #39; storage rights)."""
    return typed_setting("search", "store_snippets", False, bool)


def check_search() -> None:
    """Startup check for ``[search]``: every value parses, and with the Brave fallback on,
    the key is present and well formed. Called from the app's ``lifespan``. Reads nothing
    else and returns nothing: the key is not kept."""
    search_fallback()
    brave_timeout_seconds()
    brave_warn_monthly()
    brave_max_per_turn()
    search_store_snippets()
    if search_fallback() == "brave":
        brave_api_key()


# --- Moltbook, read-only (Phase 5; docs/MOLTBOOK_READ_DESIGN.md) ------------
#
# Every key here is BOOTSTRAP-ONLY. `moltbook.api_key` is a secret, read the way
# `auth.session_secret` is; the rest describe an external service, not tuning.

def check_moltbook() -> None:
    """Startup check for ``[moltbook]``'s switches and ceilings: ``enabled``, ``posting_enabled``
    and ``approval_required`` are real booleans, ``posts_per_day`` and ``max_pending`` real whole
    numbers of at least 1. Called from the app's ``lifespan`` beside :func:`check_search`. Each
    key is checked on its own, so ``posting_enabled`` is checked even while ``enabled`` is off.
    ``api_key`` is not read."""
    for key in ("enabled", "posting_enabled", "approval_required"):
        typed_setting("moltbook", key, _FALLBACK["moltbook"][key], bool)
    moltbook_posts_per_day()
    moltbook_max_pending()


def check_switches() -> None:
    """Startup check for the other five on/off switches: each must be a real boolean
    (``typed_setting``), so a quoted ``"false"`` stops startup instead of reading as on. A missing
    key keeps its default. Called from the app's ``lifespan`` beside :func:`check_moltbook`."""
    image_generation_enabled()
    corrections_person_corrects_entity()
    search_store_snippets()
    notes_enabled()
    retrieval_expand_siblings()


#: The one host the Moltbook client may talk to (M5). A config typo must not point
#: the client, and later the posting key, at another host.
MOLTBOOK_HOST = "www.moltbook.com"


# --- Notes (Phase 5; docs/NOTES_DESIGN.md, docs/NOTES_BUILD_PLAN.md) ------------
#
# Every key here is BOOTSTRAP-ONLY (ruling of 2026-10-02): `notes.enabled` is read like
# `moltbook.enabled`, so changing it needs a restart. Only `approval_required` is settings-backed
# (piece 6): its one writer is `scripts.note approval on|off`, and the decision path reads it
# fresh from the database (`notes.approval_required_in`), never through a cached accessor, so
# there is deliberately NO `config.notes_approval_required()`.


def notes_enabled() -> bool:
    """Whether Notes exists at all (decision #12's first axis): ``note_search``, the listing and
    the note pass. Default **false**; only Lyle switches it on. Read at call time by
    ``default_registry()``, so a disabled tool is never offered to the model."""
    return typed_setting("notes", "enabled", False, bool)


def _notes_int(key: str, default: int, minimum: int = 1) -> int:
    value = int(get("notes", key, default))
    if value < minimum:
        raise ConfigError(f"notes.{key} is {value}; it must be at least {minimum}.")
    return value


def notes_max_results() -> int:
    """Notes returned by one ``note_search`` (judgment value, like ``top_k``)."""
    return _notes_int("max_results", 5)


def notes_max_subject_chars() -> int:
    """Longest subject label. A label, not a sentence; judgment value."""
    return _notes_int("max_subject_chars", 60)


def notes_max_text_chars() -> int:
    """Longest note text, **derived** from ``agent.max_tool_result_chars`` (N11): the largest
    value for which a full page of ``notes_max_results()`` worst-case notes still renders under
    that cap. ``tests/test_notes_tools.py`` recomputes it from the live renderer."""
    return _notes_int("max_text_chars", 1)


def notes_min_quote_words() -> int:
    """Fewest words the pass instruction asks a quote for (judgment value). The check itself
    reads :func:`notes_min_fragment_words`."""
    return _notes_int("min_quote_words", 4)


def notes_min_fragment_words() -> int:
    """Fewest words in each fragment of a quote, checked by ``note_quotes`` (judgment value)."""
    return _notes_int("min_fragment_words", 3)


def notes_line_max_chars() -> int:
    """Longest one-line form of a note, shown in the listing (Notes v2; judgment value)."""
    return _notes_int("line_max_chars", 100)


def notes_listing_max_chars() -> int:
    """The listing's cap, whole entries only, header and overflow line included (Notes v2)."""
    return _notes_int("listing_max_chars", 1200)


def notes_pass_num_predict() -> int:
    """The note pass's output cap, derived from four maximal blocks with
    :func:`notes_pass_max_quote_lines` quote lines each (Notes v2 section 1.3)."""
    return _notes_int("pass_num_predict", 3072)


def notes_pass_timeout_seconds() -> float:
    """How long one piece's model call may take."""
    value = float(get("notes", "pass_timeout_seconds", 300))
    if value <= 0:
        raise ConfigError(f"notes.pass_timeout_seconds is {value}; it must be positive.")
    return value


def notes_pass_piece_max_chars() -> int:
    """A piece's cap: whole exchanges up to this many characters (Notes v2 section 1.2)."""
    return _notes_int("pass_piece_max_chars", 85000)


def notes_pass_notes_max_chars() -> int:
    """The notes, pending proposals and drafts sent with a piece (Notes v2 section 1.2)."""
    return _notes_int("pass_notes_max_chars", 24000)


def notes_pass_quote_max_chars() -> int:
    """A quote's cap in a pass block (Notes v2 section 1.3)."""
    return _notes_int("pass_quote_max_chars", 200)


def notes_pass_max_quote_lines() -> int:
    """Most ``quote:`` lines in one pass block; more is malformed (bounds the output cap)."""
    return _notes_int("pass_max_quote_lines", 5)


def notes_pass_max_attempts() -> int:
    """Attempts ``note_pass.drain`` makes at an ``unavailable`` pass (Notes v2 section 5)."""
    return _notes_int("pass_max_attempts", 3)


def notes_quiet_minutes() -> int:
    """How long no turn has run before the server closes idle conversations and runs note passes
    (``quiet_notes``, decision #72; judgment value)."""
    return _notes_int("quiet_minutes", 20)


def notes_quiet_check_seconds() -> int:
    """How often the quiet-time runner looks. At most one note pass starts per look."""
    return _notes_int("quiet_check_seconds", 60)


def notes_quiet_retry_minutes() -> int:
    """How long the quiet-time runner leaves a conversation, or a step, that failed."""
    return _notes_int("quiet_retry_minutes", 60)


def moltbook_enabled() -> bool:
    """Whether the read-only Moltbook tools exist at all right now (M1, revision 4).

    Decision #12's first axis, for **reading only**. Read at call time by
    ``default_registry()``, so a disabled capability is never offered to the model.

    **Its own setting, deliberately not "a key is configured".** The reads send no
    key (every read endpoint is public, measured 2026-09-30), so tying them to the
    key would couple reading to posting's credential. Phase 8's posting gets its
    own axes (decision #12). **Defaults to false**: an external third-party service
    stays off until someone turns it on. Bootstrap-only, like ``comfyui.enabled``.
    """
    return typed_setting("moltbook", "enabled", False, bool)


def moltbook_base_url() -> str:
    """The API root. **Raises unless it is https on exactly ``MOLTBOOK_HOST``.**"""
    raw = str(get("moltbook", "base_url", "https://www.moltbook.com/api/v1")).rstrip("/")
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme != "https" or parsed.hostname != MOLTBOOK_HOST or parsed.port:
        raise ConfigError(
            f"moltbook.base_url is {raw!r}; it must be https://{MOLTBOOK_HOST}/... "
            f"with no port. The bare moltbook.com host and plain http are refused, "
            f"and so is any other host: nothing Moltbook-bound may go elsewhere."
        )
    return raw


def moltbook_timeout_seconds() -> float:
    """How long one HTTP request to Moltbook may take. JUDGMENT VALUE (M3)."""
    value = float(get("moltbook", "timeout_seconds", 10.0))
    if value <= 0:
        raise ConfigError(
            f"moltbook.timeout_seconds is {value}; it must be positive. A request "
            f"with no timeout makes the turn unbounded."
        )
    return value


def moltbook_read_post_deadline_seconds() -> float:
    """One deadline shared by ``moltbook_read_post``'s two requests. JUDGMENT (M3).

    The comments request gets what the post request left, never a fresh
    ``timeout_seconds`` (item 18's lesson from the ComfyUI fetch).
    """
    value = float(get("moltbook", "read_post_deadline_seconds", 20.0))
    if value < moltbook_timeout_seconds():
        raise ConfigError(
            f"moltbook.read_post_deadline_seconds is {value}; it must be at least "
            f"moltbook.timeout_seconds ({moltbook_timeout_seconds():g}), or the post "
            f"request itself could never use its full timeout."
        )
    return value


def moltbook_max_results() -> int:
    """How many list or search items are rendered. Derived from the 4,000-char cap."""
    value = int(get("moltbook", "max_results", 5))
    if value < 1:
        raise ConfigError(
            f"moltbook.max_results is {value}; it must be at least 1. Zero would "
            f"report nothing found for every request."
        )
    return value


# --- Moltbook, posting (Phase 8; docs/MOLTBOOK_POST_DESIGN.md P1) -----------------
#
# Every key is BOOTSTRAP-ONLY (decision #50): read at call time, changed with a restart. There is no
# live switch and nothing in the settings table.


def moltbook_posting_enabled() -> bool:
    """Whether ``moltbook_post`` exists (P1). **No effect unless** :func:`moltbook_enabled` **is
    also true**, so this returns their conjunction. Default false; posting ships off (#50)."""
    return moltbook_enabled() and typed_setting("moltbook", "posting_enabled", False, bool)


def moltbook_approval_required() -> bool:
    """``True`` (the default, how it ships): every post is a draft Lyle approves. ``False``: the
    entity posts on its own and Lyle approves nothing (#57, #59). Read at call time."""
    return typed_setting("moltbook", "approval_required", True, bool)


def moltbook_posts_per_day() -> int:
    """The hard ceiling on sends per local calendar day (#12). At least 1."""
    value = typed_setting("moltbook", "posts_per_day", 1, int)
    if value < 1:
        raise ConfigError(
            f"moltbook.posts_per_day is {value}; it must be at least 1. Turn posting off with "
            f"moltbook.posting_enabled instead."
        )
    return value


def moltbook_max_pending() -> int:
    """Most drafts waiting for Lyle at once; past it the tool refuses (P3). At least 1."""
    value = typed_setting("moltbook", "max_pending", 3, int)
    if value < 1:
        raise ConfigError(f"moltbook.max_pending is {value}; it must be at least 1.")
    return value


def moltbook_default_submolt() -> str:
    """The submolt a post goes to when the entity named none (``"general"`` by default).

    Moltbook's ``POST /posts`` requires a submolt (its ``skill.md``, read 2026-12-18); the first
    live approve of a draft with none was refused with HTTP 400. Bootstrap-only. Must not be
    blank: a blank name would send the same refused request."""
    value = str(get("moltbook", "default_submolt", "general") or "").strip()
    if not value:
        raise ConfigError(
            "moltbook.default_submolt is blank; it must name a submolt (the default is "
            "'general'). Moltbook refuses a post with no submolt."
        )
    return value


def moltbook_solver_timeout_seconds() -> float:
    """Ceiling on ONE local-model reading of a verification challenge (Job M). Bootstrap-only.

    JUDGMENT VALUE: above the worst measured classifier call, 21.5 s cold from disk
    (``integrity.classifier_timeout_seconds``). Two readings, a send and a verify must fit inside
    ``moltbook_post``'s tool timeout (75 s; tested), which must fit inside
    ``agent.tool_budget_seconds``."""
    value = float(get("moltbook", "solver_timeout_seconds", 25.0))
    if not 0 < value <= 30:
        raise ConfigError(
            f"moltbook.solver_timeout_seconds is {value}; it must be above 0 and at most 30, or "
            f"two readings no longer fit the posting tool's timeout."
        )
    return value


def moltbook_api_key() -> str:
    """The Moltbook API key. **Raises** :class:`ConfigError` when it is not set (P2).

    Exactly one function may call this: ``program.tools.moltbook_post.send`` (an AST test across
    ``program/`` and ``scripts/`` enforces it). The message names the key, never a value. The
    caller must not log, trace, store or return the value."""
    value = get("moltbook", "api_key", None)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            "moltbook.api_key is not set. Set it in config/local.toml [moltbook] api_key or "
            "ANAM_MOLTBOOK_API_KEY. Nothing was sent."
        )
    return value


# --- Ingestion (task 2.6) ---------------------------------------------------


def ingestion_max_upload_bytes() -> int:
    """Largest file accepted. Bounds extraction time and peak memory."""
    value = int(get("ingestion", "max_upload_bytes", 10_000_000))
    if value < 1:
        raise ConfigError(
            f"ingestion.max_upload_bytes is {value}; it must be at least 1."
        )
    return value


def ingestion_max_extracted_chars() -> int:
    """Ceiling on extracted text. Bounds how many chunks one upload embeds.

    The binding constraint, not the byte limit: extracted characters per byte
    differ by ~55x between a PDF and a plain text file, so this is what actually
    bounds the work. See config/defaults.toml for the arithmetic.
    """
    value = int(get("ingestion", "max_extracted_chars", 1_000_000))
    if value < 1:
        raise ConfigError(
            f"ingestion.max_extracted_chars is {value}; it must be at least 1."
        )
    return value


def ingestion_max_image_pixels() -> int:
    """Largest uploaded image accepted, in pixels, read from the header before decoding.

    A placeholder pending measurement (U1); see config/defaults.toml.
    """
    value = int(get("ingestion", "max_image_pixels", 40_000_000))
    if value < 1:
        raise ConfigError(
            f"ingestion.max_image_pixels is {value}; it must be at least 1."
        )
    return value


def ingestion_image_max_edge() -> int:
    """Longest edge of the downscaled copy an uploaded image is described from.

    A placeholder pending measurement (U1). The stored original is never altered.
    """
    value = int(get("ingestion", "image_max_edge", 1024))
    if value < 1:
        raise ConfigError(
            f"ingestion.image_max_edge is {value}; it must be at least 1."
        )
    return value


def ingestion_image_description_timeout_seconds() -> float:
    """Ceiling on the one model call that describes an uploaded image.

    A placeholder pending measurement (U1). There is no unbounded setting: the person
    uploading is waiting on this call.
    """
    value = float(get("ingestion", "image_description_timeout_seconds", 120))
    if value <= 0:
        raise ConfigError(
            f"ingestion.image_description_timeout_seconds is {value}; it must be positive."
        )
    return value


def ingestion_attached_chars() -> int:
    """Most characters of an attached file's records one turn carries (decision #47, U2).

    Header lines included, as ``prompt.retrieved_records_max_chars`` counts them. A
    placeholder pending measurement; see config/defaults.toml. The chat message cap's
    derivation prices it (``tests/test_turn.py``).
    """
    value = int(get("ingestion", "attached_chars", 12_000))
    if value < 1:
        raise ConfigError(
            f"ingestion.attached_chars is {value}; it must be at least 1."
        )
    return value


def journal_max_message_chars() -> int:
    """Per-message clip when rendering a day for the reflection journal (J3).

    A judgment value (see ``config/defaults.toml``). Bootstrap-only: not settings-backed.
    """
    value = int(get("journal", "max_message_chars", 2000))
    if value < 1:
        raise ConfigError(
            f"journal.max_message_chars is {value}; it must be at least 1. A clip of "
            f"nothing would render every message empty."
        )
    return value


# --- web_fetch (task 2.5) ---------------------------------------------------
#
# None of these is settings-backed. The two that bound a turn feed the tool's
# declared timeout, and the two that bound content feed a render that
# agent.max_tool_result_chars must not have to truncate.


def web_fetch_total_timeout_seconds() -> float:
    """Wall-clock ceiling for one fetch, redirects included."""
    value = float(get("web_fetch", "total_timeout_seconds", 20.0))
    if value <= 0:
        raise ConfigError(
            f"web_fetch.total_timeout_seconds is {value}; it must be positive. "
            f"A fetch with no ceiling makes the turn unbounded, and the remote "
            f"server is the only other thing that would end it."
        )
    return value


def web_fetch_max_redirects() -> int:
    """Redirect hops followed. Every hop is re-validated; 0 disables following."""
    value = int(get("web_fetch", "max_redirects", 3))
    if value < 0:
        raise ConfigError(
            f"web_fetch.max_redirects is {value}; it must not be negative. Use 0 "
            f"to refuse redirects entirely."
        )
    return value


def web_fetch_max_download_bytes() -> int:
    """Ceiling on bytes read from a response body."""
    value = int(get("web_fetch", "max_download_bytes", 2_000_000))
    if value < 1:
        raise ConfigError(
            f"web_fetch.max_download_bytes is {value}; it must be at least 1."
        )
    return value


def web_fetch_max_text_chars() -> int:
    """Ceiling on extracted text handed to the model."""
    value = int(get("web_fetch", "max_text_chars", 3500))
    if value < 1:
        raise ConfigError(
            f"web_fetch.max_text_chars is {value}; it must be at least 1."
        )
    return value


# --- Database concurrency ---------------------------------------------------
#
# The write-contention fix. See docs/DB_CONTENTION_DESIGN.md.


def db_busy_timeout_seconds() -> int:
    """How long one SQLite call waits for a lock before raising.

    Returns as soon as the lock frees, so this is a ceiling rather than a cost.
    """
    value = int(get("database", "busy_timeout_seconds", 10))
    if value < 0:
        raise ConfigError(
            f"database.busy_timeout_seconds is {value}; it must not be negative."
        )
    return value


def db_write_retry_deadline_seconds() -> float:
    """How long a write may keep *starting* new attempts after a lock failure.

    Zero disables retry entirely, which is how the reproduction test
    demonstrates the original failure still exists underneath the fix.
    """
    value = float(get("database", "write_retry_deadline_seconds", 30.0))
    if value < 0:
        raise ConfigError(
            f"database.write_retry_deadline_seconds is {value}; it must not be "
            f"negative. Use 0 to disable retry."
        )
    return value


def db_write_retry_base_delay_seconds() -> float:
    value = float(get("database", "write_retry_base_delay_seconds", 0.05))
    if value <= 0:
        raise ConfigError(
            f"database.write_retry_base_delay_seconds is {value}; it must be "
            f"greater than zero or the backoff never grows."
        )
    return value


# --- Retrieval (task 1.5) ---------------------------------------------------
#
# The two floors are **unset**, not low. See docs/RETRIEVAL_DESIGN.md D4: a
# low-but-set floor is indistinguishable at the call site from a calibrated
# floor that passed, which makes "did the floor fire?" unanswerable. None keeps
# "no floor is in force" a first-class state that task 1.6 can read.


def retrieval_rrf_k() -> int:
    """RRF constant. JUDGMENT — see defaults.toml and the task 1.5 design D3."""
    value = int(get("retrieval", "rrf_k", 60))
    if value < 0:
        raise ConfigError(
            f"retrieval.rrf_k is {value}; it must not be negative. It is added "
            f"to a 1-based rank, so a negative k can divide by zero or invert "
            f"the ranking."
        )
    return value


def retrieval_candidates_per_leg() -> int:
    value = int(get("retrieval", "candidates_per_leg", 50))
    if value < 1:
        raise ConfigError(
            f"retrieval.candidates_per_leg is {value}; it must be at least 1 or "
            f"neither leg can contribute anything to fuse."
        )
    return value


def retrieval_top_k() -> int:
    value = int(get("retrieval", "top_k", 7))
    if value < 1:
        raise ConfigError(f"retrieval.top_k is {value}; it must be at least 1.")
    return value


def retrieval_best_per_leg() -> int:
    """How many of each leg's best hits always keep a place in the results. 0 is none."""
    value = int(get("retrieval", "best_per_leg", 1))
    if value < 0:
        raise ConfigError(f"retrieval.best_per_leg is {value}; it must not be negative.")
    return value


def retrieval_vector_distance_floor() -> float | None:
    """Cosine-distance ceiling for the vector leg. **None means no floor.**"""
    value = get("retrieval", "vector_distance_floor", None)
    return None if value is None else float(value)


def retrieval_lexical_score_floor() -> float | None:
    """bm25() ceiling for the lexical leg. **None means no floor.**

    bm25() is negative and more-negative is better, so this is an upper bound.
    """
    value = get("retrieval", "lexical_score_floor", None)
    return None if value is None else float(value)


def retrieval_expand_siblings() -> bool:
    return typed_setting("retrieval", "expand_siblings", True, bool)


def retrieval_render_corrections() -> bool:
    """Whether retrieved records carry their correction annotations (piece 3.1b).

    Settings-backed, so the operator can switch it without a restart. **Seeded on, which is
    the behaviour from before the setting existed**, byte for byte
    (``tests/test_render_corrections.py``). Off, links are still written and kept, but the
    resolution query is not run and nothing is rendered: not the annotations, and not the
    "check did not complete" note, because nothing was attempted.
    """
    return bool(_settings_first("retrieval", "render_corrections", True))


def retrieval_max_siblings_per_hit() -> int:
    """Cap on attached split siblings. JUDGMENT — task 1.5 design D7."""
    value = int(get("retrieval", "max_siblings_per_hit", 3))
    if value < 0:
        raise ConfigError(
            f"retrieval.max_siblings_per_hit is {value}; it must not be negative."
        )
    return value


# --- History windowing ------------------------------------------------------
#
# The divisor and the embedding-input budget are two answers to the same
# chars-per-token question, and they are deliberately different numbers. See
# config/defaults.toml under [history] for both margins and why they diverge.


def history_chars_per_token() -> float:
    """Characters per token, for the history-window estimate.

    Must be **at or below** the true ratio of the text: the estimate has to
    over-count tokens so the window under-fills rather than overflows.
    """
    value = float(get("history", "chars_per_token", 4.0))
    if value <= 0:
        raise ConfigError(
            f"history.chars_per_token is {value}; it must be greater than zero. "
            f"It is a divisor over character counts."
        )
    return value


def history_message_overhead_tokens() -> int:
    """Per-message cost of the chat template's role markers and delimiters."""
    value = int(get("history", "message_overhead_tokens", 4))
    if value < 0:
        raise ConfigError(
            f"history.message_overhead_tokens is {value}; it must not be "
            f"negative. A negative overhead would make the estimate under-count, "
            f"which is the overflow direction."
        )
    return value


def history_output_reserve_tokens() -> int:
    """Context space held back for the model's own reply."""
    value = int(get("history", "output_reserve_tokens", 2048))
    if value < 0:
        raise ConfigError(
            f"history.output_reserve_tokens is {value}; it must not be negative."
        )
    return value


def history_safety_margin_tokens() -> int:
    """Unallocated slack, absorbing estimator error on denser-than-prose text."""
    value = int(get("history", "safety_margin_tokens", 512))
    if value < 0:
        raise ConfigError(
            f"history.safety_margin_tokens is {value}; it must not be negative. "
            f"The margin exists to absorb estimator error toward overflow."
        )
    return value


def chunk_target_chars() -> int:
    return int(get("chunking", "target_chars", 2500))


def chunk_max_turns() -> int:
    return int(get("chunking", "max_turns", 8))


def expected_embedding_dimension() -> int:
    return int(get("embedding", "expected_dimension", 768))


def embedding_max_input_chars() -> int:
    return int(get("embedding", "max_input_chars", 5000))


# --- Authentication (docs/AUTH_DESIGN.md) -----------------------------------
#
# Every key here is BOOTSTRAP-ONLY: none is registered in settings.store, so
# none is editable from the admin panel. That is deliberate for the secret —
# a signing key a panel can edit is a signing key a panel can rotate by
# accident, logging everyone out with no explanation — and conservative for
# the rest, which change the cost of a login rather than a display value.


def auth_session_secret() -> str:
    """The HMAC key session tokens are signed with. **Required.**

    Raises rather than defaulting or generating. A generated-on-first-use secret
    rotates silently whenever it is lost — a fresh checkout, a wiped store — and
    every device is logged out with nothing to point at. An absent secret is an
    unconfigured system, and this is the one setting whose absence must stop the
    application rather than degrade it: serving chat unauthenticated because a
    key was missing is the exact failure this whole task exists to prevent.

    Generate one with::

        python -c "import secrets; print(secrets.token_urlsafe(32))"
    """
    value = get("auth", "session_secret")
    if value is None or not str(value).strip():
        raise ConfigError(
            "auth.session_secret is not set. Generate one with "
            "`python -c \"import secrets; print(secrets.token_urlsafe(32))\"` "
            "and put it in config/local.toml under [auth] or in "
            "ANAM_AUTH_SESSION_SECRET. There is no default, and none is "
            "generated: an unconfigured system must not serve chat."
        )
    text = str(value).strip()
    if len(text) < 32:
        raise ConfigError(
            f"auth.session_secret is {len(text)} characters; it must be at "
            f"least 32. A short signing key fails silently rather than loudly."
        )
    return text


def auth_session_lifetime_days() -> int:
    """How long a token stays valid. Absolute, never extended by use.

    JUDGMENT VALUE — nothing measured it. See docs/AUTH_DESIGN.md A5.
    """
    value = int(get("auth", "session_lifetime_days", 30))
    if value <= 0:
        raise ConfigError(
            f"auth.session_lifetime_days is {value}; it must be greater than "
            f"zero. Use a short lifetime to expire sessions quickly; there is "
            f"no value that means 'never expires'."
        )
    return value


def auth_scrypt_n() -> int:
    """scrypt cost parameter. Measured ~92 ms at 65536 on this machine."""
    value = int(get("auth", "scrypt_n", 65536))
    if value < 2 or value & (value - 1):
        raise ConfigError(
            f"auth.scrypt_n is {value}; scrypt requires a power of two greater "
            f"than one."
        )
    return value


def auth_scrypt_r() -> int:
    value = int(get("auth", "scrypt_r", 8))
    if value < 1:
        raise ConfigError(f"auth.scrypt_r is {value}; it must be at least 1.")
    return value


def auth_scrypt_p() -> int:
    value = int(get("auth", "scrypt_p", 1))
    if value < 1:
        raise ConfigError(f"auth.scrypt_p is {value}; it must be at least 1.")
    return value


def auth_login_max_attempts_per_minute() -> int:
    """Failed logins tolerated per name per minute. JUDGMENT VALUE (A8)."""
    value = int(get("auth", "login_max_attempts_per_minute", 5))
    if value < 1:
        raise ConfigError(
            f"auth.login_max_attempts_per_minute is {value}; it must be at "
            f"least 1. Zero would lock everyone out permanently."
        )
    return value
