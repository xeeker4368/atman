"""Lyle's command for Moltbook drafts: review them, and approve or reject each one.

    python -m scripts.moltbook COMMAND [options]      (python -m scripts.moltbook --help)

Design of record: ``docs/MOLTBOOK_POST_DESIGN.md`` P5. While ``moltbook.approval_required`` is true
(the default, how it ships) every post the entity writes is a draft, and nothing reaches Moltbook
until Lyle approves it here. Non-interactive. **Who may run it:** the operator at a shell, like
``scripts.note``; the role gate belongs to the Phase 9 admin panel.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

from program import config
from program.memory import moltbook_drafts as drafts
from program.tools import moltbook_post, registry

EPILOG = """\
guarantees:
  * each decision and its approval_log row are written in ONE transaction.
  * a draft is decided once; its words are never changed (there is no edit in v1).
  * this command never migrates and never creates a store; it refuses a store below schema
    version 15 (start the server once to migrate).
  * `review` and `reject` never read the Moltbook key and never contact Moltbook.
  * `approve` approves and sends as ONE act: when today's limit is used it refuses and the draft
    stays pending. A send that fails or gets no answer still counts toward the limit, and is
    never retried.
  * a verification challenge is answered ONCE, never retried. After 3 failed challenges in a
    row answering stops until `reset-verify`, and so does sending: `approve` refuses (the draft
    stays pending) and the entity's own posts are refused, without using today's limit. Moltbook
    suspends the account after 10 in a row; a challenge left unanswered expires and counts.
  * the gate's verdict on the drafting reply is a noisy aid, NOT a control: the control is you
    reading the draft.

exit status: 0 done; 1 not done, or not known to be: refused, the post failed or is held hidden,
or Moltbook did not answer (the text says which); 2 bad usage; 3 the store is not one this command
may touch.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.moltbook",
        description="Moltbook drafts: review, approve and reject the entity's posts.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)
    review = sub.add_parser("review", help="with no id, list pending drafts; with an id, show one "
                                           "in full")
    review.add_argument("draft_id", nargs="?")
    review.add_argument("--all", action="store_true",
                        help="list decided drafts and posts made without approval too")
    approve = sub.add_parser(
        "approve", help="approve a pending draft: reserves today's slot and posts it now")
    approve.add_argument("draft_id")
    reject = sub.add_parser("reject", help="reject a pending draft")
    reject.add_argument("draft_id")
    reject.add_argument("--reason", help="kept in the approval log")
    reset = sub.add_parser(
        "reset-verify", help="clear the stop on answering verification challenges, after 3 "
                             "failures in a row")
    reset.add_argument("--reason", help="kept in the approval log")
    return parser


def verification_line() -> str:
    failures = drafts.consecutive_verification_failures()
    line = (f"verification: {failures} failed challenge(s) in a row (Moltbook suspends the "
            f"account at 10)")
    if failures >= drafts.VERIFY_STOP_AFTER:
        line += ("; answering and sending are STOPPED: approve refuses and nothing is sent. "
                 "`reset-verify` to resume")
    return line


def when(iso: str | None) -> str:
    if not iso:
        return "unknown time"
    try:
        local = datetime.fromisoformat(iso).astimezone(ZoneInfo(config.timezone()))
    except ValueError:
        return iso
    return local.strftime("%Y-%m-%d %H:%M")


def _verdict(raw: str | None) -> str:
    if raw is None:
        return "no verdict recorded (this is not 'clean')"
    data = json.loads(raw)
    line = f"status: {data.get('status')}"
    for finding in data.get("findings", []):
        line += f"; cited {finding.get('evidence')!r}"
    return line


def _untrusted(trace_raw: str | None) -> str:
    if not trace_raw:
        return "not known (no stored trace)"
    names = {e.get("tool") for e in json.loads(trace_raw) if isinstance(e, dict)}
    read = sorted(names & set(registry.untrusted_tools()))
    if not read:
        return "none (no tool returning outside text ran in that turn)"
    return "WARNING: that turn read text written OUTSIDE the household: " + ", ".join(read)


def _default_submolt_note() -> str:
    try:
        return f"(none given; it is sent to {config.moltbook_default_submolt()!r})"
    except config.ConfigError as exc:
        return f"(none given; {exc})"


def render_draft(row) -> str:
    source = drafts.source_turn(row["id"])
    out = [f"DRAFT {row['id']}",
           f"  status: {row['status']}    send: {row['send_state'] or 'not sent'}    "
           f"written {when(row['created_at'])}    for: {row['user_id']}"]
    if row["post_id"] or row["send_error"]:
        # send_error is Moltbook's own answer with its status ("HTTP 400: ..."), never the request.
        out.append(f"  post id: {row['post_id'] or '-'}    Moltbook said: "
                   f"{row['send_error'] or '-'}")
    if row["send_state"] == "submitted_hidden":
        out.append("  NOT VISIBLE: Moltbook is holding this post hidden until its verification "
                   "challenge is answered; nothing here answers it.")
    out += ["", "UNTRUSTED CONTEXT (read this first)",
            f"  {_untrusted(source['tool_trace'] if source else None)}", "",
            "WHERE IT CAME FROM"]
    if source is None:
        out.append("  no stored reply records this draft (the turn may not have finished saving)")
    else:
        out += [f"  conversation: {source['conversation_id']}  (belongs to "
                f"{source['owner'] or source['owner_id']})",
                f"  the entity's reply [{when(source['timestamp'])}]: {source['content']}",
                f"  the gate on that reply (a noisy aid, not a control): "
                f"{_verdict(source['integrity_check'])}"]
    out += ["", "THE POST",
            f"  submolt: {row['submolt'] or _default_submolt_note()}",
            f"  title: {row['title']}",
            "  content:"]
    out += [f"    {line}" for line in row["content"].splitlines() or [""]]
    out += ["", f"today: {drafts.count_today()} of {config.moltbook_posts_per_day()} post(s) "
                f"used ({drafts.local_day()}, {config.timezone()})", verification_line()]
    if row["status"] == "pending":
        short = row["id"][:8]
        out.append(f"decide:  approve {short}   |   reject {short} [--reason \"...\"]")
    else:
        out.append(f"this draft is {row['status']}; decisions are final.")
    return "\n".join(out)


def render_list(rows, include_decided: bool) -> str:
    if not rows:
        return ("No drafts." if include_decided else "No pending drafts.") + "\n" + (
            verification_line())
    head = (f"{len(rows)} draft(s) and post(s), oldest first." if include_decided
            else f"{len(rows)} pending draft(s), oldest first.")
    lines = [head + " `review ID` shows one in full.",
             f"today: {drafts.count_today()} of {config.moltbook_posts_per_day()} post(s) used",
             verification_line()]
    for r in rows:
        lines.append(f"  {r['id'][:8]}  {r['status']:<9} {r['send_state'] or '-':<8} "
                     f"{when(r['created_at'])}  {r['title'][:70]}")
    return "\n".join(lines)


def run(args) -> int:
    if args.command == "review":
        if args.draft_id:
            with drafts.db.connection() as conn:
                row = drafts.by_prefix(conn, args.draft_id)
            print(render_draft(row))
        else:
            print(render_list(drafts.listing(args.all), args.all))
        return 0
    if args.command == "approve":
        message = moltbook_post.approve(args.draft_id)
        print(message)
        if not message.startswith("approved"):
            return 1
        # From the row, not from the words above: only a confirmed post is a success, so an
        # outcome nobody thought of is not one either.
        with drafts.db.connection() as conn:
            return 0 if drafts.by_prefix(conn, args.draft_id)["send_state"] == "sent" else 1
    if args.command == "reject":
        draft_id = drafts.reject(args.draft_id, args.reason)
        print(f"rejected draft {draft_id[:8]}. Nothing was posted.")
        return 0
    if args.command == "reset-verify":
        cleared = drafts.reset_verification(args.reason)
        print(f"verification reset: {cleared} failed challenge(s) in a row cleared. The next "
              f"challenge will be answered. Moltbook keeps its own count, which this does not "
              f"change.")
        return 0
    raise AssertionError(args.command)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        drafts.require_schema()
    except drafts.DraftError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 3
    try:
        return run(args)
    except drafts.DraftError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
