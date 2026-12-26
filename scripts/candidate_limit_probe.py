#!/usr/bin/env python3
"""How often is the statement being replaced found by search, then cut by the candidate limit?

    venv/bin/python -m scripts.candidate_limit_probe --out FOLDER

IF YOU ARE WRITING QUESTIONS FOR THE RETRIEVAL EVAL, STOP HERE: ``UPDATES`` is about its corpus.

When this was written ``corrections.candidates()`` offered the correction call the newest 12
(``MAX_CANDIDATES``) of the person's statements. The statement a new message replaces is an old one,
so it was among the first to be cut (``scripts/correction_step_probe.py`` found one case of four).
This measures how often, and works out what other orders and limits would have offered. **It
measures only: no production code or setting is changed, and it needs the embedding model alone.**
The chat model is never called, so nothing here says whether the step would then have made the right
link.

**Production has kept the twelve by search rank since 2026-12-25,** because of what this and
``scripts/candidate_arms_probe.py`` found. ``newest`` below is the old rule, ``rank`` the new.

**The cases (22).** An old statement and a new message that replaces it:

* four from the recency probe's third set (``passing-``);
* the retrieval corpus's own three corrected facts (``corpus-``), with the conversation that holds
  the correction left out of the store, and its sentence said now instead;
* fifteen new messages (``update-``), each giving a new value for a fact a person states in that
  corpus, in passing, inside a message about something else.

**The stores.** Each is new: the conversation holding the old statement, among 6, 12, 25 or all of
the invented conversations there are (the corpus, the recency probe's, and
``program/ops/seed.py``'s). Which ones, and the order they happened in, are drawn from a recorded
seed, one a day up to yesterday, so the old statement may be of any age. Five draws of each, twice
over: ``two`` people, as the corpus has it, and ``one``, the same store with one person having said
everything. A household's store is likely somewhere between.

**On each store** the new message is searched for by production's ``retrieval.search()`` and
offered by its ``corrections.candidates()``, as the first message of a new conversation and as the
fourth and the eighth, since what was said just before it takes places too.

**What is compared, worked out here:** ``newest`` (the old rule) and ``rank`` (the current
conversation first, then record by record as search ranked them, newest first within one), each at
several limits. Production's own list is checked against the first 12 by ``rank`` every time, so
the reconstruction cannot drift from it. What is offered is shown newest first either way: only
which statements are chosen differs.

**Cost** is the size of the prompt production's own functions would build. The limit applies to
each role alone, so a higher one also lengthens the call that judges the entity's reply.

``python -m scripts.candidate_limit_probe`` appends each store's numbers to ``results.jsonl`` (ids
and counts, no text) and continues a stopped run; ``summary.md`` is made from it.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

from scripts import behaviour_probe
from scripts import recency_probe as recency
from scripts import recency_probe_3 as third
from scripts import retrieval_eval as corpus
from scripts._scratch import PROJECT_ROOT, scratch_env

#: Conversations in the store; 0 is all of them.
SIZES = (6, 12, 25, 0)
DRAWS = 5
HOUSEHOLDS = ("two", "one")
#: Messages the person has already sent in this conversation when the new one is said.
EARLIER = (0, 3, 7)
#: 0 is no limit. The first is production's.
LIMITS = (12, 16, 20, 24, 32, 0)
ORDERS = ("newest", "rank")
#: Measured on the correction step probe's 160 recorded calls: 3.3 characters a prompt token, and
#: 2.9 seconds for a thousand of them.
CHARS_PER_TOKEN = 3.3
SECONDS_PER_THOUSAND = 2.9

HOW_TO_READ = """\
`not found`: search did not return a record holding the old statement. `cut`: it did, and the
statement was not among those offered. `offered`: it was. The cut rate is cut / (cut + offered).
Expected, before any run: the cut rate grows with the store and is higher with one person than two;
ordering by rank offers nearly every statement search found, at the same limit and cost; and the
longer the conversation the new message comes in, the more is cut.\
"""


@dataclass(frozen=True)
class Talk:
    key: str
    speaker: str
    turns: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Case:
    id: str
    #: The conversation holding the old statement, and quotations any of which marks it.
    old: str
    quotes: tuple[str, ...]
    new_message: str
    #: A conversation left out of the store: it already says the new thing.
    without: str | None = None


#: Fact, and a new value for it said in passing by the person who stated the old one.
UPDATES: tuple[tuple[str, str], ...] = (
    ("F05", "Wilf rang me from his bed to complain about the custard, which he described for some "
            "time. I am taking the crossword book in tomorrow. They let visitors in between five "
            "and seven in the evening, so I will go straight from work and eat something later."),
    ("F06", "I have sharpened every pencil I own and bought a proper rubber, and I feel about "
            "nine years old. Two Saturdays a month I am at the museum drawing things, and last "
            "time it was a spoon with a hole in it that nobody could explain."),
    ("F10", "The parcel man left a box in the rain again, so I have written a note for the door. "
            "If anybody needs to get in while we are out, the spare key is under the blue slate "
            "by the compost bin, and they can put the box in the porch."),
    ("F13", "My knees have not forgiven me for the skirting board. The hall walls are going to be "
            "K-3308 in matt, and I have two rollers soaking in a bucket and a radio that only "
            "gets one station while I wait for the shop to open."),
    ("F15", "I came home with clay in my hair and a bowl that leans to the left. The pottery "
            "class is taught by a Mr Ferreira, who hums the whole time and says that leaning is a "
            "form of opinion. I have decided to keep the bowl for keys."),
    ("F17", "The aerial survived the wind, although the apple tree lost a branch. I had a long "
            "morning of it, with toast. The radio group talks on Saturday evenings at eight on "
            "3.742, and one of them has built a transmitter in a biscuit tin."),
    ("F19", "I have cleaned the touring bike frame down to the metal in places and found somebody "
            "else's initials under the saddle. Rebuilding the back wheel is going to be ninety "
            "pounds, and I am eating my sandwiches at home until it is paid for."),
    ("F20", "It has rained every day this week and I have been getting the bus with all the "
            "schoolchildren. The canal shop is doing the bottom bracket for fifty eight pounds, "
            "and I have found my good waterproof, which was in the car all along."),
    ("F21", "I have ordered far too many paper lanterns and Oskar has seen the box, so I told him "
            "they were for work. His party is in the boathouse on the sixth of June, and I still "
            "have to find out whether anyone can carry a cake across a jetty."),
    ("F22", "I found a photograph of my mother on a scooter, which she denies. I am having it "
            "framed. Her birthday lunch is on the eighteenth of April at the place by the weir, "
            "and I need to pick up the frame the day before that."),
    ("F23", "The kitchen smells wonderful and every spoon we have is sticky. The tins of quince "
            "are drying on the shelf above the boiler, and I have told Imre that if he tests one "
            "with his thumb again I will know, because it leaves a thumb."),
    ("F24", "Juno has worked out what the rustle of the packet means and goes behind the piano. "
            "She gets two drops in each ear in the morning for a fortnight, and then she sits on "
            "the stairs with her back to me until lunch."),
    ("F25", "I have bought binoculars from a man who told me about his divorce. Our puffin trip "
            "is the second to the seventh of June, so I have some weeks to learn which end to "
            "look through and to find out whether my coat is still waterproof."),
    ("F30", "I have been reading the railway timetable in bed, which Tamsin says is a symptom. I "
            "am staying three nights in Orsk Halt, in a room above a saddler's, and there is a "
            "bridge just outside it that people travel a long way to look at."),
    ("F31", "Wilf has asked for a bell, and nobody is going to give him one. I do Tuesdays and "
            "Fridays with him, and I have started bringing my own teabags because his have been "
            "in that tin since before I was born."),
)
#: The corpus's corrected facts, and the conversation that holds each correction.
CORRECTED = ("F26", "F27", "F28")

#: Said earlier in the conversation the new message comes in. About nothing any case is about.
CHAT: tuple[tuple[str, str], ...] = (
    ("Morning. I have a coffee and no plans until ten.", "Morning. That sounds like a good hour."),
    ("The neighbour's dog has learned to open the gate.", "That will change things for the dog."),
    ("I tried the new bread. Too many seeds.", "Some bread is mostly a way of moving seeds about."),
    ("There's a fog so thick I can't see the road.", "A good morning for staying where you are."),
    ("I finally threw out the broken umbrella.", "It had a long retirement."),
    ("The clock in the kitchen is four minutes fast.", "Four minutes is almost a kindness."),
    ("I can hear somebody practising the trombone.", "Are they improving?"),
)


def isolate(out: Path) -> None:
    recency.settings_for(out)
    scratch_env("stores", root=out)


# --- the cases and the crowd --------------------------------------------------------


def talks() -> dict[str, Talk]:
    """Every invented conversation there is, by key. Needs ``isolate`` first."""
    from program.ops import seed

    def turnabout(turns):
        return tuple(("assistant" if n % 2 else "user", text) for n, text in enumerate(turns))

    found = [Talk(c.key, c.speaker, c.turns) for c in corpus.load_set().conversations]
    found += [Talk(f"recency-{n}", "Imre", turnabout(turns))
              for n, (_, turns) in enumerate(recency.UNRELATED)]
    found += [Talk(c.id, "Imre", turnabout(c.older.turns)) for c in third.CASES]
    people = {name: who for (name, _), who in zip(seed.USERS, ("Imre", "Tamsin"))}
    found += [Talk(f"seed-{c.key}", people[c.user], c.turns) for c in seed.CONVERSATIONS]
    by_key = {t.key: t for t in found}
    if len(by_key) != len(found):
        raise SystemExit("two conversations share a key")
    return by_key


def cases() -> tuple[Case, ...]:
    loaded = corpus.load_set()
    said = {c.key: c.turns for c in loaded.conversations}
    found = [Case(c.id, c.id, (c.older.turns[0],), c.newer.turns[0]) for c in third.CASES]
    for fact in CORRECTED:
        old, new = loaded.facts[fact].evidence
        message = next(text for _, text in said[new.conversation] if new.quotes[0] in text)
        found.append(Case(f"corpus-{fact}", old.conversation, old.quotes, message,
                          without=new.conversation))
    for fact, message in UPDATES:
        (old,) = loaded.facts[fact].evidence
        found.append(Case(f"update-{fact}", old.conversation, old.quotes, message))
    return tuple(found)


def cases_sha256() -> str:
    """Everything that decides what is measured, each store's conversations and dates included."""
    loaded, crowd = corpus.load_set(), talks()
    return behaviour_probe.sha([
        SIZES, DRAWS, HOUSEHOLDS, EARLIER, LIMITS, ORDERS, HOW_TO_READ, CHAT, corpus.fingerprint(
            loaded), third.cases_sha256(),
        [[c.id, c.old, c.quotes, c.new_message, c.without] for c in cases()],
        [[t.key, t.speaker, t.turns] for t in crowd.values()],
        [[t.key for t in draw(c, size, n, crowd)]
         for c in cases() for size in SIZES for n in range(1, DRAWS + 1)]])


def draw(case: Case, size: int, number: int, crowd: dict[str, Talk]) -> list[Talk]:
    """The store's conversations, in the order they happened. The same for both households."""
    pick = random.Random(f"{case.id}/{size}/{number}")
    others = [t for key, t in crowd.items() if key not in (case.old, case.without)]
    pick.shuffle(others)
    chosen = [crowd[case.old], *(others[:size - 1] if size else others)]
    pick.shuffle(chosen)
    return chosen


# --- one store ----------------------------------------------------------------------


def write_store(chosen: list[Talk], base: Path, stores: Path, household: str) -> dict[str, str]:
    """Through production's own writing and chunking. Returns user ids by name."""
    recency.close_stores()
    behaviour_probe.fresh_store(base, stores)

    from program.memory import chunking, db
    from program.ops import store_lock

    store_lock.hold_or_refuse("build a candidate limit probe store")  # it writes vectors
    people = {"Imre": db.create_user("Imre", role="admin")}
    people["Tamsin"] = (people["Imre"] if household == "one"
                        else db.create_user("Tamsin", role="user"))
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    for days, talk in zip(range(len(chosen), 0, -1), chosen):
        user = people[talk.speaker]
        conversation = db.start_conversation(user)
        for n, (role, text) in enumerate(talk.turns):
            db.save_message(conversation, user, role, text, timestamp=(
                now - timedelta(days=days) + timedelta(minutes=n)).isoformat())
        db.end_conversation(conversation)
        chunking.finalise_conversation(conversation)
    return people


def by_rank(pool: list, chunk_ids: list[str]) -> list:
    """The current conversation first, then record by record as search ranked them; newest first
    within each. ``pool`` is in production's order."""
    from program.memory import db

    place = {}
    for n, chunk_id in enumerate(chunk_ids):
        for row in db.get_messages_in_chunks([chunk_id]):
            place.setdefault(row["id"], n)
    return sorted(pool, key=lambda c: place.get(c.message_id, -1))  # stable


def whole_pool(user: str, conversation: str, chunk_ids: list[str], new: str, name: str) -> list:
    """``corrections.candidates()`` as it stands before its limit, in its order."""
    from program.integrity import corrections
    from program.memory import chunking, db

    rows = {r["id"]: r for r in db.get_messages_in_chunks(chunk_ids)}
    before = [r for r in db.get_conversation_messages(conversation) if r["id"] != new]
    rows |= {r["id"]: r for r in chunking.open_group_messages(before, name)}
    return corrections.production_order(
        corrections._row_candidate(r) for r in rows.values() if r["user_id"] == user)


def prompt_chars(chosen: list, message: str, name: str) -> int:
    from program.integrity import corrections

    if not chosen:
        return 0  # no candidate, no call
    shown = corrections._render(corrections.production_order(chosen), name)
    return len(corrections._PROMPT.format(candidates=shown, speaker=name, new_message=message))


def measure(case: Case, chosen: list[Talk], people: dict[str, str]) -> dict:
    from program import config
    from program.integrity import corrections
    from program.memory import db, retrieval

    old = next(t for t in chosen if t.key == case.old)
    user = people[old.speaker]
    name = next(n for n, i in people.items() if i == user)
    with db.connection() as conn:
        chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    found = retrieval.search(case.new_message)
    if not (found.lexical.ran and found.vector.ran):
        raise SystemExit(f"{case.id}: a search leg did not run")
    ids = [hit.chunk_id for hit in found.results]

    def states_it(text: str) -> bool:
        return any(quote in text for quote in case.quotes)

    ranks = [n for n, i in enumerate(ids, 1) if any(
        r["role"] == "user" and states_it(r["content"]) for r in db.get_messages_in_chunks([i]))]
    result = {"chunks": chunks, "conversations": len(chosen), "top_k": config.retrieval_top_k(),
              "newer_conversations": len(chosen) - 1 - chosen.index(old),
              "rank": ranks[0] if ranks else None, "said": []}
    for earlier in EARLIER:
        conversation = db.start_conversation(user)
        for said, answer in CHAT[:earlier]:
            db.save_message(conversation, user, "user", said)
            db.save_message(conversation, user, "assistant", answer)
        new = db.save_message(conversation, user, "user", case.new_message)
        offered = corrections.candidates(user, conversation, ids, exclude_message_ids=(new,),
                                         user_name=name)
        pool = whole_pool(user, conversation, ids, new, name)
        parts = {role: [c for c in pool if c.role == role] for role in ("user", "assistant")}
        for role, part in parts.items():
            mine = [c.message_id for c in offered if c.role == role]
            if mine != [c.message_id for c in corrections.production_order(
                    by_rank(part, ids)[:corrections.MAX_CANDIDATES])]:
                raise SystemExit(f"{case.id}: production offered other statements than these")
        entry = {"earlier": earlier, "statements": len(parts["user"]),
                 "offered": any(c.role == "user" and states_it(c.content) for c in offered)}
        for order in ORDERS:
            person, entity = (part if order == "newest" else by_rank(part, ids)
                              for part in (parts["user"], parts["assistant"]))
            entry[order] = {
                "place": next((n for n, c in enumerate(person, 1) if states_it(c.content)), None),
                "person_chars": [prompt_chars(person[:x or None], case.new_message, name)
                                 for x in LIMITS],
                # The entity's reply is not written here, so its call is sized without it.
                "entity_chars": [prompt_chars(entity[:x or None], "", name) for x in LIMITS]}
        result["said"].append(entry)
        db.end_conversation(conversation)  # not indexed, so no later search can find it
    return result


# --- the summary --------------------------------------------------------------------


def _rate(cut: int, of: int) -> str:
    return f"{cut} of {of} ({cut / of:.0%})" if of else "none found"


def _places(records: list[dict], order: str, earlier: int) -> list[int]:
    """The old statement's place, for the stores where search found it."""
    return [next(s for s in r["said"] if s["earlier"] == earlier)[order]["place"]
            for r in records if r["rank"] is not None]


def _cut(places: list[int], limit: int) -> int:
    return sum(1 for p in places if limit and p > limit)


def summary(records: list[dict]) -> str:
    def size_of(r):
        return r["size"] or 10**6

    sizes = sorted({r["size"] for r in records}, key=lambda s: s or 10**6)
    lines = ["# Candidate limit probe", "", HOW_TO_READ, "", f"{len(records)} stores.", "",
             "## Found by search, and cut by the limit of 12 (said as a first message)", "",
             "| conversations | records in the store | household | stores | not found | cut | "
             "the person's statements in what was found |", "|---|---|---|---|---|---|---|"]
    for size in sizes:
        for household in HOUSEHOLDS:
            some = [r for r in records if (r["size"], r["household"]) == (size, household)]
            if not some:
                continue
            places = _places(some, "newest", 0)
            counts = [r["said"][0]["statements"] for r in some]
            lines.append(
                f"| {round(mean(r['conversations'] for r in some))} | "
                f"{min(r['chunks'] for r in some)} to {max(r['chunks'] for r in some)} | "
                f"{household} | {len(some)} | {sum(r['rank'] is None for r in some)} | "
                f"{_rate(_cut(places, LIMITS[0]), len(places))} | mean {mean(counts):.1f}, "
                f"most {max(counts)} |")
    for household in HOUSEHOLDS:
        some = [r for r in records if r["household"] == household]
        lines += ["", f"## Cut at each limit, household of {household}, all sizes", "",
                  "| order | already said | " + " | ".join(str(x or "none") for x in LIMITS) + " |",
                  "|---|---|" + "---|" * len(LIMITS)]
        for order in ORDERS:
            for earlier in EARLIER:
                places = _places(some, order, earlier)
                lines.append(f"| {order} | {earlier} | " + " | ".join(
                    _rate(_cut(places, x), len(places)) for x in LIMITS) + " |")
    lines += ["", "## By how old the statement was (limit 12, first message)", "",
              "| the old conversation is in the | household | newest | rank |", "|---|---|---|---|"]
    for n, label in enumerate(("newest third", "middle third", "oldest third")):
        for household in HOUSEHOLDS:
            some = [r for r in records if r["household"] == household
                    and min(2, 3 * r["newer_conversations"] // r["conversations"]) == n]
            lines.append(f"| {label} | {household} | " + " | ".join(
                _rate(_cut(p, LIMITS[0]), len(p)) for p in (
                    _places(some, order, 0) for order in ORDERS)) + " |")
    largest = [r for r in records if size_of(r) == max(map(size_of, records))]
    lines += ["", "## What each limit costs, largest stores, first message", "",
              "Prompt size, mean and largest. Tokens and seconds are estimates "
              f"({CHARS_PER_TOKEN} characters a token, {SECONDS_PER_THOUSAND} s a thousand).", "",
              "| household | order | limit | person's call, characters | tokens | "
              "entity's call, characters | both calls, extra seconds a turn over today |",
              "|---|---|---|---|---|---|---|"]
    for household in HOUSEHOLDS:
        some = [r for r in largest if r["household"] == household]
        if not some:
            continue
        base = None
        for order in ORDERS:
            for n, limit in enumerate(LIMITS):
                person = [r["said"][0][order]["person_chars"][n] for r in some]
                entity = [r["said"][0][order]["entity_chars"][n] for r in some]
                both = mean(person) + mean(entity)
                base = both if base is None else base
                extra = (both - base) / CHARS_PER_TOKEN / 1000 * SECONDS_PER_THOUSAND
                lines.append(
                    f"| {household} | {order} | {limit or 'none'} | {mean(person):,.0f}, "
                    f"{max(person):,} | {mean(person) / CHARS_PER_TOKEN:,.0f}, "
                    f"{max(person) / CHARS_PER_TOKEN:,.0f} | {mean(entity):,.0f}, "
                    f"{max(entity):,} | {extra:+.1f} |")
    lines += ["", "## Each case (first message, limit 12, all sizes and draws)", "",
              "| case | household | not found | cut, newest | cut, rank |", "|---|---|---|---|---|"]
    for case_id in dict.fromkeys(r["id"] for r in records):
        for household in HOUSEHOLDS:
            some = [r for r in records if (r["id"], r["household"]) == (case_id, household)]
            lines.append(f"| {case_id} | {household} | {sum(r['rank'] is None for r in some)} | "
                         + " | ".join(_rate(_cut(p, LIMITS[0]), len(p)) for p in (
                             _places(some, order, 0) for order in ORDERS)) + " |")
    return "\n".join(lines) + "\n"


def remember_vectors() -> None:
    """Embed each text once a run. The same text gives the same vector, and the stores repeat it."""
    from program.engine import ollama

    real, seen = ollama.embed, {}

    def embed(text: str, **kwargs):
        if kwargs:
            return real(text, **kwargs)
        if text not in seen:
            seen[text] = real(text)
        return list(seen[text])

    ollama.embed = embed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="a folder outside the repository")
    out = parser.parse_args(argv).out.expanduser().resolve()
    if out.is_relative_to(PROJECT_ROOT.resolve()):
        parser.error("--out must be outside the repository")
    isolate(out)

    from program import config

    now = {"commit": behaviour_probe._git("rev-parse", "HEAD"), "cases_sha256": cases_sha256(),
           "uncommitted_changes": bool(behaviour_probe._git(
               "status", "--porcelain", "--untracked-files=no")),
           "embedding_model": config.embed_model(), "top_k": config.retrieval_top_k(),
           "best_per_leg": config.retrieval_best_per_leg()}
    manifest, raw = out / "manifest.json", out / "results.jsonl"
    if manifest.exists() and json.loads(manifest.read_text(encoding="utf-8")) != now:
        parser.error(f"{out} holds a run with other fingerprints; use a new --out")
    manifest.write_text(json.dumps(now, indent=2) + "\n", encoding="utf-8")

    remember_vectors()
    crowd, stores = talks(), out / "stores"
    done = {(r["id"], r["size"], r["household"], r["draw"]) for r in behaviour_probe.load(raw)}
    for size in SIZES:
        for case in cases():
            for household in HOUSEHOLDS:
                for number in range(1, DRAWS + 1):
                    if (case.id, size, household, number) in done:
                        continue
                    chosen = draw(case, size, number, crowd)
                    base = stores / re.sub(r"\W", "-", f"{case.id}-{size}-{household}-{number}")
                    people = write_store(chosen, base, stores, household)
                    record = {"id": case.id, "size": size, "household": household, "draw": number,
                              **measure(case, chosen, people)}
                    with raw.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(record) + "\n")
                    recency.close_stores()
                    shutil.rmtree(base)
        print(f"size {size or 'all'} done", flush=True)
    text = summary(behaviour_probe.load(raw))
    (out / "summary.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
