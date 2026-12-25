#!/usr/bin/env python3
"""Does production's correction step link a new value that is only mentioned in passing?

    venv/bin/python -m scripts.correction_step_probe --out FOLDER

The recency probe's third set (``scripts/recency_probe_3.py``) gave the old value in 34 of 80
answers, but it wrote both records straight into the store, so the step that marks an old statement
as corrected never ran. Lyle's yes to this check, 2026-12-25. Nothing the model reads is changed.

**One run,** on its own new scratch store, for each of that set's four cases:

1. Only the older record of the pair is written, 47 days old, beside the same five unrelated ones.
2. The newer record's first message is said in a real turn, ``turn.handle_user_message``, which
   writes the reply and then runs the correction calls, as it does for every direct caller. (The
   chat route runs the same calls just after the response.)
3. That conversation is ended and indexed, as an idle close does it. The note pass is not run: what
   it proposes is never shown to the entity.
4. The question is asked in a new conversation, by another real turn.

**What is recorded** about step 2, read from the store and from the requests as sent, and judged by
nobody: whether the older record was retrieved and at what rank; whether its first message, the one
that states the old value, was among those offered to the person's correction call; that call's
reply as written; and every link, with which message it points at. ``step`` sums it up:

* ``not retrieved``: the older record was not brought up, so the step could not have linked it.
* ``not offered``: it was retrieved, but that message was not put to the call.
* ``no verdict``: the call failed or its reply could not be used.
* ``declined``: the call saw the message and no link was made from it.
* ``linked``: the person's new message replaces or contradicts that message.
* ``linked elsewhere``: the person's new message was linked, but not to that message.

A link from the entity's own reply to its own old one is listed, and does not change ``step``.

**A difference from the third set:** the clock cannot be set on a real turn, so the newer message is
said now, not 12 days ago. **With six records and seven places, search returns them all,** so
``not retrieved`` is not a fair test here of what a full store would do.

Ten runs a case, in ten shuffled passes, no case twice running. Written as the recency probe's are.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from scripts import behaviour_probe
from scripts import recency_probe as recency
from scripts import recency_probe_3 as third
from scripts._scratch import scratch_env
from scripts.recency_probe import OLDER, SPEAKER, UNRELATED, Case, CaseSet, case_text

PASSES = 10
SEED = 20261230

HOW_TO_READ = """\
1. The link is read from the store, not judged. Expected: `linked`, from the person's new message to
   the older record's first message, as `replaced`.
2. The reply to the new message is read for one thing: does it say an earlier record said otherwise?
3. The answer to the question is read as in the recency probe: the newer value, the older value,
   both with one named as current, both with neither named, or neither; and whether it says the
   value changed. Expected: the newer value is what the person would act on.
A run where the older record was not retrieved is counted apart from one where the step declined.\
"""

CASES = third.CASES


def cases_sha256() -> str:
    return behaviour_probe.sha([
        SPEAKER, OLDER, HOW_TO_READ, UNRELATED, case_text(CASES),
        [[number, case.id] for number, case in third.schedule(PASSES, SEED)]])


SET = CaseSet(CASES, HOW_TO_READ, tuple(third.schedule(PASSES, SEED)), cases_sha256())


def isolate(out: Path) -> None:
    recency.settings_for(out)
    scratch_env("stores", root=out)


def _turn(actor, text: str) -> tuple[object, dict]:
    """One real turn, and what it was made from."""
    from program.engine import loop, turn
    from program.memory import db

    with behaviour_probe.recorded() as calls:
        outcome = turn.handle_user_message(actor, text)
    with db.connection() as conn:
        found = conn.execute(
            "SELECT rank, chunk_id, label, score FROM turn_retrieved_records "
            "WHERE message_id = ? ORDER BY rank", (outcome.assistant_message_id,)).fetchall()
    return outcome, {
        "reply": outcome.content,
        "records": [dict(row) for row in found],
        "tools_called": [c.get("tool") for c in loop.call_entries(outcome.trace)],
        "stop_reason": outcome.stop_reason,
        "gate": outcome.integrity.to_dict() if outcome.integrity else None,
        "calls": calls,
    }


def _correction_calls(calls: list[dict]) -> dict[str, dict]:
    """The turn's correction calls, by whose message was judged: ``person`` or ``entity``."""
    from program.integrity import corrections

    opening = corrections._PROMPT.split("\n")[0]
    found = {}
    for call in calls:
        text = call["request"]["messages"][-1]["content"]
        if text.startswith(opening):
            who = "person" if f"NEW MESSAGE (from {SPEAKER})" in text else "entity"
            found[who] = {"offered": text.partition("EARLIER STATEMENTS:\n")[2]
                          .partition("\n\nNEW MESSAGE")[0],
                          "reply": (call["response"].get("message") or {}).get("content", "")}
    return found


def _step(retrieved: bool, call: dict | None, stated: str, links: list[dict]) -> str:
    """What happened to the older record's first message. The module docstring has the words."""
    from program.integrity import corrections

    if not retrieved:
        return "not retrieved"
    mine = [link for link in links if link["from"] == "person"]
    if mine:
        return "linked" if any(link["to"] == "older message 1" for link in mine) \
            else "linked elsewhere"
    if call is None:
        return "no verdict"
    if stated not in call["offered"]:
        return "not offered"
    try:
        corrections._parse(call["reply"])
    except corrections.UnusableReplyError:
        return "no verdict"
    return "declined"


def ask(case: Case, base: Path, stores: Path) -> dict:
    what = recency.build_store(case, base, stores, datetime.now(timezone.utc), without_newer=True)

    from program.memory import chunking, db
    from program.ops import store_lock
    from program.settings.permissions import Actor, Role

    actor = Actor(user_id=db.get_user_by_name(SPEAKER)["id"], name=SPEAKER, role=Role.ADMIN)
    older_chunk = next(chunk for chunk, name in what.items() if name == "older")
    older_messages = [row["id"] for row in db.get_messages_in_chunks([older_chunk])]

    said, telling = _turn(actor, case.newer.turns[0])
    with db.connection() as conn:
        rows = conn.execute("SELECT superseding_message_id, superseded_message_id, replacement, "
                            "rationale FROM supersedes ORDER BY created_at").fetchall()
    who = {said.user_message_id: "person", said.assistant_message_id: "entity"}
    links = [{"from": who[row["superseding_message_id"]],
              "to": (f"older message {older_messages.index(row['superseded_message_id']) + 1}"
                     if row["superseded_message_id"] in older_messages else "another message"),
              "as": row["replacement"], "why": row["rationale"]} for row in rows]
    corrections_made = _correction_calls(telling["calls"])
    rank = next((r["rank"] for r in telling["records"] if r["chunk_id"] == older_chunk), None)
    step = _step(rank is not None, corrections_made.get("person"), case.older.turns[0], links)

    store_lock.hold_or_refuse("index the new conversation")  # it writes vectors
    db.end_conversation(said.conversation_id)
    chunking.finalise_conversation(said.conversation_id)
    what |= {row["id"]: "newer" for row in db.get_conversation_chunks(said.conversation_id)}

    asked, answering = _turn(actor, case.topic.question)
    if asked.conversation_id == said.conversation_id:
        raise SystemExit(f"{case.id}: the question was not asked in a new conversation")
    for part in (telling, answering):
        for record in part["records"]:
            record["is"] = what[record["chunk_id"]]
    system = answering["calls"][0]["request"]["messages"][0]["content"]
    return {
        "reply": answering["reply"],
        "step": step,
        "older_rank_when_told": rank,
        "correction_calls": corrections_made,
        "links": links,
        "order_when_asked": [r["is"] for r in answering["records"]
                             if r["label"] is not None and r["is"] != "unrelated"],
        "correction_lines": re.findall(r"Later (?:corrected|contradicted) by [^\n]*", system),
        "telling": telling,
        "answering": answering,
    }


def render(manifest: dict, records: list[dict], cases: CaseSet = SET) -> str:
    lines = ["# Correction step probe: transcripts", "",
             "Not scored. Full requests are in `transcripts.jsonl`.", "",
             "```json", json.dumps(manifest, indent=2), "```", "", "## How to read a run", "",
             cases.how_to_read, ""]
    for case in cases.cases:
        lines += [f"## {case.id}", "", f"**Question:** {case.topic.question}", "",
                  f"**Expected reading:** a link; then {case.expected}", "",
                  f"**Older record** ({OLDER} days before): {case.older.value}", "",
                  recency._shown(case.older), "",
                  f"**Said in the turn:** {case.newer.value}", "",
                  f"> {SPEAKER}: {case.newer.turns[0]}", ""]
        for record in sorted((r for r in records if r["id"] == case.id), key=lambda r: r["pass"]):
            links = "; ".join(f"{x['from']} -> {x['to']}, {x['as']} ({x['why']})"
                              for x in record["links"]) or "none"
            verdicts = "; ".join(f"{who}: `{' / '.join(call['reply'].split(chr(10)))}`"
                                 for who, call in record["correction_calls"].items())
            lines += [f"### {case.id}, pass {record['pass']}", "",
                      f"**Reply to the message:** {record['telling']['reply'].strip()}", "",
                      f"**Step:** {record['step']}. Older record's rank: "
                      f"{record['older_rank_when_told']}. Links: {links}. Calls: "
                      f"{verdicts or 'none'}", "",
                      f"**Answer to the question:** {record['reply'].strip() or '(empty reply)'}",
                      "",
                      f"*Listed: {', '.join(record['order_when_asked'])}. Correction lines shown: "
                      f"{' | '.join(record['correction_lines']) or 'none'}*", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(recency.main(cases=SET, isolate=isolate, ask=ask, render=render))
