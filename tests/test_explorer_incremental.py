from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import sqlite3
from email.message import EmailMessage
from pathlib import Path

import pytest

from gphotos_backup import explorer as ex
from gphotos_backup import explorer_incremental as inc

CATALOG = """
PRAGMA application_id=0x47504D41;
PRAGMA user_version=1;
CREATE TABLE account(singleton INTEGER PRIMARY KEY,address TEXT);
CREATE TABLE objects(sha256 TEXT PRIMARY KEY,size INTEGER);
CREATE TABLE versions(message_id TEXT,sha256 TEXT,PRIMARY KEY(message_id,sha256));
CREATE TABLE observations(run_id INTEGER,message_id TEXT,sha256 TEXT,metadata TEXT,
 list_metadata TEXT,provenance TEXT,observed TEXT,PRIMARY KEY(run_id,message_id));
INSERT INTO account VALUES(1,'fixture@example.invalid');
"""


def catalog(root: Path) -> Path:
    return root / ".gpb-gmail/catalog.sqlite3"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def add_mail(root: Path, mid: str, run: int, subject: str) -> str:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = "Alice <alice@example.invalid>"
    msg["To"] = "fixture@example.invalid"
    msg.set_content(f"Contenu {subject} été guitare")
    msg.add_attachment(b"print(42)\n", maintype="text", subtype="plain", filename="code.py")
    raw = msg.as_bytes()
    sha = digest(raw)
    path = root / "objects/sha256" / sha[:2] / (sha + ".eml")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    with contextlib.closing(sqlite3.connect(catalog(root))) as db, db:
        db.execute("INSERT INTO objects VALUES(?,?)", (sha, len(raw)))
        db.execute("INSERT INTO versions VALUES(?,?)", (mid, sha))
    observe(root, mid, run, sha, ["INBOX", "Label_1"])
    return sha


def observe(root: Path, mid: str, run: int, sha: str, labels: list[str] | None) -> None:
    meta = {"threadId": f"thread-{run}", "internalDate": str(1735689600000 + run * 1000)}
    metadata: dict[str, object] = dict(meta)
    if labels is not None:
        metadata["labelIds"] = labels
    with contextlib.closing(sqlite3.connect(catalog(root))) as db, db:
        db.execute(
            "INSERT INTO observations VALUES(?,?,?,?,?,?,?)",
            (run, mid, sha, json.dumps(metadata), "{}", "fixture", str(run)),
        )


@pytest.fixture
def indexed(tmp_path: Path) -> tuple[Path, ex.Explorer, dict[str, str]]:
    root = tmp_path / "mail"
    root.mkdir(mode=0o700)
    (root / ".gpb-gmail").mkdir(mode=0o700)
    (root / ".gpb-gmail/.lock").touch(mode=0o600)
    with contextlib.closing(sqlite3.connect(catalog(root))) as db, db:
        db.executescript(CATALOG)
    keys = {
        "a1": add_mail(root, "a", 1, "ancienne"),
        "a2": add_mail(root, "a", 2, "nouvelle"),
        "b": add_mail(root, "b", 2, "réponse"),
    }
    app = ex.Explorer(root, None, tmp_path / "state")
    app.rebuild()
    (app.state / ".lock").touch(mode=0o600)
    return root, app, keys


def source_hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): digest(path.read_bytes())
        for path in root.rglob("*")
        if path.is_file()
    }


def equivalent(app: ex.Explorer, reference: ex.Explorer) -> None:
    with app.connection() as left, reference.connection() as right:
        for query in (
            "SELECT * FROM mail ORDER BY id",
            "SELECT * FROM mail_label ORDER BY id,label",
            "SELECT * FROM mail_attachment ORDER BY mail_id,part",
        ):
            assert left.execute(query).fetchall() == right.execute(query).fetchall()
        for term in ("guitare", "été", "code", "ancienne", "nouvelle", "réponse", "ajoutée"):
            sql = (
                "SELECT m.id FROM mail m JOIN mail_fts f ON m.rowid=f.rowid "
                "WHERE mail_fts MATCH ? ORDER BY m.id"
            )
            assert left.execute(sql, (term,)).fetchall() == right.execute(sql, (term,)).fetchall()
        for query in ("guitare", "version:all guitare", "attachment:code", "label:SENT"):
            sql, params = ex.search_sql("mail", query, "", "", False, "date")
            assert (
                left.execute("SELECT t.id " + sql, params).fetchall()
                == right.execute("SELECT t.id " + sql, params).fetchall()
            )


def test_unchanged_legacy_without_eml_reads(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, app, _ = indexed
    with contextlib.closing(sqlite3.connect(app.index)) as db, db:
        db.execute("DELETE FROM info WHERE key='mail_index_contract'")
    before = source_hashes(root)
    original = app.index.read_bytes()
    org = app.org.read_bytes()

    def forbidden(*args: object) -> bytes:
        raise AssertionError("Existing EML must not be read")

    monkeypatch.setattr(ex, "mail_bytes", forbidden)
    preview = inc.incremental(app.state, dry_run=True)
    actual = inc.incremental(app.state)
    assert preview["status"] == "dry_run" and actual["status"] == "unchanged"
    assert actual["eml_reads"] == 0 and actual["reused_versions"] == 3
    assert actual["metadata_changed"] == 0 and actual["legacy_unstamped"] is True
    assert app.index.read_bytes() == original and app.org.read_bytes() == org
    assert source_hashes(root) == before


def test_metadata_only_and_missing_labels(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root, app, keys = indexed
    observe(root, "a", 3, keys["a2"], None)
    observe(root, "b", 3, keys["b"], ["SENT"])
    before = source_hashes(root)
    original_read = ex.mail_bytes

    def forbidden(*args: object) -> bytes:
        raise AssertionError("Metadata-only update must not read EML")

    monkeypatch.setattr(ex, "mail_bytes", forbidden)
    result = inc.incremental(app.state)
    assert result["status"] == "published" and result["metadata_changed"] == 2
    assert result["eml_reads"] == 0 and result["new_versions"] == 0
    assert source_hashes(root) == before
    with app.connection() as db:
        assert (
            db.execute("SELECT labels,warning FROM mail WHERE sha=?", (keys["a2"],))
            .fetchone()["warning"]
            .endswith(ex.MISSING_LABELS_WARNING)
        )
        assert db.execute("SELECT count(*) FROM mail_label WHERE label='SENT'").fetchone()[0] == 1
    monkeypatch.setattr(ex, "mail_bytes", original_read)
    reference = ex.Explorer(root, None, tmp_path / "reference")
    reference.rebuild()
    equivalent(app, reference)
    observe(root, "a", 4, keys["a2"], ["INBOX"])
    monkeypatch.setattr(ex, "mail_bytes", forbidden)
    assert inc.incremental(app.state)["eml_reads"] == 0
    with app.connection() as db:
        assert (
            db.execute("SELECT warning FROM mail WHERE sha=?", (keys["a2"],)).fetchone()["warning"]
            == ""
        )


def test_append_new_version_and_mail_equivalent(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root, app, keys = indexed
    with app.connection() as db:
        prior_rowids = {r["id"]: r["rowid"] for r in db.execute("SELECT id,rowid FROM mail")}
    app.set_tag("mail", ex.object_id("a", keys["a2"]), "protected", "add")
    org = app.org.read_bytes()
    sha_a3 = add_mail(root, "a", 3, "ajoutée")
    sha_c = add_mail(root, "c", 3, "nouveau message")
    before = source_hashes(root)
    reads: list[str] = []
    original_read = ex.mail_bytes

    def counted(root: Path, path: str, sha: str, size: int) -> bytes:
        reads.append(sha)
        return original_read(root, path, sha, size)

    monkeypatch.setattr(ex, "mail_bytes", counted)
    preview = inc.incremental(app.state, dry_run=True)
    assert preview["new_versions"] == 2 and reads == []
    result = inc.incremental(app.state)
    assert result["status"] == "published" and result["eml_reads"] == 2
    assert set(reads) == {sha_a3, sha_c} and len(reads) == 2
    with app.connection() as db:
        actual = {r["id"]: r["rowid"] for r in db.execute("SELECT id,rowid FROM mail")}
        assert all(actual[key] == rowid for key, rowid in prior_rowids.items())
        latest = db.execute("SELECT sha FROM mail WHERE message_id='a' AND latest=1")
        assert latest.fetchone()[0] == sha_a3
    assert inc.incremental(app.state)["status"] == "unchanged" and len(reads) == 2
    assert source_hashes(root) == before and app.org.read_bytes() == org
    monkeypatch.setattr(ex, "mail_bytes", original_read)
    reference = ex.Explorer(root, None, tmp_path / "reference")
    reference.rebuild()
    equivalent(app, reference)


def test_failure_does_not_publish(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root, app, _ = indexed
    sha = add_mail(root, "c", 3, "ajoutée")
    original = app.index.read_bytes()
    original_read = ex.mail_bytes

    def broken(*args: object) -> bytes:
        raise ValueError("bad EML")

    monkeypatch.setattr(ex, "mail_bytes", broken)
    with pytest.raises(ValueError, match="Nouvel EML non indexé"):
        inc.incremental(app.state)
    assert app.index.read_bytes() == original
    assert not list(app.state.glob("incremental-*"))
    monkeypatch.setattr(ex, "mail_bytes", original_read)
    real_replace = inc.os.replace

    def fail_publish(src: Path, dst: Path) -> None:
        if dst == app.index:
            raise OSError("publication refused")
        real_replace(src, dst)

    monkeypatch.setattr(inc.os, "replace", fail_publish)
    with pytest.raises(OSError, match="publication refused"):
        inc.incremental(app.state)
    assert app.index.read_bytes() == original
    assert not list(app.state.glob("incremental-*"))
    assert (root / "objects/sha256" / sha[:2] / (sha + ".eml")).is_file()


def test_refuses_lock_schema_account_and_removed_version(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
) -> None:
    root, app, keys = indexed
    original = app.index.read_bytes()
    with (app.state / ".lock").open("rb") as lease:
        fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="Arrêter Explorer"):
            inc.incremental(app.state)
    with contextlib.closing(sqlite3.connect(catalog(root))) as db, db:
        db.execute("UPDATE account SET address='wrong@example.invalid'")
    with pytest.raises(ValueError, match="Compte Gmail différent"):
        inc.incremental(app.state)
    with contextlib.closing(sqlite3.connect(catalog(root))) as db, db:
        db.execute("UPDATE account SET address='fixture@example.invalid'")
        db.execute("DELETE FROM versions WHERE sha256=?", (keys["b"],))
    with pytest.raises(ValueError, match="version retirée"):
        inc.incremental(app.state)
    assert app.index.read_bytes() == original
    with contextlib.closing(sqlite3.connect(app.index)) as db, db:
        db.execute("UPDATE info SET value='999' WHERE key='mail_index_contract'")
    with pytest.raises(ValueError, match="Version d'index incompatible"):
        inc.incremental(app.state)
    with contextlib.closing(sqlite3.connect(app.index)) as db, db:
        db.execute("ALTER TABLE mail ADD COLUMN incompatible TEXT")
    with pytest.raises(ValueError, match="Schéma d'index incompatible"):
        inc.incremental(app.state)


def test_refuses_stale_classification_and_unindexed_eml(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
) -> None:
    _, app, _ = indexed
    with contextlib.closing(sqlite3.connect(app.index)) as db, db:
        db.execute("UPDATE mail_attachment SET family='other'")
    before = app.index.read_bytes()
    with pytest.raises(ValueError, match="Classification obsolète"):
        inc.incremental(app.state)
    assert app.index.read_bytes() == before
    with contextlib.closing(sqlite3.connect(app.index)) as db, db:
        db.execute("UPDATE mail_attachment SET family='code'")
        db.execute("UPDATE mail SET warning='EML non indexé (ValueError)'")
    before = app.index.read_bytes()
    with pytest.raises(ValueError, match="Ancien EML non indexé"):
        inc.incremental(app.state)
    assert app.index.read_bytes() == before


def test_gmail_snapshot_lock(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
) -> None:
    root, app, _ = indexed
    original = app.index.read_bytes()
    with (root / ".gpb-gmail/.lock").open("rb") as lease:
        fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            inc.incremental(app.state)
    assert app.index.read_bytes() == original


def test_mixed_index_preserves_photos(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root, _, _ = indexed
    photo = tmp_path / "photos"
    photo.mkdir()
    (photo / ".gphotos-backup").mkdir()
    (photo / ".gphotos-backup/import.lock").touch()
    (photo / "media").mkdir()
    payload = b"fixture-original"
    (photo / "media/photo.jpg").write_bytes(payload)
    with contextlib.closing(sqlite3.connect(photo / ".gphotos-backup/state.sqlite3")) as db, db:
        db.executescript("""
            CREATE TABLE media(id TEXT PRIMARY KEY,source TEXT,download_status TEXT,
                sidecar_path TEXT,local_path TEXT,size INTEGER,original_name TEXT,mime_type TEXT,
                sha256 TEXT,capture_time TEXT,width INTEGER,height INTEGER,duration_seconds REAL);
            CREATE TABLE runs(id TEXT,command TEXT,started_at TEXT,finished_at TEXT,result TEXT);
        """)
        db.execute(
            "INSERT INTO media VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "p",
                "takeout",
                "complete",
                "",
                "media/photo.jpg",
                len(payload),
                "photo.jpg",
                "image/jpeg",
                digest(payload),
                "2026-01-01",
                10,
                10,
                None,
            ),
        )
    app = ex.Explorer(root, photo, tmp_path / "mixed")
    app.rebuild()
    (app.state / ".lock").touch(mode=0o600)
    search = "SELECT rowid FROM photo_fts WHERE photo_fts MATCH 'photo'"
    with app.connection() as db:
        photo_rows = db.execute("SELECT rowid,* FROM photo").fetchall()
        photo_fts = db.execute(search).fetchall()
    photo_hashes = source_hashes(photo)
    add_mail(root, "new", 3, "ajoutée")
    real_snapshot = inc.snapshot

    def gmail_only(path: Path, kind: str) -> object:
        assert path == root and kind == "mail"
        return real_snapshot(path, kind)

    monkeypatch.setattr(inc, "snapshot", gmail_only)
    result = inc.incremental(app.state)
    assert result["photos"] == "unchanged" and result["eml_reads"] == 1
    with app.connection() as db:
        assert db.execute("SELECT rowid,* FROM photo").fetchall() == photo_rows
        assert db.execute(search).fetchall() == photo_fts
    assert source_hashes(photo) == photo_hashes


def test_old_version_observed_again_becomes_latest_without_reading(
    indexed: tuple[Path, ex.Explorer, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    root, app, keys = indexed
    observe(root, "a", 3, keys["a1"], ["SENT"])
    original_read = ex.mail_bytes

    def forbidden(*args: object) -> bytes:
        raise AssertionError("Existing version must not be reread")

    monkeypatch.setattr(ex, "mail_bytes", forbidden)
    result = inc.incremental(app.state)
    assert result["new_versions"] == 0 and result["metadata_changed"] == 2
    assert result["eml_reads"] == 0
    with app.connection() as db:
        latest = db.execute("SELECT sha FROM mail WHERE message_id='a' AND latest=1")
        assert latest.fetchone()[0] == keys["a1"]
    monkeypatch.setattr(ex, "mail_bytes", original_read)
    reference = ex.Explorer(root, None, tmp_path / "reference")
    reference.rebuild()
    equivalent(app, reference)


def test_live_refresh_under_server_lease(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, app, keys = indexed
    before = app.index.read_bytes()
    original_read = ex.mail_bytes
    reads: list[str] = []

    def tracked(root: Path, path: str, sha: str, size: int) -> bytes:
        reads.append(sha)
        return original_read(root, path, sha, size)

    monkeypatch.setattr(ex, "mail_bytes", tracked)
    with (app.state / ".lock").open("rb") as lease:
        fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        app.refresh()
        assert "Index inchangé" in app.status and "0 EML lus" in app.status
        assert app.index.read_bytes() == before and not reads
        observe(root, "b", 3, keys["b"], ["SENT"])
        new_sha = add_mail(root, "new", 3, "ajoutée")
        app.refresh()
        assert reads == [new_sha]
        assert "1 nouvelles versions" in app.status and "1 métadonnées" in app.status
        assert "3 versions réutilisées" in app.status and "1 EML lus" in app.status
        with app.connection() as db:
            assert db.execute("SELECT count(*) FROM mail").fetchone()[0] == 4
        with pytest.raises(ValueError, match="Arrêter Explorer"):
            inc.incremental(app.state)
        reads.clear()
        app.rebuild()
        assert len(reads) == 4


def test_live_refresh_no_fallback_on_failure(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, app, _ = indexed
    before = app.index.read_bytes()

    def incompatible(*args: object) -> dict[str, object]:
        raise ValueError("incompatible")

    def forbidden(*args: object) -> bytes:
        raise AssertionError("Implicit rebuild")

    monkeypatch.setattr(inc, "_locked_incremental", incompatible)
    monkeypatch.setattr(ex, "mail_bytes", forbidden)
    with pytest.raises(ValueError, match="incompatible"):
        app.refresh()
    assert "échouée" in app.status and "ancienne génération conservée" in app.status
    assert app.index.read_bytes() == before and not app.refresh_lock.locked()


def test_background_job_exclusion_and_shutdown(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    _, app, _ = indexed
    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    modes: list[bool] = []

    def worker(*, full: bool) -> None:
        modes.append(full)
        entered.set()
        assert release.wait(5)
        completed.set()

    monkeypatch.setattr(app, "_run_index_locked", worker)
    with app.refresh_lock:
        assert not app.start_index_job(full=False)
    assert app.start_index_job(full=False)
    try:
        assert entered.wait(5)
        assert not app.start_index_job(full=True)
        assert app.refresh_lock.locked()
    finally:
        release.set()
        app.finish_index_jobs()
    assert modes == [False] and completed.is_set()
    assert not app.refresh_lock.locked() and not app.start_index_job(full=True)


def test_background_job_full_is_explicit(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, app, _ = indexed
    modes: list[bool] = []

    def worker(*, full: bool) -> None:
        modes.append(full)

    monkeypatch.setattr(app, "_run_index_locked", worker)
    assert app.start_index_job(full=True)
    app.finish_index_jobs()
    assert modes == [True] and not app.refresh_lock.locked()


def test_http_refresh_routes(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    from email.parser import BytesParser
    from types import SimpleNamespace
    from urllib.parse import urlencode

    from gphotos_backup.explorer_web import Handler

    _, app, _ = indexed
    jobs: list[bool] = []

    def start(*, full: bool) -> bool:
        jobs.append(full)
        return True

    monkeypatch.setattr(app, "start_index_job", start)

    def request(route: str, data: dict[str, str] | None = None) -> tuple[int, bytes]:
        path = f"/{app.token}/{route}"
        h = {"Host": "127.0.0.1:8782"}
        payload = b""
        method = "GET"
        if data is not None:
            method = "POST"
            payload = urlencode(data).encode()
            h.update(
                {
                    "Origin": "http://127.0.0.1:8782",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Content-Length": str(len(payload)),
                }
            )
        handler = object.__new__(Handler)
        handler.server = SimpleNamespace(app=app, server_port=8782)
        handler.command = method
        handler.path = path
        handler.request_version = "HTTP/1.1"
        handler.requestline = f"{method} {path} HTTP/1.1"
        headers = "\r\n".join(f"{k}: {v}" for k, v in h.items()) + "\r\n\r\n"
        handler.headers = BytesParser().parsebytes(headers.encode())
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        (handler.do_GET if method == "GET" else handler.do_POST)()
        head, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(head.split()[1]), body

    status, page = request("")
    assert status == 200 and b"Actualiser Gmail" in page
    assert b"Reconstruire int" in page and b'name="confirm"' in page
    assert request("refresh", {"refresh": "1"})[0] == 303 and jobs == [False]
    assert request("rebuild", {"confirm": "0"})[0] == 400 and jobs == [False]
    assert request("rebuild", {"confirm": "1"})[0] == 303 and jobs == [False, True]
    monkeypatch.setattr(app, "start_index_job", lambda **kwargs: False)
    assert request("refresh", {"refresh": "1"})[0] == 400 and jobs == [False, True]


def test_explorer_cli_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from gphotos_backup.cli import app

    flags: list[tuple[bool, bool]] = []

    def serve(
        mail: Path | None,
        photos: Path | None,
        state: Path,
        port: int,
        refresh: bool = False,
        *,
        rebuild: bool = False,
    ) -> None:
        if refresh and rebuild:
            raise ValueError("Choisir --refresh ou --rebuild")
        flags.append((refresh, rebuild))

    monkeypatch.setattr(ex, "serve", serve)
    runner = CliRunner()
    for options, expected in (
        ([], (False, False)),
        (["--refresh"], (True, False)),
        (["--rebuild"], (False, True)),
    ):
        result = runner.invoke(app, ["explorer", "--gmail-archive", "/fixture", *options])
        assert result.exit_code == 0, result.output
        assert flags[-1] == expected
    result = runner.invoke(app, ["explorer", "--refresh", "--rebuild"])
    assert result.exit_code != 0 and len(flags) == 3


def test_serve_dispatch_and_lease(
    indexed: tuple[Path, ex.Explorer, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from gphotos_backup import explorer_web

    root, app, _ = indexed
    modes: list[bool] = []

    def run_locked(instance: ex.Explorer, *, full: bool) -> None:
        assert instance.refresh_lock.locked()
        with (instance.state / ".lock").open("rb") as lease, pytest.raises(BlockingIOError):
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        modes.append(full)

    class NoNetworkServer:
        server_port = 8782

        def __init__(self, instance: ex.Explorer, port: int) -> None:
            self.app = instance
            self.server_port = port

        def __enter__(self) -> NoNetworkServer:
            return self

        def __exit__(self, *args: object) -> None:
            assert self.app._closing

        def serve_forever(self) -> None:
            pass

    monkeypatch.setattr(ex.Explorer, "_run_index_locked", run_locked)
    monkeypatch.setattr(explorer_web, "ExplorerServer", NoNetworkServer)
    ex.serve(root, None, app.state, 8782)
    assert modes == []
    ex.serve(root, None, app.state, 8782, refresh=True)
    assert modes == [False]
    ex.serve(root, None, app.state, 8782, rebuild=True)
    assert modes == [False, True]
    with pytest.raises(ValueError, match="Choisir --refresh ou --rebuild"):
        ex.serve(root, None, app.state, 8782, refresh=True, rebuild=True)
    assert modes == [False, True]
