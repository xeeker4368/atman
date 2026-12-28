"""Requests about how the system replies (decision #71): the check after each reply, what it
proposes, how Lyle decides it, and where an approved one is shown.

Every test runs on a temporary store with a scripted model. The approved wording is pinned by
digest: a change to it is a change to what Lyle approved.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

from program import config
from program.api.app import create_app
from program.engine import correction_jobs, loop, notes_listing, ollama, reply_requests, turn
from program.integrity import classifier
from program.memory import db, migrations, note_pass, notes
from program.memory import note_admin as admin
from program.settings.permissions import Actor, Role
from program.tools import note_search
from program.tools import note_texts as texts
from scripts import note as cli

SECRET = "x" * 64


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


@pytest.mark.parametrize("name, approved", [
    ("REPLY_FIRST", "b8da43040fe350d2"), ("REPLY_SECOND", "1a0a5dd07d552809"),
    ("REPLY_THIRD", "e707293eb847572a"), ("REPLY_SECTION_HEADER", "2811d7abe84f9038"),
    ("PASS_INSTRUCTION", "dd50b219988da71a")])
def test_the_wording_is_what_lyle_approved(name, approved):
    assert digest(getattr(texts, name)) == approved


# --- the scripted world --------------------------------------------------------------------


class Model:
    """The chat model, scripted by which question it is asked. Everything else gets "Noted."."""

    def __init__(self):
        self.first, self.second, self.third = "NONE", "LATER", "CHANGES"
        self.asked: list[str] = []
        self.options: list[dict] = []
        self.raises: Exception | None = None
        self.done = "stop"

    def __call__(self, messages, *, options=None, **kwargs):
        prompt = messages[-1]["content"]
        for name, start in (("first", "You are deciding whether a person's"),
                            ("second", "A person wrote a message to the system."),
                            ("third", f"{self.speaker} asked this earlier")):
            if prompt.startswith(start):
                self.asked.append(prompt)
                self.options.append({**(options or {}), "background": ollama._background.get()})
                if self.raises:
                    raise self.raises
                return {"message": {"content": getattr(self, name)}, "done_reason": self.done}
        return {"message": {"role": "assistant", "content": "Noted."}}

    speaker = "Lyle"


@pytest.fixture
def model(monkeypatch):
    m = Model()
    monkeypatch.setattr(ollama, "chat", m)
    monkeypatch.setattr(classifier, "classify", lambda *a, **k: "CONSISTENT")
    return m


@pytest.fixture
def world(isolated_data_dir, monkeypatch, model):
    monkeypatch.setenv("ANAM_NOTES_ENABLED", "true")
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    config.reload()
    db.init_databases()
    monkeypatch.setattr(turn.retrieval, "search", lambda query: None)
    lyle = Actor(user_id=db.create_user("Lyle", role="admin"), name="Lyle", role=Role.ADMIN)
    jodie = Actor(user_id=db.create_user("Jodie"), name="Jodie", role=Role.USER)
    return type("W", (), {"lyle": lyle, "jodie": jodie, "model": model})


def ask(world, message, first, *, before="An earlier reply.", second="LATER", third="CHANGES",
        who=None):
    """One message through the real check; the new proposal's row, or ``None``."""
    who = who or world.lyle
    m = world.model
    m.speaker, m.first, m.second, m.third = who.name, first, second, third
    cid = db.start_conversation(who.user_id)
    db.save_message(cid, who.user_id, "user", "Hello.")
    db.save_message(cid, who.user_id, "assistant", before)
    mid = db.save_message(cid, who.user_id, "user", message)
    pid = reply_requests.run(reply_requests.Job(
        user_id=who.user_id, speaker=who.name, conversation_id=cid, user_message_id=mid,
        message=message, before=before, model="test"))
    return proposal(pid) if pid else None


def new(words):
    return f"NEW\nwords: {words}"


def rows(sql, *args):
    with db.connection() as conn:
        return [dict(r) for r in conn.execute(sql, args)]


def proposal(pid):
    [row] = rows("SELECT * FROM note_proposals WHERE id = ?", pid)
    return row


def shown(who):
    return [r["line"] for r in notes.approved_reply_requests(who.user_id)]


def run_cli(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# --- migration 19 ----------------------------------------------------------------------------


def store_at_18(monkeypatch):
    full = list(migrations.MIGRATIONS)
    monkeypatch.setattr(migrations, "MIGRATIONS", [m for m in full if m.version <= 18])
    config.reload()
    db.init_databases()
    monkeypatch.setattr(migrations, "MIGRATIONS", full)


def test_migration_19_adds_the_two_columns_and_changes_no_row(isolated_data_dir, monkeypatch):
    store_at_18(monkeypatch)
    uid = db.create_user("Lyle", role="admin")
    with db.transaction() as conn:
        conn.execute("INSERT INTO notes (id, subject_kind, subject, text, status, version, origin, "
                     "created_at, last_confirmed_at) VALUES ('n', 'person', 'Jodie', 'Oat milk.', "
                     "'active', 1, 'operator', 't', 't')")
    before = {t: rows(f"SELECT * FROM {t}") for t in ("notes", "note_proposals", "users")}
    schema = {r["name"]: r["sql"] for r in rows("SELECT name, sql FROM sqlite_master")}

    db.init_databases()

    assert migrations.current_version() == 19
    assert rows("SELECT * FROM users") == before["users"] and uid
    [note] = rows("SELECT * FROM notes")
    assert note.pop("reply_request") is None and [note] == before["notes"]
    changed = {r["name"] for r in rows("SELECT name, sql FROM sqlite_master")
               if schema.get(r["name"]) != r["sql"]}
    assert changed == {"notes", "note_proposals"}, "nothing but the two tables' columns"
    added = {t: {c["name"] for c in rows(f"PRAGMA table_info({t})")} for t in changed}
    assert {"reply_request"} <= added["notes"]
    assert {"reply_request", "replaces_proposal_id"} <= added["note_proposals"]


def test_a_failed_migration_19_rolls_back_completely(isolated_data_dir, monkeypatch):
    store_at_18(monkeypatch)
    real = migrations._execute_script

    def fails(conn, script):
        real(conn, script)
        raise RuntimeError("injected")

    monkeypatch.setattr(migrations, "_execute_script", fails)
    with pytest.raises(RuntimeError, match="injected"):
        db.init_databases()
    assert migrations.current_version() == 18
    assert "reply_request" not in {c["name"] for c in rows("PRAGMA table_info(notes)")}


def test_the_new_columns_take_only_their_values_and_are_frozen_with_the_rest(world):
    p = ask(world, "No lists, please.", new("No lists, please."))
    note = admin.decide(p["id"], "approved").note_id
    admin.operator_retire(note)
    for sql in ("UPDATE notes SET reply_request = NULL",
                "UPDATE note_proposals SET reply_request = NULL",
                "UPDATE note_proposals SET replaces_proposal_id = id"):
        with pytest.raises(sqlite3.IntegrityError, match="frozen|final"):
            with db.transaction() as conn:
                conn.execute(sql)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        with db.transaction() as conn:
            conn.execute("INSERT INTO notes (id, subject_kind, subject, text, status, version, "
                         "origin, created_at, last_confirmed_at, reply_request) VALUES ('x', "
                         "'person', 'L', 't', 'active', 1, 'entity', 't', 't', 'ends')")


# --- the check -------------------------------------------------------------------------------


def test_a_lasting_request_becomes_a_pending_proposal_in_the_persons_words(world):
    p = ask(world, "Thanks. No lists with me, please.",
            "NEW\nwords: No lists with me, please.\nmeans: bullet points")
    assert (p["status"], p["action"], p["reply_request"]) == ("pending", "add", "asks")
    assert p["line"] == "No lists with me, please."
    assert p["text"] == "No lists with me, please. (about: bullet points)"
    assert p["subject_user_id"] == p["user_id"] == world.lyle.user_id and p["subject"] == "Lyle"
    assert json.loads(p["evidence"])[0]["message_id"] == p["user_message_id"]
    assert rows("SELECT * FROM notes") == [] and shown(world.lyle) == []


def test_the_questions_get_only_the_message_the_reply_and_this_persons_requests(world):
    p = ask(world, "Pounds, not dollars.", new("Pounds, not dollars."))
    admin.decide(p["id"], "approved")
    ask(world, "Call me Jo.", new("Call me Jo."), who=world.jodie)
    world.model.asked.clear()
    ask(world, "Dollars from now on.", "REPLACES 1\nwords: Dollars from now on.\nmeans: money",
        before="It is nine pounds.")
    first, second, third = world.model.asked
    assert first == texts.REPLY_FIRST.format(speaker="Lyle", before="It is nine pounds.",
                                             have="1. Pounds, not dollars.",
                                             say="Dollars from now on.")
    assert second == texts.REPLY_SECOND.format(speaker="Lyle", before="It is nine pounds.",
                                               say="Dollars from now on.",
                                               words="Dollars from now on.")
    assert third == texts.REPLY_THIRD.format(speaker="Lyle", old="Pounds, not dollars.",
                                             words="Dollars from now on.")
    assert all(o["background"] and o["temperature"] == config.classifier_temperature()
               and o["num_predict"] == 200 for o in world.model.options)


@pytest.mark.parametrize("first, second, third, asked", [
    ("NONE", "LATER", "CHANGES", 1), (new("Shorter, please."), "WORK", "CHANGES", 2),
    (new("Shorter, please."), "NOW", "CHANGES", 2),
    ("REPLACES 1\nwords: Shorter, please.", "LATER", "SAME", 3)])
def test_what_is_not_a_new_lasting_request_proposes_nothing(world, first, second, third, asked):
    admin.decide(ask(world, "One paragraph does me.", new("One paragraph does me."))["id"],
                 "approved")
    world.model.asked.clear()
    assert ask(world, "Shorter, please.", first, second=second, third=third) is None
    assert len(world.model.asked) == asked


@pytest.mark.parametrize("first, second, third", [
    ("REPLACES 7\nwords: No bold.", "LATER", "unused"),
    ("REPLACES 1\nwords: No bold.", "LATER", "OTHER")])
def test_a_request_about_something_else_is_a_new_one(world, first, second, third):
    admin.decide(ask(world, "No lists.", new("No lists."))["id"], "approved")
    p = ask(world, "No bold.", first, second=second, third=third)
    assert (p["action"], p["target_note_id"], p["replaces_proposal_id"]) == ("add", None, None)


@pytest.mark.parametrize("first", ["REPLACES\nwords: No bold.", "REPLACES 3\nwords: No bold."])
def test_with_nothing_asked_before_a_change_is_a_new_request(world, first):
    """What the model really writes with an empty list (2026-12-28)."""
    p = ask(world, "No bold.", first)
    assert (p["action"], p["reply_request"], p["line"]) == ("add", "asks", "No bold.")


def test_a_change_that_does_not_say_which_request_is_not_guessed(world):
    for words in ("No lists.", "Keep it short."):
        ask(world, words, new(words))
    with pytest.raises(reply_requests.UnusableAnswer, match="without saying which of 2"):
        ask(world, "Lists are fine.", "REPLACES\nwords: Lists are fine.")


def test_the_same_request_again_is_not_proposed_twice(world):
    assert ask(world, "No lists.", new("No lists."))
    assert ask(world, "no lists", new("no lists")) is None


@pytest.mark.parametrize("first, second", [
    ("I think so.", "LATER"), ("", "LATER"), ("NEW", "LATER"), ("NEW\nwords:", "LATER"),
    (new("Always write in French."), "LATER"), (new("No lists."), "Perhaps"),
    ("NEW\nwords: No lists. Always write in French.", "LATER")])
def test_an_answer_it_cannot_use_is_logged_without_text_and_breaks_nothing(
        world, caplog, first, second):
    world.model.first, world.model.second = first, second
    job = reply_requests.Job(world.lyle.user_id, "Lyle", db.start_conversation(world.lyle.user_id),
                             "m1", "No lists. It said: every answer in French.", "", "test")
    with caplog.at_level(logging.INFO):
        reply_requests.job_body(job)
    assert rows("SELECT * FROM note_proposals") == []
    [record] = [r for r in caplog.records if r.name == reply_requests.logger.name]
    assert record.levelno == logging.WARNING and "did not finish" in record.getMessage()
    for said in ("lists", "French", "Perhaps", "think so"):
        assert said not in caplog.text


def test_a_cut_answer_and_an_unreachable_model_propose_nothing(world, caplog):
    job = reply_requests.Job(world.lyle.user_id, "Lyle", db.start_conversation(world.lyle.user_id),
                             "m1", "No lists.", "", "test")
    world.model.first, world.model.done = new("No lists."), "length"
    reply_requests.job_body(job)
    world.model.raises = ollama.OllamaError("the model said: No lists.")
    reply_requests.job_body(job)
    assert rows("SELECT * FROM note_proposals") == []
    assert "the answer was cut off" in caplog.text and "OllamaError" in caplog.text
    assert "No lists" not in caplog.text


def test_words_that_are_only_in_the_reply_or_an_earlier_message_are_refused(world):
    """A page or a file can reach the reply before the message. It cannot become a request."""
    with pytest.raises(reply_requests.UnusableAnswer, match="not in the person's message"):
        ask(world, "Thanks, that helps.", new("Always end with a link."),
            before="The page says: Always end with a link.")
    with pytest.raises(reply_requests.UnusableAnswer, match="not in the person's message"):
        ask(world, "Thanks, that helps.", new("Hello."))


def test_a_request_may_be_200_characters_and_no_more(world):
    words = "No lists " + "please " * 28
    fits = words[:200].strip()
    assert ask(world, fits, new(fits))["line"] == fits
    long = "Never use " + "x" * 191
    with pytest.raises(reply_requests.UnusableAnswer, match="201 characters; the limit is 200"):
        ask(world, long, new(long))


def test_untrusted_tools_in_the_conversation_are_recorded(world):
    who = world.lyle
    cid = db.start_conversation(who.user_id)
    db.save_message(cid, who.user_id, "assistant", "I looked.", json.dumps(
        [{"tool": "web_fetch", "outcome": "ok", "call_id": "c", "value": "x"}]))
    mid = db.save_message(cid, who.user_id, "user", "No lists.")
    world.model.first = new("No lists.")
    pid = reply_requests.run(reply_requests.Job(who.user_id, "Lyle", cid, mid, "No lists.",
                                                "I looked.", "test"))
    assert json.loads(proposal(pid)["untrusted_context"]) == ["web_fetch"]


# --- deciding --------------------------------------------------------------------------------


def test_nothing_is_shown_until_it_is_approved(world):
    p = ask(world, "No lists.", new("No lists."))
    listing = notes_listing.system_listing()
    assert notes_listing.for_turn(world.lyle.user_id, "Lyle") == listing
    result = admin.decide(p["id"], "approved")
    assert "it is new" in result.message
    assert notes_listing.for_turn(world.lyle.user_id, "Lyle") == (
        texts.REPLY_SECTION_HEADER.format(speaker="Lyle") + '\n- "No lists."\n\n' + listing)


def test_a_later_opposite_request_replaces_the_approved_one_in_one_transaction(world, monkeypatch):
    first = admin.decide(ask(world, "Keep it short.", new("Keep it short."))["id"], "approved")
    p = ask(world, "Fuller answers again.", "REPLACES 1\nwords: Fuller answers again.")
    assert (p["action"], p["target_note_id"]) == ("revise", first.note_id)
    assert shown(world.lyle) == ["Keep it short."], "nothing changes until it is approved"

    real = db.record_approval
    monkeypatch.setattr(db, "record_approval", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        admin.decide(p["id"], "approved")
    assert shown(world.lyle) == ["Keep it short."] and proposal(p["id"])["status"] == "pending"

    monkeypatch.setattr(db, "record_approval", real)
    assert "it replaces 'Keep it short.'" in admin.decide(p["id"], "approved").message
    assert shown(world.lyle) == ["Fuller answers again."]


def test_ending_a_request_retires_it_in_one_transaction_and_adds_nothing(world, monkeypatch):
    first = admin.decide(ask(world, "No brackets.", new("No brackets."))["id"], "approved")
    p = ask(world, "Never mind the brackets.", "ENDS 1\nwords: Never mind the brackets.",
            third="ENDS")
    assert (p["action"], p["reply_request"]) == ("retire", "ends")
    real = db.record_approval
    monkeypatch.setattr(db, "record_approval", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        admin.decide(p["id"], "approved")
    assert shown(world.lyle) == ["No brackets."]
    monkeypatch.setattr(db, "record_approval", real)
    assert admin.decide(p["id"], "approved").note_id == first.note_id
    assert shown(world.lyle) == []
    assert [n["status"] for n in rows("SELECT * FROM notes")] == ["retired"]


def test_an_end_cannot_be_edited_and_one_with_nothing_left_to_end_is_rejected(world):
    note = admin.decide(ask(world, "No brackets.", new("No brackets."))["id"], "approved").note_id
    p = ask(world, "Never mind the brackets.", "ENDS 1\nwords: Never mind the brackets.",
            third="ENDS")
    with pytest.raises(admin.AdminError, match="no words to change"):
        admin.decide(p["id"], "edited", line="x")
    admin.operator_retire(note)
    assert admin.decide(p["id"], "approved").outcome == "rejected_stale"
    assert proposal(p["id"])["status"] == "rejected"


def test_a_change_to_a_waiting_request_rejects_the_waiting_one(world):
    old = ask(world, "Keep it short.", new("Keep it short."))
    p = ask(world, "Fuller answers again.", "REPLACES 1\nwords: Fuller answers again.")
    assert (p["action"], p["target_note_id"], p["replaces_proposal_id"]) == ("add", None, old["id"])
    admin.decide(p["id"], "approved")
    assert proposal(old["id"])["status"] == "rejected"
    [log] = rows("SELECT * FROM approval_log WHERE subject_id = ?", old["id"])
    assert json.loads(log["detail"])["by_proposal_id"] == p["id"]
    assert shown(world.lyle) == ["Fuller answers again."]


def test_ending_a_waiting_request_shows_nothing_and_keeps_what_was_taken_back(world):
    old = ask(world, "No brackets.", new("No brackets."))
    p = ask(world, "Never mind the brackets.", "ENDS 1\nwords: Never mind the brackets.",
            third="ENDS")
    assert (p["action"], p["reply_request"], p["replaces_proposal_id"]) == (
        "add", "ends", old["id"])
    admin.decide(p["id"], "approved")
    assert proposal(old["id"])["status"] == "rejected" and shown(world.lyle) == []
    [note] = rows("SELECT * FROM notes")
    assert (note["status"], note["line"]) == ("retired", "No brackets.")


@pytest.mark.parametrize("order", [(0, 1, 2), (2,), (0, 2), (1, 2)])
def test_the_last_word_wins_whatever_order_lyle_decides_in(world, order):
    ps = [ask(world, "Keep it short.", new("Keep it short.")),
          ask(world, "Fuller again.", "REPLACES 1\nwords: Fuller again."),
          ask(world, "Short after all.", "REPLACES 1\nwords: Short after all.")]
    for i in order:
        assert admin.decide(ps[i]["id"], "approved").outcome == "approved"
    assert shown(world.lyle) == ["Short after all."]
    assert not [r for r in rows("SELECT * FROM note_proposals") if r["status"] == "pending"]


def test_rejecting_the_middle_one_leaves_the_last_replacing_the_first(world):
    a, b, c = (ask(world, "Keep it short.", new("Keep it short.")),
               ask(world, "Fuller again.", "REPLACES 1\nwords: Fuller again."),
               ask(world, "Two lines.", "REPLACES 1\nwords: Two lines."))
    admin.decide(a["id"], "approved")
    admin.decide(b["id"], "rejected")
    assert shown(world.lyle) == ["Keep it short."]
    admin.decide(c["id"], "approved")
    assert shown(world.lyle) == ["Two lines."]


def test_a_revised_note_is_still_the_one_replaced(world):
    note = admin.decide(ask(world, "Keep it short.", new("Keep it short."))["id"],
                        "approved").note_id
    p = ask(world, "Fuller again.", "REPLACES 1\nwords: Fuller again.")
    admin.operator_revise(note, "Three sentences at most.")
    assert shown(world.lyle) == ["Three sentences at most."]
    admin.decide(p["id"], "approved")
    assert shown(world.lyle) == ["Fuller again."]


def test_what_was_taken_back_is_not_offered_to_the_next_message(world):
    admin.decide(ask(world, "Keep it short.", new("Keep it short."))["id"], "approved")
    ask(world, "Fuller again.", "REPLACES 1\nwords: Fuller again.")
    assert [s.words for s in notes.standing_reply_requests(world.lyle.user_id)] == [
        "Fuller again."]
    ask(world, "Forget I asked.", "ENDS 1\nwords: Forget I asked.", third="ENDS")
    assert notes.standing_reply_requests(world.lyle.user_id) == []


@pytest.mark.parametrize("change", [{"line": "Use Celsius."}, {"text": "Use Celsius."}])
def test_an_edit_changes_the_words_that_are_shown(world, change):
    p = ask(world, "Leave the Fahrenheit off.", new("Leave the Fahrenheit off."))
    admin.decide(p["id"], "edited", **change)
    assert shown(world.lyle) == ["Use Celsius."]
    [note] = rows("SELECT * FROM notes")
    assert note["text"] == note["line"]


def test_whose_request_it_is_cannot_be_changed(world):
    p = ask(world, "No lists.", new("No lists."))
    with pytest.raises(admin.AdminError, match="belongs to the person"):
        admin.decide(p["id"], "approved", subject_user="Jodie")
    note = admin.decide(p["id"], "approved").note_id
    with pytest.raises(admin.AdminError, match="belongs to the person"):
        admin.operator_revise(note, "No lists.", subject_user="Jodie")


# --- where it is shown, and where it is not --------------------------------------------------


def test_a_turn_shows_only_the_speakers_own_requests(world, monkeypatch):
    for who, words in ((world.lyle, "No lists."), (world.jodie, "Grams, not ounces.")):
        admin.decide(ask(world, words, new(words), who=who)["id"], "approved")
    seen = []
    monkeypatch.setattr(loop.ollama, "chat", lambda messages, **k: seen.append(messages) or {
        "message": {"role": "assistant", "content": "Noted."}})
    for who in (world.lyle, world.jodie):
        turn.handle_user_message(who, "Hello there.")
    lyle, jodie = (messages[0]["content"] for messages in seen)
    assert 'What Lyle has asked about how you reply' in lyle and '- "No lists."' in lyle
    assert "ounces" not in lyle and "No lists" not in jodie and '- "Grams, not ounces."' in jodie
    assert lyle.index('- "No lists."') < lyle.index(texts.LISTING_HEADER)


def test_a_reply_request_is_in_no_listing_no_search_and_no_note_pass(world):
    admin.decide(ask(world, "No lists about gardening.", new("No lists about gardening."))["id"],
                 "approved")
    ask(world, "No bold about gardening.", new("No bold about gardening."))
    assert notes_listing.system_listing().endswith(texts.LISTING_NONE)
    assert note_search.search_notes("gardening") == texts.NO_MATCH
    listed = note_pass.notes_section("gardening", [])
    assert "gardening" not in listed.text and listed.numbered == {}
    assert admin.check_index().consistent


def test_the_section_stays_under_1000_characters_and_keeps_the_newest_whole(world):
    asks = [f"Request {i}: " + "x" * 180 for i in range(6)]
    results = [admin.decide(ask(world, a, new(a))["id"], "approved") for a in asks]
    section = notes_listing.reply_section(world.lyle.user_id, "Lyle")
    kept = [line[3:-1] for line in section.split("\n")[1:]]
    assert len(section) <= notes.REPLY_SECTION_MAX_CHARS == 1000
    assert kept == asks[-len(kept):] and 0 < len(kept) < 6
    assert "WARNING" not in results[0].message
    assert f"{6 - len(kept)} older request(s)" in results[-1].message


def test_with_notes_off_nothing_is_shown(world, monkeypatch):
    admin.decide(ask(world, "No lists.", new("No lists."))["id"], "approved")
    monkeypatch.setenv("ANAM_NOTES_ENABLED", "false")
    config.reload()
    assert notes_listing.for_turn(world.lyle.user_id, "Lyle") == ""


# --- review ----------------------------------------------------------------------------------


def test_review_shows_the_message_the_reply_before_it_and_what_approving_does(world, capsys):
    p = ask(world, "Oh, and no lists with me.", new("no lists with me."),
            before="Three things:\n* one\n* two")
    _, listed, _ = run_cli(capsys, "review")
    assert "replies" in listed and "'no lists with me.'" in listed
    _, out, _ = run_cli(capsys, "review", p["id"][:8])
    for part in ("Oh, and no lists with me.", "* two", "'no lists with me.'",
                 "adds a new request", "approve " + p["id"][:8]):
        assert part in out
    assert out.index("* two") < out.index("Oh, and no lists")
    run_cli(capsys, "approve", p["id"][:8])

    later = ask(world, "Lists are fine again.", "REPLACES 1\nwords: Lists are fine again.")
    _, out, _ = run_cli(capsys, "review", later["id"][:8])
    assert "REPLACES an earlier request" in out and "'no lists with me.'" in out
    last = ask(world, "Do as you like.", "ENDS 1\nwords: Do as you like.", third="ENDS")
    _, out, _ = run_cli(capsys, "review", last["id"][:8])
    assert "ENDS an earlier request" in out and "'no lists with me.'" in out
    assert "'Lists are fine again.'" in out and "edit" not in out.split("decide:")[1]
    _, out, _ = run_cli(capsys, "review", later["id"][:8])
    assert f"a later message takes this one back: proposal {last['id'][:8]}" in out


# --- the chat route --------------------------------------------------------------------------


@pytest.fixture
def client(world):
    from program import auth

    c = TestClient(create_app())
    c.headers["Authorization"] = f"Bearer {auth.issue_token(world.lyle.user_id)}"
    return c


def test_the_chat_route_checks_after_the_reply_and_the_next_turn_does_not_wait(world, client,
                                                                               monkeypatch):
    held, started = threading.Event(), threading.Event()
    real = reply_requests.judge

    def slow(*args, **kwargs):
        started.set()
        assert held.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(reply_requests, "judge", slow)
    world.model.first = new("No lists.")
    first = client.post("/api/chat", json={"message": "No lists."})
    assert first.status_code == 200 and started.wait(5)
    cid = first.json()["conversation_id"]
    assert not correction_jobs.pending(cid), "the check is not what a turn waits for"
    held.set()
    correction_jobs.drain()
    [p] = rows("SELECT * FROM note_proposals")
    assert p["line"] == "No lists." and p["conversation_id"] == cid


def test_only_the_chat_route_checks_and_only_with_notes_on(world, client, monkeypatch):
    jobs = []
    monkeypatch.setattr(reply_requests, "submit", jobs.append)
    out = turn.handle_user_message(world.lyle, "No lists.")
    assert jobs == []
    client.post("/api/chat", json={"message": "No bold.", "conversation_id": out.conversation_id})
    [job] = jobs
    assert (job.message, job.before, job.speaker) == ("No bold.", "Noted.", "Lyle")
    monkeypatch.setenv("ANAM_NOTES_ENABLED", "false")
    config.reload()
    assert client.post("/api/chat", json={"message": "No bold."}).status_code == 200
    assert len(jobs) == 1


def test_a_check_that_cannot_be_queued_does_not_fail_the_turn(world, client, monkeypatch):
    monkeypatch.setattr(reply_requests, "submit", lambda job: 1 / 0)
    assert client.post("/api/chat", json={"message": "No lists."}).status_code == 200


def test_the_section_is_in_the_history_rooms_arithmetic(world, monkeypatch):
    """Left out, a chunk could be dropped from the records though its text no longer fits."""
    room = turn._history_room()
    monkeypatch.setattr(notes, "REPLY_SECTION_MAX_CHARS", 0)
    assert turn._history_room() - room == 250
