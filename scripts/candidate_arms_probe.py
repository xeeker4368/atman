#!/usr/bin/env python3
"""Choosing the correction step's twelve candidates by time and by search together.

    venv/bin/python -m scripts.candidate_arms_probe --out FOLDER [--offline] [--arms A ...]

IF YOU ARE WRITING QUESTIONS FOR THE RETRIEVAL EVAL, STOP HERE: the messages are about its corpus.

Lyle asked (2026-12-25) whether the choice should use both how new a statement is and how well it
matches. This adds that to the two earlier probes, whose cases it uses as they stand:
``scripts/candidate_limit_probe.py`` (is the statement offered at all, over 880 stores; no chat
model) and ``scripts/candidate_order_probe.py`` (does the classifier then judge well). **It measures
only:** no production code, prompt or setting is changed.

**The arms.** All put the current conversation's statements first, newest first, and then order the
statements in the records search returned. Twelve are offered, shown newest first as production
does.

* ``newest``: by time. Production's own until 2026-12-25.
* ``rank``: record by record as search ranked them, newest first within one. Production's own since,
  and checked against ``corrections.candidates()`` at every store.
* ``split``: turn about, the newest not yet taken and the best ranked not yet taken, the newest
  first. So the places left are split evenly, with no statement twice.
* ``fused``: one score from both. A statement's place by time and its record's place in the search
  results are combined by reciprocal rank fusion, ``1 / (k + time) + 1 / (k + search)``, with
  retrieval's own ``k`` and equal weight. Statements in one record share its search place. A tie
  goes to the newer.
* ``fused-level`` (offline only, CC's addition): the same, but a statement's search place counts the
  statements in better records rather than the records. Search places then run as far as time
  places do. In ``fused`` they stop at 7, while time goes on to 30 or more.

Nothing is tuned: ``k`` and the weights were fixed before any result.

**Offline:** the limit probe's 880 stores again, from the same seeds.

**The classifier:** the order probe's 58 messages on its 348 stores, and its 12 vague messages
again on 144 more where the age of the replaced statement is set: its conversation is the 2nd, 4th
or 6th newest in the store (``vague-recent``), or the 2nd, 4th or 6th oldest (``vague-old``). Lists
that are the same are asked about once. All arms are asked in one shuffled order.

Under ``--out``, outside the repository: ``offline.jsonl`` and ``summary.md`` (ids and counts),
``lists.jsonl`` and ``verdicts.jsonl`` (these hold the corpus's words). A stopped run continues.
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
from dataclasses import asdict
from pathlib import Path

from scripts import behaviour_probe
from scripts import candidate_limit_probe as limit
from scripts import candidate_order_probe as order
from scripts import recency_probe as recency
from scripts._scratch import PROJECT_ROOT, scratch_env
from scripts.candidate_limit_probe import DRAWS, EARLIER, HOUSEHOLDS, SIZES, Case

ARMS = ("newest", "rank", "split", "fused")
OFFLINE_ARMS = (*ARMS, "fused-level")
OFFERED = 12
SEED = 20270101
AGES = ("recent", "old")
GROUPS = ("replace", "nothing", "vague", "vague-recent", "vague-old")

HOW_TO_READ = """\
A link is read as in the order probe: `right`, `elsewhere`, `none`, or `unusable`.
Expected, before any run.
Offline: `split` cuts almost nothing where search ranks the record well, since the best record's
statements all have a place within eight or so. `fused` falls between `newest` and `rank`, and
nearer `newest`: by arithmetic, the whole range of search places (1 to 7) is worth about eight
places of time, so an old statement in the best record still falls behind many newer ones.
`fused-level` cuts less than `fused`.
The classifier: right links on `replace` follow how often the statement is offered. False links on
`nothing` do not differ between the arms.
`vague-recent`: `newest`, `split` and `fused` do at least as well as `rank`.
`vague-old`: `rank` and `split` do better than the other two, where search finds the statement at
all.\
"""


def isolate(out: Path) -> None:
    recency.settings_for(out)
    scratch_env("stores", root=out)


# --- the arms -------------------------------------------------------------------------


def arrange(arm: str, pool: list, place: dict[str, int], k: int) -> list:
    """``pool`` in ``arm``'s order. ``pool`` is newest first. ``place`` is where search put each
    statement's record; a statement that is not in it is of this conversation."""
    current = [c for c in pool if c.message_id not in place]
    newest = [c for c in pool if c.message_id in place]
    if arm == "newest":
        return current + newest
    ranked = sorted(newest, key=lambda c: place[c.message_id])  # stable: newest first within one
    if arm == "rank":
        return current + ranked
    if arm == "split":
        taken: list = []
        while len(taken) < len(newest):
            for line in (newest, ranked):
                if (following := next((c for c in line if c not in taken), None)) is not None:
                    taken.append(following)
        return current + taken
    if arm == "fused":
        search = place
    elif arm == "fused-level":
        search = {c.message_id: 1 + sum(place[o.message_id] < place[c.message_id] for o in newest)
                  for c in newest}
    else:
        raise ValueError(arm)
    score = {c.message_id: 1 / (k + time) + 1 / (k + search[c.message_id])
             for time, c in enumerate(newest, start=1)}
    return current + sorted(newest, key=lambda c: -score[c.message_id])


def search_places(ids: list[str]) -> dict[str, int]:
    """Message id to its record's place, the best one if it is in two."""
    from program.memory import db

    place: dict[str, int] = {}
    for n, chunk_id in enumerate(ids, start=1):
        for row in db.get_messages_in_chunks([chunk_id]):
            place.setdefault(row["id"], n)
    return place


def offered(case: Case, people: dict[str, str], speaker: str, earlier: int, arms: tuple[str, ...],
            ids: list[str]) -> tuple[str, list, dict[str, list]]:
    """``(name, pool, each arm's order)`` of the person's statements, production's list checked."""
    from program import config
    from program.integrity import corrections
    from program.memory import db

    user = people[speaker]
    name = next(n for n, i in people.items() if i == user)
    conversation = db.start_conversation(user)
    for said, answer in limit.CHAT[:earlier]:
        db.save_message(conversation, user, "user", said)
        db.save_message(conversation, user, "assistant", answer)
    new = db.save_message(conversation, user, "user", case.new_message)
    production = [c for c in corrections.candidates(
        user, conversation, ids, exclude_message_ids=(new,), user_name=name) if c.role == "user"]
    pool = [c for c in limit.whole_pool(user, conversation, ids, new, name) if c.role == "user"]
    db.end_conversation(conversation)  # not indexed, so no later search can find it
    place = search_places(ids)
    ordered = {arm: arrange(arm, pool, place, config.retrieval_rrf_k()) for arm in arms}
    if production != corrections.production_order(ordered["rank"][:OFFERED]):
        raise SystemExit(f"{case.id}: production offered other statements than these")
    if ordered["newest"] != pool or ordered["rank"] != limit.by_rank(pool, ids):
        raise SystemExit(f"{case.id}: these orders are not the limit probe's")
    return name, pool, ordered


def searched(case: Case) -> list[str]:
    from program.memory import retrieval

    found = retrieval.search(case.new_message)
    if not (found.lexical.ran and found.vector.ran):
        raise SystemExit(f"{case.id}: a search leg did not run")
    return [hit.chunk_id for hit in found.results]


def states_it(case: Case, candidate) -> bool:
    return any(quote in candidate.content for quote in case.quotes)


# --- what is asked --------------------------------------------------------------------


def aged(chosen: list, old: str, age: str, number: int) -> list:
    """The same store with the old conversation 2nd, 4th or 6th from one end of it, by draw."""
    rest = [t for t in chosen if t.key != old]
    away = 2 * number - 1  # conversations between it and that end
    at = len(rest) - away if age == "recent" else away
    return [*rest[:at], next(t for t in chosen if t.key == old), *rest[at:]]


def stores_to_ask(crowd: dict) -> list[tuple[str, str, Case, int, list]]:
    """``(group, kind, case, draw, conversations in order)``, for each household alike."""
    found = []
    for group, kind, case in order.cases():
        for number in range(1, order.DRAWS + 1):
            chosen = limit.draw(case, 0, number, crowd)
            found.append((group, kind, case, number, chosen))
            if group == "vague":
                found += [(f"vague-{age}", kind, case, number, aged(chosen, case.old, age, number))
                          for age in AGES]
    return found


def cases_sha256() -> str:
    return behaviour_probe.sha([
        limit.cases_sha256(), order.cases_sha256(), OFFLINE_ARMS, OFFERED, SEED, HOW_TO_READ,
        [[group, case.id, number, [t.key for t in chosen]]
         for group, _, case, number, chosen in stores_to_ask(limit.talks())]])


def schedule(built: list[dict], arms: tuple[str, ...] = ARMS) -> list[tuple[dict, tuple[str, ...]]]:
    """``(store, arms)`` as asked: a call for each different list, shuffled, and never two in a row
    about one message."""
    waiting = []
    for store in built:
        same: dict[str, list[str]] = {}
        for arm in arms:
            same.setdefault(json.dumps([c["message_id"] for c in store[arm]]), []).append(arm)
        waiting += [(store, tuple(alike)) for alike in same.values()]
    random.Random(SEED).shuffle(waiting)
    asked: list[tuple[dict, tuple[str, ...]]] = []
    while waiting:
        last = asked[-1][0]["case"] if asked else None
        at = next((n for n, (s, _) in enumerate(waiting) if s["case"] != last), None)
        if at is not None:
            asked.append(waiting.pop(at))
            continue
        call = waiting.pop()  # only the last message's are left: put it where it first fits
        ids = [None, *(s["case"] for s, _ in asked)]
        asked.insert(next(n for n in range(len(asked))
                          if call[0]["case"] not in (ids[n], ids[n + 1])), call)
    return asked


# --- the summary ----------------------------------------------------------------------


def _share(n: int, of: int) -> str:
    return f"{n} of {of} ({n / of:.0%})" if of else "-"


def offline_summary(records: list[dict]) -> list[str]:
    lines = ["## Offline: cut at 12, of the stores where search found the statement", "",
             "| household | already said | " + " | ".join(OFFLINE_ARMS) + " |",
             "|---|---|" + "---|" * len(OFFLINE_ARMS)]

    def cut(some, earlier, arm):
        places = [r["places"][str(earlier)][arm] for r in some if r["found"]]
        return _share(sum(p > OFFERED for p in places), len(places))

    for household in HOUSEHOLDS:
        some = [r for r in records if r["household"] == household]
        for earlier in EARLIER:
            lines.append(f"| {household} | {earlier} | " + " | ".join(
                cut(some, earlier, arm) for arm in OFFLINE_ARMS) + " |")
    lines += ["", "| household | conversations | " + " | ".join(OFFLINE_ARMS) + " |",
              "|---|---|" + "---|" * len(OFFLINE_ARMS)]
    for household in HOUSEHOLDS:
        for size in SIZES:
            some = [r for r in records if (r["household"], r["size"]) == (household, size)]
            lines.append(f"| {household} | {size or 'all'} | " + " | ".join(
                cut(some, 0, arm) for arm in OFFLINE_ARMS) + " |")
    lines += ["", "| household | the old conversation is in the | " + " | ".join(OFFLINE_ARMS)
              + " |", "|---|---|" + "---|" * len(OFFLINE_ARMS)]
    for household in HOUSEHOLDS:
        for n, label in enumerate(("newest third", "middle third", "oldest third")):
            some = [r for r in records if r["household"] == household
                    and min(2, 3 * r["newer_conversations"] // r["conversations"]) == n]
            lines.append(f"| {household} | {label} | " + " | ".join(
                cut(some, 0, arm) for arm in OFFLINE_ARMS) + " |")
    return lines


def summary(built: list[dict], verdicts: list[dict],
            arms: tuple[str, ...] = ARMS) -> list[str]:
    said = {(v["store"], arm): v["outcome"] for v in verdicts for arm in v["arms"]}
    lines = ["", "## The classifier", "", f"{len(built)} stores, {len(verdicts)} calls.", "",
             "| messages | household | stores | search found it | arm | offered | right | "
             "elsewhere | none | unusable |", "|---|---|---|---|---|---|---|---|---|---|"]

    def rows(label, some, household):
        found = sum(s["found"] for s in some)
        for arm in arms:
            got = [said[s["store"], arm] for s in some]
            shown = sum(any(c["message_id"] in s["old"] for c in s[arm]) for s in some)
            lines.append(
                f"| {label} | {household} | {len(some)} | {found} | {arm} | "
                + " | ".join(_share(n, len(some)) for n in (shown, *(got.count(o) for o in (
                    "right", "elsewhere", "none", "unusable")))) + " |")

    for group in GROUPS:
        for household in HOUSEHOLDS:
            rows(group, [s for s in built if (s["group"], s["household"]) == (group, household)],
                 household)
    for group, kind in dict.fromkeys((s["group"], s["kind"]) for s in built
                                     if s["group"] != "replace"):
        rows(f"{group}: {kind}", [s for s in built if (s["group"], s["kind"]) == (group, kind)],
             "both")
    lines += ["", "## Each message (every store; offered / right / elsewhere)", "",
              "| message | group | stores | found | " + " | ".join(arms) + " |",
              "|---|---|---|---|" + "---|" * len(arms)]
    for group, case_id in dict.fromkeys((s["group"], s["case"]) for s in built):
        some = [s for s in built if (s["group"], s["case"]) == (group, case_id)]
        cells = []
        for arm in arms:
            got = [said[s["store"], arm] for s in some]
            shown = sum(any(c["message_id"] in s["old"] for c in s[arm]) for s in some)
            cells.append(f"{shown} / {got.count('right')} / {got.count('elsewhere')}")
        lines.append(f"| {case_id} | {group} | {len(some)} | {sum(s['found'] for s in some)} | "
                     + " | ".join(cells) + " |")
    return lines


# --- the run --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repository")
    parser.add_argument("--offline", action="store_true",
                        help="stop before the classifier: the embedding model only")
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS),
                        help="put only these to the classifier (the lists are built for all)")
    args = parser.parse_args(argv)
    out = args.out.expanduser().resolve()
    if out.is_relative_to(PROJECT_ROOT.resolve()):
        parser.error("--out must be outside the repository: the files hold the corpus's words")
    isolate(out)

    arms = tuple(arm for arm in ARMS if arm in args.arms)
    now = {**behaviour_probe.fingerprints(), "questions_sha256": cases_sha256(), "arms": arms}
    now = json.loads(json.dumps(now))
    manifest = out / "manifest.json"
    if manifest.exists() and json.loads(manifest.read_text(encoding="utf-8")) != now:
        parser.error(f"{out} holds a run with other fingerprints; use a new --out")
    manifest.write_text(json.dumps(now, indent=2) + "\n", encoding="utf-8")

    def append(path: Path, record: dict) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    limit.remember_vectors()
    crowd, stores = limit.talks(), out / "stores"

    def on_a_store(name: str, chosen: list, household: str, measure) -> dict:
        base = stores / name
        found = measure(limit.write_store(chosen, base, stores, household))
        recency.close_stores()
        shutil.rmtree(base)
        return found

    offline_path = out / "offline.jsonl"
    done = {r["store"] for r in behaviour_probe.load(offline_path)}
    for size in SIZES:
        for case in limit.cases():
            for household in HOUSEHOLDS:
                for number in range(1, DRAWS + 1):
                    name = f"{case.id}-{size}-{household}-{number}"
                    if name in done:
                        continue
                    chosen = limit.draw(case, size, number, crowd)
                    old = next(t for t in chosen if t.key == case.old)

                    def places(people, case=case, old=old):
                        ids, found = searched(case), {}
                        for earlier in EARLIER:
                            _, _, ordered = offered(case, people, old.speaker, earlier,
                                                    OFFLINE_ARMS, ids)
                            found[str(earlier)] = {arm: next(
                                (n for n, c in enumerate(line, 1) if states_it(case, c)), None)
                                for arm, line in ordered.items()}
                        return found

                    found = on_a_store(name, chosen, household, places)
                    append(offline_path, {
                        "store": name, "id": case.id, "size": size, "household": household,
                        "draw": number, "conversations": len(chosen),
                        "newer_conversations": len(chosen) - 1 - chosen.index(old),
                        "found": found["0"]["newest"] is not None, "places": found})
        print(f"offline: size {size or 'all'} done", flush=True)

    lists_path = out / "lists.jsonl"
    done = {s["store"] for s in behaviour_probe.load(lists_path)}
    to_ask = stores_to_ask(crowd)
    for group, kind, case, number, chosen in to_ask:
        for household in HOUSEHOLDS:
            name = f"{group}-{case.id}-{household}-{number}"
            if name in done:
                continue

            def chosen_by_arm(people, case=case):
                ids = searched(case)
                from program.integrity import corrections

                speaker, pool, ordered = offered(case, people, crowd[case.old].speaker, 0, ARMS,
                                                 ids)
                old = [c.message_id for c in pool if states_it(case, c)]
                return {"speaker": speaker, "statements": len(pool), "found": bool(old), "old": old,
                        **{arm: [asdict(c) for c in corrections.production_order(line[:OFFERED])]
                           for arm, line in ordered.items()}}

            append(lists_path, {"store": name, "case": case.id, "group": group, "kind": kind,
                                "household": household, "draw": number,
                                **on_a_store(name, chosen, household, chosen_by_arm)})
    built, offline = behaviour_probe.load(lists_path), behaviour_probe.load(offline_path)
    plan = schedule(built, arms)
    print(f"{len(built)} stores to ask about, {len(plan)} classifier calls", flush=True)
    text = ["# Candidate arms probe", "", HOW_TO_READ, "", *offline_summary(offline)]
    if args.offline:
        print("\n".join(text))
        return 0

    # The lists' stores are gone; the classifier's settings are read from this empty one.
    behaviour_probe.fresh_store(stores / "asking", stores)
    messages = {case.id: case.new_message for _, _, case, _, _ in to_ask}
    verdicts_path = out / "verdicts.jsonl"
    asked = {(v["store"], tuple(v["arms"])) for v in behaviour_probe.load(verdicts_path)}
    for n, (store, alike) in enumerate(plan, start=1):
        if (store["store"], alike) not in asked:
            append(verdicts_path, {"store": store["store"], "arms": alike,
                                   **order.judge(store, alike[0], messages[store["case"]])})
        if n % 200 == 0:
            print(f"{n} of {len(plan)}", flush=True)
    text += summary(built, behaviour_probe.load(verdicts_path), arms)
    (out / "summary.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    print("\n".join(text))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
