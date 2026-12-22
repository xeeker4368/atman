#!/usr/bin/env python3
"""Lyle's research command. Research piece 3 builds one subcommand:

    python -m scripts.research report [DATE]   # the night that began on DATE (default: last night)

Design of record: ``docs/RESEARCH_DESIGN.md`` R14. **Read-only**: ``working.db`` is opened with
``mode=ro``; nothing is created, migrated or written, and no model or network call is made, so it
runs beside a server. The report is rendered from the rows (``program/research/report.py``); it
is printed here and stored nowhere. ``run``, ``show`` and ``list-unindexed`` are piece 4, ``index``
is piece 5.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from program.research import report  # noqa: E402


def cmd_report(date_text: str | None) -> int:
    try:
        night = date.fromisoformat(date_text) if date_text else report.default_night()
    except ValueError:
        print(f"refused: {date_text!r} is not a date (YYYY-MM-DD)", file=sys.stderr)
        return 2
    try:
        conn = report.open_read_only()
    except report.ReportError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    try:
        print(report.render_report(night, conn), end="")
    finally:
        conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lyle's research command (read-only report)")
    commands = parser.add_subparsers(dest="command", required=True)
    rep = commands.add_parser("report", help="print the research report for one night")
    rep.add_argument("date", nargs="?", help="the local date the night began, YYYY-MM-DD "
                                             "(default: last night)")
    args = parser.parse_args(argv)
    if args.command == "report":
        return cmd_report(args.date)
    return 2   # unreachable: argparse requires a known command


if __name__ == "__main__":
    sys.exit(main())
