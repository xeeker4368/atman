#!/usr/bin/env python3
"""Close conversations that have gone quiet past their idle window.

    python -m scripts.close_idle_conversations [--dry-run] [--drain] [--passes N]

Closing runs final chunking, which is what makes a conversation's trailing turns
retrievable from outside it — chunking never indexes the open trailing group.

**The server closes idle conversations itself**, lazily, with no timer: the chat
route closes the speaker's own idle conversations before a turn retrieves, and
sweeps the rest after each response, then drains one conversation from the
recovery queue (``program/api/routes/chat.py``; ``program/memory/idle.py``). Both
leave a conversation whose turn is running open. With Notes on, the server also
closes them, and runs note passes, after a quiet spell
(``program/engine/quiet_notes.py``); with Notes off nothing closes while no one
is chatting. This script is the operator's manual path for that case, and for
``--drain`` and ``--passes``. It takes the store lock and refuses while a server
holds the store.
"""

from __future__ import annotations

import argparse
import sys

from program import config
from program.memory import idle, note_pass
from program.ops import store_lock


def main() -> int:
    parser = argparse.ArgumentParser(description="Close idle conversations")
    parser.add_argument("--dry-run", action="store_true", help="Report, change nothing")
    parser.add_argument(
        "--drain", action="store_true",
        help="also finish final chunking for conversations closed but not chunked",
    )
    parser.add_argument(
        "--limit", type=int, default=5,
        help="with --drain, how many queued conversations to attempt (default 5)",
    )
    parser.add_argument(
        "--passes", type=int, default=0, metavar="N",
        help="then run the note pass on up to N closed, chunked conversations whose pass is "
             "due, oldest first (Notes v2; nothing when Notes is off)",
    )
    args = parser.parse_args()

    # Chunking writes vectors, and a second process writing them breaks a running
    # server's vector search until it restarts (B23).
    try:
        store_lock.hold_or_refuse("close idle conversations")
    except store_lock.StoreInUse as exc:
        print(exc, file=sys.stderr)
        return 1

    print(f"idle window (turn complete) : {config.idle_close_minutes()}m")
    print(f"in-flight grace             : {config.in_flight_grace_minutes()}m "
          f"(floor {config.IN_FLIGHT_GRACE_FLOOR_MINUTES}m)")

    candidates = idle.find_idle_conversations()
    for candidate in candidates:
        print(f"  {candidate.conversation_id[:8]}  {candidate.reason}")

    try:
        result = idle.close_idle_conversations(dry_run=args.dry_run)
    except idle.IdleCloseError as exc:
        print(f"\nSweep completed with failures:\n{exc}", file=sys.stderr)
        return 1

    print(f"examined : {result.examined}")
    print(f"closed   : {result.closed}{' (dry run)' if args.dry_run else ''}")
    print(f"chunked  : {result.chunked}")
    if result.skipped_recently_active:
        print(
            f"left open: {result.skipped_recently_active} "
            f"(a message arrived after this sweep judged them idle)"
        )

    if args.drain and not args.dry_run:
        drained = idle.drain_recovery_queue(limit=args.limit)
        print(
            f"queue    : {drained.queued} closed-but-unchunked, "
            f"{drained.chunked} chunked now"
        )
        for conversation_id, message in drained.failures:
            print(f"  {conversation_id[:8]}  still queued: {message}", file=sys.stderr)
        if drained.failures:
            return 1

    if args.passes and not args.dry_run:
        if not config.notes_enabled():
            print("passes   : none (Notes is off)")
            return 0
        results = note_pass.drain(limit=args.passes)
        print(f"passes   : {len(results)} run")
        for r in results:
            print(f"  {r.conversation_id[:8]}  attempt {r.attempt}: {r.outcome}, "
                  f"{len(r.proposals)} proposal(s), {r.seconds:.1f}s"
                  + (f"  ({r.error})" if r.error else ""))
        if any(r.outcome == "unavailable" for r in results):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
