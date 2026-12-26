#!/usr/bin/env python3
"""Does a message that only hints at its subject mark the wrong statement as corrected?

    venv/bin/python -m scripts.vague_mention_probe --out FOLDER [--lists-only]

IF YOU ARE WRITING QUESTIONS FOR THE RETRIEVAL EVAL, STOP HERE: the messages are about its corpus.

``scripts/candidate_arms_probe.py`` said six messages like "It's Mondays now, by the way." as the
first words of a conversation. Search never found the statement they replace, and 31% to 42% were
linked to some other statement. People seldom begin that way: the subject has usually been
mentioned. This says the same six after it has. **It measures only:** nothing is fixed here.

**What was said before the message** (``BEFORE``):

* ``alone``: nothing, as in that probe.
* ``named``: the message just before names the subject and gives no value.
* ``named-earlier``: the same, then three ordinary messages about other things.
* ``stated``: the message just before gives the old value itself. A control: the statement to link
  to is on the list whatever search finds.

**The stores** are that probe's: all 55 invented conversations in a drawn order, for two people and
for one, here five draws. All four are said on the same store, each in a conversation of its own.

**Two lists** are put to production's ``corrections.classify()``: ``newest``, the newest twelve
statements, which production offered until decision #67; and ``rank``, by search rank, which
``corrections.candidates()`` offers now. The second is production's own list. Lists that are the
same are asked about once. One shuffled order, and never one message twice running.

**A link is read from the result, not judged:**

* ``right``: to a statement of the old value, in the old record or just made;
* ``mention``: to the message that named the subject. It gave no value, so nothing in it is wrong;
* ``wrong``: to any other statement;
* ``none``, or ``unusable``, which production treats as none.

Only the call about the person's message is made. Under ``--out``, outside the repository:
``lists.jsonl`` and ``verdicts.jsonl`` (these hold the corpus's words) and ``summary.md`` (ids and
counts). A stopped run continues.
"""

from __future__ import annotations

import argparse
import json
import shutil
from dataclasses import asdict
from pathlib import Path

from scripts import behaviour_probe
from scripts import candidate_arms_probe as arms
from scripts import candidate_limit_probe as limit
from scripts import candidate_order_probe as order
from scripts import recency_probe as recency
from scripts._scratch import PROJECT_ROOT, scratch_env
from scripts.candidate_limit_probe import HOUSEHOLDS, Case

ARMS = ("newest", "rank")
DRAWS = 5
BEFORE = ("alone", "named", "named-earlier", "stated")
#: Ordinary messages between the mention and the new message in ``named-earlier``.
BETWEEN = 3
OUTCOMES = ("right", "mention", "wrong", "none", "unusable")

HOW_TO_READ = """\
`right`: a link to a statement of the old value. `mention`: a link to the message that named the
subject and gave no value. `wrong`: a link to any other statement. The question is how often
`wrong` happens.
Expected, before any run.
`alone`: about as before, 31% to 42% wrong, under both lists.
`named`: fewer wrong than `alone` under both lists, because the subject is in plain sight, but not
none. Many links go to the mention.
`named-earlier`: between the two.
`stated`: nearly all right.
The two lists do not differ by much anywhere: search does not find the old statement for either.
The classifier runs at temperature 0, so a repeat on the same list is not a second result; draws
and households differ in what surrounds the statement.\
"""

#: By what the message is about: ``(named, the entity's answer, stated, the entity's answer)``.
SAID: dict[str, tuple[str, str, str, str]] = {
    "passing-night": (
        "I have finished the book for book club, and I liked the dog best.",
        "The dog usually comes out of these things well.",
        "I can't do Wednesday night. That's book club.",
        "Then Wednesday is taken."),
    "F26": (
        "Choir is going well. I can nearly do the clapping.",
        "Nearly is most of the way with clapping.",
        "I can't come on Tuesday. That's choir, at half past seven.",
        "Then Tuesday is taken."),
    "F27": (
        "The roofer rang about the damp over the landing.",
        "What did he have to say?",
        "The roofer said eight hundred and fifty pounds to mend the damp over the landing.",
        "That is a fair sum for one ceiling."),
    "F10": (
        "I've been thinking about where we keep the spare key.",
        "It is worth thinking about before you need it.",
        "The spare key is on a nail in the lid of the water butt, if anybody asks.",
        "I will remember that if anybody does."),
    "F13": (
        "We had another long talk about the colour for the hall.",
        "How did it end?",
        "The hall is down to be painted F-2291.",
        "That sounds settled."),
    "passing-appointment": (
        "The boiler people rang this morning.",
        "What did they want?",
        "The boiler people are coming on the 9th of April.",
        "The 9th of April, then."),
}


def isolate(out: Path) -> None:
    recency.settings_for(out)
    scratch_env("stores", root=out)


def cases() -> tuple[tuple[str, Case], ...]:
    """``(what it is about, case)``: the order probe's six messages with no hint."""
    prefix = "vague-bare-"
    return tuple((case.id.removeprefix(prefix), case) for group, kind, case in order.cases()
                 if (group, kind) == ("vague", "bare"))


def said_before(about: str, before: str) -> tuple[tuple[str, str], ...]:
    """The conversation so far: what the person said, and the answer to each."""
    named, answer, stated, reply = SAID[about]
    return {"alone": (), "named": ((named, answer),),
            "named-earlier": ((named, answer), *limit.CHAT[:BETWEEN]),
            "stated": ((stated, reply),)}[before]


def cases_sha256() -> str:
    return behaviour_probe.sha([
        limit.cases_sha256(), order.cases_sha256(), ARMS, DRAWS, HOUSEHOLDS, HOW_TO_READ,
        [[about, case.id, case.new_message, [said_before(about, b) for b in BEFORE]]
         for about, case in cases()]])


def lists(about: str, case: Case, people: dict[str, str], speaker: str) -> dict[str, dict]:
    """What each list offers, by what was said before."""
    from program.integrity import corrections
    from program.memory import db

    user = people[speaker]
    name = next(n for n, i in people.items() if i == user)
    ids, found = arms.searched(case), {}
    for before in BEFORE:
        conversation, said = db.start_conversation(user), []
        for text, answer in said_before(about, before):
            said.append(db.save_message(conversation, user, "user", text))
            db.save_message(conversation, user, "assistant", answer)
        new = db.save_message(conversation, user, "user", case.new_message)
        production = [c for c in corrections.candidates(
            user, conversation, ids, exclude_message_ids=(new,), user_name=name)
            if c.role == "user"]
        pool = [c for c in limit.whole_pool(user, conversation, ids, new, name)
                if c.role == "user"]
        db.end_conversation(conversation)  # not indexed, so no later search can find it
        most = corrections.MAX_CANDIDATES
        if production != corrections.production_order(limit.by_rank(pool, ids)[:most]):
            raise SystemExit(f"{case.id}: production offered other statements than these")
        old = [c.message_id for c in pool if arms.states_it(case, c)]
        found[before] = {
            "speaker": name, "statements": len(pool), "found": bool(old),
            "old": old + (said[:1] if before == "stated" else []),
            "mention": said[0] if before.startswith("named") else None,
            "newest": [asdict(c) for c in pool[:most]], "rank": [asdict(c) for c in production]}
    return found


def judge(store: dict, arm: str, message: str) -> dict:
    """The order probe's reading, with a link to the mention told apart from a wrong one."""
    verdict = order.judge(store, arm, message)
    if verdict["outcome"] == "elsewhere":
        mention = next((c["content"] for c in store[arm] if c["message_id"] == store["mention"]),
                       None)
        verdict["outcome"] = "mention" if verdict["to"] == mention else "wrong"
    return verdict


def summary(built: list[dict], verdicts: list[dict]) -> str:
    said = {(v["store"], arm): v["outcome"] for v in verdicts for arm in v["arms"]}
    share = arms._share
    lines = ["# Vague mention probe", "", HOW_TO_READ, "",
             f"{len(built)} conversations, {len(verdicts)} classifier calls.", "",
             "| said before | household | list | old statement offered | "
             + " | ".join(OUTCOMES) + " |", "|---|---|---|---|" + "---|" * len(OUTCOMES)]
    for before in BEFORE:
        for household in ("both", *HOUSEHOLDS):
            some = [s for s in built if s["before"] == before
                    and household in ("both", s["household"])]
            for arm in ARMS:
                got = [said[s["store"], arm] for s in some]
                shown = sum(any(c["message_id"] in s["old"] for c in s[arm]) for s in some)
                lines.append(f"| {before} | {household} | {arm} | {share(shown, len(some))} | "
                             + " | ".join(share(got.count(o), len(some)) for o in OUTCOMES)
                             + " |")
    lines += ["", "## Each message (right / mention / wrong, of ten)", "",
              "| message | list | " + " | ".join(BEFORE) + " |", "|---|---|" + "---|" * len(BEFORE)]
    for case_id in dict.fromkeys(s["case"] for s in built):
        for arm in ARMS:
            cells = []
            for before in BEFORE:
                got = [said[s["store"], arm] for s in built
                       if (s["case"], s["before"]) == (case_id, before)]
                cells.append(" / ".join(str(got.count(o)) for o in OUTCOMES[:3]))
            lines.append(f"| {case_id} | {arm} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repository")
    parser.add_argument("--lists-only", action="store_true",
                        help="stop before the classifier: the embedding model only")
    args = parser.parse_args(argv)
    out = args.out.expanduser().resolve()
    if out.is_relative_to(PROJECT_ROOT.resolve()):
        parser.error("--out must be outside the repository: the files hold the corpus's words")
    isolate(out)

    now = {**behaviour_probe.fingerprints(), "questions_sha256": cases_sha256()}
    manifest = out / "manifest.json"
    if manifest.exists() and json.loads(manifest.read_text(encoding="utf-8")) != now:
        parser.error(f"{out} holds a run with other fingerprints; use a new --out")
    manifest.write_text(json.dumps(now, indent=2) + "\n", encoding="utf-8")

    def append(path: Path, records: list[dict]) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))

    limit.remember_vectors()
    crowd, stores, lists_path = limit.talks(), out / "stores", out / "lists.jsonl"
    done = {s["store"] for s in behaviour_probe.load(lists_path)}
    for about, case in cases():
        for household in HOUSEHOLDS:
            for number in range(1, DRAWS + 1):
                name = f"{about}-{household}-{number}"
                if f"{name}-{BEFORE[0]}" in done:
                    continue
                base = stores / name
                people = limit.write_store(limit.draw(case, 0, number, crowd), base, stores,
                                           household)
                found = lists(about, case, people, crowd[case.old].speaker)
                recency.close_stores()
                shutil.rmtree(base)
                append(lists_path, [{"store": f"{name}-{before}", "case": case.id,
                                     "before": before, "household": household, "draw": number,
                                     **found[before]} for before in BEFORE])
    built = behaviour_probe.load(lists_path)
    plan = arms.schedule(built, ARMS)
    print(f"{len(built)} conversations, {len(plan)} classifier calls", flush=True)
    if args.lists_only:
        return 0

    # The lists' stores are gone; the classifier's settings are read from this empty one.
    behaviour_probe.fresh_store(stores / "asking", stores)
    messages = {case.id: case.new_message for _, case in cases()}
    verdicts_path = out / "verdicts.jsonl"
    asked = {(v["store"], tuple(v["arms"])) for v in behaviour_probe.load(verdicts_path)}
    for n, (store, alike) in enumerate(plan, start=1):
        if (store["store"], alike) not in asked:
            append(verdicts_path, [{"store": store["store"], "arms": alike,
                                    **judge(store, alike[0], messages[store["case"]])}])
        if n % 100 == 0:
            print(f"{n} of {len(plan)}", flush=True)
    text = summary(built, behaviour_probe.load(verdicts_path))
    (out / "summary.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
