"""C4 (fuzzing and mutation report, 2026-12-20): two connections race for the last approval slot.

The mutant that survived counted today's reservations in a separate ``SELECT`` and then ran an
unconditional ``UPDATE``. The existing race test released two threads from a barrier, but one
transaction finished before the other began, so nothing ever ran between a count and an update.

Here the interleaving is forced. The loser's transaction has begun (``BEGIN``, which takes no
lock) when a second connection reserves the last slot and commits; then the loser continues. It
must be refused cleanly: ``Reserved(ok=False)``, the draft still pending, no approval row, no
``OperationalError``. And no statement in a reservation may read the count on its own: the count
lives inside the ``UPDATE``, which is the only place no other writer can get between.

No Moltbook code is changed by this file, and nothing is sent: the key accessor raises.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from program import config
from program.memory import db
from program.memory import moltbook_drafts as drafts

NOON = datetime(2026, 12, 18, 12, 0, tzinfo=ZoneInfo("America/New_York"))


@pytest.fixture
def store(isolated_data_dir, monkeypatch):
    config.reload()
    db.init_databases()

    def never(*a, **k):
        raise AssertionError("the Moltbook key was read")

    monkeypatch.setattr(config, "moltbook_api_key", never)
    return db.create_user("Lyle", role="admin")


def _draft(uid, title):
    return drafts.queue_draft(title=title, content="Some words.", submolt=None,
                              user_id=uid).draft_id


def _approvals():
    with db.connection() as conn:
        return [(r["subject_id"], r["decision"]) for r in conn.execute(
            "SELECT subject_id, decision FROM approval_log WHERE capability = 'moltbook.post'")]


def test_a_second_connection_taking_the_last_slot_mid_approval_leaves_the_loser_refused_cleanly(
        store, monkeypatch):
    loser, winner = _draft(store, "loser"), _draft(store, "winner")
    real_by_prefix, won = drafts.by_prefix, []

    def by_prefix(conn, prefix):
        # The loser's transaction is open here and has read nothing yet. Another connection
        # now takes the last slot and commits, before the loser's own reservation runs.
        if prefix == loser and not won:
            won.append(drafts.approve_and_reserve(winner, posts_per_day=1, now=NOON))
        return real_by_prefix(conn, prefix)

    monkeypatch.setattr(drafts, "by_prefix", by_prefix)
    result = drafts.approve_and_reserve(loser, posts_per_day=1, now=NOON)

    assert won and won[0].ok is True
    assert result.ok is False and "limit of 1 post(s) is used" in result.reason
    row = drafts.get(loser)
    assert (row["status"], row["send_state"], row["decided_at"]) == ("pending", None, None)
    assert drafts.count_today(NOON) == 1
    assert _approvals() == [(winner, "approved")], "no approval row for the refused draft"


def test_a_reservation_never_reads_the_count_on_its_own(store, monkeypatch):
    """The count must be inside the conditional UPDATE: a count read first can be outrun."""
    loser, winner = _draft(store, "loser"), _draft(store, "winner")
    statements, real_transaction = [], db.transaction

    @contextmanager
    def traced():
        with real_transaction() as conn:
            conn.set_trace_callback(statements.append)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    monkeypatch.setattr(db, "transaction", traced)
    assert drafts.approve_and_reserve(winner, posts_per_day=1, now=NOON).ok is True
    assert drafts.approve_and_reserve(loser, posts_per_day=1, now=NOON).ok is False

    counting = [s for s in statements if "count(" in s.lower()]
    assert counting, "the trace saw the reservations"
    for statement in counting:
        assert statement.lstrip().upper().startswith("UPDATE"), (
            f"a reservation read the count outside its UPDATE: {statement[:80]!r}")
