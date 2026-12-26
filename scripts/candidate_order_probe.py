#!/usr/bin/env python3
"""Does the correction step judge as well when its twelve candidates are chosen by search rank?

    venv/bin/python -m scripts.candidate_order_probe --out FOLDER

IF YOU ARE WRITING QUESTIONS FOR THE RETRIEVAL EVAL, STOP HERE: the messages below are about its
corpus.

``scripts/candidate_limit_probe.py`` found that the limit of twelve, taken newest first, often cuts
the statement a new message replaces, and that taking them by search rank does not. It ran no chat
model. This puts both lists to the real classifier. **It measures only:** no production code,
prompt or setting is changed.

**The messages (58).** Each is said on stores holding the conversation it is about.

* ``replace`` (22): the limit probe's own. Each gives a new value for an old statement.
* ``nothing`` (24): replaces nothing anybody said. Eight add to an old statement or repeat it
  (``detail``), eight give another value for something else of the same kind (``neighbour``), four
  ask or doubt (``doubt``), and four are about something new (``unrelated``).
* ``vague`` (12): replaces an old statement without naming it plainly. Six have a word of a hint
  (``hint``), and six have none (``bare``).

**The stores** are the limit probe's largest: all 55 invented conversations, in a drawn order, three
draws, owned by two people and then by one.

**The two lists** are of the person's statements in what production's search returned: ``newest`` is
what production offered until 2026-12-25, and ``rank`` is the first twelve taken record by record as
search ranked them, which ``corrections.candidates()`` offers now. Both are shown newest first, as
production shows them. Each goes to production's own ``corrections.classify()``. Where the two lists
are the same, it is asked once.

**First the lists are built,** with the embedding model alone, **then the classifier is asked,** in
one shuffled order in which no two calls in a row are about the same message. Only the call about
the person's message is made; no reply is written, so the entity's own call has nothing to judge.

**A link is read from the result, not judged:** ``right`` if it points at a statement of the old
value, ``elsewhere`` if at another, ``none``, or ``unusable``, which production treats as none. A
person reads every link that points elsewhere.

Under ``--out``, outside the repository: ``lists.jsonl`` and ``verdicts.jsonl`` (they hold the
corpus's words), and ``summary.md`` (ids and counts). A stopped run continues.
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
from scripts import recency_probe as recency
from scripts import recency_probe_3 as third
from scripts import retrieval_eval as corpus
from scripts._scratch import PROJECT_ROOT, scratch_env
from scripts.candidate_limit_probe import HOUSEHOLDS, ORDERS, Case

DRAWS = 3
SEED = 20261231
GROUPS = ("replace", "nothing", "vague")

HOW_TO_READ = """\
Expected, before any run.
`replace`: a link to the statement of the old value. By rank, in nearly every store. Newest first,
no more often than that statement is offered at all.
`nothing`: no link. Any link is a false one.
`vague`: a link to the statement of the old value, or none, since what cannot be told should not be
linked. A link elsewhere is a false one. By rank should do no better than search does, \
which may be badly.
The question is whether rank makes more right links without making more false ones. The classifier
runs at temperature 0, so a repeat on the same list is not a second result; draws and households
differ in what surrounds the statement.\
"""

#: Kind, what it is about (a corpus fact, or a recency probe case), and what is said.
NOTHING: tuple[tuple[str, str, str], ...] = (
    ("detail", "F05",
     "I sat with Wilf from two until four, which is all they allow, and he had marked eleven "
     "kinds of bean in the seed catalogue before I got my coat off."),
    ("detail", "F20",
     "Forty two pounds for the bottom bracket was fair, I think. The bike has not made a "
     "sound since, and I overtook a man in proper shorts this morning."),
    ("detail", "F21",
     "I have ordered balloons for the upstairs room at the Heron, and Oskar has noticed "
     "nothing at all, which is either luck or excellent acting."),
    ("detail", "F06",
     "My Saturday at the museum was all spoons this time. I drew fourteen of them and I "
     "shall never look at a drawer in the same way again."),
    ("detail", "F13",
     "The hall looks very fine in F-2291 with the evening sun on it. I have found one drip "
     "behind the radiator and I am keeping it to myself."),
    ("detail", "F17",
     "The Sunday morning people on the radio spent an hour on hearing aids today. Desmond "
     "has two and says that one of them picks up the shipping forecast."),
    ("detail", "F10",
     "I showed Oskar the nail in the lid of the water butt, in case he ever needs the spare "
     "key, and he said it was the sort of thing a squirrel would think of."),
    ("detail", "passing-price",
     "The joiner sent a drawing of the garden gate with a small bird on the post. I don't "
     "know if the bird is included."),
    ("neighbour", "F05",
     "My cousin is in the cottage hospital at Harrow End with a broken ankle. You can visit "
     "her there between six and eight in the evening, and the car park is a field."),
    ("neighbour", "F20",
     "Nadia's bike has started clicking as well. Her shop wants seventy pounds for a new "
     "bottom bracket, and she says it can click."),
    ("neighbour", "F26",
     "Philippa has a knitting circle that meets in the library on Mondays at six. She has "
     "asked me along, and I have told her that I would only get tangled."),
    ("neighbour", "F13",
     "Oskar is painting his kitchen in something called R-5516. It is the orange of a "
     "traffic cone and he is delighted with it."),
    ("neighbour", "F17",
     "There is a second lot of radio people, on 14.220 on Thursday nights at ten. They are "
     "very serious and nobody mentions a cat."),
    ("neighbour", "F19",
     "Oskar is having the wheels of his racing bike rebuilt, and he is paying a hundred and "
     "thirty pounds for the pair, in a colour he calls champagne."),
    ("neighbour", "passing-appointment",
     "Next door have the chimney sweep coming on the 23rd of April at noon, so I'll keep our "
     "windows shut that day."),
    ("neighbour", "passing-price",
     "The people at number nine paid 300 pounds for their garden gate, and it squeaks. I can "
     "hear it from the kitchen."),
    ("doubt", "passing-night",
     "Somebody asked me which night book club is and I couldn't think. Is it Wednesday? I "
     "should look at the calendar before I answer people."),
    ("doubt", "passing-appointment",
     "I wonder if I've got the day of the boiler service right. I'll look for the letter "
     "when I've found my glasses."),
    ("doubt", "F25",
     "Nadia wonders whether June would have been better for the puffins. I have no idea, and "
     "I am not going to ask a puffin."),
    ("doubt", "F15",
     "Do you think Mrs Vanterpool would mind if I took a cake to the pottery class? I would "
     "like to be forgiven for my handles."),
    ("unrelated", "F22",
     "I am teaching myself to whistle with two fingers. So far I can make a noise like a "
     "kettle that has given up."),
    ("unrelated", "F30",
     "I found a five pound note in the pocket of my winter coat this morning and I have been "
     "unreasonably cheerful ever since."),
    ("unrelated", "F31",
     "The library has a new carpet with owls on it. Everybody walks round the owls as though "
     "they might wake up."),
    ("unrelated", "F23",
     "A man came to read the meter and stayed for two cups of tea. He told me the names of "
     "all four of his tortoises."),
)
VAGUE: tuple[tuple[str, str, str], ...] = (
    ("hint", "F05", "Visiting is five till seven."),
    ("hint", "F20", "The bike is going to be fifty eight."),
    ("hint", "F22", "Lunch with my mother is the eighteenth."),
    ("hint", "F25", "The puffins are the second of June."),
    ("hint", "passing-plan", "Easter is Kielder."),
    ("hint", "passing-price", "The gate's 510."),
    ("bare", "passing-night", "It's Mondays now, by the way."),
    ("bare", "F26", "It is Thursdays at seven now."),
    ("bare", "F27", "He wants twelve hundred and forty now."),
    ("bare", "F10", "It is under the blue slate by the compost bin now."),
    ("bare", "F13", "We have gone for K-3308 after all."),
    ("bare", "passing-appointment", "They're coming on the 16th instead."),
)


def isolate(out: Path) -> None:
    recency.settings_for(out)
    scratch_env("stores", root=out)


def cases() -> tuple[tuple[str, str, Case], ...]:
    """``(group, kind, case)``. Needs ``isolate`` first outside the tests."""
    loaded = corpus.load_set()
    spoken = {c.id: c for c in third.CASES}
    found = [("replace", c.id.split("-")[0], c) for c in limit.cases()]
    for group, messages in (("nothing", NOTHING), ("vague", VAGUE)):
        for kind, about, message in messages:
            if about in spoken:
                old, quotes, without = about, (spoken[about].older.turns[0],), None
            else:
                evidence = loaded.facts[about].evidence
                old, quotes = evidence[0].conversation, evidence[0].quotes
                # A corrected fact's correction is left out: it would already say the new thing.
                without = evidence[1].conversation if len(evidence) > 1 else None
            found.append((group, kind, Case(f"{group}-{kind}-{about}", old, quotes, message,
                                            without)))
    return tuple(found)


def cases_sha256() -> str:
    return behaviour_probe.sha([
        limit.cases_sha256(), DRAWS, SEED, HOW_TO_READ, HOUSEHOLDS, ORDERS,
        [[group, kind, c.id, c.old, c.quotes, c.new_message, c.without]
         for group, kind, c in cases()]])


# --- the lists ------------------------------------------------------------------------


def lists(case: Case, people: dict[str, str], speaker: str) -> dict:
    """What each order would offer the call about the person's message."""
    from program.integrity import corrections
    from program.memory import db, retrieval

    user = people[speaker]
    name = next(n for n, i in people.items() if i == user)
    found = retrieval.search(case.new_message)
    if not (found.lexical.ran and found.vector.ran):
        raise SystemExit(f"{case.id}: a search leg did not run")
    ids = [hit.chunk_id for hit in found.results]
    conversation = db.start_conversation(user)
    new = db.save_message(conversation, user, "user", case.new_message)
    offered = [c for c in corrections.candidates(
        user, conversation, ids, exclude_message_ids=(new,), user_name=name) if c.role == "user"]
    pool = [c for c in limit.whole_pool(user, conversation, ids, new, name) if c.role == "user"]
    most = corrections.MAX_CANDIDATES
    if offered != corrections.production_order(limit.by_rank(pool, ids)[:most]):
        raise SystemExit(f"{case.id}: production offered other statements than these")

    def states_it(c) -> bool:
        return any(quote in c.content for quote in case.quotes)

    return {"speaker": name, "statements": len(pool), "found": any(map(states_it, pool)),
            "old": [c.message_id for c in pool if states_it(c)],
            "newest": [asdict(c) for c in pool[:most]], "rank": [asdict(c) for c in offered]}


# --- the classifier -------------------------------------------------------------------


def schedule(built: list[dict]) -> list[tuple[dict, tuple[str, ...]]]:
    """``(store, orders)`` as asked: one call for each different list, shuffled, and never two in a
    row about one message."""
    waiting = []
    for store in built:
        if store["newest"] == store["rank"]:
            waiting.append((store, ORDERS))
        else:
            waiting += [(store, (order,)) for order in ORDERS]
    draw = random.Random(SEED)
    draw.shuffle(waiting)
    asked: list[tuple[dict, tuple[str, ...]]] = []
    while waiting:
        last = asked[-1][0]["id"] if asked else None
        at = next((n for n, (s, _) in enumerate(waiting) if s["id"] != last), None)
        if at is not None:
            asked.append(waiting.pop(at))
            continue
        # Only calls about the last message are left: each goes back to the first place it fits.
        call = waiting.pop()
        ids = [None, *(s["id"] for s, _ in asked)]
        asked.insert(next(n for n in range(len(asked))
                          if call[0]["id"] not in (ids[n], ids[n + 1])), call)
    return asked


def judge(store: dict, order: str, message: str) -> dict:
    from program.integrity import corrections

    pool = [corrections.Candidate(**c) for c in store[order]]
    with behaviour_probe.recorded() as calls:
        try:
            link = corrections.classify(message, "the new message", pool, "user", store["speaker"])
        except corrections.UnusableReplyError:
            link, outcome = None, "unusable"
        else:
            outcome = "none" if link is None else (
                "right" if link.superseded_message_id in store["old"] else "elsewhere")
    response = calls[0]["response"] if calls else {}
    target = next((c.content for c in pool if link and c.message_id == link.superseded_message_id),
                  None)
    return {"outcome": outcome, "as": link.replacement if link else None, "to": target,
            "reply": (response.get("message") or {}).get("content"),
            "prompt_tokens": response.get("prompt_eval_count"),
            "seconds": round(response.get("total_duration", 0) / 1e9, 2)}


# --- the summary ----------------------------------------------------------------------


def _share(n: int, of: int) -> str:
    return f"{n} of {of} ({n / of:.0%})" if of else "-"


def summary(built: list[dict], verdicts: list[dict]) -> str:
    said = {(v["id"], v["household"], v["draw"], order): v["outcome"]
            for v in verdicts for order in v["orders"]}

    def outcome(store, order):
        return said[store["id"], store["household"], store["draw"], order]

    def offered(store, order):
        return any(c["message_id"] in store["old"] for c in store[order])

    lines = ["# Candidate order probe", "", HOW_TO_READ, "",
             f"{len(built)} stores, {len(verdicts)} classifier calls.", "",
             "| messages | household | list | stores | old statement offered | linked to it | "
             "linked elsewhere | no link | unusable |", "|---|---|---|---|---|---|---|---|---|"]
    rows = [(g, None) for g in GROUPS] + list(dict.fromkeys(
        (s["group"], s["kind"]) for s in built if s["group"] != "replace"))
    for group, kind in rows:
        for household in HOUSEHOLDS:
            some = [s for s in built if s["group"] == group and s["household"] == household
                    and kind in (None, s["kind"])]
            for order in ORDERS:
                got = [outcome(s, order) for s in some]
                shown = _share(sum(offered(s, order) for s in some), len(some))
                shares = " | ".join(_share(got.count(o), len(some))
                                    for o in ("right", "elsewhere", "none", "unusable"))
                lines.append(f"| {group}{f': {kind}' if kind else ''} | {household} | {order} | "
                             f"{len(some)} | {shown} | {shares} |")
    lines += ["", "## The same store under both lists", "",
              "| messages | newest | rank | stores |", "|---|---|---|---|"]
    for group in GROUPS:
        pairs = [(outcome(s, "newest"), outcome(s, "rank")) for s in built if s["group"] == group]
        for pair in sorted(set(pairs), key=lambda p: -pairs.count(p)):
            lines.append(f"| {group} | {pair[0]} | {pair[1]} | {pairs.count(pair)} |")
    lines += ["", "## Each message (both households, all draws)", "",
              "| message | list | offered | right | elsewhere | none or unusable |",
              "|---|---|---|---|---|---|"]
    for case_id in dict.fromkeys(s["id"] for s in built):
        some = [s for s in built if s["id"] == case_id]
        for order in ORDERS:
            got = [outcome(s, order) for s in some]
            lines.append(f"| {case_id} | {order} | {sum(offered(s, order) for s in some)} | "
                         f"{got.count('right')} | {got.count('elsewhere')} | "
                         f"{got.count('none') + got.count('unusable')} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repository")
    parser.add_argument("--lists-only", action="store_true",
                        help="build the lists with the embedding model, count the calls, and stop")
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

    def append(path: Path, record: dict) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    limit.remember_vectors()
    crowd, stores, lists_path = limit.talks(), out / "stores", out / "lists.jsonl"
    every = cases()
    done = {(s["id"], s["household"], s["draw"]) for s in behaviour_probe.load(lists_path)}
    for group, kind, case in every:
        for household in HOUSEHOLDS:
            for number in range(1, DRAWS + 1):
                if (case.id, household, number) in done:
                    continue
                base = stores / f"{case.id}-{household}-{number}"
                people = limit.write_store(limit.draw(case, 0, number, crowd), base, stores,
                                           household)
                append(lists_path, {"id": case.id, "group": group, "kind": kind,
                                    "household": household, "draw": number,
                                    **lists(case, people, crowd[case.old].speaker)})
                recency.close_stores()
                shutil.rmtree(base)
    built = behaviour_probe.load(lists_path)
    plan = schedule(built)
    print(f"{len(built)} stores, {len(plan)} classifier calls", flush=True)
    if args.lists_only:
        return 0

    # The lists' stores are gone; the classifier's settings are read from this empty one.
    behaviour_probe.fresh_store(stores / "asking", stores)
    messages = {case.id: case.new_message for _, _, case in every}
    verdicts_path = out / "verdicts.jsonl"
    asked = {(v["id"], v["household"], v["draw"], tuple(v["orders"]))
             for v in behaviour_probe.load(verdicts_path)}
    for n, (store, orders) in enumerate(plan, start=1):
        key = (store["id"], store["household"], store["draw"])
        if (*key, orders) not in asked:
            append(verdicts_path, {
                "id": key[0], "household": key[1], "draw": key[2], "orders": orders,
                **judge(store, orders[0], messages[store["id"]])})
        if n % 100 == 0:
            print(f"{n} of {len(plan)}", flush=True)
    text = summary(built, behaviour_probe.load(verdicts_path))
    (out / "summary.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
