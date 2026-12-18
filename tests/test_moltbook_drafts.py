"""Moltbook drafts: migration 13, the queue, the ceiling and Lyle's review command (piece 2).

Design: ``docs/MOLTBOOK_POST_DESIGN.md`` P3, P5 and P11. Nothing here sends anything or reads the
key: piece 4's ``send`` does. The key accessor is patched to raise throughout, which proves the
queue path and ``review``/``reject`` never read it.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from program import config
from program.memory import db, migrations
from program.memory import moltbook_drafts as drafts
from scripts import moltbook as command


@pytest.fixture
def store(isolated_data_dir, monkeypatch):
    config.reload()
    db.init_databases()

    def never(*a, **k):
        raise AssertionError("the Moltbook key was read")

    monkeypatch.setattr(config, "moltbook_api_key", never)
    return db.create_user("Lyle", role="admin")


def _draft(uid, title="A title", **k):
    return drafts.queue_draft(title=title, content="Some words.", submolt=None, user_id=uid, **k)


def _log(decision=None):
    with db.connection() as conn:
        rows = conn.execute("SELECT * FROM approval_log WHERE capability = 'moltbook.post'"
                            ).fetchall()
    return [r for r in rows if decision is None or r["decision"] == decision]


# --- migration 13 ------------------------------------------------------------------------------


def test_migration_13_creates_the_table(store):
    assert migrations.current_version() >= 13
    with db.connection() as conn:
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(moltbook_drafts)")}
    assert columns == {"id", "title", "content", "submolt", "user_id", "status", "send_state",
                       "local_day", "post_id", "sent_at", "send_error", "created_at",
                       "decided_at"}
    assert "conversation_id" not in columns, "a tool is never told its conversation (P3)"


def test_migration_13_failing_midway_rolls_back(isolated_data_dir, monkeypatch):
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 12])
    db.init_databases()
    real = migrations._statements

    def with_failure(script):
        out = []
        for statement in real(script):
            if statement.startswith("CREATE TRIGGER moltbook_drafts_words_unchanged"):
                out.append("SELECT injected_mid_migration_failure()")
            out.append(statement)
        return out

    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    monkeypatch.setattr(migrations, "_statements", with_failure)
    with pytest.raises(sqlite3.OperationalError, match="injected_mid_migration_failure"):
        migrations.run_working_migrations()
    assert migrations.current_version() == 12
    with db.connection() as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'moltbook_drafts'"
                            ).fetchone() is None
    monkeypatch.setattr(migrations, "_statements", real)  # by hand, never monkeypatch.undo()
    assert str(db.working_path()).startswith(str(isolated_data_dir))
    migrations.run_working_migrations()
    assert migrations.current_version() >= 13


def test_the_entitys_words_cannot_be_changed(store):
    draft_id = _draft(store).draft_id
    for column in ("title", "content", "submolt", "user_id", "created_at"):
        with pytest.raises(sqlite3.IntegrityError, match="words unchanged"):
            with db.transaction() as conn:
                conn.execute(f"UPDATE moltbook_drafts SET {column} = 'x' WHERE id = ?",
                             (draft_id,))


def test_a_send_state_needs_a_day_and_a_decided_row(store):
    draft_id = _draft(store).draft_id
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:  # pending, yet reserved
            conn.execute("UPDATE moltbook_drafts SET send_state = 'sending', local_day = "
                         "'2026-12-18' WHERE id = ?", (draft_id,))


# --- the queue ---------------------------------------------------------------------------------


def test_queueing_writes_one_pending_row_and_nothing_else(store):
    queued = _draft(store)
    row = drafts.get(queued.draft_id)
    assert (row["status"], row["send_state"], row["local_day"]) == ("pending", None, None)
    assert queued.pending == 1
    assert _log() == [], "queueing is not a decision"


def test_the_pending_cap_refuses_the_next_draft(store):
    for n in range(3):
        assert _draft(store, title=f"t{n}", max_pending=3).draft_id
    refused = _draft(store, title="one too many", max_pending=3)
    assert refused.draft_id is None and refused.pending == 3


def test_reject_is_logged_with_its_reason_and_decided_once(store):
    draft_id = _draft(store).draft_id
    drafts.reject(draft_id[:8], "not this one")
    assert drafts.get(draft_id)["status"] == "rejected"
    [row] = _log("rejected")
    assert json.loads(row["detail"]) == {"reason": "not this one"}
    with pytest.raises(drafts.DraftError, match="already rejected"):
        drafts.reject(draft_id)
    with pytest.raises(drafts.DraftError, match="already rejected"):
        drafts.approve_and_reserve(draft_id)


def test_a_failed_log_write_leaves_the_draft_undecided(store, monkeypatch):
    draft_id = _draft(store).draft_id

    def broken(*a, **k):
        raise RuntimeError("log write failed")

    monkeypatch.setattr(drafts.db, "record_approval", broken)
    for decide in (lambda: drafts.reject(draft_id), lambda: drafts.approve_and_reserve(draft_id)):
        with pytest.raises(RuntimeError):
            decide()
        row = drafts.get(draft_id)
        assert (row["status"], row["send_state"]) == ("pending", None)


# --- the ceiling -------------------------------------------------------------------------------

NOON = datetime(2026, 12, 18, 12, 0, tzinfo=ZoneInfo("America/New_York"))


def test_approval_reserves_under_the_ceiling_and_the_ceiling_holds(store):
    first, second = _draft(store).draft_id, _draft(store).draft_id
    assert drafts.approve_and_reserve(first, posts_per_day=1, now=NOON).ok
    row = drafts.get(first)
    assert (row["status"], row["send_state"], row["local_day"]) == (
        "approved", "sending", "2026-12-18")
    refused = drafts.approve_and_reserve(second, posts_per_day=1, now=NOON)
    assert not refused.ok and "limit of 1" in refused.reason
    assert drafts.get(second)["status"] == "pending", "approval and sending are one act"
    assert len(_log("approved")) == 1


@pytest.mark.parametrize("outcome", ["sent", "failed", "unknown"])
def test_every_reserved_send_counts_whatever_its_outcome(store, outcome):
    first, second = _draft(store).draft_id, _draft(store).draft_id
    drafts.approve_and_reserve(first, posts_per_day=1, now=NOON)
    drafts.record_outcome(first, outcome, post_id="p1" if outcome == "sent" else None)
    assert not drafts.approve_and_reserve(second, posts_per_day=1, now=NOON).ok


def test_the_ceiling_survives_a_reopen_of_the_store(store):
    drafts.approve_and_reserve(_draft(store).draft_id, posts_per_day=1, now=NOON)
    config.reload()
    db.init_databases()
    assert drafts.count_today(NOON) == 1
    assert not drafts.approve_and_reserve(_draft(store).draft_id, posts_per_day=1, now=NOON).ok


def test_the_day_rolls_over_in_the_household_timezone(store):
    assert config.timezone() == "America/New_York"
    late = datetime(2026, 12, 18, 23, 30, tzinfo=ZoneInfo("America/New_York"))  # 04:30 UTC 19th
    assert drafts.local_day(late) == "2026-12-18"
    drafts.approve_and_reserve(_draft(store).draft_id, posts_per_day=1, now=late)
    after = datetime(2026, 12, 19, 0, 30, tzinfo=ZoneInfo("America/New_York"))
    assert drafts.approve_and_reserve(_draft(store).draft_id, posts_per_day=1, now=after).ok


def test_two_approvals_racing_for_the_last_slot_reserve_one(store):
    ids = [_draft(store, title=f"t{n}").draft_id for n in range(2)]
    results, gate = [], threading.Barrier(2)

    def approve(draft_id):
        gate.wait()
        results.append(drafts.approve_and_reserve(draft_id, posts_per_day=1, now=NOON).ok)

    threads = [threading.Thread(target=approve, args=(i,)) for i in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == [False, True]
    assert drafts.count_today(NOON) == 1


def test_the_immediate_path_reserves_under_the_same_ceiling(store):
    first = drafts.reserve_immediate(title="t", content="c", submolt=None, user_id=store,
                                     posts_per_day=1, now=NOON)
    row = drafts.get(first)
    assert (row["status"], row["send_state"]) == ("immediate", "sending")
    assert drafts.reserve_immediate(title="t", content="c", submolt=None, user_id=store,
                                    posts_per_day=1, now=NOON) is None
    assert [r["decision"] for r in _log()] == ["posted_without_approval", "refused_ceiling"]
    assert all(r["decided_by"] == drafts.NOBODY for r in _log())


def test_an_outcome_is_recorded_once_and_only_on_a_reserved_send(store):
    draft_id = _draft(store).draft_id
    with pytest.raises(drafts.DraftError):
        drafts.record_outcome(draft_id, "sent")
    drafts.approve_and_reserve(draft_id, posts_per_day=1, now=NOON)
    drafts.record_outcome(draft_id, "sent", post_id="p1")
    with pytest.raises(drafts.DraftError):
        drafts.record_outcome(draft_id, "failed")
    assert drafts.get(draft_id)["post_id"] == "p1"


# --- scripts.moltbook --------------------------------------------------------------------------


def test_review_lists_pending_and_shows_one_in_full(store, capsys):
    draft_id = drafts.queue_draft(title="On fern spores", content="Line one.\nLine two.",
                                  submolt="general", user_id=store).draft_id
    assert command.main(["review"]) == 0
    listed = capsys.readouterr().out
    assert "1 pending draft(s)" in listed and draft_id[:8] in listed
    assert command.main(["review", draft_id[:8]]) == 0
    shown = capsys.readouterr().out
    for part in ("On fern spores", "    Line one.", "    Line two.", "submolt: general",
                 "UNTRUSTED CONTEXT", "today: 0 of 1", f"approve {draft_id[:8]}"):
        assert part in shown, part


def test_review_shows_the_source_conversation_from_the_stored_trace(store, capsys):
    draft_id = _draft(store).draft_id
    cid = db.start_conversation(store)
    db.save_message(cid, store, "user", "post something")
    trace = [{"tool": "web_fetch", "outcome": "ok"},
             {"tool": "moltbook_post", "outcome": "ok",
              "records": [{"kind": "moltbook_draft", "id": draft_id}]}]
    db.save_message(cid, store, "assistant", "It is saved as a draft.",
                    tool_trace=json.dumps(trace))
    command.main(["review", draft_id])
    shown = capsys.readouterr().out
    assert f"conversation: {cid}" in shown and "belongs to Lyle" in shown
    assert "It is saved as a draft." in shown
    assert "WARNING" in shown and "web_fetch" in shown


def test_reject_through_the_command(store, capsys):
    draft_id = _draft(store).draft_id
    assert command.main(["reject", draft_id[:8], "--reason", "no"]) == 0
    assert "Nothing was posted" in capsys.readouterr().out
    assert command.main(["reject", draft_id[:8]]) == 1


def test_the_command_refuses_a_store_below_13_and_never_migrates(isolated_data_dir, monkeypatch,
                                                                   capsys):
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 12])
    db.init_databases()
    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    assert command.main(["review"]) == 3
    assert "schema version 12" in capsys.readouterr().err
    assert migrations.current_version() == 12


# --- migration 14 (Job L): submitted_hidden, keeping every row ---------------------------------


def _store_at_13(monkeypatch):
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 13])
    db.init_databases()
    monkeypatch.setattr(migrations, "MIGRATIONS", full)
    return db.create_user("Lyle", role="admin")


def test_migration_14_keeps_every_row_and_admits_submitted_hidden(isolated_data_dir, monkeypatch):
    uid = _store_at_13(monkeypatch)
    sent_id = _draft(uid, title="first").draft_id
    drafts.approve_and_reserve(sent_id, posts_per_day=5)
    drafts.record_outcome(sent_id, "failed", error="Bad Request")
    waiting = _draft(uid, title="second").draft_id
    with db.connection() as conn:
        before = [dict(r) for r in conn.execute("SELECT * FROM moltbook_drafts ORDER BY id")]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE moltbook_drafts SET send_state = 'submitted_hidden'")
    assert migrations.run_working_migrations()[0] == "moltbook_submitted_hidden"
    with db.connection() as conn:
        after = [dict(r) for r in conn.execute("SELECT * FROM moltbook_drafts ORDER BY id")]
        indexes = {r["name"] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE tbl_name = 'moltbook_drafts'")}
    assert after == before
    assert {"idx_moltbook_drafts_day", "idx_moltbook_drafts_status",
            "moltbook_drafts_words_unchanged"} <= indexes
    drafts.approve_and_reserve(waiting, posts_per_day=5)
    drafts.record_outcome(waiting, "submitted_hidden", post_id="p2")
    assert drafts.get(waiting)["send_state"] == "submitted_hidden"
    assert drafts.count_today() == 2
    with pytest.raises(sqlite3.IntegrityError, match="words unchanged"):
        with db.transaction() as conn:
            conn.execute("UPDATE moltbook_drafts SET title = 'x' WHERE id = ?", (waiting,))


def test_the_command_refuses_a_store_at_13_until_it_is_migrated(isolated_data_dir, monkeypatch,
                                                                capsys):
    _store_at_13(monkeypatch)
    assert command.main(["review"]) == 3
    assert "schema version 13" in capsys.readouterr().err
    assert migrations.current_version() == 13, "the command never migrates"


@pytest.mark.parametrize("outcome", ["sent", "failed", "unknown", "submitted_hidden"])
def test_every_send_outcome_counts_toward_the_ceiling(store, outcome):
    draft_id = _draft(store).draft_id
    drafts.approve_and_reserve(draft_id)
    drafts.record_outcome(draft_id, outcome, post_id="p" if outcome != "failed" else None)
    assert drafts.count_today() == 1
    later = _draft(store).draft_id
    assert not drafts.approve_and_reserve(later).ok
    hidden_rows = _log("submitted_hidden")
    assert len(hidden_rows) == (1 if outcome == "submitted_hidden" else 0)
    assert [r["decision"] for r in _log("approved")] == ["approved"]


# --- migration 15 (Job M): the verification log, the stop and the reset -------------------------


def _hidden(uid, result, **k):
    draft_id = _draft(uid).draft_id
    drafts.approve_and_reserve(draft_id, posts_per_day=99)
    outcome = "sent" if result == "published" else "submitted_hidden"
    drafts.record_outcome(draft_id, outcome, post_id="p",
                          verification=drafts.Verification(result, **k))
    return draft_id


def test_migration_15_creates_an_append_only_log(store):
    assert migrations.current_version() >= 15
    _hidden(store, "wrong", status=400, detail="HTTP 400: Incorrect answer")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with db.transaction() as conn:
            conn.execute("UPDATE moltbook_verifications SET failure = 0")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with db.transaction() as conn:
            conn.execute("DELETE FROM moltbook_verifications")
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction() as conn:  # a failure flag that contradicts the result
            conn.execute("INSERT INTO moltbook_verifications (id, draft_id, result, failure, "
                         "created_at) VALUES ('x', 'd', 'published', 1, 'now')")


def test_three_failures_in_a_row_stop_answering_until_reset(store, capsys):
    for result in ("wrong", "unsolved"):
        _hidden(store, result)
        assert not drafts.verification_stopped()
    _hidden(store, "expired", status=410)
    assert drafts.consecutive_verification_failures() == 3 and drafts.verification_stopped()
    _hidden(store, "stopped")
    assert drafts.consecutive_verification_failures() == 4, "a stopped challenge still counts"
    assert command.main(["review"]) == 0
    assert "answering and sending are STOPPED" in capsys.readouterr().out
    assert command.main(["reset-verify", "--reason", "checked the account"]) == 0
    assert "4 failed challenge(s) in a row cleared" in capsys.readouterr().out
    assert drafts.consecutive_verification_failures() == 0 and not drafts.verification_stopped()
    [entry] = _log("verify_reset")
    assert json.loads(entry["detail"]) == {"cleared": 4, "reason": "checked the account"}
    from program.settings.permissions import OPERATOR_ID
    assert entry["decided_by"] == OPERATOR_ID


def test_a_success_resets_the_count(store):
    _hidden(store, "wrong")
    _hidden(store, "wrong")
    _hidden(store, "published")
    assert drafts.consecutive_verification_failures() == 0
    _hidden(store, "no_answer")
    assert drafts.consecutive_verification_failures() == 1


def test_the_hidden_audit_row_names_the_verification_result(store):
    draft_id = _hidden(store, "unsolved", detail="the readings disagreed")
    [entry] = _log("submitted_hidden")
    assert json.loads(entry["detail"]) == {"post_id": "p", "verification": "unsolved"}
    assert entry["subject_id"] == draft_id


def test_an_unknown_verification_result_is_refused_and_nothing_moves(store):
    draft_id = _draft(store).draft_id
    drafts.approve_and_reserve(draft_id)
    with pytest.raises(ValueError, match="unknown verification result"):
        drafts.record_outcome(draft_id, "submitted_hidden",
                              verification=drafts.Verification("guessed"))
    assert drafts.get(draft_id)["send_state"] == "sending"


def test_the_store_and_the_send_module_agree_on_the_verify_results():
    from program.tools import moltbook_post
    assert set(moltbook_post.VERIFY_RESULTS) <= set(drafts.VERIFY_RESULTS)
    assert set(drafts.VERIFY_RESULTS) - set(moltbook_post.VERIFY_RESULTS) == {
        "unsolved", "stopped", "no_challenge"}
