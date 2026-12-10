from __future__ import annotations

import contextlib
import fcntl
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

from gphotos_backup.explorer import (
    Explorer,
    SafeHTML,
    search_sql,
)
from gphotos_backup.explorer_web import Handler

# Column names and joins match the catalogs at 51a365a. No real data or Google calls.
GMAIL = """
PRAGMA application_id=1196444993;
PRAGMA user_version=1;
CREATE TABLE account(singleton INTEGER PRIMARY KEY,address TEXT);
CREATE TABLE objects(sha256 TEXT PRIMARY KEY,size INTEGER);
CREATE TABLE versions(message_id TEXT,sha256 TEXT);
CREATE TABLE observations(run_id INTEGER,message_id TEXT,sha256 TEXT,metadata TEXT,
 list_metadata TEXT,provenance TEXT,observed TEXT);
"""
PHOTO = """
CREATE TABLE media(id TEXT PRIMARY KEY,provider_id TEXT,source TEXT,original_name TEXT,
 local_path TEXT,mime_type TEXT,size INTEGER,sha256 TEXT,capture_time TEXT,
 remote_creation_time TEXT,imported_at TEXT,width INTEGER,height INTEGER,duration_seconds REAL,
 download_status TEXT,verification_status TEXT,remote_url TEXT,metadata_provenance TEXT,
 sidecar_path TEXT,error TEXT,attempts INTEGER);
CREATE TABLE runs(id TEXT,command TEXT,started_at TEXT,finished_at TEXT,counters_json TEXT,
 result TEXT,errors_json TEXT);
"""


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def archive_pair(tmp_path: Path) -> tuple[Path, Path, Path]:
    mail = tmp_path / "gmail"
    mail.mkdir(mode=0o700)
    (mail / ".gpb-gmail").mkdir(mode=0o700)
    (mail / ".gpb-gmail/.lock").touch(mode=0o600)
    with contextlib.closing(sqlite3.connect(mail / ".gpb-gmail/catalog.sqlite3")) as db, db:
        db.executescript(GMAIL)
        db.execute("PRAGMA application_id=0x47504D41")
        db.execute("INSERT INTO account VALUES(1,'fixture@example.invalid')")
        for run, mid, subject in (
            (1, "a", "ancienne version"),
            (2, "a", "Facture guitare"),
            (2, "b", "Réponse guitare"),
        ):
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = "Test <amazon@example.invalid>"
            msg["To"] = "fixture@example.invalid"
            msg.set_content("Référence secrète fictive, été")
            msg.add_alternative(
                (
                    "<p>Facture <b>HTML</b></p><script>hostile()</script><img "
                    'src="https://tracker.invalid/pixel">'
                ),
                subtype="html",
            )
            msg.add_attachment(
                b"attachment bytes",
                maintype="application",
                subtype="octet-stream",
                filename="preuve.bin",
            )
            raw = msg.as_bytes()
            sha = digest(raw)
            path = mail / "objects/sha256" / sha[:2] / (sha + ".eml")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            db.execute("INSERT INTO objects VALUES(?,?)", (sha, len(raw)))
            db.execute("INSERT INTO versions VALUES(?,?)", (mid, sha))
            meta = {
                "id": mid,
                "threadId": "thread1",
                "internalDate": "1735689600000",
                "labelIds": ["CATEGORY_PROMOTIONS", "Label_42"],
            }
            db.execute(
                "INSERT INTO observations VALUES(?,?,?,?,?,?,?)",
                (
                    run,
                    mid,
                    sha,
                    json.dumps(meta),
                    "{}",
                    "gmail.messages.get/RAW+list",
                    (f"2025-01-0{run}"),
                ),
            )
    photo = tmp_path / "photos"
    (photo / ".gphotos-backup").mkdir(parents=True)
    (photo / ".gphotos-backup/import.lock").touch()
    (photo / "media").mkdir()
    (photo / "metadata").mkdir()
    media = b"fixture-original"
    (photo / "media/été.jpg").write_bytes(media)
    (photo / "metadata/a.json").write_text(json.dumps({"description": "Vacances en Bretagne"}))
    with contextlib.closing(sqlite3.connect(photo / ".gphotos-backup/state.sqlite3")) as db, db:
        db.executescript(PHOTO)
        db.execute(
            (
                "INSERT INTO media(id,source,original_name,local_path,mime_"
                "type,size,sha256,capture_time,download_status,sidecar_path"
                ",width,height) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"
            ),
            (
                "photo1",
                "takeout",
                "été.jpg",
                "media/été.jpg",
                "image/jpeg",
                len(media),
                digest(media),
                "2024-07-01T10:00:00+00:00",
                "complete",
                "metadata/a.json",
                1920,
                1080,
            ),
        )
        db.execute(
            (
                "INSERT INTO media(id,source,original_name,local_path,mime_"
                "type,size,sha256,download_status) VALUES(?,?,?,?,?,?,?,?)"
            ),
            (
                "picker1",
                "picker",
                "private.jpg",
                "media/private.jpg",
                "image/jpeg",
                1,
                "0" * 64,
                "complete",
            ),
        )
        db.execute(
            "INSERT INTO runs(id,command,started_at,result) "
            "VALUES('run','takeout import','2024-07-01','success')"
        )
    return mail, photo, tmp_path / "state"


def source_hashes(*roots: Path) -> dict[str, str]:
    return {
        str(p): digest(p.read_bytes()) for root in roots for p in root.rglob("*") if p.is_file()
    }


def test_index_search_and_organization(archive_pair: tuple[Path, Path, Path]) -> None:
    mail, photo, state = archive_pair
    before = source_hashes(mail, photo)
    app = Explorer(mail, photo, state)
    app.rebuild()
    with app.connection() as db:
        assert db.execute("SELECT count(*) FROM mail").fetchone()[0] == 3
        assert db.execute("SELECT count(*) FROM mail WHERE latest=1").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM photo").fetchone()[0] == 1
        sql, args = search_sql(
            "mail", "guitare from:amazon has:attachment category:promotions", "", "", False, "date"
        )
        assert len(db.execute("SELECT t.* " + sql, args).fetchall()) == 2
        sql, args = search_sql("mail", "ete subject:facture", "", "", False, "date")
        rows = db.execute("SELECT t.* " + sql, args).fetchall()
        assert len(rows) == 1
        key = rows[0]["id"]
        sql, args = search_sql("photo", "bretagne minwidth:1000 format:jpg", "", "", False, "size")
        assert len(db.execute("SELECT t.* " + sql, args).fetchall()) == 1
    app.set_tag("mail", key, "Personnel", "add")
    app.set_tag("mail", key, "", "favorite")
    app.set_tag("photo", "photo1", "Vacances", "add")
    app.rebuild()
    with app.connection() as db:
        sql, args = search_sql("mail", "", "", "Personnel", True, "date")
        assert len(db.execute("SELECT t.* " + sql, args).fetchall()) == 1
        sql, args = search_sql("photo", "album:Vacances", "", "", False, "date")
        assert len(db.execute("SELECT t.* " + sql, args).fetchall()) == 1
    assert source_hashes(mail, photo) == before


def test_busy_preserves_previous_index(archive_pair: tuple[Path, Path, Path]) -> None:
    mail, photo, state = archive_pair
    app = Explorer(mail, photo, state)
    app.rebuild()
    before = digest(app.index.read_bytes())
    with (mail / ".gpb-gmail/.lock").open("rb") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            app.rebuild()
    assert digest(app.index.read_bytes()) == before
    assert "échouée" in app.status


def test_html_and_mime() -> None:
    parser = SafeHTML()
    parser.feed(
        '<p onclick="evil()">A &lt; B <b>bien</b></p><svg><script>x'
        '()</script></svg><a href="javascript:evil()">lien</a><img '
        'src="https://tracker.invalid">'
    )
    text, rendered = parser.finish()
    assert "A < B" in text and "bien" in text and "lien" in text
    assert "<b>bien</b>" in rendered and "&lt;" in rendered
    for token in ("onclick", "javascript:", "tracker.invalid", "<script", "<svg"):
        assert token not in rendered
    with pytest.raises(ValueError):
        search_sql("mail", "unknown:test", "", "", False, "date")


def test_http_and_export(
    archive_pair: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    mail, photo, state = archive_pair
    app = Explorer(mail, photo, state)
    app.rebuild()
    with app.connection() as db:
        key = db.execute("SELECT id FROM mail WHERE latest=1 AND message_id='a'").fetchone()[0]
    # Exercise the actual HTTP handler and serialize its response in memory. This
    # deliberately works under the repository-wide socket audit guard.
    port = 8782
    base = "/" + app.token + "/"
    origin = f"http://127.0.0.1:{port}"

    def request(
        path: str,
        *,
        method: str = "GET",
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        h = {"Host": f"127.0.0.1:{port}", **(headers or {})}
        payload = urlencode(data).encode() if data is not None else b""
        if data is not None:
            h.update(
                {
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": origin,
                    "Content-Length": str(len(payload)),
                }
            )
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(app=app, server_port=port)
        handler.command = method
        handler.path = path
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"{method} {path} HTTP/1.1"
        handler.headers = BytesParser().parsebytes(
            "\r\n".join(f"{k}: {v}" for k, v in h.items()).encode() + b"\r\n\r\n"
        )
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        (handler.do_GET if method == "GET" else handler.do_POST)()
        raw = handler.wfile.getvalue()
        head, body = raw.split(b"\r\n\r\n", 1)
        status, fields = head.split(b"\r\n", 1)
        return int(status.split()[1]), body, dict(BytesParser().parsebytes(fields).items())

    from gphotos_backup.explorer_labels import merge_labels, publish_cache

    status, page, _ = request(base + "mail")
    assert status == 200 and b"Label_42 (nom inconnu)" in page
    original_index = digest(app.index.read_bytes())
    publish_cache(
        state,
        merge_labels(
            "fixture@example.invalid",
            None,
            {"Label_42": "Famille <privé>"},
        ),
    )
    status, page, _ = request(base + "mail?label=Label_42")
    assert status == 200 and b"Famille &lt;priv" in page
    assert b"Label_42 (nom inconnu)" not in page
    assert b"Facture guitare" in page
    status, page, _ = request(base + "mail/detail?id=" + key)
    assert status == 200 and b"Famille &lt;priv" in page
    assert digest(app.index.read_bytes()) == original_index

    from gphotos_backup.explorer_storage import sender_key

    status, page, _ = request(base + "storage?by=sender")
    assert status == 200 and b"amazon@example.invalid" in page
    assert b"<meter" in page
    query = "senderkey:" + sender_key("Test <amazon@example.invalid>")
    status, page, _ = request(base + "mail?" + urlencode({"q": query}))
    assert status == 200 and b"Facture guitare" in page
    assert b"ancienne version" not in page

    assert b"sender%3Aamazon%40example.invalid" in request(base + "storage?by=sender")[1]
    status, page, _ = request(
        base
        + "mail?"
        + urlencode({"address": "amazon@example.invalid", "direction": "with", "q": "guitare"})
    )
    assert status == 200 and b"Facture guitare" in page
    assert b"with:amazon@example.invalid" in page and b"Correspondant" in page
    assert b"with%3Aamazon%40example.invalid" in page
    status, page, _ = request(base + "mail?" + urlencode({"q": "to:fixture@example.invalid"}))
    assert status == 200 and b"Facture guitare" in page
    assert request(base + "mail?" + urlencode({"address": "bad", "direction": "with"}))[0] == 400

    assert request("/")[0] == 403
    assert request(base, headers={"Host": "evil.invalid"})[0] == 403
    assert request(base, headers={"Origin": "https://evil.invalid"})[0] == 403
    assert (
        request(base + "refresh", method="POST", headers={"Origin": "https://evil.invalid"})[0]
        == 403
    )
    status, page, headers = request(base + "mail?q=guitare")
    assert status == 200 and b"Facture guitare" in page and b"ancienne version" not in page
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    status, page, _ = request(base + "mail/detail?id=" + key)
    assert (
        status == 200
        and b"preuve.bin" in page
        and b"tracker.invalid" not in page
        and b"hostile()" not in page
    )
    assert request(base + "mail/attachment?id=" + key + "&part=0")[1] == b"attachment bytes"
    assert request(base + "photo/preview?id=photo1", headers={"Range": "bytes=0-6"})[:2] == (
        206,
        b"fixture",
    )
    assert request(base + "photo/preview?id=photo1", headers={"Range": "bytes=99-100"})[0] == 416
    assert (
        request(
            base + "organize",
            method="POST",
            data={"kind": "photo", "id": "photo1", "action": "add", "tag": "Famille"},
        )[0]
        == 303
    )
    status, data, _ = request(
        base + "export", method="POST", data={"kind": "photo", "ids": "photo1"}
    )
    assert status == 200
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.read("001/original-été.jpg") == b"fixture-original"
        assert json.loads(z.read("manifest.json"))[0]["sha256"] == digest(b"fixture-original")
        assert "001/metadata.json" in z.namelist()
    # Exercise selection and reading on two distinct pages without a large fixture.
    import gphotos_backup.explorer_web as web
    from gphotos_backup.explorer_ux import index_generation

    original_sources = source_hashes(mail, photo)
    # Browser policy must not turn a legitimate same-origin POST into Origin: null.
    status, _, headers = request(base + "mail")
    assert status == 200 and headers["Referrer-Policy"] == "same-origin"
    assert request(base + "selection", method="POST", headers={"Origin": "null"})[0] == 403
    assert request(base + "selection", method="POST")[0] == 403
    assert (
        request(base + "selection", method="POST", headers={"Origin": "https://evil.invalid"})[0]
        == 403
    )
    status, page, _ = request(base + "mail?q=larger%3A999M")
    assert status == 200 and b"Facture guitare" not in page
    status, page, _ = request(
        base + "mail?" + urlencode({"q": "larger:999M", "larger": "1", "size_unit": "B"})
    )
    assert status == 200 and b"Facture guitare" in page
    assert b"Retirer larger:1" in page and b"larger:999M" not in page

    with monkeypatch.context() as mp:
        mp.setattr(web, "PAGE", 1)
        status, page, _ = request(base + "mail?q=guitare")
        assert status == 200 and b"mail-workspace" in page and b"Filtres avanc" in page
        assert b"Page 1/2" in page
        assert request(base + "contacts")[0] == 200
        cached = app.contact_cache.entries
        assert cached and app.contact_cache.get(app) is cached
        contact_html = request(base + "contacts?q=amazon")[1]
        assert b"amazon@example.invalid" in contact_html
        assert b"fixture@example.invalid" not in contact_html
        with app.connection() as db:
            sql, args = search_sql("mail", "guitare", "", "", False, "date")
            ordered = [str(r[0]) for r in db.execute("SELECT t.id " + sql, args)]
        assert len(ordered) == 2
        first, second = ordered
        generation = index_generation(app.index)
        revision, _, _ = app.mail_selection.view(generation)
        fields = {
            "q": "guitare",
            "sort": "date",
            "page": "1",
            "generation": generation,
            "revision": str(revision),
            "page_id": first,
            "ids": first,
            "open_id": first,
        }
        status, _, headers = request(base + "selection", method="POST", data=fields)
        assert status == 303 and "q=guitare" in headers["Location"]
        assert "open=" + first in headers["Location"]
        status, page, _ = request(headers["Location"])
        assert status == 200 and b"preuve.bin" in page and b"tracker.invalid" not in page
        assert b"mail-reader" in page
        assert request(base + "selection", method="POST", data=fields)[0] == 400
        revision, items, stale = app.mail_selection.view(generation)
        assert set(items) == {first} and not stale
        nav = {**fields, "revision": str(revision), "open_id": "", "action": "next"}
        status, _, headers = request(base + "selection", method="POST", data=nav)
        assert status == 303 and "page=2" in headers["Location"]
        revision, _, _ = app.mail_selection.view(generation)
        save = {
            **nav,
            "page": "2",
            "revision": str(revision),
            "page_id": second,
            "ids": second,
            "action": "save",
        }
        assert request(base + "selection", method="POST", data=save)[0] == 303
        revision, items, stale = app.mail_selection.view(generation)
        assert set(items) == {first, second} and not stale
        export = {**save, "revision": str(revision), "action": "export", "batch": "1"}
        status, data, headers = request(base + "selection", method="POST", data=export)
        assert status == 200 and "gpb-mails-selection-" in headers["Content-Disposition"]
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            records = json.loads(z.read("manifest.json"))
            assert {r["id"] for r in records} == {first, second}
            assert all(digest(z.read(r["file"])) == r["sha256"] for r in records)
        clear = {**export, "action": "clear"}
        assert request(base + "selection", method="POST", data=clear)[0] == 303
        revision, items, _ = app.mail_selection.view(generation)
        assert not items
        invalid = {**fields, "revision": str(revision), "page_id": second, "action": "all"}
        assert request(base + "selection", method="POST", data=invalid)[0] == 400
        all_rows = {**fields, "revision": str(revision), "action": "all", "open_id": ""}
        assert request(base + "selection", method="POST", data=all_rows)[0] == 303
        revision, items, _ = app.mail_selection.view(generation)
        assert set(items) == {first, second}
        # A newly published index cannot retarget a basket or ZIP batch silently.
        import os

        stat = app.index.stat()
        os.utime(app.index, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        assert app.mail_selection.view(index_generation(app.index))[2]
        assert app.contact_cache.get(app) is not cached
        export = {**export, "revision": str(revision)}
        assert request(base + "selection", method="POST", data=export)[0] == 400
        assert b"Index actualis" in request(base + "mail?q=guitare")[1]
        status, _, _ = request(
            base + "selection", method="POST", data={**export, "action": "clear"}
        )
        assert status == 303
        # When an index rebuild holds the lock, browsing uses the existing generation.
        with app.refresh_lock:
            status, page, _ = request(base + "mail?q=guitare&open=" + first)
            assert status == 200 and b"preuve.bin" in page and b"lecture disponible" in page
        status, _, headers = request(
            base + "organize",
            method="POST",
            data={
                "kind": "mail",
                "id": first,
                "action": "favorite",
                "return_workspace": "1",
                "q": "guitare",
                "page": "2",
            },
        )
        assert status == 303 and "q=guitare" in headers["Location"]
        assert "page=2" in headers["Location"] and "open=" + first in headers["Location"]
        assert digest(app.index.read_bytes()) == original_index
        assert source_hashes(mail, photo) == original_sources

    # Replaced original or symlink is rejected rather than leaking an external file.
    (photo / "media/été.jpg").unlink()
    (photo / "media/été.jpg").symlink_to(state / "organisation.sqlite3")
    assert request(base + "photo/raw?id=photo1")[0] == 400


def test_state_inside_archive_refused(archive_pair: tuple[Path, Path, Path]) -> None:
    mail, photo, _ = archive_pair
    with pytest.raises(ValueError):
        Explorer(mail, photo, mail / "index")
    assert not (mail / "index").exists()
