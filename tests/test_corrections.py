"""The correction/supersession classifier. Design: `docs/CORRECTION_DESIGN.md`.

The classifier is scripted throughout — this file checks the mechanism, not its
accuracy. **Accuracy is task 3.4's frozen case set**, which does not exist yet,
and nothing here should be read as establishing that the detection is good
enough to trust. The same split the fabrication gate keeps between
`test_gate.py` and `test_gate_eval.py`.
"""

from __future__ import annotations

import sqlite3

import pytest

from program.engine import ollama
from program.integrity import corrections
from program.memory import chunking, db
from program.settings.permissions import Actor, Role


@pytest.fixture
def store(isolated_data_dir):
    db.init_databases()
    lyle = db.create_user("Lyle", role="admin")
    jodie = db.create_user("Jodie", role="user")
    return {
        "lyle": Actor(user_id=lyle, name="Lyle", role=Role.ADMIN),
        "jodie": Actor(user_id=jodie, name="Jodie", role=Role.USER),
    }


def script(monkeypatch, reply):
    monkeypatch.setattr(corrections.classifier, "classify", lambda *a, **k: reply)


def candidate(message_id="m1", role="user", content="It was Tuesday.", ts="2026-09-18T10:00:00"):
    return corrections.Candidate(
        message_id=message_id, role=role, content=content, timestamp=ts)


# --- the grammar -------------------------------------------------------------


def test_none_means_no_link():
    assert corrections._parse("NONE") == (None, "", "")


def test_a_correction_carries_its_number_rationale_and_state():
    number, rationale, state = corrections._parse(
        "CORRECTS 2 REPLACED\n- Wednesday, not Tuesday | replaces the day rather than adding one")

    assert number == 2
    assert "Wednesday" in rationale
    assert state == "replaced"


@pytest.mark.parametrize("word, expected", [
    ("REPLACED", "replaced"),
    ("CONTRADICTED", "contradicted"),
    ("replaced", "replaced"),
    ("Contradicted", "contradicted"),
])
def test_both_states_parse_and_case_does_not_matter(word, expected):
    """CO8/migration 6. `contradicted` means the message said the earlier claim was
    wrong without giving the correct value, which task 3.5 renders differently."""
    assert corrections._parse(f"CORRECTS 1 {word}\n- a | b") == (1, "a | b", expected)


@pytest.mark.parametrize("reply", [
    "CORRECTS 1\n- a | b",
    "CORRECTS 1 MAYBE\n- a | b",
    "CORRECTS 1 WRONG\n- a | b",
])
def test_a_candidate_without_a_state_is_unusable_not_defaulted(reply):
    """R4. Picking a state on the model's behalf would manufacture whichever
    annotation is cheaper to render, and would make "the classifier did not say"
    indistinguishable from "the classifier said contradicted" — the same
    None-versus-sentinel mistake `Actor.operator()` and the unset retrieval floors
    exist to avoid.

    **The cost is real and is the point of the test:** a correction the classifier
    did identify becomes a miss. That is the safe direction (no wrong link, no
    wrong annotation) and it is a deliberate trade, not an oversight.
    """
    with pytest.raises(corrections.UnusableReplyError, match="replaced or only contradicted"):
        corrections._parse(reply)


def test_the_state_reaches_the_correction_and_the_row(monkeypatch):
    script(monkeypatch, "CORRECTS 1 CONTRADICTED\n- not Tuesday | says the claim is wrong")

    result = corrections.classify("The dentist isn't Tuesday.", "new", [candidate()], "user")

    assert result is not None and result.replacement == "contradicted"


@pytest.mark.parametrize("reply", ["", "   ", "maybe?", "I think so", "42"])
def test_an_unusable_reply_raises(reply):
    """The shared framework's principle, pointed the other way: a model that
    answered neither form has not said "no correction"."""
    with pytest.raises(corrections.UnusableReplyError):
        corrections._parse(reply)


def test_a_reply_naming_several_candidates_writes_nothing(monkeypatch):
    """CO5. A reply that did not obey the grammar is not trustworthy enough to
    write, and guessing which candidate was meant is how a wrong link happens."""
    script(monkeypatch, "CORRECTS 1\n- a | b\nCORRECTS 3\n- c | d")

    assert corrections.classify("x", "new", [candidate(), candidate("m2")], "user") is None


@pytest.mark.parametrize("reply", [
    "CORRECTS 1, 2\n- a | b",
    "CORRECTS 1 and 2\n- a | b",
    "CORRECTS 2,1\n- a | b",
])
def test_several_candidates_on_one_line_also_write_nothing(monkeypatch, reply):
    """The form the model actually uses, and the one the first parser missed.

    `CORRECTS 1, 2` is one line and one `CORRECTS` token, so counting matches saw
    a single confident verdict and linked candidate 1. Measured through the frozen
    harness at 20/20 false links on `G2-ambiguous-two-claims` before this was
    fixed — CO5 was enforced against a reply shape the model does not produce.
    """
    script(monkeypatch, reply)

    assert corrections.classify("x", "new", [candidate(), candidate("m2")], "user") is None


def test_a_rationale_on_the_same_line_does_not_look_like_a_second_candidate(monkeypatch):
    """The opposite failure the widened pattern could cause: sweeping digits out
    of trailing prose would turn a valid single verdict into no link."""
    script(monkeypatch, "CORRECTS 1 REPLACED - the time 3 became 4")

    result = corrections.classify("x", "new", [candidate(), candidate("m2")], "user")

    assert result is not None and result.superseded_message_id == "m1"


@pytest.mark.parametrize("number", ["0", "7", "99"])
def test_a_number_outside_the_list_writes_nothing(monkeypatch, number):
    script(monkeypatch, f"CORRECTS {number} REPLACED\n- a | b")

    assert corrections.classify("x", "new", [candidate()], "user") is None


# --- never linked by default -------------------------------------------------


def test_no_candidates_means_no_call(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("the classifier ran with nothing to correct")

    monkeypatch.setattr(corrections.classifier, "classify", must_not_run)

    assert corrections.classify("x", "new", [], "user") is None


def test_a_none_verdict_produces_no_correction(monkeypatch):
    script(monkeypatch, "NONE")

    assert corrections.classify("x", "new", [candidate()], "user") is None


def test_a_correction_names_both_sides(monkeypatch):
    script(monkeypatch, "CORRECTS 1 REPLACED\n- Wednesday | replaces the day")

    result = corrections.classify("Actually it was Wednesday.", "new", [candidate()], "user")

    assert result.superseding_message_id == "new"
    assert result.superseded_message_id == "m1"
    assert result.confidence is None, "no calibrated number exists to write (C7)"


# --- who may correct whom, by construction -----------------------------------


def test_the_entity_is_never_offered_a_persons_statement(monkeypatch):
    """CO4. An automated classifier's inference must not override a human's
    explicit self-report about their own words."""
    seen = {}

    def capture(prompt, *a, **k):
        seen["prompt"] = prompt
        return "NONE"

    monkeypatch.setattr(corrections.classifier, "classify", capture)

    result = corrections.classify(
        "I said Tuesday earlier.", "new",
        [candidate(role="user", content="It was Tuesday.")],
        "assistant", "the system",
    )

    assert result is None, "a user statement was offered to the entity"
    assert "prompt" not in seen, "the call was made with nothing eligible"


def test_a_person_is_never_offered_the_entitys_claim(monkeypatch):
    script(monkeypatch, "CORRECTS 1 REPLACED\n- a | b")

    assert corrections.classify(
        "Actually it was Wednesday.", "new",
        [candidate(role="assistant", content="The meeting was Tuesday.")],
        "user", "Lyle",
    ) is None


def test_the_other_household_member_is_never_a_candidate(store):
    """Decision #21/Q16, enforced where the candidates are built rather than in
    the prompt: a cross-user target is never offered, so it cannot be picked."""
    lyle_conversation = db.start_conversation(store["lyle"].user_id)
    db.save_message(lyle_conversation, store["lyle"].user_id, "user", "Espresso at 9.")
    jodie_conversation = db.start_conversation(store["jodie"].user_id)
    db.save_message(jodie_conversation, store["jodie"].user_id, "user", "Pour-over at 10.")

    pool = corrections.candidates(
        store["jodie"].user_id, jodie_conversation, [], user_name="Jodie")

    assert {c.content for c in pool} == {"Pour-over at 10."}


def test_candidates_are_ordered_through_production_order(store, monkeypatch):
    """`candidates()` orders through `corrections.production_order`, the same
    function the eval harness uses (`correction_eval.Case.pool`), so the two cannot
    drift. They did once: the harness showed candidates oldest first, and CO10.2's
    false link depends on position (B11)."""
    conversation = db.start_conversation(store["lyle"].user_id)
    for text in ("The code is 4471.", "The boiler sits at 1.4 bar."):
        db.save_message(conversation, store["lyle"].user_id, "user", text)

    calls = []
    real = corrections.production_order
    monkeypatch.setattr(corrections, "production_order",
                        lambda items: calls.append(1) or real(items))
    pool = corrections.candidates(store["lyle"].user_id, conversation, [], user_name="Lyle")

    assert calls, "corrections.candidates() must order through production_order"
    assert [c.content for c in pool] == ["The boiler sits at 1.4 bar.", "The code is 4471."]


# --- candidate assembly ------------------------------------------------------


def test_the_open_trailing_group_is_a_candidate_source(store):
    """The case that matters most and that retrieval cannot serve: chunking never
    indexes the trailing group, so without this a correction of something said a
    minute ago is invisible."""
    conversation = db.start_conversation(store["lyle"].user_id)
    first = db.save_message(conversation, store["lyle"].user_id, "user", "It was Tuesday.")
    db.save_message(conversation, store["lyle"].user_id, "assistant", "Noted.")

    pool = corrections.candidates(
        store["lyle"].user_id, conversation, [], user_name="Lyle")

    assert first in {c.message_id for c in pool}


def test_the_turns_own_messages_are_excluded(store):
    """A message cannot correct itself, and the self-link CHECK would refuse it
    anyway — but offering it as a candidate would waste a call and invite the
    classifier to pick it."""
    conversation = db.start_conversation(store["lyle"].user_id)
    earlier = db.save_message(conversation, store["lyle"].user_id, "user", "It was Tuesday.")
    current = db.save_message(
        conversation, store["lyle"].user_id, "user", "Actually Wednesday.")

    pool = corrections.candidates(
        store["lyle"].user_id, conversation, [], exclude_message_ids=(current,),
        user_name="Lyle")

    ids = {c.message_id for c in pool}
    assert earlier in ids and current not in ids


def test_the_candidate_list_is_bounded(store):
    conversation = db.start_conversation(store["lyle"].user_id)
    for i in range(corrections.MAX_CANDIDATES + 6):
        db.save_message(conversation, store["lyle"].user_id, "user", f"claim {i}")

    pool = corrections.candidates(
        store["lyle"].user_id, conversation, [], user_name="Lyle")

    assert len(pool) <= corrections.MAX_CANDIDATES


def test_recent_means_chunkings_own_boundary(store):
    """CO3: tied to the existing trailing-group boundary rather than a new
    constant, so one definition governs what "not yet sealed" means."""
    conversation = db.start_conversation(store["lyle"].user_id)
    for i in range(4):
        db.save_message(conversation, store["lyle"].user_id, "user", f"q{i}")
        db.save_message(conversation, store["lyle"].user_id, "assistant", f"a{i}")

    messages = db.get_conversation_messages(conversation)
    expected = {row["id"] for row in chunking.open_group_messages(messages, "Lyle")}
    pool = corrections.candidates(
        store["lyle"].user_id, conversation, [], user_name="Lyle")

    assert {c.message_id for c in pool} <= expected | set()


# --- the record --------------------------------------------------------------


def test_a_link_is_written_and_edits_nothing(store):
    conversation = db.start_conversation(store["lyle"].user_id)
    old = db.save_message(conversation, store["lyle"].user_id, "user", "It was Tuesday.")
    new = db.save_message(conversation, store["lyle"].user_id, "user", "Actually Wednesday.")

    link_id = corrections.record(corrections.Correction(new, old, "the day changed", "replaced"))

    assert link_id
    [link] = db.get_supersedes_links(old)
    assert link["superseding_message_id"] == new
    assert link["superseded_message_id"] == old
    assert link["confidence"] is None
    messages = {row["id"]: row["content"] for row in db.get_conversation_messages(conversation)}
    assert messages[old] == "It was Tuesday.", "raw experience was edited"


def test_the_schema_refuses_a_cycle_and_the_module_survives_it(store):
    """The guard lives in the schema because the writer is not always this
    module. A refusal is expected behaviour, not an error to crash on."""
    conversation = db.start_conversation(store["lyle"].user_id)
    a = db.save_message(conversation, store["lyle"].user_id, "user", "a")
    b = db.save_message(conversation, store["lyle"].user_id, "user", "b")

    assert corrections.record(corrections.Correction(b, a, "first", "replaced")) is not None
    loop = corrections.Correction(a, b, "would close a loop", "replaced")
    assert corrections.record(loop) is None
    assert len(db.get_supersedes_links()) == 1


def test_a_duplicate_link_is_refused_once_not_raised(store):
    conversation = db.start_conversation(store["lyle"].user_id)
    a = db.save_message(conversation, store["lyle"].user_id, "user", "a")
    b = db.save_message(conversation, store["lyle"].user_id, "user", "b")

    corrections.record(corrections.Correction(b, a, "first", "replaced"))

    assert corrections.record(corrections.Correction(b, a, "again", "replaced")) is None
    assert len(db.get_supersedes_links()) == 1


def test_a_message_cannot_supersede_itself(store):
    conversation = db.start_conversation(store["lyle"].user_id)
    only = db.save_message(conversation, store["lyle"].user_id, "user", "a")

    self_link = corrections.Correction(only, only, "nonsense", "contradicted")
    assert corrections.record(self_link) is None


# --- the link table's granularity -------------------------------------------


def test_the_link_table_is_message_granular(store):
    db.init_databases()
    with db.connection() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(supersedes)")}

    assert {"superseding_message_id", "superseded_message_id"} <= columns
    assert "superseding_chunk_id" not in columns


def test_working_sql_still_holds_the_version_one_definition():
    """Migration 5 brings the live schema forward; `working.sql` stays version 1,
    so a fresh store and an existing one reach the same shape by the same path."""
    text = (db.SCHEMA_DIR / "working.sql").read_text(encoding="utf-8")

    assert "superseding_chunk_id" in text
    assert "superseding_message_id" not in text


def test_a_chunks_messages_resolve_by_timestamp_window(store, monkeypatch):
    """The mapping 3.5 will need, and the reason message granularity costs
    something: there is no ordinal, so the range is resolved by timestamp."""
    from program.memory import chunking as chunking_module

    # Chunking embeds each chunk; a deterministic fake keeps this off the real Ollama.
    monkeypatch.setattr(chunking_module.ollama, "embed", _embed)
    conversation = db.start_conversation(store["lyle"].user_id)
    ids = [
        db.save_message(conversation, store["lyle"].user_id, role, text)
        for role, text in (("user", "It was Tuesday."), ("assistant", "Noted."),
                           ("user", "And the venue?"), ("assistant", "The hall."))
    ]
    db.end_conversation(conversation)
    chunking_module.finalise_conversation(conversation)

    with db.connection() as conn:
        chunk_ids = [row["id"] for row in conn.execute(
            "SELECT id FROM chunks WHERE conversation_id = ?", (conversation,))]
    assert chunk_ids, "the conversation produced no chunk to resolve"

    resolved = {row["id"] for cid in chunk_ids for row in db.get_messages_in_chunk(cid)}
    assert set(ids) <= resolved


def test_a_link_survives_the_chunk_it_predates(store, monkeypatch):
    """The timing gap C3 dissolves: the correction is written against messages,
    so it does not wait for a chunk and does not break when one arrives."""
    from program.memory import chunking as chunking_module

    monkeypatch.setattr(chunking_module.ollama, "embed", _embed)
    conversation = db.start_conversation(store["lyle"].user_id)
    old = db.save_message(conversation, store["lyle"].user_id, "user", "It was Tuesday.")
    db.save_message(conversation, store["lyle"].user_id, "assistant", "Noted.")
    new = db.save_message(conversation, store["lyle"].user_id, "user", "Actually Wednesday.")
    db.save_message(conversation, store["lyle"].user_id, "assistant", "Corrected.")

    corrections.record(corrections.Correction(new, old, "the day changed", "replaced"))
    db.end_conversation(conversation)
    chunking_module.finalise_conversation(conversation)

    [link] = db.get_supersedes_links(old)
    assert link["superseded_message_id"] == old


# --- no actor reaches the classifier ----------------------------------------


def test_nothing_in_the_call_path_takes_an_actor():
    """F13 holds: candidate *assembly* queries the database with a user id, the
    same way the gate assembles its trace, but neither the classifier nor the
    framework is handed an actor."""
    import inspect

    for fn in (corrections.classify, corrections._parse, corrections.record):
        params = set(inspect.signature(fn).parameters)
        assert not params & {"actor", "role", "user", "user_id"}


def test_a_failed_classifier_does_not_take_the_turn_down(store, monkeypatch):
    """A missed link leaves the record accurate; a failed turn loses an answer
    that was already generated."""
    from program.engine import loop, turn

    monkeypatch.setattr(turn, "_retrieve", lambda query: None)
    monkeypatch.setattr(
        loop.ollama, "chat",
        lambda messages, **kw: {"message": {"role": "assistant", "content": "Grind finer."}},
    )
    def route(prompt, *a, **k):
        if "EARLIER STATEMENTS" in prompt:
            raise ollama.OllamaUnreachable("down")
        return "CONSISTENT"

    monkeypatch.setattr(corrections.classifier, "classify", route)

    outcome = turn.handle_user_message(store["lyle"], "sour espresso?")

    assert outcome.content == "Grind finer."
    assert db.get_supersedes_links() == []


def test_a_real_turn_records_a_correction(store, monkeypatch):
    """End to end through `turn.py`: the wiring, not the judgment."""
    from program.engine import loop, turn

    monkeypatch.setattr(turn, "_retrieve", lambda query: None)
    monkeypatch.setattr(
        loop.ollama, "chat",
        lambda messages, **kw: {"message": {"role": "assistant", "content": "Understood."}},
    )
    # `corrections.classifier` and `gate.classifier` are the SAME module object,
    # so patching the attribute cannot script them separately. Route on the
    # prompt instead — which is also what a real turn does: one classifier,
    # two prompts.
    def route(prompt, *a, **k):
        return ("CORRECTS 1 REPLACED\n- Wednesday | replaces the day"
                if "EARLIER STATEMENTS" in prompt else "CONSISTENT")

    monkeypatch.setattr(corrections.classifier, "classify", route)

    first = turn.handle_user_message(store["lyle"], "The meeting is Tuesday.")
    # The same conversation, deliberately: a fresh one has nothing to correct,
    # which is the designed behaviour and not what this test is about.
    turn.handle_user_message(
        store["lyle"], "Actually the meeting is Wednesday.",
        conversation_id=first.conversation_id)

    links = db.get_supersedes_links()
    assert len(links) >= 1
    assert all(link["classifier_model"] for link in links), "the judging model is recorded"
    with db.connection() as conn:
        row = conn.execute(
            "SELECT content FROM messages WHERE id = ?",
            (links[0]["superseded_message_id"],)).fetchone()
    assert row is not None, "the link points at a real message"


def test_integrity_error_is_caught_not_leaked(store, monkeypatch):
    def boom(*args, **kwargs):
        raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")

    monkeypatch.setattr(db, "create_supersedes_link", boom)
    # Real messages: since stage 3, `record()` reads both ends before writing, so
    # made-up ids would be refused by the scope check before reaching this path.
    conversation = db.start_conversation(store["lyle"].user_id)
    old = db.save_message(conversation, store["lyle"].user_id, "user", "It was Tuesday.")
    new = db.save_message(conversation, store["lyle"].user_id, "user", "It was Wednesday.")

    assert corrections.record(corrections.Correction(new, old, "x", "replaced")) is None


# --- the candidate pool (merged-queue items 6, 22b, C3; plan B2) -------------


def _embed(text, **kwargs):
    import hashlib

    digest = hashlib.sha256(text.encode()).digest()
    return [(digest[i % len(digest)] / 255.0) for i in range(768)]


def _turn(conversation, user_id, n):
    u = db.save_message(conversation, user_id, "user", f"claim {n}: it was Tuesday {n}.")
    a = db.save_message(conversation, user_id, "assistant", f"noted {n}.")
    return u, a


def test_the_turn_that_opens_a_new_group_still_has_the_conversation_as_candidates(store):
    """Item 6. The turn's own messages are saved before candidates are gathered, so
    on the ninth turn (the 8-turn cap) the open group holds only the excluded pair
    and contributed nothing — with no retrieval either, a correction of anything
    earlier in the conversation was silently lost. The pool is now the open group as
    it stood before this turn."""
    lyle = store["lyle"]
    conversation = db.start_conversation(lyle.user_id)
    earlier = [_turn(conversation, lyle.user_id, n) for n in range(8)]
    ninth = _turn(conversation, lyle.user_id, 8)

    assert [
        m["id"] for m in chunking.open_group_messages(
            db.get_conversation_messages(conversation), "Lyle")
    ] == list(ninth), "precondition: the current open group is only the ninth turn"

    pool = corrections.candidates(
        lyle.user_id, conversation, [], exclude_message_ids=ninth, user_name="Lyle")

    offered = {c.message_id for c in pool}
    assert {u for u, _ in earlier} <= offered
    assert not offered & set(ninth)


def test_an_ordinary_turn_still_offers_the_open_group_minus_itself(store):
    lyle = store["lyle"]
    conversation = db.start_conversation(lyle.user_id)
    earlier = [_turn(conversation, lyle.user_id, n) for n in range(3)]
    current = _turn(conversation, lyle.user_id, 3)

    pool = corrections.candidates(
        lyle.user_id, conversation, [], exclude_message_ids=current, user_name="Lyle")

    assert {c.message_id for c in pool} == {m for pair in earlier for m in pair}


def test_retrieved_candidates_are_not_crowded_out_by_the_other_role(store, monkeypatch):
    """Item 22b. One cap of twelve was applied across both roles before each call
    filtered to its own, so a full open group (up to 16 messages, 8 per role) took
    every slot and retrieval-derived candidates never reached the classifier."""
    monkeypatch.setattr(chunking.ollama, "embed", _embed)
    lyle = store["lyle"]

    old = db.start_conversation(lyle.user_id)
    old_claims = [_turn(old, lyle.user_id, n)[0] for n in range(4)]
    db.end_conversation(old)
    chunking.finalise_conversation(old)
    old_chunks = [c["id"] for c in db.get_conversation_chunks(old)]

    live = db.start_conversation(lyle.user_id)
    for n in range(7):
        _turn(live, lyle.user_id, 100 + n)
    current = _turn(live, lyle.user_id, 107)

    pool = corrections.candidates(
        lyle.user_id, live, old_chunks, exclude_message_ids=current, user_name="Lyle")

    users = [c for c in pool if c.role == "user"]
    assert len(users) <= corrections.MAX_CANDIDATES
    assert set(old_claims) & {c.message_id for c in users}, (
        "retrieval-derived claims must survive the cap")
    assert all(
        sum(1 for c in pool if c.role == role) <= corrections.MAX_CANDIDATES
        for role in ("user", "assistant")
    )


def _records(user_id: str, monkeypatch, *sizes: int) -> list[tuple[str, list[str], list[str]]]:
    """One finished conversation of each size, oldest first: ``(chunk id, the person's message ids,
    the entity's)``."""
    monkeypatch.setattr(chunking.ollama, "embed", _embed)
    found = []
    for n, turns in enumerate(sizes):
        conversation = db.start_conversation(user_id)
        pairs = [_turn(conversation, user_id, 100 * n + t) for t in range(turns)]
        db.end_conversation(conversation)
        chunking.finalise_conversation(conversation)
        (chunk,) = db.get_conversation_chunks(conversation)
        found.append((chunk["id"], [u for u, _ in pairs], [a for _, a in pairs]))
    return found


def _offered(user_id: str, conversation: str, chunk_ids: list[str], role: str, exclude=()) -> list:
    return [c.message_id for c in corrections.candidates(
        user_id, conversation, chunk_ids, exclude_message_ids=exclude, user_name="Lyle")
        if c.role == role]


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_the_best_ranked_records_are_kept_however_old_they_are(store, monkeypatch, role):
    """The statement a correction replaces is old, so "keep the newest" cut it first."""
    user = store["lyle"].user_id
    old, middle, new = _records(user, monkeypatch, 5, 5, 5)
    said = {name: record[1 if role == "user" else 2]
            for name, record in (("old", old), ("middle", middle), ("new", new))}
    live = db.start_conversation(user)

    # Fifteen for twelve places: what search ranked last loses its three oldest.
    assert _offered(user, live, [old[0], middle[0], new[0]], role) == [
        *said["new"][:2:-1], *said["middle"][::-1], *said["old"][::-1]]
    assert _offered(user, live, [new[0], old[0], middle[0]], role) == [
        *said["new"][::-1], *said["middle"][:2:-1], *said["old"][::-1]]
    # Where search ranked the newest first, that is still "keep the newest".
    assert _offered(user, live, [new[0], middle[0], old[0]], role) == [
        *said["new"][::-1], *said["middle"][::-1], *said["old"][:2:-1]]


def test_a_pool_that_fits_is_offered_whole_and_newest_first_whatever_the_ranking(
        store, monkeypatch):
    user = store["lyle"].user_id
    old, new = _records(user, monkeypatch, 6, 6)
    live = db.start_conversation(user)
    whole = [*new[1][::-1], *old[1][::-1]]
    assert len(whole) == corrections.MAX_CANDIDATES
    assert _offered(user, live, [old[0], new[0]], "user") == whole
    assert _offered(user, live, [new[0], old[0]], "user") == whole


def test_this_conversation_comes_first_and_leaves_places_for_the_best_record(store, monkeypatch):
    user = store["lyle"].user_id
    old, new = _records(user, monkeypatch, 6, 6)
    live = db.start_conversation(user)
    said = [_turn(live, user, 900 + n)[0] for n in range(8)]  # the most an open group holds
    current = _turn(live, user, 999)
    assert _offered(user, live, [old[0], new[0]], "user", exclude=current) == [
        *said[::-1], *old[1][:1:-1]]


def test_only_the_open_group_goes_first_not_a_sealed_part_of_this_conversation(
        store, monkeypatch):
    """Else a long conversation could take every place. Its sealed part is a record like others."""
    user = store["lyle"].user_id
    (old,) = _records(user, monkeypatch, 6)
    live = db.start_conversation(user)
    sealed = [_turn(live, user, 800 + n)[0] for n in range(8)]
    still_open = [_turn(live, user, 900 + n)[0] for n in range(3)]
    chunking.checkpoint_conversation(live)
    (chunk,) = db.get_conversation_chunks(live)
    current = _turn(live, user, 999)
    assert _offered(user, live, [old[0], chunk["id"]], "user", exclude=current) == [
        *still_open[::-1], *sealed[:4:-1], *old[1][::-1]]


def test_the_group_that_has_just_sealed_goes_first_though_search_ranked_it_last(
        store, monkeypatch):
    """On the turn that opens a new group, the open group as it stood is also a record."""
    user = store["lyle"].user_id
    old, older = _records(user, monkeypatch, 6, 6)
    live = db.start_conversation(user)
    just_sealed = [_turn(live, user, 800 + n)[0] for n in range(8)]
    current = _turn(live, user, 999)
    chunking.checkpoint_conversation(live)
    (chunk,) = db.get_conversation_chunks(live)
    assert _offered(user, live, [old[0], older[0], chunk["id"]], "user", exclude=current) == [
        *just_sealed[::-1], *old[1][:1:-1]]


def test_a_message_in_two_records_takes_the_better_place(monkeypatch):
    rows = {"best": [{"message_id": "both"}], "worst": [{"message_id": "both"}],
            "middle": [{"message_id": "one"}]}
    monkeypatch.setattr(db, "get_messages_by_chunk", lambda ids: rows)
    pool = [corrections.Candidate(i, "user", i, i) for i in ("one", "both", "unplaced")]
    assert [c.message_id for c in corrections.by_search_rank(
        pool, set(), ["best", "middle", "worst"])] == ["both", "one", "unplaced"]


def test_retrieved_chunks_resolve_in_one_read_not_one_per_chunk(store, monkeypatch):
    """C3. Up to ten connections per turn became one, and the batched reader returns
    exactly what the per-chunk reader did."""
    monkeypatch.setattr(chunking.ollama, "embed", _embed)
    lyle = store["lyle"]
    chunk_ids = []
    for c in range(3):
        conversation = db.start_conversation(lyle.user_id)
        for n in range(2):
            _turn(conversation, lyle.user_id, c * 10 + n)
        db.end_conversation(conversation)
        chunking.finalise_conversation(conversation)
        chunk_ids += [row["id"] for row in db.get_conversation_chunks(conversation)]

    per_chunk = {r["id"] for cid in chunk_ids for r in db.get_messages_in_chunk(cid)}
    assert {r["id"] for r in db.get_messages_in_chunks(chunk_ids)} == per_chunk
    assert db.get_messages_in_chunks([]) == []

    live = db.start_conversation(lyle.user_id)
    current = _turn(live, lyle.user_id, 99)
    calls = {"per_chunk": 0, "connections": 0}
    real_connection = db.connection

    def counting_connection():
        calls["connections"] += 1
        return real_connection()

    monkeypatch.setattr(db, "get_messages_in_chunk", lambda cid: calls.__setitem__(
        "per_chunk", calls["per_chunk"] + 1) or [])
    monkeypatch.setattr(db, "connection", counting_connection)

    corrections.candidates(
        lyle.user_id, live, chunk_ids, exclude_message_ids=current, user_name="Lyle")

    assert calls["per_chunk"] == 0
    # The chunks' messages, which chunk each is from, and the conversation.
    assert calls["connections"] == 3


def test_a_transport_error_is_not_reported_as_an_unusable_reply(monkeypatch):
    """B7: the two failures are different types, so a caller can tell "the model
    answered badly" from "nothing was judged". A server error passes through as
    itself rather than being dressed up as a verdict problem."""
    def server_error(prompt):
        raise ollama.OllamaResponseError("HTTP 500")

    monkeypatch.setattr(corrections.classifier, "classify", server_error)
    pool = [candidate()]

    with pytest.raises(ollama.OllamaResponseError) as raised:
        corrections.classify("It was Wednesday.", "m2", pool, "user")

    assert not isinstance(raised.value, corrections.UnusableReplyError)
    assert not issubclass(corrections.UnusableReplyError, ollama.OllamaResponseError)
