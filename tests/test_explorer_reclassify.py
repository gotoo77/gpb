from __future__ import annotations

import contextlib
import fcntl
import json
import sqlite3
from pathlib import Path

import pytest

from gphotos_backup.explorer_attachments import SCHEMA, family_from_metadata, family_of
from gphotos_backup.explorer_reclassify import reclassify


@pytest.fixture
def state(tmp_path: Path) -> Path:
    state = tmp_path / "explorer"
    state.mkdir(mode=0o700)
    (state / ".lock").touch(mode=0o600)
    # The archive does not even need to be present for reclassification.
    roots = json.dumps({"mail": [str(tmp_path / "unmounted-archive"), 1, 2]})
    config = state / "roots.json"
    config.write_text(roots, encoding="utf-8")
    config.chmod(0o600)
    index = state / "index.sqlite3"
    with contextlib.closing(sqlite3.connect(index)) as db, db:
        db.executescript(
            SCHEMA
            + "CREATE TABLE info(key TEXT PRIMARY KEY,value TEXT NOT NULL);"
            + "CREATE TABLE mail(id TEXT PRIMARY KEY,subject TEXT);"
            + "CREATE VIRTUAL TABLE mail_fts USING fts5(subject,content='');"
        )
        db.executemany("INSERT INTO info VALUES(?,?)", [("roots", roots), ("indexed_at", "old")])
        db.execute("INSERT INTO mail VALUES('m','Guitare')")
        db.execute("INSERT INTO mail_fts(rowid,subject) VALUES(1,'Guitare')")
        rows = [
            ("m", 0, "slides.PPS", "application/octet-stream", "pps", "other", 42, "a" * 64),
            ("m", 1, "memo.DS2", "application/octet-stream", "ds2", "other", 99, "b" * 64),
            ("m", 2, "invitation", "text/calendar", "", "other", 20, "c" * 64),
            ("m", 3, "code.py", "text/plain", "py", "code", 20, "d" * 64),
            ("m", 4, "mystere.dat", "application/octet-stream", "dat", "other", 1, "e" * 64),
        ]
        db.executemany("INSERT INTO mail_attachment VALUES(?,?,?,?,?,?,?,?)", rows)
    index.chmod(0o600)
    return state


def test_family_mapping() -> None:
    expected = [
        ("slides.PPS", "application/octet-stream", "presentation"),
        ("agenda.ics", "text/plain", "calendar"),
        ("card.vcf", "application/octet-stream", "contact"),
        ("memo.ds2", "application/octet-stream", "audio"),
        ("memo.dss", "application/octet-stream", "audio"),
        ("project.sc2map", "application/octet-stream", "game"),
        ("package.whl", "application/zip", "package"),
        ("code.CSS", "text/plain", "code"),
        ("schema.xml", "application/octet-stream", "structured"),
        ("no-extension", "text/calendar", "calendar"),
        ("no-extension", "application/pkcs7-signature", "signature"),
        ("no-extension", "font/ttf", "font"),
        ("file.unknown", "application/octet-stream", "other"),
        ("picture", "image/jpeg", "image"),
    ]
    for name, mime, family in expected:
        assert family_of(name, mime) == family
    assert family_from_metadata("pps", "application/octet-stream") == "presentation"


def test_metadata_only_publication(state: Path) -> None:
    index = state / "index.sqlite3"
    before = index.read_bytes()
    inode = index.stat().st_ino
    with contextlib.closing(sqlite3.connect(index)) as db:
        original = db.execute(
            "SELECT mail_id,part,name,mime,extension,size,sha FROM mail_attachment ORDER BY part"
        ).fetchall()
    preview = reclassify(state, dry_run=True)
    assert preview["changed"] == 3 and preview["eml_reads"] == 0
    assert index.read_bytes() == before and index.stat().st_ino == inode
    result = reclassify(state)
    assert result["status"] == "published" and result["changed"] == 3
    assert index.stat().st_ino != inode
    with contextlib.closing(sqlite3.connect(index)) as db:
        assert (
            db.execute(
                "SELECT mail_id,part,name,mime,extension,size,sha "
                "FROM mail_attachment ORDER BY part"
            ).fetchall()
            == original
        )
        assert db.execute("SELECT family FROM mail_attachment ORDER BY part").fetchall() == [
            ("presentation",),
            ("audio",),
            ("calendar",),
            ("code",),
            ("other",),
        ]
        assert db.execute("SELECT value FROM info WHERE key='indexed_at'").fetchone() == ("old",)
        assert db.execute(
            "SELECT rowid FROM mail_fts WHERE mail_fts MATCH 'Guitare'"
        ).fetchall() == [(1,)]
    published = index.read_bytes()
    assert reclassify(state)["status"] == "unchanged"
    assert index.read_bytes() == published
    assert not list(state.glob("*.partial*"))


def test_refuses_busy_or_journal(state: Path) -> None:
    index = state / "index.sqlite3"
    before = index.read_bytes()
    with (state / ".lock").open("rb") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="Arrêter Explorer"):
            reclassify(state)
    journal = state / "index.sqlite3-journal"
    journal.touch()
    with pytest.raises(ValueError, match="Journal SQLite"):
        reclassify(state)
    assert journal.exists() and index.read_bytes() == before


def test_failed_publish_preserves_index(state: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    index = state / "index.sqlite3"
    before = index.read_bytes()

    def fail(_source: Path, _destination: Path) -> None:
        raise OSError("synthetic failure")

    monkeypatch.setattr("gphotos_backup.explorer_reclassify.os.replace", fail)
    with pytest.raises(OSError, match="synthetic failure"):
        reclassify(state)
    assert index.read_bytes() == before
    assert not list(state.glob("*.partial*"))
