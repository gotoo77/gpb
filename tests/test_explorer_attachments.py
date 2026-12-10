from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sqlite3
import zipfile
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

from gphotos_backup import explorer_attachments as a
from gphotos_backup.explorer import Explorer, mime_parts, search_sql
from gphotos_backup.explorer_ux import MailQuery, index_generation
from gphotos_backup.explorer_web import Handler


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_mime_metadata_and_filters() -> None:
    msg = EmailMessage()
    msg.set_content("mentions wav and mp3 without relying on filename tokenization")
    msg.add_attachment(b"synthetic mp3", maintype="audio", subtype="mpeg", filename="DEMO.MP3")
    msg.add_attachment(b"pdf", maintype="application", subtype="pdf", filename="report.pdf")
    msg.add_attachment(b"wave", maintype="application", subtype="octet-stream", filename="a.WAV")
    details: list[tuple[str, str, str, str, int, str]] = []
    _, _, _, parts, _ = mime_parts(msg.as_bytes(), details=details)
    assert [r[:4] for r in details] == [
        ("DEMO.MP3", "audio/mpeg", "mp3", "audio"),
        ("report.pdf", "application/pdf", "pdf", "document"),
        ("a.WAV", "application/octet-stream", "wav", "audio"),
    ]
    assert [r[-1] for r in details] == [digest(p[1]) for p in parts]
    assert a.family_of("<x>.ZIP", "application/octet-stream") == "archive"
    assert a.family_of("no-extension", "audio/mpeg") == "audio"
    assert "&lt;x&gt;" in a.card("<x>.mp3", "audio/mpeg", 2, "/local", str)
    view = MailQuery.parse(
        {
            "q": ["attachment:audio filename:mp3"],
            "attachment_family": ["audio"],
            "attachment_ext": ["wav"],
            "edit_filters": ["1"],
        }
    )
    assert view.query == "attachment:audio filename:wav"
    assert 'name="attachment_family"' in view.filter_tools(lambda p, **q: p)


@pytest.fixture
def app(tmp_path: Path) -> Explorer:
    mail = tmp_path / "gmail"
    mail.mkdir(mode=0o700)
    meta = mail / ".gpb-gmail"
    meta.mkdir(mode=0o700)
    (meta / ".lock").touch(mode=0o600)
    with contextlib.closing(sqlite3.connect(meta / "catalog.sqlite3")) as db, db:
        db.executescript("""
        PRAGMA application_id=0x47504D41;
        PRAGMA user_version=1;
        CREATE TABLE account(singleton INTEGER PRIMARY KEY,address TEXT);
        CREATE TABLE objects(sha256 TEXT PRIMARY KEY,size INTEGER);
        CREATE TABLE versions(message_id TEXT,sha256 TEXT);
        CREATE TABLE observations(run_id INTEGER,message_id TEXT,sha256 TEXT,metadata TEXT,
         list_metadata TEXT,provenance TEXT,observed TEXT);
        INSERT INTO account VALUES(1,'fixture@example.invalid');
        """)
        for run, mid, content, format_name in (
            (1, "a", b"obsolete", "old.mp3"),
            (2, "a", b"same-audio", "../demo.MP3"),
            (2, "b", b"same-audio", "demo.MP3"),
            (2, "c", b"wav-audio", "record.wav"),
        ):
            msg = EmailMessage()
            msg["Subject"] = "audio fixture"
            msg["From"] = "fixture@example.invalid"
            msg["To"] = "other@example.invalid"
            msg.set_content("PDF and mp3 words in the body")
            msg.add_attachment(content, maintype="audio", subtype="mpeg", filename=format_name)
            msg.add_attachment(
                b"unwanted pdf", maintype="application", subtype="pdf", filename="report.pdf"
            )
            raw = msg.as_bytes()
            sha = digest(raw)
            file = mail / "objects/sha256" / sha[:2] / (sha + ".eml")
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(raw)
            db.execute("INSERT INTO objects VALUES(?,?)", (sha, len(raw)))
            db.execute("INSERT INTO versions VALUES(?,?)", (mid, sha))
            metadata = {"id": mid, "internalDate": "1735689600000", "labelIds": []}
            db.execute(
                "INSERT INTO observations VALUES(?,?,?,?,?,?,?)",
                (
                    run,
                    mid,
                    sha,
                    json.dumps(metadata),
                    "{}",
                    "fixture",
                    str(run),
                ),
            )
    explorer = Explorer(mail, None, tmp_path / "state")
    explorer.rebuild()
    return explorer


def request(
    app: Explorer,
    path: str,
    data: dict[str, str] | None = None,
    origin: str = "http://127.0.0.1:8782",
) -> tuple[int, bytes]:
    handler = object.__new__(Handler)
    handler.server = SimpleNamespace(app=app, server_port=8782)
    handler.command = "POST" if data is not None else "GET"
    handler.path = "/" + app.token + "/" + path
    handler.request_version = "HTTP/1.1"
    handler.requestline = f"{handler.command} {handler.path} HTTP/1.1"
    payload = urlencode(data).encode() if data is not None else b""
    headers = "Host: 127.0.0.1:8782\r\n"
    if data is not None:
        headers += (
            f"Origin: {origin}\r\nContent-Type: application/x-www-form-urlencoded\r\n"
            f"Content-Length: {len(payload)}\r\n"
        )
    handler.headers = BytesParser().parsebytes((headers + "\r\n").encode())
    handler.rfile = io.BytesIO(payload)
    handler.wfile = io.BytesIO()
    (handler.do_POST if data is not None else handler.do_GET)()
    head, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), body


def test_filtered_download_all_and_dedup(app: Explorer) -> None:
    roots = app.roots["mail"]
    before = {p: digest(p.read_bytes()) for p in roots.rglob("*") if p.is_file()}
    q = {"family": ["audio"], "ext": ["mp3"]}
    values = a.filters(q)
    with app.connection() as db:
        assert db.execute("SELECT count(*) FROM mail_attachment").fetchone()[0] == 8
        rows = a.file_rows(db, values)
        assert len(rows) == 2 and all(r["extension"] == "mp3" for r in rows)
        sql, args = search_sql("mail", "attachment:audio filename:mp3", "", "", False, "date")
        assert len(db.execute("SELECT t.id " + sql, args).fetchall()) == 2
        sql, args = search_sql("mail", "attachment:audio filename:pdf", "", "", False, "date")
        assert db.execute("SELECT t.id " + sql, args).fetchall() == []
        assert len(a.icons_for(db, [r["mail_id"] for r in rows])) == 2
        scoped = a.filters({"mail_q": ["attachment:audio filename:mp3"]})
        assert [r["sha"] for r in a.file_rows(db, scoped)] == [r["sha"] for r in rows]
    status, page = request(app, "attachments?" + urlencode({"family": "audio", "ext": "mp3"}))
    assert status == 200 and b"2 fichiers" in page and b"Tout t" in page
    assert b"report.pdf" not in page and b"old.mp3" not in page and b"record.wav" not in page
    fields = {
        **values,
        "generation": index_generation(app.index),
        "signature": a.signature(rows, values),
        "batch": "1",
    }
    assert request(app, "attachments/export", fields, origin="null")[0] == 403
    status, data = request(app, "attachments/export", fields)
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        records = json.loads(z.read("manifest.json"))["files"]
        assert len(records) == 2
        assert len({r["file"] for r in records}) == 2
        assert all("/" not in r["file"] for r in records)
        assert all(z.read(r["file"]) == b"same-audio" for r in records)
        assert all(digest(z.read(r["file"])) == r["sha256"] for r in records)
    unique = {**values, "unique": "1"}
    status, data = request(
        app,
        "attachments/export",
        {
            **fields,
            **unique,
            "signature": a.signature(rows, unique),
        },
    )
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        records = json.loads(z.read("manifest.json"))["files"]
        assert len(records) == 1 and len(records[0]["origins"]) == 2
    assert request(app, "attachments/export", {**fields, "generation": "stale"})[0] == 400
    key, part = rows[0]["mail_id"], rows[0]["part"]
    assert request(app, f"attachments/preview?id={key}&part={part}") == (200, b"same-audio")
    assert request(app, f"attachments/preview?id={key}&part=1")[0] == 400
    status, mail_page = request(app, "mail?q=attachment%3Aaudio+filename%3Amp3")
    assert status == 200 and b"mail_q=attachment%3Aaudio+filename%3Amp3" in mail_page
    status, body = request(app, f"mail/detail?id={key}")
    assert status == 200 and "🎵".encode() in body and b"MP3" in body
    assert before == {p: digest(p.read_bytes()) for p in roots.rglob("*") if p.is_file()}
    # Corrupted EML cannot produce a successful ZIP response.
    (roots / rows[0]["path"]).write_bytes(b"corrupt")
    assert request(app, "attachments/export", fields)[0] == 400


def test_export_batch_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(a, "BATCH_BYTES", 10)
    monkeypatch.setattr(a, "BATCH_FILES", 2)
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE fixture(size INTEGER)")
        db.executemany("INSERT INTO fixture VALUES(?)", [(6,), (5,), (1,), (1,)])
        rows = db.execute("SELECT size FROM fixture").fetchall()
    lots = a.batches([[row] for row in rows])
    assert [len(lot) for lot in lots] == [1, 2, 1]
    assert [sum(g[0]["size"] for g in lot) for lot in lots] == [6, 6, 1]


def test_attachment_selection_and_scoped_export(
    app: Explorer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(a, "PAGE_SIZES", (1, 50, 100, 250, 500))
    monkeypatch.setattr(a, "BATCH_FILES", 1)
    values = a.filters({"family": ["audio"], "ext": ["mp3"]})
    with app.connection() as db:
        rows = a.file_rows(db, values)
    generation = index_generation(app.index)
    sig = a.signature(rows, values)
    basket = app.attachment_selection
    scope = a.selection_scope(generation, sig)
    revision, _, _ = basket.view(scope)
    fields = {
        **values,
        "generation": generation,
        "signature": sig,
        "revision": str(revision),
        "sort": "date",
        "per_page": "1",
        "page": "1",
        "action": "nav:2",
        "checked": "0",
    }
    status, page = request(app, "attachments?family=audio&ext=mp3&per_page=1")
    assert status == 200 and b"Page 1/2" in page and b"attachment-preview" in page
    assert page.count(b'name="checked"') == 1
    assert b'data-preview="audio"' in page
    assert b'aria-label="Aper' in page
    assert b'attachment-export" open' not in page
    assert request(app, "attachments/select", fields, origin="null")[0] == 403
    assert request(app, "attachments/select", {**fields, "checked": "1"})[0] == 400
    assert request(app, "attachments/select", fields)[0] == 303
    revision, items, stale = basket.view(scope)
    assert not stale and list(items) == [a.group_key([rows[0]], False)]
    assert request(app, "attachments/select", fields)[0] == 400
    status, page = request(app, "attachments?family=audio&ext=mp3&per_page=1&page=2")
    assert status == 200 and b"Page 2/2" in page and b'data-other-count="1"' in page
    fields.update(page="2", revision=str(revision), action="prepare")
    assert request(app, "attachments/select", fields)[0] == 303
    revision, items, _ = basket.view(scope)
    assert len(items) == 2
    status, page = request(app, "attachments?family=audio&ext=mp3&per_page=1&page=2&show_export=1")
    assert status == 200 and b'attachment-export" open' in page
    assert b"Page courante" in page and b"Tous les r" in page
    assert b"2 lots" in page
    export_fields = {**fields, "revision": str(revision), "scope": "selected", "batch": "2"}
    status, data = request(app, "attachments/export", export_fields)
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["scope"] == "selected" and manifest["batches"] == 2
        assert manifest["files"][0]["origins"][0]["mail_id"] == rows[1]["mail_id"]
    status, data = request(
        app, "attachments/export", {**export_fields, "scope": "page", "batch": "1"}
    )
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["scope"] == "page" and manifest["batches"] == 1
        assert manifest["files"][0]["origins"][0]["mail_id"] == rows[1]["mail_id"]
    # Uncheck the current page; the first page remains selected.
    unchecked = {k: v for k, v in fields.items() if k != "checked"}
    unchecked.update(revision=str(revision), action="save")
    assert request(app, "attachments/select", unchecked)[0] == 303
    assert request(app, "attachments/export", export_fields)[0] == 400
    revision, items, _ = basket.view(scope)
    assert list(items) == [a.group_key([rows[0]], False)]
    status, data = request(
        app, "attachments/export", {**export_fields, "revision": str(revision), "batch": "1"}
    )
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        manifest = json.loads(z.read("manifest.json"))
        assert len(manifest["files"]) == 1 and manifest["batches"] == 1
        assert manifest["files"][0]["origins"][0]["mail_id"] == rows[0]["mail_id"]
    # Different filters cannot silently reinterpret selected occurrence identities.
    status, page = request(app, "attachments?family=document")
    assert status == 200 and b"autre recherche" in page
    assert request(app, "attachments/export", {**export_fields, "ext": "wav"})[0] == 400


def test_attachment_page_sizes_and_order(app: Explorer) -> None:
    values = a.filters({})
    with app.connection() as db:
        rows = a.file_rows(db, values)
    groups = a.ordered_groups(rows, False, "size")
    assert [a.group_size(g) for g in groups] == sorted((int(r["size"]) for r in rows), reverse=True)
    assert a.view_options({"per_page": ["500"]}) == ("date", 500, 1)
    with pytest.raises(ValueError):
        a.view_options({"per_page": ["501"]})
    visible, number, last = a.page_groups(groups, 2, 100)
    assert number == last == 3 and len(visible) == 2
    assert a.csp_hash() and "'sha256-" not in a.csp_hash()
    handler = object.__new__(Handler)
    payload = urlencode([("checked", str(i)) for i in range(500)]).encode()
    handler.headers = BytesParser().parsebytes(
        (
            "Content-Type: application/x-www-form-urlencoded\r\n"
            f"Content-Length: {len(payload)}\r\n\r\n"
        ).encode()
    )
    handler.rfile = io.BytesIO(payload)
    assert len(handler.post_form(max_fields=550)["checked"]) == 500
    handler.rfile = io.BytesIO(payload)
    with pytest.raises(ValueError):
        handler.post_form()


def test_attachment_size_header_preserves_selection(app: Explorer) -> None:
    values = a.filters({})
    with app.connection() as db:
        rows = a.file_rows(db, values)
    generation = index_generation(app.index)
    sig = a.signature(rows, values)
    scope = a.selection_scope(generation, sig)
    basket = app.attachment_selection
    revision, _, _ = basket.view(scope)
    initial = a.ordered_groups(rows, False, "date")
    expected = a.group_key(initial[0], False)
    fields = {
        **values,
        "generation": generation,
        "signature": sig,
        "revision": str(revision),
        "sort": "date",
        "per_page": "50",
        "page": "1",
        "action": "sort:size",
        "checked": "0",
    }
    status, page = request(app, "attachments")
    assert status == 200 and b'aria-sort="none"' in page
    assert b'value="sort:size"' in page
    assert b'aria-label="S' in page and b">Choix</th>" not in page
    assert request(app, "attachments/select", fields)[0] == 303
    revision, selected, stale = basket.view(scope)
    assert not stale and list(selected) == [expected]
    status, page = request(app, "attachments?sort=size")
    assert status == 200 and b'aria-sort="descending"' in page
    assert b'value="sort:small"' in page
    ordered = a.ordered_groups(rows, False, "size")
    checked = next(i for i, g in enumerate(ordered) if a.group_key(g, False) == expected)
    fields.update(revision=str(revision), sort="size", action="sort:small", checked=str(checked))
    assert request(app, "attachments/select", fields)[0] == 303
    revision, selected, stale = basket.view(scope)
    assert not stale and list(selected) == [expected]
    status, page = request(app, "attachments?sort=small")
    assert status == 200 and b'aria-sort="ascending"' in page
    assert b'value="sort:size"' in page
    fields.update(revision=str(revision), action="sort:invalid")
    assert request(app, "attachments/select", fields)[0] == 400
    assert basket.view(scope) == (revision, selected, False)


def test_mail_reader_previews_and_display_mode(app: Explorer) -> None:
    with app.connection() as db:
        row = db.execute("SELECT id FROM mail WHERE latest=1 AND message_id='a'").fetchone()
    assert row is not None
    key = row[0]
    before = digest(app.index.read_bytes())
    for preferred in (True, False):
        app.accept_html_render = preferred
        for path in (f"mail/detail?id={key}", f"mail?open={key}"):
            status, body = request(app, path)
            assert status == 200
            assert b"mail-detail-workspace" in body
            assert body.count(b'id="attachment-preview"') == 1
            assert body.count(b'data-preview="audio"') == 1
            assert b"attachments/preview?" in body
            assert b'data-preview="application"' not in body
            assert body.count(b"<script>") == 1
            mode = b"rich" if preferred else b"plain"
            assert b'id="gpb-render-' + mode + b'" checked' in body
    assert request(app, f"attachments/preview?id={key}&part=0") == (200, b"same-audio")
    assert request(app, f"attachments/preview?id={key}&part=1")[0] == 400
    assert digest(app.index.read_bytes()) == before
