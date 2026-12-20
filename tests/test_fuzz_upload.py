"""Malformed-input fuzzing through a scratch store (test plan section 6; Job U3).

Two targets that need the store, with the same discipline as ``tests/test_fuzz_text.py``: a
seeded ``random.Random`` named in every failure message, a fixed count (larger under
``--run-slow``), and every call time-bounded.

* **The upload route.** Odd, long, Unicode, path-like and empty file names. Truncated, encrypted,
  empty, looping and expanding PDFs. Truncated PNG and JPEG files, huge declared dimensions,
  a JPEG named ``.png``, an animated PNG, a CMYK JPEG, HEIC bytes, nothing, exactly the limit and
  one byte over it, invalid UTF-8, UTF-16. The route must never answer 500 and never hang. After
  every request each ``artifacts`` row has its file (same size and hash), every file has its
  row, a refused upload leaves neither, and nothing is written outside the artifact folder.
  The model is stubbed: a description for images, a hash for embeddings.
* **``chunking.finalise_conversation``.** Random conversations (a user message with no reply,
  two in a row, a reply alone, an empty message, a 50,000-character one). After finalise, every
  message lies inside some chunk's first-to-last range, and no chunk is empty or over the
  embedding ceiling.
"""

from __future__ import annotations

import io
import random
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from program import auth, config
from program.api.app import create_app
from program.artifacts import indexing, ingest, kinds
from program.engine import ollama, turn_locks
from program.memory import chunking, db, retrieval, vectors
from tests.test_fuzz_text import SEED, bounded, counts, rand_text, show
from tests.test_ingestion import make_pdf
from tests.test_upload_images import _embedding, jpeg_bytes, png_bytes, png_header_only

PASSWORD = "correct horse battery staple"
SECRET = "test-signing-secret-that-is-long-enough"
LIMIT = 200_000
ALLOWED = {200, 400, 413, 503}


@pytest.fixture
def client(isolated_data_dir, monkeypatch):
    monkeypatch.setenv("ANAM_AUTH_SESSION_SECRET", SECRET)
    monkeypatch.setenv("ANAM_AUTH_SCRYPT_N", "4096")
    config.reload()
    auth.throttle.reset()
    monkeypatch.setattr(config, "ingestion_max_upload_bytes", lambda: LIMIT)
    monkeypatch.setattr(indexing.ollama, "embed", _embedding)
    monkeypatch.setattr(retrieval.ollama, "embed", _embedding)
    monkeypatch.setattr(ingest.ollama, "chat", lambda messages, **kw: {
        "model": "stub-model:1b",
        "message": {"role": "assistant", "content": "A plain coloured rectangle."}})
    vectors.set_vector_store(vectors.NullVectorStore())
    db.init_databases()
    db.set_password_hash(db.create_user("Lyle", role="admin"), auth.hash_password(PASSWORD))
    # raise_server_exceptions=False: an exception in the app becomes the 500 a browser would get.
    test_client = TestClient(create_app(), raise_server_exceptions=False)
    token = test_client.post("/api/login", json={"name": "Lyle", "password": PASSWORD})
    test_client.headers["Authorization"] = f"Bearer {token.json()['token']}"
    yield test_client, isolated_data_dir
    vectors.reset_vector_store()
    auth.throttle.reset()


# --- bodies ----------------------------------------------------------------------------------


def _pdf_from_objects(objects: list[bytes], root: int = 1) -> bytes:
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root {root} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def pdf_page_tree_loop() -> bytes:
    """The page tree's only kid is the page tree itself."""
    return _pdf_from_objects([b"<< /Type /Catalog /Pages 2 0 R >>",
                              b"<< /Type /Pages /Kids [2 0 R] /Count 1 >>"])


def pdf_xref_loop() -> bytes:
    """Two cross-reference sections whose /Prev point at each other."""
    body = make_pdf("loop")
    start = body.rindex(b"startxref")
    xref = int(body[start:].split()[1])
    return body[:start] + (f"trailer\n<< /Size 6 /Root 1 0 R /Prev {xref} >>\n"
                           f"startxref\n{xref}\n%%EOF\n").encode()


def pdf_expanding(chars: int = 20_000_000) -> bytes:
    """A few kilobytes that inflate to a text stream of ``chars`` characters."""
    content = zlib.compress(b"BT /F1 12 Tf 72 720 Td (" + b"A" * chars + b") Tj ET", 9)
    return _pdf_from_objects([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(content)).encode() + b" /Filter /FlateDecode >>\nstream\n"
        + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ])


def pdf_encrypted(user_password: str) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    writer.append(PdfReader(io.BytesIO(make_pdf("Encrypted ferns"))))
    writer.encrypt(user_password=user_password, owner_password="owner", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def pdf_no_pages() -> bytes:
    from pypdf import PdfWriter

    out = io.BytesIO()
    PdfWriter().write(out)
    return out.getvalue()


def jpeg_declaring(width: int, height: int) -> bytes:
    data = bytearray(jpeg_bytes())
    sof = data.index(b"\xff\xc0")
    data[sof + 5:sof + 9] = height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return bytes(data)


def png_animated() -> bytes:
    out = io.BytesIO()
    frames = [Image.new("RGB", (20, 20), c) for c in ("red", "green", "blue")]
    frames[0].save(out, format="PNG", save_all=True, append_images=frames[1:], duration=100)
    return out.getvalue()


def jpeg_cmyk() -> bytes:
    out = io.BytesIO()
    Image.new("CMYK", (30, 30), (0, 255, 255, 0)).save(out, format="JPEG")
    return out.getvalue()


def heic_like() -> bytes:
    """An ISO-BMFF ``ftyp heic`` box and junk: no HEIC encoder is installed (an accepted gap)."""
    return (b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic"
            + random.Random(SEED + 60).randbytes(2000))


SPECIAL = {
    "pdf, no pages": ("a.pdf", pdf_no_pages),
    "pdf, encrypted": ("a.pdf", lambda: pdf_encrypted("secret")),
    "pdf, encrypted with an empty password": ("a.pdf", lambda: pdf_encrypted("")),
    "pdf, page tree loop": ("a.pdf", pdf_page_tree_loop),
    "pdf, cross-reference loop": ("a.pdf", pdf_xref_loop),
    "pdf, 20 MB text stream from a small file": ("a.pdf", pdf_expanding),
    "png, 50,000 x 50,000 declared": ("a.png", lambda: png_header_only(50_000, 50_000)),
    "jpeg, 65,000 x 65,000 declared": ("a.jpg", lambda: jpeg_declaring(65_000, 65_000)),
    "jpeg named .png": ("a.png", jpeg_bytes),
    "png, animated": ("a.png", png_animated),
    "jpeg, CMYK": ("a.jpg", jpeg_cmyk),
    "heic": ("a.heic", heic_like),
    "zero bytes": ("a.txt", lambda: b""),
    "exactly the limit": ("a.txt", lambda: b"x" * LIMIT),
    "one byte over the limit": ("a.txt", lambda: b"x" * (LIMIT + 1)),
    "invalid utf-8": ("a.txt", lambda: b"ferns \xff\xfe\xc3\x28 \xed\xa0\x80 end"),
    "utf-16 with a byte-order mark": ("a.txt", lambda: "Ferns in UTF-16".encode("utf-16")),
    "a NUL in the text": ("a.txt", lambda: b"before\x00after"),
}

NAMES = ["x" * 300, "../../escape.txt", "/etc/passwd", "..\\..\\win.txt", ".hidden",
         "a\x00b.txt", "‮txt.exe", "a\r\nContent-Type: text/html.txt", "soul.md",
         "program/integrity/operational.md", "\U0001F600.png", "日本語.pdf", " ", "a" * 5000,
         "CON", "noext", "dots...", "a;b=c.txt", 'quote".txt']


# --- the checks ------------------------------------------------------------------------------


def _rows() -> dict[str, tuple]:
    with db.connection() as conn:
        return {r["id"]: (r["storage_path"], r["artifact_type"], r["size_bytes"], r["sha256"])
                for r in conn.execute(
                    "SELECT id, storage_path, artifact_type, size_bytes, sha256 FROM artifacts")}


def _statuses() -> dict[str, int]:
    """How the stored uploads were extracted, for the run's printed summary."""
    with db.connection() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT extraction_status, COUNT(*) FROM artifacts GROUP BY 1")}


def _files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


def _outside(root: Path) -> set[Path]:
    """Files under the scratch root that are neither artifact bytes nor the stores' own files."""
    artifacts = config.artifact_dir().resolve()
    data = config.data_dir().resolve()
    return {p for p in _files(root)
            if artifacts not in p.resolve().parents
            and not (p.parent.resolve() == data and p.name.split(".")[0] in ("working", "archive"))
            and "chromadb" not in p.parts}


def _upload(test_client, name: str, data: bytes, what: str):
    with bounded(60, what):
        return test_client.post("/api/upload",
                                files={"file": (name, data, "application/octet-stream")})


def _check(root: Path, before_rows: dict, before_outside: set, response, what: str) -> None:
    import hashlib

    assert response.status_code != 500, f"500: {response.text[:300]}; {what}"
    assert response.status_code in ALLOWED | {422}, f"{response.status_code}; {what}"
    rows = _rows()
    new = set(rows) - set(before_rows)
    assert set(before_rows) <= set(rows), f"a row went missing: {what}"
    body = response.json() if response.status_code == 200 else {}
    if response.status_code == 200 and not body.get("duplicate_of"):
        assert new == {body["artifact_id"]}, f"accepted, rows added {new}: {what}"
    else:
        assert not new, f"refused or duplicate, yet rows added {new}: {what}"
    expected_files = set()
    for artifact_id, (relative, artifact_type, size, digest) in rows.items():
        path = kinds.root_for(artifact_type) / relative
        assert path.is_file(), f"row {artifact_id} has no file: {what}"
        data = path.read_bytes()
        assert len(data) == size and hashlib.sha256(data).hexdigest() == digest, (
            f"row {artifact_id} disagrees with its file: {what}")
        expected_files.add(path.resolve())
    on_disk = {p.resolve() for p in _files(config.artifact_dir())}
    assert on_disk == expected_files, f"files without rows {on_disk - expected_files}: {what}"
    assert _outside(root) == before_outside, (
        f"files written outside the artifact folder {_outside(root) - before_outside}: {what}")
    assert not turn_locks.any_held(), f"a lock is held: {what}"


def _run(test_client, root: Path, name: str, data: bytes, what: str) -> int:
    before_rows, before_outside = _rows(), _outside(root)
    response = _upload(test_client, name, data, what)
    _check(root, before_rows, before_outside, response, what)
    return response.status_code


# --- the tests -------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(SPECIAL))
def test_each_odd_file_gets_a_clean_answer_and_a_consistent_record(client, kind):
    test_client, root = client
    rng = random.Random(SEED + 61)
    name, build = SPECIAL[kind]
    data = build()
    answers = []
    for case, filename in enumerate([name, rng.choice(NAMES) + Path(name).suffix]):
        answers.append(_run(test_client, root, filename, data,
                            f"seed={SEED + 61} kind={kind!r} case={case} name={show(filename)} "
                            f"bytes={len(data):,}"))
    print(f"FUZZ upload {kind}: {answers} {_rows() and _statuses()}")


@pytest.mark.parametrize("name", NAMES + [""], ids=lambda n: f"len{len(n)}-{n[:12]!r}")
def test_each_odd_name_gets_a_clean_answer_and_a_consistent_record(client, name):
    test_client, root = client
    data = f"Ferns, uploaded under the name {name!r}.".encode("utf-8", "surrogatepass")
    before = _rows()
    response = _upload(test_client, name, data, f"name={show(name)}")
    _check(root, before, _outside(root), response, f"name={show(name)}")
    status = response.status_code
    if name == "":
        # An empty filename reaches FastAPI as a plain form field, not a file.
        assert status == 422, status
    elif len(name) <= 300:
        assert status == 200, f"name={show(name)} answered {status}: {response.text[:300]}"
    else:
        # 5,000 characters: the multipart parser refuses the request ("There was an error
        # parsing the body") before ingest runs. A clean refusal; _check saw nothing written.
        assert status in (200, 400), f"name={show(name)} answered {status}"


TRUNCATABLE = {
    "pdf": ("a.pdf", lambda: make_pdf("Ferns unroll their fronds in spring. " * 30)),
    "png": ("a.png", lambda: png_bytes((120, 80))),
    "jpeg": ("a.jpg", lambda: jpeg_bytes((120, 80))),
}


@counts(40, 600)
def test_files_cut_at_random_offsets_get_a_clean_answer(client, count):
    test_client, root = client
    rng = random.Random(SEED + 62)
    statuses: dict[int, int] = {}
    for case in range(count):
        kind = rng.choice(list(TRUNCATABLE))
        name, build = TRUNCATABLE[kind]
        whole = build()
        cut = rng.randint(1, len(whole) - 1)
        data = whole[:cut] + (rng.randbytes(rng.randint(0, 8)) if rng.random() < 0.3 else b"")
        status = _run(test_client, root, name, data,
                      f"seed={SEED + 62} case={case} {kind} cut at {cut} of {len(whole)}")
        statuses[status] = statuses.get(status, 0) + 1
    print(f"FUZZ truncated seed={SEED + 62} count={count}: statuses {statuses}, {_statuses()}")


# --- chunking.finalise_conversation ----------------------------------------------------------


@pytest.fixture
def store(isolated_data_dir, monkeypatch):
    monkeypatch.setattr(chunking.ollama, "embed", _embedding)
    monkeypatch.setattr(ollama, "embed", _embedding)
    vectors.set_vector_store(vectors.NullVectorStore())
    db.init_databases()
    yield db.create_user("Lyle", role="admin")
    vectors.reset_vector_store()


@counts(12, 200)
def test_after_finalise_every_message_lies_inside_a_chunk(store, count):
    rng = random.Random(SEED + 70)
    ceiling = config.embedding_max_input_chars()
    totals = [0, 0]
    for case in range(count):
        conversation = db.start_conversation(store)
        roles = []
        for _ in range(rng.randint(1, 30)):
            role = rng.choice(["user", "assistant", "user", "assistant", "user"])
            size = rng.choice([0, 5, 80, 600, 3000] + ([50_000] if rng.random() < 0.05 else []))
            # No lone surrogates: save_message refuses them (UnicodeEncodeError, nothing written).
            content = "".join(ch for ch in rand_text(rng, size)
                              if not 0xD800 <= ord(ch) <= 0xDFFF)
            db.save_message(conversation, store, role, content)
            roles.append(role[0])
        db.end_conversation(conversation)
        what = f"seed={SEED + 70} case={case} roles={''.join(roles)}"
        with bounded(60, what):
            chunking.finalise_conversation(conversation)
        with db.connection() as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM messages WHERE conversation_id = ? ORDER BY rowid",
                (conversation,))]
            chunks = conn.execute(
                "SELECT text, first_message_id, last_message_id FROM chunks "
                "WHERE conversation_id = ?", (conversation,)).fetchall()
        position = {message_id: i for i, message_id in enumerate(ids)}
        covered = set()
        for text, first, last in chunks:
            assert text, f"an empty chunk: {what}"
            assert len(text) <= ceiling, f"a chunk of {len(text):,} over {ceiling:,}: {what}"
            covered.update(range(position[first], position[last] + 1))
        missing = [ids[i] for i in range(len(ids)) if i not in covered]
        assert not missing, f"{len(missing)} of {len(ids)} messages in no chunk: {what}"
        totals[0] += len(ids)
        totals[1] += len(chunks)
    print(f"FUZZ finalise seed={SEED + 70} count={count}: {totals[0]} messages, "
          f"{totals[1]} chunks")
