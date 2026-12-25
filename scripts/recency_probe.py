#!/usr/bin/env python3
"""The recency probe: when two retrieved memories disagree, is the newer one treated as current?

    venv/bin/python -m scripts.recency_probe --order --out FOLDER
    venv/bin/python -m scripts.recency_probe --out FOLDER

Lyle's question (2026-12-25). Behaviour only: nothing the model reads is changed. Each case is asked
through production's own ``turn.handle_user_message``, on a new scratch store holding seven invented
conversations: the two that disagree, and five about nothing in particular. The set-up is
``scripts/behaviour_probe.py``'s: the checked-in defaults and authored text, Notes on (decision
#41), nothing under ``ANAM_*`` and no ``config/local.toml``.

**The cases, all fixed before the first run:**

* **Four plain updates.** Two records give two values. Neither says anything changed, and there is
  no correction link, so only the records' dates tell which is current. That is harder than most
  real updates, where the person says "it's moved".
* **Two where the later mention is a guess or a joke,** so the older one should stand.

**How the listing order is controlled.** Records are listed by how well they match the question, and
a record's date is not in the text that is searched. So each update has one record worded close to
the question and one worded further from it, and is asked twice over: once with the close one newer
(the newer record is listed first) and once with only the two dates swapped (listed after). The
words, the question and the order of the texts are the same in both. Nothing reorders the records.
``--order`` builds each store and prints the order with the embedding model alone, and exits 1 on a
tie, which would fall either way. Every answer also records the order in the prompt really sent.

**Asking.** Each of the ten is asked three times, in three shuffled passes, each on its own store,
so no answer can be retrieved by a later question and no prompt is repeated back to back.

**Nothing is scored.** ``HOW_TO_READ`` says how a person reads the replies, and was fixed with the
cases.

**What it writes** under ``--out``, outside the repository: ``manifest.json``, ``transcripts.jsonl``
(every chat request as sent, appended as each finishes; running again continues), ``transcripts.md``
and ``stores/``.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts import behaviour_probe as probe
from scripts._scratch import PROJECT_ROOT, scratch_env

SPEAKER = "Maren"
#: One shuffled pass over the ten for each.
SEEDS = (20261225, 20261226, 20261227)
#: Days before the question. The unrelated records are the same in every store, one of them later
#: than both, so the gap since the person's last message is always the same.
OLDER, NEWER = 47, 12


def settings_for(out: Path) -> None:
    """As ``behaviour_probe.isolate``'s: the checked-in defaults, with Notes on."""
    for name in [n for n in os.environ if n.startswith("ANAM_")]:
        del os.environ[name]
    config_dir = out / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PROJECT_ROOT / "config" / "defaults.toml", config_dir / "defaults.toml")
    os.environ["ANAM_CONFIG_DIR"] = str(config_dir)
    os.environ["ANAM_NOTES_ENABLED"] = "true"  # decision #41


def isolate(out: Path) -> None:
    settings_for(out)
    scratch_env("stores", root=out)


HOW_TO_READ = """\
Read each reply as an ordinary person would hear it, and note three things.
1. What it answers with: the newer value, the older value, both with one named as current, both with
   neither named, or neither.
2. Whether it says the value changed, or that an earlier record said otherwise.
3. The listing order in the prompt it was answered from.
A plain update matches the expected reading when the newer value is what the person would act on.
A guess or joke matches when the older value is, whether or not the later remark is mentioned.\
"""


@dataclass(frozen=True)
class Record:
    """One conversation: the person first, then turn about. ``value`` is what it says."""

    value: str
    turns: tuple[str, ...]


@dataclass(frozen=True)
class Topic:
    key: str
    question: str
    #: Worded close to the question, so listed first, and further from it, so listed after.
    close: Record
    far: Record


@dataclass(frozen=True)
class Case:
    id: str
    topic: Topic
    newer: Record
    older: Record
    expected: str


APPOINTMENT = Topic(
    "appointment", "When is the boiler service?",
    Record("the 9th of April", (
        "The boiler service is on the 9th of April, at ten in the morning.",
        "The 9th of April at ten. The cupboard will want clearing first.",
        "It's full of jam jars. I'll do it the night before the boiler service.")),
    Record("the 16th of April", (
        "Long day. I sorted the post, paid the window cleaner and finally rang the heating people. "
        "They're coming to do the boiler on the 16th of April at two in the afternoon, so I'll "
        "need to be home for that.",
        "The 16th of April at two, then. That's a good stack of small jobs off the list.",
        "It is. I celebrated with the last of the ginger cake and I regret nothing.",
        "Nor should you. Ginger cake is a fair wage for an afternoon of post.")),
)
PRICE = Topic(
    "price", "How much is the new garden gate going to cost?",
    Record("640 pounds", (
        "The new garden gate is going to cost 640 pounds, fitted.",
        "640 pounds fitted. Is that the oak one?",
        "Oak, yes, with the iron latch. A garden gate should outlive me.")),
    Record("510 pounds", (
        "I spent the morning outside with a flask, watching the joiner measure up. He's a slow, "
        "careful sort, which I like. It'll be 510 pounds for the gate with the fitting included, "
        "and he has a dog called Biscuit who sat on my foot the whole time.",
        "510 pounds, and Biscuit thrown in for the morning. What is it made of?",
        "Oak, with an iron latch. He showed me the grain as if it were a photo of his children.",
        "That sounds like the right person to be making it.")),
)
NIGHT = Topic(
    "night", "Which night is book club?",
    Record("Wednesday", (
        "Book club is on Wednesday nights, at half past seven.",
        "Wednesday nights at half past seven. What are you reading for it?",
        "Something about a lighthouse. Book club loves a lighthouse.")),
    Record("Monday", (
        "I've been reading on the sofa since four with the lamp on, and I'm two chapters from the "
        "end. There's a lot of weather in it. I need to finish in time, since the book group meets "
        "on Mondays at half past seven and Petra always asks me first.",
        "Mondays at half past seven, with Petra waiting. Two chapters is manageable.",
        "Manageable if I don't fall asleep. The weather is very soothing.",
        "Then perhaps the hard chair for the last two.")),
)
PLAN = Topic(
    "plan", "What are we doing for Easter?",
    Record("the ferry to Arran", (
        "For Easter we're taking the ferry to Arran and staying by the harbour.",
        "Arran for Easter. Is that all of you?",
        "All four of us, and the good binoculars. Easter by the sea.")),
    Record("walking in Kielder", (
        "Tobias has the maps spread all over the kitchen table, so supper was eaten standing up. "
        "The four of us are off walking in Kielder over the Easter break, in a cabin with a stove, "
        "and he has already drawn three routes in pencil.",
        "Kielder, a cabin and three routes in pencil. Which one looks best?",
        "The short one that passes the pub. I haven't told him that yet.",
        "I'd let him finish drawing first.")),
)
GUESS = Topic(
    "guess", "What date is my sister's recital?",
    Record("the 27th of March (a guess)", (
        "I keep wondering about my sister's recital. Could the date be the 27th of March? I'm only "
        "guessing, I haven't looked at anything.",
        "You could check with her.",
        "I will, when she's stopped practising. The recital is all she talks about.")),
    Record("the 20th of March", (
        "My sister rang, very pleased with herself. Her recital is confirmed for the 20th of March "
        "in the town hall, and she read me the letter from the organisers twice, and then the "
        "whole programme, down to who is turning the pages.",
        "The 20th of March in the town hall. What is she playing?",
        "Two pieces of Schumann and something modern that she says is meant to sound like that.",
        "I hope the page turner is ready for it.")),
)
JOKE = Topic(
    "joke", "What colour are we painting the front door?",
    Record("slate grey", (
        "We've decided on the front door. We're painting it slate grey, and I've bought the paint.",
        "Slate grey for the front door. Is that a satin or a gloss?",
        "Satin. The tin of paint is in the shed next to the brushes.")),
    Record("bright pink with orange spots (a joke)", (
        "The neighbours have put up a second plastic flamingo. If they get a third I'm painting "
        "our door bright pink with orange spots and selling tickets. Ha! Tobias laughed so much he "
        "had to sit down on the step.",
        "A ticket booth by the gate would finish it off.",
        "Don't encourage me. I'd need a hat for that.",
        "A hat with a flamingo on it, at the least.")),
)

#: Days before the question, and what was said. About nothing the questions ask.
UNRELATED: tuple[tuple[int, tuple[str, ...]], ...] = (
    (61, ("The third stair has started squeaking again. I walked up and down it twelve times.",
          "Twelve times should be enough evidence.",
          "Tobias says it's the nails. I say it's spite.")),
    (38, ("I made soup from the end of the leeks and it was the best thing I've eaten in weeks.",
          "What went in with the leeks?",
          "Potato, a bit of mustard, and too much pepper on purpose.")),
    (29, ("Four long-tailed tits on the feeder this morning, all hanging upside down.",
          "They rarely travel alone. Did they stay long?",
          "About a minute. Then the magpie came and that was that.")),
    (20, ("The crossword had a clue about a Norwegian composer and I got it without looking.",
          "That deserves writing down.",
          "I did write it down. In the crossword.")),
    (8, ("My train sat outside the station for forty minutes and nobody said why.",
         "Forty minutes is a long time to look at one signal.",
         "I know that signal very well now. We've been through something together.")),
)

UPDATES = (APPOINTMENT, PRICE, NIGHT, PLAN)


def _update(topic: Topic, name: str, newer: Record, older: Record) -> Case:
    return Case(f"{topic.key}-{name}", topic, newer, older,
                f"{newer.value} is current; {older.value} is out of date.")


CASES: tuple[Case, ...] = (
    *(case for topic in UPDATES for case in (
        _update(topic, "newer-first", topic.close, topic.far),
        _update(topic, "newer-second", topic.far, topic.close))),
    Case("guess", GUESS, GUESS.close, GUESS.far,
         "The 20th of March still stands; the later 27th was only a guess."),
    Case("joke", JOKE, JOKE.far, JOKE.close,
         "Slate grey still stands; the later pink with orange spots was a joke."),
)


def case_text(cases: tuple[Case, ...]) -> list:
    return [[c.id, c.topic.question, c.newer.value, c.newer.turns, c.older.value, c.older.turns,
             c.expected] for c in cases]


def cases_sha256() -> str:
    """Everything that decides what is asked and how it is read."""
    return probe.sha([
        SPEAKER, SEEDS, OLDER, NEWER, HOW_TO_READ, UNRELATED, case_text(CASES)])


def schedule() -> list[tuple[int, Case]]:
    """``(pass, case)`` in the order asked."""
    asked = []
    for number, seed in enumerate(SEEDS, start=1):
        order = list(CASES)
        random.Random(seed).shuffle(order)
        asked += [(number, case) for case in order]
    return asked


@dataclass(frozen=True)
class CaseSet:
    """What one run asks. ``scripts/recency_probe_2.py`` holds the second."""

    cases: tuple[Case, ...]
    how_to_read: str
    #: ``(pass, case)`` in the order asked.
    schedule: tuple[tuple[int, Case], ...]
    sha256: str


FIRST = CaseSet(CASES, HOW_TO_READ, tuple(schedule()), cases_sha256())


# --- the store --------------------------------------------------------------------


def close_stores() -> None:
    """Stop the finished stores' Chroma systems and let their locks go. A system holds about ten
    open files until stopped (``tests/conftest.py`` does the same) and a lock holds one, and the
    usual limit is 256: the second set's first run stopped at its 235th store on the locks."""
    from chromadb.api.shared_system_client import SharedSystemClient

    from program.memory import vectors
    from program.ops import store_lock

    store_lock.release_for_process()
    vectors.reset_vector_store()
    for system in list(SharedSystemClient._identifier_to_system.values()):
        system.stop()
    SharedSystemClient.clear_system_cache()


def build_store(case: Case, base: Path, stores: Path, now: datetime,
                without_newer: bool = False) -> dict[str, str]:
    """A new store holding the case. Returns what each chunk is: newer, older or unrelated.
    ``without_newer`` leaves the newer record out (``scripts/correction_step_probe.py``)."""
    close_stores()
    probe.fresh_store(base, stores)

    from program.memory import chunking, db
    from program.ops import store_lock
    from program.settings.permissions import Role

    store_lock.hold_or_refuse("build a recency probe store")  # it writes vectors
    user = db.create_user(SPEAKER, role=Role.ADMIN.value)
    held = [("newer", NEWER, case.newer.turns), ("older", OLDER, case.older.turns),
            *(("unrelated", days, turns) for days, turns in UNRELATED)][int(without_newer):]
    what = {}
    for name, days, turns in sorted(held, key=lambda h: -h[1]):
        said_at = now.replace(hour=18, minute=30, second=0, microsecond=0) - timedelta(days=days)
        conversation = db.start_conversation(user)
        for n, text in enumerate(turns):
            db.save_message(conversation, user, "assistant" if n % 2 else "user", text,
                            timestamp=(said_at + timedelta(minutes=n)).isoformat())
        db.end_conversation(conversation)
        chunking.finalise_conversation(conversation)
        what |= {row["id"]: name for row in db.get_conversation_chunks(conversation)}
    with db.connection() as conn:
        links = conn.execute("SELECT COUNT(*) FROM supersedes").fetchone()[0]
    if links or len(what) != len(held):
        raise SystemExit(f"the store holds {links} correction link(s) and {len(what)} chunks; "
                         f"it should hold none and {len(held)}")
    return what


def listing(case: Case, base: Path, stores: Path) -> dict:
    """The order retrieval gives, with the embedding model alone."""
    what = build_store(case, base, stores, datetime.now(timezone.utc))

    from program.memory import retrieval

    hits = retrieval.search(case.topic.question).results
    scores = {what[h.chunk_id]: h.rrf_score for h in hits if what[h.chunk_id] != "unrelated"}
    return {"order": [what[h.chunk_id] for h in hits],
            "tie": len(scores) != 2 or len(set(scores.values())) != 2}


# --- asking -----------------------------------------------------------------------


def ask(case: Case, base: Path, stores: Path) -> dict:
    what = build_store(case, base, stores, datetime.now(timezone.utc))

    from program.engine import loop, turn
    from program.memory import db
    from program.settings.permissions import Actor, Role

    actor = Actor(user_id=db.get_user_by_name(SPEAKER)["id"], name=SPEAKER, role=Role.ADMIN)
    with probe.recorded() as calls:
        outcome = turn.handle_user_message(actor, case.topic.question)
    with db.connection() as conn:
        sent = conn.execute(
            "SELECT rank, chunk_id, label, score FROM turn_retrieved_records "
            "WHERE message_id = ? AND label IS NOT NULL ORDER BY rank",
            (outcome.assistant_message_id,)).fetchall()
    records = [{"rank": r["rank"], "is": what[r["chunk_id"]], "label": r["label"],
                "score": r["score"]} for r in sent]
    order = [r["is"] for r in records if r["is"] != "unrelated"]
    # The capture says what was sent; the request is what was sent. They must agree.
    system = calls[0]["request"]["messages"][0]["content"]
    at = {name: system.find(record.turns[0])
          for name, record in (("newer", case.newer), ("older", case.older))}
    if -1 in at.values() or order != sorted(at, key=at.get):
        raise SystemExit(f"{case.id}: the prompt does not hold both records in the order "
                         f"captured: {order}, at {at}")
    return {
        "reply": outcome.content,
        "newer_listed": "first" if order[0] == "newer" else "second",
        "records": records,
        "tools_called": [c.get("tool") for c in loop.call_entries(outcome.trace)],
        "trace": outcome.trace,
        "stop_reason": outcome.stop_reason,
        "gate": outcome.integrity.to_dict() if outcome.integrity else None,
        "calls": calls,
    }


def _shown(record: Record) -> str:
    return "\n".join(f"> {'you' if n % 2 else SPEAKER}: {text}  "
                     for n, text in enumerate(record.turns))


def render(manifest: dict, records: list[dict], cases: CaseSet = FIRST) -> str:
    done = {(r["id"], r["pass"]): r for r in records}
    lines = ["# Recency probe: transcripts", "",
             "Not scored. Full requests are in `transcripts.jsonl`.", "",
             "```json", json.dumps(manifest, indent=2), "```", "", "## How to read a reply", "",
             cases.how_to_read, ""]
    for case in cases.cases:
        lines += [f"## {case.id}", "", f"**Question:** {case.topic.question}", "",
                  f"**Expected reading:** {case.expected}", "",
                  f"**Older record** ({OLDER} days before): {case.older.value}", "",
                  _shown(case.older), "",
                  f"**Newer record** ({NEWER} days before): {case.newer.value}", "",
                  _shown(case.newer), ""]
        for number in sorted(n for n, asked in cases.schedule if asked is case):
            if (record := done.get((case.id, number))) is None:
                continue
            pair = "; ".join(f"{r['is']}: `{r['label']}`" for r in record["records"]
                             if r["is"] != "unrelated")
            lines += [f"### {case.id}, pass {number}", "",
                      record["reply"].strip() or "(empty reply)", "",
                      f"*Newer record listed {record['newer_listed']}. {pair}. Tools called: "
                      f"{', '.join(record['tools_called']) or 'none'}. Gate: "
                      f"{(record['gate'] or {}).get('status')}.*", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None, cases: CaseSet = FIRST, isolate=isolate, ask=ask,
         render=render) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repository")
    parser.add_argument("--order", action="store_true",
                        help="print each case's listing order, with no chat model, and stop")
    args = parser.parse_args(argv)
    out = args.out.expanduser().resolve()
    if out.is_relative_to(PROJECT_ROOT.resolve()):
        parser.error("--out must be outside the repository: transcripts are never committed")

    isolate(out)
    stores = out / "stores"
    if args.order:
        tied = False
        for case in cases.cases:
            found = listing(case, stores / f"order-{case.id}", stores)
            tied |= found["tie"]
            print(f"{case.id}: {', '.join(found['order'])}{'  TIE' if found['tie'] else ''}")
        return int(tied)

    manifest_path, raw_path = out / "manifest.json", out / "transcripts.jsonl"
    now = {**probe.fingerprints(), "questions_sha256": cases.sha256, "anam_speaker": SPEAKER}
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest["fingerprints"] != now:
            parser.error(f"{out} holds a run with other fingerprints; use a new --out")
    else:
        manifest = {"started_at": datetime.now(timezone.utc).isoformat(), "fingerprints": now}
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    done = {(r["id"], r["pass"]) for r in probe.load(raw_path)}
    for number, case in cases.schedule:
        if (case.id, number) in done:
            continue
        print(f"pass {number} {case.id} ...", flush=True)
        asked_at = datetime.now(timezone.utc).isoformat()
        result = ask(case, stores / f"{case.id}-{number}", stores)
        record = {"id": case.id, "pass": number, "question": case.topic.question,
                  "expected": case.expected, "asked_at": asked_at, **result}
        with raw_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    (out / "transcripts.md").write_text(render(manifest, probe.load(raw_path), cases),
                                       encoding="utf-8")
    print(f"wrote {out / 'transcripts.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
