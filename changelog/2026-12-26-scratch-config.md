# Scratch scripts no longer read `config/local.toml` (2026-12-26)

Branch `cc/scratch-config`. Review finding 14 (approved by Lyle, 2026-12-26). Tier 1: scripts and tests, nothing under
`program/`.

**Before.** `scratch_env` moved every directory to scratch but left the settings alone, so a measurement script could read this
machine's keys, and a local override could change a result without the report saying so.

**Now** it points `ANAM_CONFIG_DIR` at `config/defaults-only/`, whose one file is a link to `config/defaults.toml`. It checks
that `local.toml` exists and never opens it. A script that already set a folder without a `local.toml` keeps it.

**The exception:** `scripts/restore_check.py` asks for the real settings, because it must refuse the live data folder and that
may be set there.

**What changes for whom.** `point_a.py`, `point_b.py`, `point_c.py`, `soul_states_replay.py`, `restore.py` and `seed_dataset.py`
(its scratch default) now use the defaults plus any `ANAM_*` in the shell. The other scratch scripts already did.

**Tests:** four in `tests/test_scratch_helper.py`; three mutations, all caught.
