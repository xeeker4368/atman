"""What the operator does to notes. Notes piece 4 (`docs/NOTES_BUILD_PLAN.md`).

``scripts/note.py`` is the command line over this module. **This is the only human control on what
a note may say** (N0): the entity proposes (since Notes v2, only through the note pass at a
conversation's close, ``note_pass``), and nothing becomes a note until a person decides here.

Rules that hold for every write in this module:

* **One transaction per decision.** The note change, the proposal's status flip and the
  ``approval_log`` row (``db.record_approval``) are written inside one ``db.transaction()``, so a
  failure anywhere leaves nothing changed. There is no route by which a note changes and the log
  does not know.
* **The connection helper is used throughout** (``db.connection`` / ``db.transaction``), because
  ``FOREIGN KEY`` clauses are inert on a plain ``sqlite3`` connection.
* **It never migrates.** :func:`require_schema` refuses a store below schema version 19 (the reply
  request columns, decision #71) before any other work, and refuses to create a store
  that does not exist. Migrations run at server startup only.
* **A proposal is flipped by an UPDATE from ``pending``**, in the same transaction as the note it
  creates or changes; the schema refuses any other route to a decided status.
* **``subject_user_id`` is set only when the reviewer asks for it** (``--subject-user``). A
  household member's name in the subject is *suggested*, never applied. The one exception is a
  **reply request** (decision #71): code sets it from who was speaking, because the request is
  shown only to them.
"""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from program import config
from program.memory import db
from program.memory import notes as notes_db
from program.memory.db import retry_on_locked
from program.settings import store
from program.settings.permissions import OPERATOR_ID, Actor
from program.tools import note_texts

CAPABILITY = "notes"
MIN_SCHEMA_VERSION = 19
SUBJECT_KINDS = ("person", "topic", "project")
STALE_REASON = "the note changed since this was proposed"
NOTHING_TO_END = "the request it takes back is no longer there"
REPLY_REQUEST_IS_THEIRS = (
    "a reply request belongs to the person who made it: whose it is cannot be changed.")


class AdminError(Exception):
    """The operator asked for something that cannot be done. The message says why; nothing was
    changed. (Distinct from a decision *recorded* as a rejection.)"""


# --- the store --------------------------------------------------------------------------------


def require_schema() -> int:
    """Refuse a store this command must not touch; return its schema version.

    **Never migrates and never creates**: it opens ``working.db`` read-only and reads
    ``schema_version``. A missing store, or one below :data:`MIN_SCHEMA_VERSION`, is refused with
    the reason; the server's startup applies the migrations.
    """
    working, archive = db.working_path(), db.archive_path()
    for path in (working, archive):
        if not path.exists():
            raise AdminError(
                f"there is no store at {path}. This command never creates one: databases are "
                f"created and migrated by the server's startup."
            )
    try:
        conn = sqlite3.connect(f"file:{working}?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        raise AdminError(f"cannot open {working} read-only: {exc}") from exc
    try:
        try:
            version = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] or 0
        except sqlite3.OperationalError as exc:
            # Only a missing table means "no schema yet". A lock, a disk error or an unreadable
            # file says nothing about the version, so it is refused as itself and never as
            # "version 0" (the same rule as `db.require_store_not_migrating`).
            if "no such table" not in str(exc):
                raise AdminError(f"cannot read the schema version of {working}: {exc}") from exc
            version = 0
    finally:
        conn.close()
    if version < MIN_SCHEMA_VERSION:
        raise AdminError(
            f"this store is at schema version {version}; Notes needs version "
            f"{MIN_SCHEMA_VERSION}. This command never migrates: migrations run only when the "
            f"server starts."
        )
    return version


def _now() -> str:
    return db.now_iso()


# --- lookups ----------------------------------------------------------------------------------


def _by_prefix(conn: sqlite3.Connection, table: str, prefix: str, what: str) -> sqlite3.Row:
    prefix = (prefix or "").strip()
    if not prefix:
        raise AdminError(f"give a {what} id.")
    escaped = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    rows = conn.execute(f"SELECT * FROM {table} WHERE id LIKE ? ESCAPE '!'",
                        (escaped + "%",)).fetchall()
    if not rows:
        raise AdminError(f"no {what} has an id starting {prefix!r}.")
    if len(rows) > 1:
        raise AdminError(f"{prefix!r} matches {len(rows)} {what}s; give more of the id.")
    return rows[0]


def household_users(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return [u for u in conn.execute("SELECT * FROM users ORDER BY created_at")
            if u["name"] != db.ENTITY_USER_NAME]


def household_match(conn: sqlite3.Connection, subject: str) -> sqlite3.Row | None:
    """The household member whose name is the subject (case-insensitive), or ``None``.
    A **suggestion** only: nothing here applies it."""
    wanted = (subject or "").strip().lower()
    for user in household_users(conn):
        if user["name"].lower() == wanted:
            return user
    return None


def _resolve_subject_user(conn: sqlite3.Connection, name: str | None) -> str | None:
    if name is None:
        return None
    for user in household_users(conn):
        if user["name"].lower() == name.strip().lower():
            return user["id"]
    known = ", ".join(u["name"] for u in household_users(conn)) or "(none)"
    raise AdminError(f"{name!r} is not a household member. Known: {known}.")


def check_line(line: str | None, *, reply_request: bool = False) -> str | None:
    """A note's one-line form (Notes v2): one line, within ``notes.line_max_chars``, or within
    ``notes.REPLY_REQUEST_MAX_CHARS`` for a reply request (decision #71)."""
    if line is None:
        return None
    line = line.strip()
    if not line:
        raise AdminError("the line is empty.")
    if "\n" in line:
        raise AdminError("the line is one line: it may not contain a line break.")
    limit = notes_db.REPLY_REQUEST_MAX_CHARS if reply_request else config.notes_line_max_chars()
    if len(line) > limit:
        raise AdminError(f"the line is {len(line)} characters; the limit is {limit}.")
    return line


def _request_words(text: str | None, line: str | None) -> tuple[str | None, str | None]:
    """An operator's change to a reply request, as (text, line). Its words are both, so giving
    either one changes both, and what is shown can never differ from what the note says."""
    words = line if line is not None else (text or "").strip() or None
    line = check_line(words, reply_request=True)
    return (text or "").strip() or line, line


def _check_note_fields(
    kind: str, subject: str, text: str | None, need_text: bool
) -> tuple[str, str | None]:
    if kind not in SUBJECT_KINDS:
        raise AdminError(f"kind must be one of {', '.join(SUBJECT_KINDS)}; got {kind!r}.")
    subject = (subject or "").strip()
    if not subject:
        raise AdminError("the subject is empty.")
    if len(subject) > config.notes_max_subject_chars():
        raise AdminError(f"the subject is {len(subject)} characters; the limit is "
                         f"{config.notes_max_subject_chars()}.")
    text = text.strip() if isinstance(text, str) else text
    if need_text:
        if not text:
            raise AdminError("the note text is empty.")
        if len(text) > config.notes_max_text_chars():
            raise AdminError(f"the note is {len(text)} characters; the limit is "
                             f"{config.notes_max_text_chars()}. A note is one short fact: "
                             f"make it two notes.")
    return subject, text


def _require_active(conn: sqlite3.Connection, note_prefix: str) -> sqlite3.Row:
    note = _by_prefix(conn, "notes", note_prefix, "note")
    if note["status"] != "active":
        raise AdminError(f"note {note['id'][:8]} is {note['status']}, not active.")
    return note


def _check_evidence_ids(conn: sqlite3.Connection, ids: list[str]) -> list[str]:
    out = []
    for prefix in ids or []:
        out.append(_by_prefix(conn, "messages", prefix, "message")["id"])
    return out


# --- the operator's own notes (immediate, origin operator, logged) ----------------------------


@dataclass(frozen=True)
class Done:
    note_id: str | None
    message: str


@retry_on_locked
def operator_add(kind: str, subject: str, text: str, *, subject_user: str | None = None,
                 evidence: list[str] | None = None, line: str | None = None) -> Done:
    subject, text = _check_note_fields(kind, subject, text, need_text=True)
    line = check_line(line)
    with db.transaction() as conn:
        user_id = _resolve_subject_user(conn, subject_user)
        evidence_ids = _check_evidence_ids(conn, evidence or [])
        note_id = notes_db.insert_note(conn, kind=kind, subject=subject, subject_user_id=user_id,
                                   text=text, origin="operator", line=line)
        db.record_approval(conn, capability=CAPABILITY, subject_kind="note", subject_id=note_id,
                           decision="operator_add", decided_by=OPERATOR_ID,
                           detail={"note_id": note_id, "evidence_message_ids": evidence_ids})
    return Done(note_id, f"added note {note_id[:8]} (origin operator).")


@retry_on_locked
def operator_revise(note_prefix: str, text: str, *, subject: str | None = None,
                    subject_user: str | None = None, line: str | None = None) -> Done:
    with db.transaction() as conn:
        old = _require_active(conn, note_prefix)
        if old["reply_request"]:
            if subject is not None or subject_user is not None:
                raise AdminError(REPLY_REQUEST_IS_THEIRS)
            text, line = _request_words(text, line)
        else:
            line = check_line(line)
        new_subject, text = _check_note_fields(old["subject_kind"], subject or old["subject"],
                                               text, need_text=True)
        user_id = (_resolve_subject_user(conn, subject_user)
                   if subject_user is not None else old["subject_user_id"])
        conn.execute("UPDATE notes SET status = 'superseded' WHERE id = ?", (old["id"],))
        new_id = notes_db.insert_note(conn, kind=old["subject_kind"], subject=new_subject,
                              subject_user_id=user_id, text=text, origin="operator",
                              version=old["version"] + 1, previous_note_id=old["id"],
                              line=line if line is not None else old["line"],
                              reply_request=old["reply_request"])
        db.record_approval(conn, capability=CAPABILITY, subject_kind="note", subject_id=new_id,
                           decision="operator_revise", decided_by=OPERATOR_ID,
                           detail={"previous_note_id": old["id"], "note_id": new_id,
                                   "before": old["text"], "after": text})
    return Done(new_id, f"revised: note {old['id'][:8]} is superseded by {new_id[:8]} "
                        f"(version {old['version'] + 1}).")


@retry_on_locked
def operator_retire(note_prefix: str) -> Done:
    with db.transaction() as conn:
        old = _require_active(conn, note_prefix)
        conn.execute("UPDATE notes SET status = 'retired', retired_at = ? WHERE id = ?",
                     (_now(), old["id"]))
        db.record_approval(conn, capability=CAPABILITY, subject_kind="note", subject_id=old["id"],
                           decision="operator_retire", decided_by=OPERATOR_ID,
                           detail={"note_id": old["id"], "text": old["text"]})
    return Done(old["id"], f"retired note {old['id'][:8]} (its text is kept).")


# --- deciding a proposal ----------------------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    outcome: str                  # approved | edited | rejected | rejected_stale
    proposal_id: str
    note_id: str | None
    message: str
    suggestion: str | None = None  # a household name the subject matches and was NOT applied


def _flip(conn: sqlite3.Connection, proposal_id: str, status: str, resulting: str | None) -> None:
    cur = conn.execute(
        "UPDATE note_proposals SET status = ?, decided_at = ?, resulting_note_id = ? "
        "WHERE id = ? AND status = 'pending'", (status, _now(), resulting, proposal_id))
    if cur.rowcount != 1:
        raise AdminError("that proposal is already decided; decisions are final. A change of "
                         "mind is a new proposal.")


@retry_on_locked
def decide(proposal_prefix: str, decision: str, *, text: str | None = None,
           subject_user: str | None = None, reason: str | None = None,
           line: str | None = None) -> Decision:
    """Approve, edit or reject one pending proposal, in **one transaction** with the note change
    and the log row. ``decision`` is ``approved``, ``edited`` or ``rejected``.

    A revise or retire whose target is no longer active is **refused at approval and recorded as
    rejected** with that reason, so a stale proposal can never overwrite a newer note.
    """
    if decision not in ("approved", "edited", "rejected"):
        raise AdminError(f"unknown decision {decision!r}.")
    if decision == "edited" and not (text or "").strip() and line is None:
        raise AdminError("an edit needs the changed text, the changed line, or both.")
    with db.transaction() as conn:
        proposal = _by_prefix(conn, "note_proposals", proposal_prefix, "proposal")
        pid = proposal["id"]
        if proposal["status"] != "pending":
            raise AdminError(f"proposal {pid[:8]} is already {proposal['status']}; decisions are "
                             f"final. A change of mind is a new proposal.")

        if decision == "rejected":
            _flip(conn, pid, "rejected", None)
            db.record_approval(conn, capability=CAPABILITY, subject_kind="note_proposal",
                               subject_id=pid, decision="rejected", decided_by=OPERATOR_ID,
                               detail={"reason": reason} if reason else {})
            return Decision("rejected", pid, None, f"rejected proposal {pid[:8]}.")

        if proposal["reply_request"]:
            if subject_user is not None:
                raise AdminError(REPLY_REQUEST_IS_THEIRS)
            return _decide_reply_request(conn, proposal, decision, text, line)
        line = check_line(line)

        target = None
        if proposal["action"] in ("revise", "retire"):
            target = conn.execute("SELECT * FROM notes WHERE id = ?",
                                  (proposal["target_note_id"],)).fetchone()
            if target is None or target["status"] != "active":
                _flip(conn, pid, "rejected", None)
                db.record_approval(
                    conn, capability=CAPABILITY, subject_kind="note_proposal", subject_id=pid,
                    decision="rejected", decided_by=OPERATOR_ID,
                    detail={"reason": STALE_REASON, "target_note_id": proposal["target_note_id"],
                            "target_status": target["status"] if target else "missing"})
                return Decision("rejected_stale", pid, None,
                                f"refused: {STALE_REASON}. Proposal {pid[:8]} is recorded as "
                                f"rejected and no note was changed.")

        user_id = _resolve_subject_user(conn, subject_user)
        entity_text = proposal["text"]
        final_text = (text or "").strip() if (decision == "edited" and (text or "").strip()) \
            else entity_text
        final_line = line if (decision == "edited" and line is not None) else proposal["line"]
        suggestion = None
        if user_id is None and subject_user is None:
            match = household_match(conn, proposal["subject"])
            suggestion = match["name"] if match else None

        if proposal["action"] != "retire":
            _, final_text = _check_note_fields(proposal["subject_kind"], proposal["subject"],
                                               final_text, need_text=True)
        result_id, detail = notes_db.apply_change(
            conn, action=proposal["action"], kind=proposal["subject_kind"],
            subject=proposal["subject"], target=target, text=final_text,
            subject_user_id=user_id, carry_link=(subject_user is None),
            line=final_line if proposal["action"] != "retire" else None)
        detail["subject_user_id"] = user_id
        if decision == "edited":
            detail["before"], detail["after"] = entity_text, final_text
            if final_line != proposal["line"]:
                detail["line_before"], detail["line_after"] = proposal["line"], final_line
        _flip(conn, pid, decision, result_id)
        db.record_approval(conn, capability=CAPABILITY, subject_kind="note_proposal",
                           subject_id=pid, decision=decision, decided_by=OPERATOR_ID,
                           detail=detail)
    verb = {"approved": "approved", "edited": "approved with changed text"}[decision]
    note = (f"{verb}: proposal {pid[:8]} -> note {result_id[:8]} "
            f"({'retired' if proposal['action'] == 'retire' else 'active'}).")
    return Decision(decision, pid, result_id, note, suggestion)


def _decide_reply_request(conn: sqlite3.Connection, p: sqlite3.Row, decision: str,
                          text: str | None, line: str | None) -> Decision:
    """Approve one reply request, inside :func:`decide`'s transaction (decision #71).

    What it replaces or ends is worked out here and now (``notes.reply_target``), so the order
    Lyle decides in does not matter. The earlier note is superseded or retired, every earlier
    proposal of the same request still waiting is rejected with the reason, and the log says so."""
    pid = p["id"]
    ending = p["reply_request"] == "ends"
    if ending and decision == "edited":
        raise AdminError("this takes an earlier request back, so there are no words to change: "
                         "approve or reject it.")
    target = notes_db.reply_target(conn, p)
    earlier = notes_db.waiting_before(conn, p)
    if ending and target is None and not earlier:
        _flip(conn, pid, "rejected", None)
        db.record_approval(conn, capability=CAPABILITY, subject_kind="note_proposal",
                           subject_id=pid, decision="rejected", decided_by=OPERATOR_ID,
                           detail={"reason": NOTHING_TO_END})
        return Decision("rejected_stale", pid, None,
                        f"refused: {NOTHING_TO_END}. Proposal {pid[:8]} is recorded as rejected "
                        f"and no note was changed.")
    new_text, new_line = (_request_words(text, line) if decision == "edited"
                          else (p["text"], p["line"]))
    if not ending:
        _check_note_fields("person", p["subject"], new_text, need_text=True)
    kept = {"kind": p["subject_kind"], "subject": p["subject"], "carry_link": False,
            "subject_user_id": p["subject_user_id"], "reply_request": "asks"}
    if ending and target is None:
        # The request it takes back was never approved. It is kept as a note already retired, so
        # that the record says what was taken back, and it is never shown.
        note_id, _ = notes_db.apply_change(conn, action="add", target=None,
                                           text=earlier[0]["text"], line=earlier[0]["line"], **kept)
        target = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    action = "retire" if ending else "revise" if target is not None else "add"
    result_id, detail = notes_db.apply_change(conn, action=action, target=target, text=new_text,
                                              line=new_line, **kept)
    for old in earlier:
        _flip(conn, old["id"], "rejected", None)
        db.record_approval(conn, capability=CAPABILITY, subject_kind="note_proposal",
                           subject_id=old["id"], decision="rejected", decided_by=OPERATOR_ID,
                           detail={"reason": "taken back by a later request" if ending
                                   else "replaced by a later request", "by_proposal_id": pid})
    detail |= {"reply_request": p["reply_request"], "subject_user_id": p["subject_user_id"],
               "rejected_proposal_ids": [old["id"] for old in earlier]}
    if decision == "edited":
        detail |= {"before": p["text"], "after": new_text,
                   "line_before": p["line"], "line_after": new_line}
    _flip(conn, pid, decision, result_id)
    db.record_approval(conn, capability=CAPABILITY, subject_kind="note_proposal", subject_id=pid,
                       decision=decision, decided_by=OPERATOR_ID, detail=detail)
    verb = "approved" if decision == "approved" else "approved with changed words"
    if ending:
        did = f"the earlier request is retired: {target['line']!r}"
    elif target is not None:
        did = f"it replaces {target['line']!r}"
    else:
        did = "it is new"
    message = f"{verb}: proposal {pid[:8]} -> note {result_id[:8]}; {did}."
    if earlier:
        message += f" {len(earlier)} earlier waiting proposal(s) of it rejected."
    return Decision(decision, pid, result_id, message + _left_out(conn, p))


def _left_out(conn: sqlite3.Connection, p: sqlite3.Row) -> str:
    """A warning when this person's approved requests no longer all fit in their section."""
    requests = [r["line"] for r in conn.execute(
        "SELECT line FROM notes WHERE status = 'active' AND reply_request IS NOT NULL "
        "AND subject_user_id = ? ORDER BY created_at, rowid", (p["subject_user_id"],))]
    _, left_out = note_texts.reply_section(p["subject"], requests,
                                           notes_db.REPLY_SECTION_MAX_CHARS)
    return (f"\nWARNING: {left_out} older request(s) of theirs no longer fit in the section and "
            f"are not shown. Retire or shorten some.") if left_out else ""


# --- the approval toggle ---------------------------------------------------------------------


def pending_count() -> int:
    with db.connection() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM note_proposals WHERE status = 'pending'").fetchone()[0]


@dataclass(frozen=True)
class Toggle:
    required: bool
    previous: bool
    pending: int
    message: str


#: Why ``approval off`` is refused (Notes v2 section 4).
APPROVAL_OFF_REFUSED = (
    "approval cannot be switched off: every note proposal waits for you (decision #36(c)), "
    "and nothing applies one without review. This stays so until the web UI has a Notes page."
)


def set_approval_required(required: bool) -> Toggle:
    """Switch approval on, or refuse to switch it off. **The only writer of
    ``notes.approval_required``** (``store.set`` and ``store.clear`` refuse it): the setting and
    its ``approval_required_on`` log row are written in ONE transaction, so there is no change of
    it the log does not know about. **Off is refused** since Notes v2 (#36(c)): the auto-apply
    path it switched on is gone."""
    if not required:
        raise AdminError(APPROVAL_OFF_REFUSED)
    return _write_approval_required(required)


@retry_on_locked
def _write_approval_required(required: bool) -> Toggle:
    with db.transaction() as conn:
        previous = notes_db.approval_required_in(conn)
        store.write_in_transaction(conn, notes_db.APPROVAL_SETTING, required, Actor.operator())
        db.record_approval(
            conn, capability=CAPABILITY, subject_kind="setting",
            subject_id=notes_db.APPROVAL_SETTING,
            decision="approval_required_on" if required else "approval_required_off",
            decided_by=OPERATOR_ID, detail={"before": previous, "after": required})
    store.invalidate()      # this process's cache; another process reads fresh regardless
    pending = pending_count()
    message = "approval is now REQUIRED: every proposal waits for a person."
    if pending:
        message += (f"\n{pending} pending proposal(s). Decide them with approve, edit or "
                    f"reject.")
    return Toggle(required, previous, pending, message)


# --- reading ----------------------------------------------------------------------------------


def list_notes(include_inactive: bool = False) -> list[sqlite3.Row]:
    with db.connection() as conn:
        where = "" if include_inactive else "WHERE status = 'active'"
        return conn.execute(f"SELECT n.*, u.name AS subject_user_name FROM notes n "
                            f"LEFT JOIN users u ON u.id = n.subject_user_id {where} "
                            f"ORDER BY n.created_at").fetchall()


def list_pending() -> list[sqlite3.Row]:
    with db.connection() as conn:
        return conn.execute(
            "SELECT p.*, u.name AS made_for FROM note_proposals p "
            "LEFT JOIN users u ON u.id = p.user_id WHERE p.status = 'pending' "
            "ORDER BY p.created_at").fetchall()


def _message_view(conn: sqlite3.Connection, message_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT m.id, m.role, m.user_id, m.content, m.timestamp, m.conversation_id, "
        "m.integrity_check, m.integrity_advisory, u.name AS speaker "
        "FROM messages m LEFT JOIN users u ON u.id = m.user_id WHERE m.id = ?",
        (message_id,)).fetchone()
    return dict(row) if row else None


def _reply_for(conn: sqlite3.Connection, conversation_id: str, call_id: str | None):
    """The assistant message whose stored trace contains this call id: the entity's own reply to
    the turn that made the proposal."""
    if not call_id:
        return None
    for row in conn.execute(
            "SELECT id, tool_trace FROM messages WHERE conversation_id = ? AND role = 'assistant' "
            "AND tool_trace LIKE ? ORDER BY timestamp", (conversation_id, f"%{call_id}%")):
        try:
            entries = json.loads(row["tool_trace"])
        except ValueError:
            continue
        if any(isinstance(e, dict) and e.get("call_id") == call_id for e in entries):
            return _message_view(conn, row["id"])
    return None


#: Where one sentence ends: after ., ! or ? followed by whitespace, or at a line break.
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


def sentences(text: str) -> list[str]:
    """A note's text as sentences, each with its inner whitespace collapsed (display only)."""
    return [" ".join(s.split()) for s in _SENTENCE_END.split(text) if s.strip()]


def sentence_diff(old: str, new: str) -> list[tuple[str, str]]:
    """What a revise changes, by sentence: ``("-", s)`` removed from the note, ``("+", s)`` added
    by the proposal, ``(" ", s)`` kept. A sentence with one word changed is one removed and one
    added: the reviewer sees the old wording, not only the new. Read by ``scripts.note review``
    only; nothing decides or stores anything from it."""
    a, b = sentences(old), sentences(new)
    out: list[tuple[str, str]] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            out.extend((" ", s) for s in a[i1:i2])
            continue
        out.extend(("-", s) for s in a[i1:i2])
        out.extend(("+", s) for s in b[j1:j2])
    return out


def review_view(proposal_prefix: str) -> dict[str, Any]:
    """Everything a reviewer reads about one proposal, assembled from primary records."""
    with db.connection() as conn:
        p = dict(_by_prefix(conn, "note_proposals", proposal_prefix, "proposal"))
        conversation = conn.execute(
            "SELECT c.*, u.name AS owner FROM conversations c "
            "LEFT JOIN users u ON u.id = c.user_id WHERE c.id = ?",
            (p["conversation_id"],)).fetchone()
        evidence = []
        for item in json.loads(p["evidence"]):
            message = _message_view(conn, item["message_id"])
            evidence.append({**item, "message": message})
        target = conn.execute("SELECT * FROM notes WHERE id = ?",
                              (p["target_note_id"],)).fetchone() if p["target_note_id"] else None
        match = household_match(conn, p["subject"])
        made_for = conn.execute("SELECT name FROM users WHERE id = ?", (p["user_id"],)).fetchone()
        result_note = conn.execute("SELECT * FROM notes WHERE id = ?",
                                   (p["resulting_note_id"],)).fetchone() \
            if p["resulting_note_id"] else None
        untrusted = p["untrusted_context"]
        if untrusted is None and p["status"] == "applied_without_review":
            # a decided proposal is frozen, so its context was appended to the log instead
            logged = conn.execute(
                "SELECT detail FROM approval_log WHERE capability = 'notes' AND subject_id = ? "
                "AND decision = 'untrusted_context_recorded' ORDER BY created_at LIMIT 1",
                (p["id"],)).fetchone()
            if logged:
                untrusted = json.dumps(json.loads(logged["detail"])["tools"])
        conversation_messages = [dict(r) for r in conn.execute(
            "SELECT m.id, m.role, m.content, m.timestamp, u.name AS speaker FROM messages m "
            "LEFT JOIN users u ON u.id = m.user_id WHERE m.conversation_id = ? "
            "ORDER BY m.timestamp, m.id", (p["conversation_id"],))]
        passes = [dict(r) for r in conn.execute(
            "SELECT attempt, outcome, pieces, proposals, seconds, created_at FROM note_passes "
            "WHERE conversation_id = ? ORDER BY attempt", (p["conversation_id"],))]
        reply_request = _reply_request_view(conn, p) if p["reply_request"] else None
        return {
            "reply_request": reply_request,
            "conversation_messages": conversation_messages,
            "passes": passes,
            "untrusted_raw": untrusted,
            "result_note": dict(result_note) if result_note else None,
            "proposal": p,
            "conversation": dict(conversation) if conversation else None,
            "trigger": _message_view(conn, p["user_message_id"]),
            "evidence": evidence,
            "target": dict(target) if target else None,
            "target_is_active": bool(target and target["status"] == "active"),
            "diff": (sentence_diff(target["text"], p["text"] or "")
                     if target is not None and p["action"] == "revise" else None),
            "household_suggestion": match["name"] if match else None,
            "made_for": made_for["name"] if made_for else None,
            "reply": _reply_for(conn, p["conversation_id"], p["call_id"]),
        }


def _reply_request_view(conn: sqlite3.Connection, p: dict[str, Any]) -> dict[str, Any]:
    """The reply the message answered, and what approving would replace or end, as of now."""
    before = conn.execute(
        "SELECT m.id FROM messages m JOIN messages said ON said.id = ?2 WHERE "
        "m.conversation_id = ?1 AND m.role = 'assistant' "
        "AND (m.timestamp, m.id) < (said.timestamp, said.id) "
        "ORDER BY m.timestamp DESC, m.id DESC LIMIT 1",
        (p["conversation_id"], p["user_message_id"])).fetchone()
    later = conn.execute("SELECT * FROM note_proposals WHERE status = 'pending' "
                         "AND replaces_proposal_id = ? ORDER BY rowid", (p["id"],)).fetchall()
    target = notes_db.reply_target(conn, p) if p["status"] == "pending" else None
    return {"before": _message_view(conn, before["id"]) if before else None,
            "note": dict(target) if target else None,
            "waiting": [dict(w) for w in notes_db.waiting_before(conn, p)],
            "later": [dict(w) for w in later]}


def list_passes(include_done: bool = False, limit: int = 50) -> list[sqlite3.Row]:
    """Ended conversations by their note pass status, newest closed first (``note_pass_status``,
    Notes v2 section 5). By default only those needing a look: ``unavailable``, ``truncated``,
    ``not_run``, ``waiting``, and any whose latest attempt refused something. ``refused`` counts
    the latest attempt's blocks set aside as refused (an unresolved quote or a duplicate), read
    from its ``set_aside``."""
    where = "" if include_done else "WHERE status NOT IN ('proposals', 'none') OR refused > 0"
    with db.connection() as conn:
        return conn.execute(
            f"SELECT * FROM (SELECT s.*, u.name AS owner, "
            f"(SELECT p.error FROM note_passes p WHERE p.conversation_id = s.conversation_id "
            f" ORDER BY p.attempt DESC LIMIT 1) AS error, "
            f"(SELECT p.proposals FROM note_passes p WHERE p.conversation_id = s.conversation_id "
            f" ORDER BY p.attempt DESC LIMIT 1) AS proposals, "
            f"(SELECT (SELECT count(*) FROM json_each(p.set_aside) j "
            f"         WHERE json_extract(j.value, '$.why') = 'refused') "
            f" FROM note_passes p WHERE p.conversation_id = s.conversation_id "
            f" ORDER BY p.attempt DESC LIMIT 1) AS refused "
            f"FROM note_pass_status s LEFT JOIN users u ON u.id = s.user_id) {where} "
            f"ORDER BY ended_at DESC LIMIT ?", (limit,)).fetchall()


def conversation_by_prefix(prefix: str) -> str:
    """A conversation's full id from a prefix (the ``pass`` command)."""
    with db.connection() as conn:
        return _by_prefix(conn, "conversations", prefix, "conversation")["id"]


def list_applied(limit: int = 50) -> list[sqlite3.Row]:
    """Proposals applied without review, newest first: where graduation data comes from."""
    with db.connection() as conn:
        return conn.execute(
            "SELECT p.*, u.name AS made_for FROM note_proposals p "
            "LEFT JOIN users u ON u.id = p.user_id WHERE p.status = 'applied_without_review' "
            "ORDER BY p.decided_at DESC, p.created_at DESC LIMIT ?", (limit,)).fetchall()


def misses(limit: int = 50) -> list[dict[str, Any]]:
    """``note_search`` calls that found nothing, newest first, read from stored traces.

    A read-only query over ``messages.tool_trace``. A miss is a ``note_search`` entry with
    ``outcome == "ok"`` whose ``value`` is exactly ``note_texts.NO_MATCH``: the shared constant, so
    rewording that sentence in one place cannot silently empty this report. It makes misses
    **visible, not explained**: whether one was a paraphrase, a note never made or a retired note
    still needs a person.
    """
    found: list[dict[str, Any]] = []
    with db.connection() as conn:
        for row in conn.execute(
                "SELECT m.id, m.timestamp, m.tool_trace, u.name AS owner FROM messages m "
                "JOIN conversations c ON c.id = m.conversation_id "
                "LEFT JOIN users u ON u.id = c.user_id "
                "WHERE m.role = 'assistant' AND m.tool_trace LIKE '%note_search%' "
                "ORDER BY m.timestamp DESC"):
            try:
                entries = json.loads(row["tool_trace"])
            except ValueError:
                continue
            for e in entries:
                if (isinstance(e, dict) and e.get("tool") == "note_search"
                        and e.get("outcome") == "ok" and e.get("value") == note_texts.NO_MATCH):
                    found.append({"when": row["timestamp"], "whose_turn": row["owner"],
                                  "query": (e.get("arguments") or {}).get("query"),
                                  "message_id": row["id"]})
    return found[:limit]


# --- the index --------------------------------------------------------------------------------


@dataclass(frozen=True)
class IndexReport:
    active: int
    indexed: int
    missing: list[int]       # active but not in the index
    extra: list[int]         # in the index but not active
    fts_check: str           # "ok" or the error FTS5 raised

    @property
    def consistent(self) -> bool:
        return not self.missing and not self.extra and self.fts_check == "ok"


def check_index() -> IndexReport:
    with db.connection() as conn:
        active = {r[0] for r in conn.execute("SELECT rowid FROM notes WHERE status = 'active'")}
        indexed = {r[0] for r in conn.execute("SELECT id FROM notes_fts_docsize")}
        try:
            conn.execute("INSERT INTO notes_fts(notes_fts, rank) VALUES ('integrity-check', 1)")
            verdict = "ok"
        except sqlite3.DatabaseError as exc:
            verdict = f"{type(exc).__name__}: {exc}"
    return IndexReport(len(active), len(indexed), sorted(active - indexed),
                       sorted(indexed - active), verdict)


@retry_on_locked
def reindex() -> IndexReport:
    """Rebuild the derived index from ``notes``. Changes no note."""
    with db.transaction() as conn:
        conn.execute("INSERT INTO notes_fts(notes_fts) VALUES ('rebuild')")
    return check_index()
