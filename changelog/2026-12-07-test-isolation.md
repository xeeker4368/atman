# 2026-12-07: test-isolation (Tier 1, tests only)

**What changed.** `tests/conftest.py` removes `ANAM_CONFIG_DIR` and every name in `program.config._ENV_MAP`
from the environment at import, before the `REAL_*` paths are resolved, then calls `config.reload()`. The
suite now runs as if no `ANAM_*` configuration variable were set in the shell that started it. No test was
removed and no assertion changed.

**Why.** With the `[paths]` variables set (a play-kit shell), `REAL_*` followed them, so the session guard
watched those directories instead of the repository's `data/` and `workspace/`, and the isolation-guard and
directory tests failed. Any other config variable outranked the config files that `tests/test_config.py`
checks. The backlog recorded 16 failures; the count depends on which variables are set.

**Tests** (dummy values only, never real ones; the suite run under `ulimit -n 256`; measured 2026-12-09):

| `ANAM_*` set | main `08f7efc` | with this change |
|---|---|---|
| none | 2,397 passed | 2,397 passed |
| 7: the four `[paths]` dirs, `API_PORT`, `OLLAMA_HOST`, `CHAT_MODEL` | 14 failed | 2,397 passed |
| 12: those plus `EMBED_MODEL`, `MODEL_NUM_CTX`, `MODEL_TEMPERATURE`, `COMFYUI_ENABLED`, `SEARXNG_URL` | 31 failed, 1 error | 2,397 passed |

24 skipped in every run (the 22 live tests and two opt-in Moltbook tests).

**Known limitations.**
- Variables `program.config` does not read are left alone: `ANAM_NETWATCH_LOG` and `ANAM_MOLTBOOK_LIVE`
  (opt-ins for the suite itself), `ANAM_LEAK_PATTERNS` (`scripts/leak_check.py`) and `ANAM_NAME`
  (a placeholder in `scripts/_scratch.py`'s docstring).
- The suite can no longer be pointed at another config through `ANAM_*`; a test that needs a variable
  sets it itself (`monkeypatch.setenv`), as the existing ones do.
- A variable added to `program/config.py` outside `_ENV_MAP` would not be removed.
