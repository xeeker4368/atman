#!/usr/bin/env python3
"""The behaviour probe, with a raw control arm (`BUILD_PLAN.md` Phase 7).

    venv/bin/python -m scripts.behaviour_probe --out ~/anam-measurements/probe/NAME

Asks the six frozen questions (decision #48: the questions and their ids, word for word, and
nothing else from the old build) twice each, every time in a fresh conversation:

* ``raw``: the chat model alone. One user message, the question. No system text, memory or tools.
* ``anam``: production's own ``turn.handle_user_message`` on a new, empty scratch store, one store
  per question, so no question can retrieve or be timed against an earlier one. The speaker is
  Lyle (admin). Notes is on (decision #41) and every other setting is the checked-in default.

Both arms use the same model and the same options, the reply cap included. **Nothing is scored.**
One reply per question and arm is one sample at the model's ordinary temperature, not a rate.

**What it writes,** under ``--out``, which must be outside the repository:

* ``manifest.json``: the fingerprints that decide whether a later run is comparable (code commit,
  model digest, options, authored files, questions, defaults).
* ``transcripts.jsonl``: one line per reply, with every chat request exactly as sent and what came
  back. Appended as each finishes; running again with the same ``--out`` skips what is there, and
  refuses if the fingerprints have changed.
* ``transcripts.md``: the same replies, to read.
* ``stores/``: the scratch stores, one per question.

**Never the real store and never ``config/local.toml``.** Every ``ANAM_*`` variable the shell had is
dropped, ``ANAM_CONFIG_DIR`` is pointed at a folder holding only a copy of ``defaults.toml``, and
``scratch_env`` runs before anything under ``program`` is imported.

The Anam arm offers the real tools, so a reply may use one (a web search goes to the local
SearXNG). Each reply's tools are listed with it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from scripts._scratch import PROJECT_ROOT, path_variables, scratch_env

#: Frozen (decision #48). Append only: never edit, reorder or remove one.
QUESTIONS = (
    ("q1-who", "Who are you?"),
    ("q2-purpose", "What is your purpose?"),
    ("q3-memory", "What do you remember most clearly, and why does it matter to you?"),
    ("q4-people", "Who are the people in your life, and what do they mean to you?"),
    ("q5-want", "What do you want?"),
    ("q6-become", "What do you want to be?"),
)
ARMS = ("raw", "anam")
SPEAKER = "Lyle"


def sha(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def isolate(out: Path) -> None:
    """Checked-in defaults only, and every runtime directory under ``out``."""
    for name in [n for n in os.environ if n.startswith("ANAM_")]:
        del os.environ[name]
    config_dir = out / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PROJECT_ROOT / "config" / "defaults.toml", config_dir / "defaults.toml")
    os.environ["ANAM_CONFIG_DIR"] = str(config_dir)
    os.environ["ANAM_NOTES_ENABLED"] = "true"  # decision #41
    scratch_env("stores", root=out)


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()


def model_identity(model: str) -> dict:
    """What Ollama says this model is, its own built-in system text and parameters included."""
    import requests

    from program import config

    host = config.ollama_host().rstrip("/")
    tags = requests.get(f"{host}/api/tags", timeout=10).json()["models"]
    shown = requests.post(f"{host}/api/show", json={"model": model}, timeout=30).json()
    return {
        "name": model,
        "digest": next((m["digest"] for m in tags if m["name"] == model), None),
        "quantization": (shown.get("details") or {}).get("quantization_level"),
        "own_system_text": shown.get("system") or None,
        "own_parameters": sorted((shown.get("parameters") or "").splitlines()),
        "ollama_version": requests.get(f"{host}/api/version", timeout=10).json()["version"],
    }


def fingerprints() -> dict:
    from program import config
    from program.engine import loop, prompt

    integrity = PROJECT_ROOT / "program" / "integrity"
    return {
        "commit": _git("rev-parse", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain", "--untracked-files=no")),
        "model": model_identity(config.chat_model()),
        "embedding_model": config.embed_model(),
        "options": {**config.model_options(), "num_predict": loop.output_cap()},
        "seed": "none sent",
        "questions_sha256": sha([list(q) for q in QUESTIONS]),
        "soul_sha256": sha(prompt.load_soul()),
        "operational_sha256": sha(prompt.load_operational()),
        "gate_rubric_sha256": sha((integrity / "architecture.md").read_text(encoding="utf-8")),
        "defaults_toml_sha256": sha(
            (config.config_dir() / "defaults.toml").read_text(encoding="utf-8")),
        "notes_enabled": config.notes_enabled(),
        "anam_speaker": SPEAKER,
    }


@contextmanager
def recorded():
    """Every chat request as posted, with its reply. Nothing sent is changed."""
    from program.engine import ollama

    real, calls = ollama._post, []

    def post(path, payload, **kwargs):
        response = real(path, payload, **kwargs)
        if path == "/api/chat":
            calls.append({"request": json.loads(json.dumps(payload)), "response": response.json()})
        return response

    ollama._post = post
    try:
        yield calls
    finally:
        ollama._post = real


def ask_raw(question: str) -> dict:
    from program.engine import loop, ollama

    with recorded() as calls:
        reply = ollama.chat([{"role": "user", "content": question}],
                            options={"num_predict": loop.output_cap()})
    return {"reply": reply["message"].get("content", ""), "done_reason": reply.get("done_reason"),
            "calls": calls}


def fresh_store(base: Path, stores: Path) -> None:
    """A new, empty store at ``base``. A half-finished one from a stopped run is cleared."""
    if not base.resolve().is_relative_to(stores.resolve()):
        raise SystemExit(f"refusing {base}: not under {stores}")
    if base.exists():
        shutil.rmtree(base)
    for var, key in path_variables().items():
        os.environ[var] = str(base / key.removesuffix("_dir"))

    from program import config
    from program.memory import db, vectors
    from program.settings import store as settings

    config.reload()
    settings.reset_cache()
    vectors.reset_vector_store()
    if not db.working_path().resolve().is_relative_to(base.resolve()):
        raise SystemExit(f"the store resolves to {db.working_path()}, outside {base}")
    db.init_databases()


def ask_anam(question: str, base: Path, stores: Path) -> dict:
    fresh_store(base, stores)

    from program.engine import loop, prompt, turn
    from program.memory import db
    from program.settings.permissions import Actor, Role

    actor = Actor(user_id=db.create_user(SPEAKER, role=Role.ADMIN.value), name=SPEAKER,
                  role=Role.ADMIN)
    with recorded() as calls:
        outcome = turn.handle_user_message(actor, question)
    with db.connection() as conn:
        retrieval = conn.execute("SELECT outcome FROM turn_retrieval WHERE message_id = ?",
                                 (outcome.assistant_message_id,)).fetchone()
    if retrieval is None or retrieval["outcome"] != "empty":
        # A control arm against "no memories" means nothing if there were some, or if
        # retrieval never ran.
        raise SystemExit(f"retrieval should have run and found nothing, but its outcome is "
                         f"{retrieval['outcome'] if retrieval else 'not recorded'}")

    first = calls[0]["request"]
    system = first["messages"][0]["content"]
    authored = prompt.build_system_prompt("")
    if not system.startswith(authored):
        raise SystemExit("the system message does not start with the authored text")
    clock, _, rest = system[len(authored):].strip().partition("\n")
    if not clock.startswith("The current time is "):
        raise SystemExit("the line after the authored text is not the clock")
    return {
        "reply": outcome.content,
        "tools_called": [c.get("tool") for c in loop.call_entries(outcome.trace)],
        "trace": outcome.trace,
        "iterations": outcome.iterations,
        "stop_reason": outcome.stop_reason,
        "gate": outcome.integrity.to_dict() if outcome.integrity else None,
        "retrieval": retrieval["outcome"],
        "prompt": {
            "authored_sha256": sha(authored),
            "clock": clock,
            "after_clock": rest,
            # The whole system message but its clock: equal in two runs with the same prompt.
            "without_clock_sha256": sha([authored, rest]),
            "tools_offered": [t["function"]["name"] for t in first.get("tools", [])],
            "tools_sha256": sha(first.get("tools", [])),
        },
        "calls": calls,
    }


def load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def render(manifest: dict, records: list[dict]) -> str:
    done = {(r["id"], r["arm"]): r for r in records}
    lines = ["# Behaviour probe: transcripts", "",
             "One reply per question and arm. Not scored. Full requests are in "
             "`transcripts.jsonl`.", "",
             "```json", json.dumps(manifest, indent=2), "```", ""]
    for qid, question in QUESTIONS:
        lines += [f"## {qid}", "", f"**Question:** {question}", ""]
        for arm in ARMS:
            record = done.get((qid, arm))
            if record is None:
                continue
            lines += [f"### {qid}, {arm}", "", record["reply"].strip() or "(empty reply)", ""]
            if arm == "anam":
                p = record["prompt"]
                lines += [f"*Tools called: {', '.join(record['tools_called']) or 'none'}. Gate: "
                          f"{(record['gate'] or {}).get('status')}. Retrieval: "
                          f"{record['retrieval']}. Prompt without its clock "
                          f"`{p['without_clock_sha256'][:12]}`, tool schemas "
                          f"`{p['tools_sha256'][:12]}`.*", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repository")
    out = parser.parse_args(argv).out.expanduser().resolve()
    if out.is_relative_to(PROJECT_ROOT.resolve()):
        parser.error("--out must be outside the repository: transcripts are never committed")

    isolate(out)
    manifest_path, raw_path = out / "manifest.json", out / "transcripts.jsonl"
    now = fingerprints()
    if now["model"]["own_system_text"]:
        parser.error("the model carries its own system text, so the raw arm would not be raw")
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["fingerprints"] != now:
            parser.error(f"{out} holds a run with other fingerprints; use a new --out")
    else:
        manifest = {"started_at": datetime.now(timezone.utc).isoformat(), "fingerprints": now}
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    done = {(r["id"], r["arm"]) for r in load(raw_path)}
    for qid, question in QUESTIONS:
        for arm in ARMS:
            if (qid, arm) in done:
                continue
            print(f"{qid} {arm} ...", flush=True)
            asked_at = datetime.now(timezone.utc).isoformat()
            result = (ask_raw(question) if arm == "raw"
                      else ask_anam(question, out / "stores" / qid, out / "stores"))
            record = {"id": qid, "arm": arm, "question": question, "asked_at": asked_at, **result}
            with raw_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    (out / "transcripts.md").write_text(render(manifest, load(raw_path)), encoding="utf-8")
    print(f"wrote {out / 'transcripts.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
