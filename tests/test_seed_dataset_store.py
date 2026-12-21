"""``scripts.seed_dataset`` seeds a scratch store unless ``--real-store`` is given (Job V6 item 4).

Each test runs the script in a child process with ``HOME`` and the configuration folder in a
temporary directory, ``ANAM_DATA_DIR`` naming a "configured" store that must stay untouched, and
Ollama pointed at a closed port, so nothing reaches the real store, the real home folder or a
model.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from tests import conftest

ROOT = Path(__file__).resolve().parents[1]


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run(tmp_path, *args):
    home, configured, config_dir = tmp_path / "home", tmp_path / "configured", tmp_path / "config"
    home.mkdir()
    config_dir.mkdir()
    shutil.copy2(conftest.TRACKED_CONFIG_DIR / "defaults.toml", config_dir / "defaults.toml")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ANAM_")}
    env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1", ANAM_CONFIG_DIR=str(config_dir),
               ANAM_DATA_DIR=str(configured),
               ANAM_OLLAMA_HOST=f"http://127.0.0.1:{_closed_port()}")
    done = subprocess.run([sys.executable, "-m", "scripts.seed_dataset", *args], cwd=ROOT,
                          env=env, capture_output=True, text=True, timeout=120)
    return done, home / "anam-measurements" / "seed-dataset", configured


def test_by_default_it_names_the_scratch_store(tmp_path):
    done, scratch, configured = _run(tmp_path, "--dry-run")

    assert done.returncode == 0, done.stderr
    assert f"store         : {scratch / 'data'} (scratch" in done.stdout
    assert not configured.exists()


def test_with_real_store_it_names_the_configured_store(tmp_path):
    done, scratch, configured = _run(tmp_path, "--dry-run", "--real-store")

    assert done.returncode == 0, done.stderr
    assert f"store         : {configured}\n" in done.stdout
    assert not scratch.exists()


def test_a_default_run_writes_the_scratch_store_and_never_the_configured_one(tmp_path):
    """A real run (it fails at the first embedding, Ollama being unreachable) still shows where
    it wrote: the scratch store was created, the configured one was never touched."""
    done, scratch, configured = _run(tmp_path)

    assert (scratch / "data" / "working.db").exists(), done.stdout + done.stderr
    assert not configured.exists()
