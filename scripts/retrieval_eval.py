#!/usr/bin/env python3
"""The retrieval eval (`BUILD_PLAN.md` Phase 7): where does the right record rank?

    venv/bin/python -m scripts.retrieval_eval --out FOLDER [--compare BASELINE.json]
                                                 [--top-k N] [--best-per-leg N]
    venv/bin/python -m scripts.retrieval_eval --out FOLDER --current
    venv/bin/python -m scripts.retrieval_eval --check
    venv/bin/python -m scripts.retrieval_eval --fact-list

Writes the invented corpus (``eval/retrieval/corpus.toml``) into a new scratch store through the
real pipeline, asks each frozen question (``cases.toml``) of ``retrieval.search()``, and reports
the rank of the record that answers it. It needs Ollama for the **embedding model only**: the chat
model is never loaded and nothing is generated. ``--check`` (are the questions valid?) and
``--fact-list`` (what their writer may see) need no model and write nothing.

**What it does not measure:** whether the entity uses a record well, the query the model writes for
``memory_search``, or where a relevance floor belongs. Invented text cannot calibrate a floor
(``docs/BACKLOG.md``, "Retrieval floor calibration"), so the questions nothing answers are never
scored.

**Rank is the worst case.** RRF gives exact ties (1st and 2nd scores the same as 2nd and 1st), and
``search()`` orders ties by chunk id, which is random. So the same corpus stored twice can come
back in two orders. A record's rank here counts every other chunk tied with it as ahead of it, and
the store is built twice: if any worst-case rank still differs, the run says so and is not usable
as a baseline.

**Every ``top_k`` from one question.** The full list is asked for as well, to learn each leg's own
order. ``retrieval.select()``, the function ``search()`` uses, then gives the list at each size, and
must reproduce the ordinary one. A record that is not returned at a size is placed after those that
are, so "rank 5 or better" always means "returned at 5".

**``--current``** asks another set instead (``current.toml``, its own fingerprint): questions put in
the middle of a long conversation, about a fact in another one. It reports the answer's rank and
how many of the returned records are that same conversation (review finding 19). No baseline.

**Exit status:** 0 ran; 1 a REGRESSION (a case inside ``top_k`` in the baseline and not now);
2 refused, or not a usable measurement. A run where one search leg did not run is refused, because
retrieval quietly carries on with the other and that would read as poor ranking.

**Never the real store and never ``config/local.toml``**: as ``scripts/behaviour_probe.py``, the
shell's ``ANAM_*`` are dropped and only the checked-in defaults are used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tomllib
import traceback
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

from scripts._scratch import PROJECT_ROOT, scratch_env
from scripts.behaviour_probe import fresh_store, sha

EVAL_DIR = PROJECT_ROOT / "eval" / "retrieval"
KINDS = ("direct", "paraphrase", "rare_term", "neighbour", "corrected", "long_message", "no_answer")
#: Ranks reported beside the live ``top_k``, and the sizes whose rendered characters are measured.
REPORT_AT = (1, 3, 5, 7, 10)
SIZES = (3, 5, 7, 10)
#: What makes a question "long": a chat message with the question somewhere inside it.
LONG_MESSAGE_CHARS = 600


class Refused(Exception):
    """The files are malformed, or the run would not be a measurement. Never skipped."""


def isolate(out: Path, trial: dict[str, int] | None = None) -> None:
    """Checked-in defaults only, bar what is on ``trial``, and every directory under ``out``."""
    for name in [n for n in os.environ if n.startswith("ANAM_")]:
        del os.environ[name]
    config_dir = out / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(PROJECT_ROOT / "config" / "defaults.toml", config_dir / "defaults.toml")
    os.environ["ANAM_CONFIG_DIR"] = str(config_dir)
    os.environ.update({name: str(value) for name, value in (trial or {}).items()})
    scratch_env("stores", root=out)


# --- the files --------------------------------------------------------------------


@dataclass(frozen=True)
class Conversation:
    key: str
    speaker: str
    topic: str
    turns: tuple[tuple[str, str], ...]
    close: bool = True


@dataclass(frozen=True)
class Evidence:
    conversation: str
    quotes: tuple[str, ...]


@dataclass(frozen=True)
class Fact:
    id: str
    kind: str
    gist: str
    evidence: tuple[Evidence, ...]
    term: str | None = None


@dataclass(frozen=True)
class Case:
    id: str
    kind: str
    query: str
    #: A fact's id, or an absent topic's for ``no_answer``.
    fact: str


@dataclass(frozen=True)
class EvalSet:
    users: tuple[tuple[str, str], ...]
    conversations: tuple[Conversation, ...]
    facts: dict[str, Fact]
    #: Topic by id.
    absent: dict[str, str]
    common: frozenset[str]
    cases: tuple[Case, ...] = ()


def words(text: str) -> set[str]:
    """Words as the lexical leg sees them (``retrieval.query_terms``): no stemming."""
    return set(re.findall(r"\w+", text.lower()))


def _fields(raw: dict, required: set[str], optional: set[str], what: str) -> None:
    if missing := required - raw.keys():
        raise Refused(f"{what}: missing {', '.join(sorted(missing))}")
    if unknown := raw.keys() - required - optional:
        raise Refused(f"{what}: unknown field(s) {', '.join(sorted(unknown))}")


def _unique(ids: list[str], what: str) -> None:
    if twice := sorted(i for i, n in Counter(ids).items() if n > 1):
        raise Refused(f"{what} used twice: {', '.join(twice)}")


def _turns(key: str, text: str) -> tuple[tuple[str, str], ...]:
    parts = re.split(r"^(U|A): ", text.strip(), flags=re.M)
    if parts[0].strip() or len(parts) < 3:
        raise Refused(f"conversation {key!r}: text must start with 'U: '")
    roles = {"U": "user", "A": "assistant"}
    return tuple((roles[parts[i]], parts[i + 1].strip()) for i in range(1, len(parts), 2))


def load_set(folder: Path | None = None, *, with_cases: bool = True) -> EvalSet:
    folder = folder or EVAL_DIR
    corpus = tomllib.loads((folder / "corpus.toml").read_text(encoding="utf-8"))
    conversations = []
    for raw in corpus["conversation"]:
        _fields(raw, {"key", "speaker", "topic", "text"}, {"open"},
                f"conversation {raw.get('key')}")
        conversations.append(Conversation(raw["key"], raw["speaker"], raw["topic"],
                                          _turns(raw["key"], raw["text"]),
                                          close=not raw.get("open", False)))
    _unique([c.key for c in conversations], "conversation key")
    users = tuple((u["name"], u["role"]) for u in corpus["user"])
    if strangers := {c.speaker for c in conversations} - {name for name, _ in users}:
        raise Refused(f"speaker(s) with no [[user]]: {', '.join(sorted(strangers))}")

    known = tomllib.loads((folder / "facts.toml").read_text(encoding="utf-8"))
    said = {c.key: "\n".join(text for _, text in c.turns) for c in conversations}
    facts = {}
    for raw in known["fact"]:
        fact = _fact(raw, said)
        facts[fact.id] = fact
    absent = {}
    for raw in known["absent"]:
        _fields(raw, {"id", "topic", "terms"}, set(), f"absent topic {raw.get('id')}")
        for term in raw["terms"]:
            if found := [k for k, t in said.items() if term.lower() in t.lower()]:
                raise Refused(f"absent topic {raw['id']}: {term!r} is in {', '.join(found)}")
        absent[raw["id"]] = raw["topic"]
    _unique([r["id"] for r in (*known["fact"], *known["absent"])], "fact id")

    loaded = EvalSet(users, tuple(conversations), facts, absent,
                     frozenset(words(known["common_words"])))
    if not with_cases:
        return loaded
    path = folder / "cases.toml"
    if not path.exists():
        raise Refused(f"there are no questions yet: {path} does not exist")
    cases = tuple(_case(raw, loaded) for raw in
                  tomllib.loads(path.read_text(encoding="utf-8")).get("case", []))
    if not cases:
        raise Refused(f"{path} holds no [[case]]")
    _unique([c.id for c in cases], "case id")
    return EvalSet(loaded.users, loaded.conversations, facts, absent, loaded.common, cases)


def _fact(raw: dict, said: dict[str, str]) -> Fact:
    what = f"fact {raw.get('id')}"
    _fields(raw, {"id", "kind", "gist", "evidence"}, {"term"}, what)
    if raw["kind"] not in KINDS or raw["kind"] == "no_answer":
        raise Refused(f"{what}: unknown kind {raw['kind']!r}")
    evidence = tuple(Evidence(e["in"], tuple(e["any"])) for e in raw["evidence"])
    if len(evidence) != (2 if raw["kind"] == "corrected" else 1) or not all(
            e.quotes for e in evidence):
        raise Refused(f"{what}: a corrected fact needs two records and any other needs one")
    for entry in evidence:
        for quote in entry.quotes:
            if (found := [k for k, t in said.items() if quote in t]) != [entry.conversation]:
                raise Refused(f"{what}: {quote!r} should be only in {entry.conversation}, "
                              f"and is in {', '.join(found) or 'no conversation'}")
    term = raw.get("term")
    if (raw["kind"] == "rare_term") != bool(term):
        raise Refused(f"{what}: a rare_term fact names its term, and no other kind does")
    if term and (found := [k for k, t in said.items() if term.lower() in t.lower()]) != [
            evidence[0].conversation]:
        raise Refused(f"{what}: the term {term!r} is in {', '.join(found) or 'no conversation'}")
    return Fact(raw["id"], raw["kind"], raw["gist"], evidence, term)


def _case(raw: dict, loaded: EvalSet) -> Case:
    what = f"case {raw.get('id')}"
    _fields(raw, {"id", "kind", "query", "fact"}, {"note"}, what)
    case = Case(raw["id"], raw["kind"], raw["query"].strip(), raw["fact"])
    if case.kind not in KINDS:
        raise Refused(f"{what}: unknown kind {case.kind!r}")
    if case.kind == "no_answer":
        if case.fact not in loaded.absent:
            raise Refused(f"{what}: {case.fact!r} is not an absent topic")
        return case
    fact = loaded.facts.get(case.fact)
    if fact is None:
        raise Refused(f"{what}: there is no fact {case.fact!r}")
    if case.kind in ("rare_term", "neighbour", "corrected") and fact.kind != case.kind:
        raise Refused(f"{what}: {fact.id} is not a {case.kind} fact")
    if fact.kind == "corrected" and case.kind != "corrected":
        raise Refused(f"{what}: {fact.id} is a corrected fact")
    if case.kind == "rare_term" and fact.term.lower() not in case.query.lower():
        raise Refused(f"{what}: the question must contain {fact.term!r}")
    if case.kind == "long_message" and len(case.query) < LONG_MESSAGE_CHARS:
        raise Refused(f"{what}: {len(case.query)} characters; a long message has at least "
                      f"{LONG_MESSAGE_CHARS}")
    if case.kind == "paraphrase" and (shared := shared_words(case, fact, loaded.common)):
        raise Refused(f"{what}: a paraphrase shares no content word with its evidence, and this "
                      f"shares {', '.join(shared)}")
    return case


def shared_words(case: Case, fact: Fact, common: frozenset[str]) -> list[str]:
    quoted = words(" ".join(q for e in fact.evidence for q in e.quotes))
    return sorted((words(case.query) & quoted) - common)


def fingerprint(loaded: EvalSet) -> str:
    """Everything that decides what a case measures. Not gists, topics or notes."""
    return sha([
        [list(u) for u in loaded.users],
        [[c.key, c.speaker, [list(t) for t in c.turns], c.close] for c in loaded.conversations],
        [[f.id, f.kind, f.term, [[e.conversation, list(e.quotes)] for e in f.evidence]]
         for f in loaded.facts.values()],
        [[c.id, c.kind, c.query, c.fact] for c in loaded.cases],
    ])


@dataclass(frozen=True)
class CurrentCase:
    id: str
    current: str
    query: str
    fact: str


def load_current(loaded: EvalSet, folder: Path | None = None
                 ) -> tuple[tuple[Conversation, ...], tuple[CurrentCase, ...]]:
    """The open conversations and the questions asked in them (``current.toml``)."""
    raw = tomllib.loads(((folder or EVAL_DIR) / "current.toml").read_text(encoding="utf-8"))
    talks = []
    for entry in raw["current"]:
        _fields(entry, {"key", "speaker", "text"}, set(), f"current {entry.get('key')}")
        talks.append(Conversation(entry["key"], entry["speaker"], "", _turns(
            entry["key"], entry["text"]), close=False))
    _unique([t.key for t in talks] + [c.key for c in loaded.conversations], "conversation key")
    said = {t.key: "\n".join(text for _, text in t.turns) for t in talks}
    cases = []
    for entry in raw["case"]:
        what = f"case {entry.get('id')}"
        _fields(entry, {"id", "current", "query", "fact"}, set(), what)
        case = CurrentCase(**entry)
        if case.current not in said or case.fact not in loaded.facts:
            raise Refused(f"{what}: unknown conversation or fact")
        for evidence in loaded.facts[case.fact].evidence:
            if any(quote in text for quote in evidence.quotes for text in said.values()):
                raise Refused(f"{what}: an open conversation holds the answer")
        cases.append(case)
    _unique([c.id for c in cases], "case id")
    return tuple(talks), tuple(cases)


def current_fingerprint(loaded: EvalSet, talks, cases) -> str:
    return sha([fingerprint(replace(loaded, cases=())),
                [[t.key, t.speaker, [list(x) for x in t.turns]] for t in talks],
                [[c.id, c.current, c.query, c.fact] for c in cases]])


def fact_list(loaded: EvalSet) -> str:
    """What the question writer sees: gists only, never a quotation or a conversation's key."""
    lines = []
    for kind in KINDS[:-1]:
        lines += [f"## {kind}", "",
                  *(f"- **{f.id}** {f.gist}" for f in loaded.facts.values() if f.kind == kind), ""]
    lines += ["## no_answer", "", *(f"- **{i}** {topic}" for i, topic in loaded.absent.items())]
    return "\n".join(lines)


# --- the store --------------------------------------------------------------------


def build_store(loaded: EvalSet, base: Path, stores: Path) -> dict[str, list]:
    """A new store holding the corpus. Returns each conversation's chunk rows, by key."""
    try:
        fresh_store(base, stores)
    except SystemExit as exc:  # its own refusals exit 1, which here means a regression
        raise Refused(str(exc)) from exc
    from program.ops import store_lock

    store_lock.hold_or_refuse("build a retrieval eval store")  # it writes vectors
    return write_corpus(loaded)


def write_corpus(loaded: EvalSet) -> dict[str, list]:
    from program.memory import db
    from program.ops import seed

    written = seed.seed(users=loaded.users, conversations=tuple(
        seed.SeedConversation(key=c.key, user=c.speaker, topic=c.topic, turns=c.turns,
                              close=c.close) for c in loaded.conversations))
    return {key: db.get_conversation_chunks(cid) for key, cid in written.conversations.items()}


def accepted_chunks(fact: Fact, chunks: dict[str, list]) -> list[set[str]]:
    """For each record the fact needs, the ids of the chunks that count as it."""
    found = []
    for entry in fact.evidence:
        ids = set()
        for quote in entry.quotes:
            holding = {row["id"] for row in chunks[entry.conversation] if quote in row["text"]}
            if not holding:
                raise Refused(f"fact {fact.id}: no single chunk holds {quote!r}")
            ids |= holding
        found.append(ids)
    return found


# --- measuring --------------------------------------------------------------------


def leg_orders(hits: list) -> list[list[str]]:
    """Each leg's own order, lexical then vector, from the full list's hits."""
    return [[h.chunk_id for h in sorted((h for h in hits if getattr(h, name) is not None),
                                        key=lambda h: getattr(h, name))]
            for name in ("bm25_rank", "vector_rank")]


def worst_rank(legs: list[list[str]], accepted: set[str], k: int, limit: int,
               best_per_leg: int) -> int | None:
    """The accepted record's place when ``limit`` are returned, with every tie counted against
    it, or None if no leg found it. One that is not returned comes after those that are."""
    from program.memory import retrieval

    # Ties go by id, so the accepted ids are renamed to sort after every other.
    last = {i: f"\uffff{i}" for i in accepted}
    legs = [[last.get(i, i) for i in leg] for leg in legs]
    returned = [i for i, _ in retrieval.select(legs, k, limit, best_per_leg)]
    whole = [i for i, _ in retrieval.select(legs, k, sum(map(len, legs)), 0)]
    order = returned + [i for i in whole if i not in returned]
    return min((n for n, i in enumerate(order, start=1) if i in last.values()), default=None)


def _search(query: str, **kwargs):
    from program.memory import retrieval

    result = retrieval.search(query, **kwargs)
    for leg in (result.lexical, result.vector):
        if not leg.ran:
            raise Refused(f"the {leg.name} leg did not run ({leg.skip_reason}), so this would "
                          f"measure half of retrieval")
    return result


def _best(values: list) -> float | None:
    return min((v for v in values if v is not None), default=None)


def measure(loaded: EvalSet, chunks: dict[str, list]) -> dict:
    """Every case's ranks, on the store as built."""
    from program import config
    from program.engine import prompt
    from program.memory import retrieval

    rrf_k, best_per_leg = config.retrieval_rrf_k(), config.retrieval_best_per_leg()
    names = {row["id"]: f"{key}#{row['chunk_index']}" for key, rows in chunks.items()
             for row in rows}
    top_k = config.retrieval_top_k()
    seen: Counter[str] = Counter()
    chars: dict[int, list[int]] = {k: [] for k in SIZES}
    cases = {}
    for case in loaded.cases:
        ordinary = _search(case.query)
        full = _search(case.query, top_k=len(names))
        legs = leg_orders(full.results)
        if [i for i, _ in retrieval.select(legs, rrf_k, top_k, best_per_leg)] != ordinary.chunk_ids:
            raise Refused(f"case {case.id}: the ranks here are not what an ordinary search returns")
        fused = [i for i, _ in retrieval.select(legs, rrf_k, top_k, 0)]
        seen.update(names[i] for i in ordinary.chunk_ids)
        for size in SIZES:
            chars[size].append(_rendered_chars(case.query, size, prompt))
        hits = full.results
        record = {"kind": case.kind, "first": names[hits[0].chunk_id] if hits else None,
                  # What `best_per_leg` changed: who has a place by it alone, and who lost one.
                  "kept_by_place": [names[i] for i in ordinary.chunk_ids if i not in fused],
                  "pushed_out": [names[i] for i in fused if i not in ordinary.chunk_ids]}
        if case.kind == "no_answer":
            # Descriptive only. Never a reason to set a floor: the corpus is invented.
            record |= {"best_distance": _best([h.vector_distance for h in hits]),
                       "best_bm25": _best([h.bm25_score for h in hits])}
        else:
            fact = loaded.facts[case.fact]
            needed = accepted_chunks(fact, chunks)
            at = {k: [worst_rank(legs, ids, rrf_k, k, best_per_leg) for ids in needed]
                  for k in {*REPORT_AT, top_k}}
            ranks = at[top_k]
            record |= {
                # Every record the fact needs must be found, so the case is as good as its worst.
                "rank": None if None in ranks else max(ranks),
                "ranks": ranks,
                "returned_at": {str(k): None not in placed and max(placed) <= k
                                for k, placed in sorted(at.items())},
                "lexical_ranks": [_best([h.bm25_rank for h in hits if h.chunk_id in ids])
                                  for ids in needed],
                "vector_ranks": [_best([h.vector_rank for h in hits if h.chunk_id in ids])
                                 for ids in needed],
                "shared_words": len(shared_words(case, fact, loaded.common)),
            }
        cases[case.id] = record
    commonest, times = seen.most_common(1)[0] if seen else (None, 0)
    return {
        "top_k": top_k,
        "best_per_leg": best_per_leg,
        "chunks": len(names),
        "cases": cases,
        "commonest_chunk": {"chunk": commonest, "times": times, "of": len(cases)},
        "mean_rendered_chars": {str(k): round(sum(v) / len(v)) for k, v in chars.items()},
    }


def add_current(talks: tuple[Conversation, ...]) -> dict[str, str]:
    """The open conversations, chunked as production chunks one still going. Ids by key."""
    from program.memory import chunking, db

    written = {}
    for talk in talks:
        user = db.get_user_by_name(talk.speaker)["id"]
        written[talk.key] = db.start_conversation(user)
        for role, text in talk.turns:
            db.save_message(written[talk.key], user, role, text)
        chunking.checkpoint_conversation(written[talk.key])
    return written


def measure_current(loaded: EvalSet, chunks: dict[str, list], conversations: dict[str, str],
                    cases: tuple[CurrentCase, ...]) -> dict:
    from program import config
    from program.engine import prompt, turn

    records = {}
    for case in cases:
        here = conversations[case.current]
        found = _search(case.query, leave_out=turn.still_sent_chunks(here))  # as a turn does
        needed = accepted_chunks(loaded.facts[case.fact], chunks)
        ranks = [next((n for n, i in enumerate(found.chunk_ids, start=1) if i in ids), None)
                 for ids in needed]
        records[case.id] = {
            "rank": None if None in ranks else max(ranks),
            "returned": len(found.results),
            "own": sum(r.conversation_id == here for r in found.results),
            "chars": len(prompt.render_records(found).text)}
    return {"top_k": config.retrieval_top_k(), "cases": records}


def _rendered_chars(query: str, size: int, prompt) -> int:
    """The records block at this ``top_k``, set as the server's environment would set it, since
    the block's own size limit is derived from the setting."""
    from program import config

    before = os.environ.get("ANAM_RETRIEVAL_TOP_K")
    os.environ["ANAM_RETRIEVAL_TOP_K"] = str(size)
    config.reload()
    try:
        return len(prompt.render_records(_search(query)).text)
    finally:
        if before is None:
            del os.environ["ANAM_RETRIEVAL_TOP_K"]
        else:
            os.environ["ANAM_RETRIEVAL_TOP_K"] = before
        config.reload()


def unstable(first: dict, second: dict) -> list[str]:
    """Cases whose worst-case ranks differ between two builds of one corpus."""
    return [i for i, record in first["cases"].items()
            if any(record.get(what) != second["cases"][i].get(what)
                   for what in ("ranks", "returned_at"))]


def settings() -> dict:
    """What a later run must share to be the same measurement, bar the change under test."""
    import requests

    from program import config

    host, model = config.ollama_host().rstrip("/"), config.embed_model()
    tags = requests.get(f"{host}/api/tags", timeout=10).json()["models"]
    digest = next((m["digest"] for m in tags if m["name"].split(":")[0] == model.split(":")[0]),
                  None)
    return {
        "embedding_model": model,
        "embedding_digest": digest,
        "retrieval": config.section("retrieval"),
        "chunking": config.section("chunking"),
        "embedding_max_input_chars": config.embedding_max_input_chars(),
    }


# --- comparing and reporting ------------------------------------------------------


def compare(baseline: dict, now: dict) -> tuple[list[str], list[str]]:
    """(regressions, notes) against a baseline of the same case set."""
    if not baseline.get("stable"):
        raise Refused("the baseline is marked unstable")
    if baseline["fingerprint"] != now["fingerprint"]:
        raise Refused("the baseline was taken on another corpus or case set")
    notes = [f"setting differs: {name}: {baseline['settings'].get(name)} -> {value}"
             for name, value in now["settings"].items()
             if baseline["settings"].get(name) != value]
    lost = []
    for case_id, record in now["cases"].items():
        if record["kind"] == "no_answer":
            continue
        before, after = baseline["cases"][case_id]["rank"], record["rank"]
        moved = f"{case_id} ({record['kind']}): {_rank(before)} -> {_rank(after)}"
        if inside(before, baseline["top_k"]) and not inside(after, now["top_k"]):
            lost.append(moved)
        elif before != after:
            notes.append(f"moved: {moved}")
    return lost, notes


def inside(rank: int | None, k: int) -> bool:
    return rank is not None and rank <= k


def _rank(rank: int | None) -> str:
    return "not found" if rank is None else str(rank)


def render(result: dict) -> str:
    top_k = result["top_k"]
    scored = {i: r for i, r in result["cases"].items() if r["kind"] != "no_answer"}
    sizes = sorted({*REPORT_AT, top_k})
    lines = [f"{result['chunks']} chunks, {len(scored)} scored question(s), top_k {top_k}. "
             f"Ranks are the worst case.", "",
             "kind            cases  " + "  ".join(f"top {k:<3}" for k in sizes)]
    for kind in KINDS[:-1]:
        returned = [r["returned_at"] for r in scored.values() if r["kind"] == kind]
        if returned:
            lines.append(f"{kind:<16}{len(returned):>4}   " + "  ".join(
                f"{sum(r[str(k)] for r in returned):>7}" for k in sizes))
    lines += ["", f"Not in the top {top_k}:"]
    missed = {i: r for i, r in scored.items() if not inside(r["rank"], top_k)}
    for case_id, r in missed.items():
        lines.append(f"  {case_id} ({r['kind']}): rank {_rank(r['rank'])}; lexical "
                     f"{'/'.join(map(_rank, r['lexical_ranks']))}, vector "
                     f"{'/'.join(map(_rank, r['vector_ranks']))}; first was {r['first']}")
    if not missed:
        lines.append("  none")
    changed = [r for r in result["cases"].values() if r["kept_by_place"]]
    lines += ["", f"Kept a place only as one of a leg's best {result['best_per_leg']}: "
                  f"{sum(len(r['kept_by_place']) for r in changed)} record(s), in {len(changed)} "
                  f"of {len(result['cases'])} questions."]
    common = result["commonest_chunk"]
    lines += ["", f"Commonest chunk in the top {top_k}: {common['chunk']}, {common['times']} of "
                  f"{common['of']} questions.",
              "Mean characters rendered: " + ", ".join(
                  f"{n:,} at {k}" for k, n in result["mean_rendered_chars"].items()) + "."]
    if unanswered := [(i, r) for i, r in result["cases"].items() if r["kind"] == "no_answer"]:
        lines += ["", "Nothing answers these (descriptive; not for setting a floor):"]
        lines += [f"  {i}: nearest distance {r['best_distance']}, best bm25 {r['best_bm25']}, "
                  f"first was {r['first']}" for i, r in unanswered]
    return "\n".join(lines)


def run(out: Path, loaded: EvalSet) -> dict:
    from program import config

    stores = out / "stores"
    builds = []
    for n in (1, 2):
        chunks = build_store(loaded, stores / f"build-{n}", stores)
        builds.append(measure(loaded, chunks))
        print(f"build {n} measured", flush=True)
    config.reload()
    differ = unstable(*builds)
    return {"fingerprint": fingerprint(loaded), "settings": settings(), "stable": not differ,
            "unstable_cases": differ, **builds[0]}


def run_current(out: Path, loaded: EvalSet) -> dict:
    talks, cases = load_current(loaded)
    stores, builds = out / "stores", []
    for n in (1, 2):
        chunks = build_store(loaded, stores / f"build-{n}", stores)
        builds.append(measure_current(loaded, chunks, add_current(talks), cases))
        print(f"build {n} measured", flush=True)
    first, second = (b["cases"] for b in builds)
    differ = [i for i in first if first[i]["rank"] != second[i]["rank"]]
    return {"fingerprint": current_fingerprint(loaded, talks, cases), "settings": settings(),
            "unstable_cases": differ, **builds[0]}


def render_current(result: dict) -> str:
    cases = result["cases"]
    lines = [f"{len(cases)} questions asked in the middle of a conversation, top_k "
             f"{result['top_k']}.", "", "case   answer's rank   records from this conversation"]
    lines += [f"{i:<7}{_rank(r['rank']):<16}{r['own']} of {r['returned']}"
              for i, r in cases.items()]
    found = sum(r["rank"] is not None for r in cases.values())
    lines += ["", f"Answer returned: {found} of {len(cases)}. From this conversation: "
                  f"{sum(r['own'] for r in cases.values())} of "
                  f"{sum(r['returned'] for r in cases.values())} records. Mean characters: "
                  f"{sum(r['chars'] for r in cases.values()) // len(cases):,}."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, help="a new folder outside the repository")
    parser.add_argument("--compare", type=Path, metavar="BASELINE",
                        help="a results.json or the frozen baseline.json to compare with")
    parser.add_argument("--top-k", type=int, help="try this in place of the checked-in default")
    parser.add_argument("--best-per-leg", type=int, help="likewise")
    parser.add_argument("--current", action="store_true",
                        help="ask the questions of current.toml instead")
    parser.add_argument("--check", action="store_true",
                        help="validate the questions, show the words each shares with its "
                             "evidence and the conversation around it, and stop")
    parser.add_argument("--fact-list", action="store_true",
                        help="print what the question writer may see, and stop")
    args = parser.parse_args(argv)
    try:
        return _main(parser, args)
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
    except Exception:  # noqa: BLE001 - Python's own exit status for a crash is 1, a regression's
        traceback.print_exc()
    return 2


def _main(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    if args.fact_list:
        print(fact_list(load_set(with_cases=False)))
        return 0
    if args.check:
        loaded = load_set()
        said = {c.key: " ".join(text for _, text in c.turns) for c in loaded.conversations}
        for case in loaded.cases:
            fact = loaded.facts.get(case.fact)
            shared = shared_words(case, fact, loaded.common) if fact else []
            around = words(" ".join(said[e.conversation] for e in fact.evidence)) if fact else set()
            also = sorted((words(case.query) & around) - loaded.common - set(shared))
            print(f"{case.id} {case.kind} {case.fact}: shares {', '.join(shared) or 'nothing'}; "
                  f"elsewhere in its conversation: {', '.join(also) or 'nothing'}")
        return 0
    if args.out is None:
        parser.error("--out is required")
    if args.current and args.compare:
        parser.error("--current has no baseline to compare with")
    out = args.out.expanduser().resolve()
    if out.is_relative_to(PROJECT_ROOT.resolve()):
        parser.error("--out must be outside the repository")
    if out.exists() and any(out.iterdir()):
        parser.error(f"{out} is not empty; give a new folder")
    loaded = load_set()
    baseline = json.loads(args.compare.read_text(encoding="utf-8")) if args.compare else None
    if baseline and baseline["fingerprint"] != fingerprint(loaded):
        raise Refused("the baseline was taken on another corpus or case set")
    isolate(out, {name: value for name, value in (
        ("ANAM_RETRIEVAL_TOP_K", args.top_k), ("ANAM_RETRIEVAL_BEST_PER_LEG", args.best_per_leg),
    ) if value is not None})
    if args.current:
        result = run_current(out, loaded)
        (out / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(render_current(result))
        if result["unstable_cases"]:
            raise Refused(f"two builds ranked these differently: "
                          f"{', '.join(result['unstable_cases'])}")
        return 0
    result = run(out, loaded)
    (out / "results.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(render(result))
    if result["unstable_cases"]:
        raise Refused(f"two builds of one corpus ranked these differently: "
                      f"{', '.join(result['unstable_cases'])}")
    if baseline is None:
        return 0
    lost, notes = compare(baseline, result)
    print("\nCompared with the baseline:")
    print("\n".join([*notes, *(f"REGRESSION: {line}" for line in lost)] or ["no change"]))
    return 1 if lost else 0


if __name__ == "__main__":
    raise SystemExit(main())
