#!/usr/bin/env python3
"""Seed a small, varied corpus for the Phase 1 retrieval checkpoint.

    python -m scripts.seed_dataset [--allow-existing] [--dry-run] [--real-store]

**A scratch store by default** (``~/anam-measurements/seed-dataset/``, through
``scripts._scratch.scratch_env``, before anything under ``program`` is imported). Writing into
the configured store (``data/``, or wherever ``ANAM_DATA_DIR`` points) takes ``--real-store``,
said on purpose: ``db.init_databases()`` creates or migrates whatever store it opens, and the
seed corpus is development data.

Everything is written through the real pipeline — ``db.save_message()`` then
``chunking.finalise_conversation()`` — so the chunks carry genuine provenance
and real embeddings. **A reachable Ollama instance is required.**

Additive only: nothing is deleted or overwritten, and seeding a store that
already holds conversations is refused unless ``--allow-existing`` is passed.

Every chunk lands as ``source_type="conversation"``, which is the provisional
convention ``program/memory/chunking.py`` uses. Task 1.7 owns the real vocabulary
and has not landed, so this corpus is deliberately single-provenance.
"""

from __future__ import annotations

import argparse
import sys

SCRATCH_NAME = "seed-dataset"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed a development corpus")
    parser.add_argument(
        "--allow-existing",
        action="store_true",
        help="Add the corpus even if the store already holds conversations",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Describe what would be written, touching nothing",
    )
    parser.add_argument(
        "--real-store",
        action="store_true",
        help="Write into the configured store (data/ unless ANAM_DATA_DIR says otherwise) "
             "instead of the scratch store",
    )
    args = parser.parse_args(argv)

    if not args.real_store:
        from scripts._scratch import scratch_env

        scratch_env(SCRATCH_NAME)  # before anything under program is imported
    from program import config
    from program.memory import db
    from program.ops import seed, store_lock

    print(f"store         : {config.data_dir()}"
          f"{'' if args.real_store else ' (scratch; --real-store writes the configured one)'}")

    # Seeding chunks and embeds, so it writes vectors; a second process doing that
    # breaks a running server's vector search until it restarts (B23). Taken before
    # anything is written, and it creates the data directory itself if needed.
    if not args.dry_run:
        try:
            store_lock.hold_or_refuse("seed a corpus")
        except store_lock.StoreInUse as exc:
            print(exc, file=sys.stderr)
            return 1

    if args.dry_run:
        print(f"{len(seed.CONVERSATIONS)} conversation(s), "
              f"{len(seed.USERS)} user(s). Nothing written.\n")
        for spec in seed.CONVERSATIONS:
            state = "closed + chunked" if spec.close else "LEFT OPEN"
            print(f"  {spec.key:<14} {spec.user:<7} {len(spec.turns)} turns  {state}")
            print(f"  {'':<14} {spec.topic} — {spec.note}")
        return 0

    try:
        result = seed.seed(allow_existing=args.allow_existing)
    except seed.SeedError as exc:
        print(f"Seeding refused: {exc}", file=sys.stderr)
        return 1
    except db.StoreWouldMigrateError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

    print(f"users         : {', '.join(sorted(result.users))}")
    print(f"conversations : {len(result.conversations)}")
    print(f"messages      : {result.messages}")
    print(f"chunks        : {result.chunks}")
    print(f"left open     : {', '.join(result.open_conversations) or 'none'}")
    print(f"split chunks  : {', '.join(result.split_conversations) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
