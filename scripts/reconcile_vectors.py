#!/usr/bin/env python3
"""Re-embed and store vectors for chunks that have none.

    python -m scripts.reconcile_vectors [--dry-run] [--limit N]
    python -m scripts.reconcile_vectors --rebuild [--dry-run]

The repair path for chunk rows written without a vector: the crash window
between the row insert and the vector upsert, and the backlog of chunks written
before ChromaDB landed. Idempotent — a second run finds nothing.

``--rebuild`` is for a store that cannot be opened (review finding 22; the server says so at start).
It moves the damaged folder aside, never deleting it, and makes every vector again from the
databases, which needs Ollama and the embedding model. If it stops part way, run the command again
without ``--rebuild``. The server must be stopped for either.

Exit status: 0 done; 1 refused, with nothing moved or rebuilt.
"""

from __future__ import annotations

import argparse
import sys

from program.engine import ollama
from program.memory import db, reconcile, vectors
from program.ops import store_lock


def main() -> int:
    parser = argparse.ArgumentParser(description="Reconcile chunk vectors")
    parser.add_argument("--dry-run", action="store_true", help="Report, change nothing")
    parser.add_argument("--limit", type=int, default=None, help="Repair at most N")
    parser.add_argument("--rebuild", action="store_true",
                        help="Move a damaged vector store aside and make every vector again")
    args = parser.parse_args()
    if args.rebuild and args.limit is not None:
        parser.error("--rebuild makes every vector again; it takes no --limit")

    # The whole point of this script is to write vectors, and a second process
    # doing that breaks a running server's vector search until it restarts (B23).
    try:
        store_lock.hold_or_refuse("reconcile vectors")
    except store_lock.StoreInUse as exc:
        print(exc, file=sys.stderr)
        return 1

    if args.rebuild:
        if args.dry_run:
            print(f"would move {vectors.chroma_path()} aside and make every vector again "
                  f"(dry run: nothing was changed)")
            return 0
        try:
            ollama.embed("a first word")  # before anything is moved
        except Exception as exc:  # noqa: BLE001 - whatever it is, there is nothing to rebuild with
            print(f"refused: the embedding model does not answer ({exc}). Nothing was changed.",
                  file=sys.stderr)
            return 1
        aside = reconcile.set_store_aside()
        print(f"moved aside  : {aside or 'nothing, there was no vector store'}")
        print("making every vector again. If this stops part way, run it again without --rebuild.")
    else:
        try:
            vectors.check_opens()
        except vectors.VectorStoreDamaged as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 1

    store = vectors.get_vector_store()
    print(f"data dir     : {db.working_path().parent}")
    print(f"vector store : {vectors.chroma_path()}")
    print(f"indexes vectors: {store.indexes_vectors}")
    if hasattr(store, "count"):
        print(f"vectors before : {store.count()}")

    result = reconcile.reconcile_vectors(limit=args.limit, dry_run=args.dry_run)

    print(f"chunks checked : {result.checked}")
    print(f"already present: {result.already_present}")
    print(f"missing vectors: {result.missing}")
    print(f"repaired       : {result.repaired}{' (dry run)' if result.dry_run else ''}")
    if hasattr(store, "count"):
        print(f"vectors after  : {store.count()}")
    if args.rebuild and aside:
        print(f"Once search works, {aside} can be deleted by hand.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
