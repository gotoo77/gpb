from __future__ import annotations

import errno
import hashlib
import json
import os
import sqlite3

import pytest
from test_gmail_acquisition import Mailbox, install, invoke, message, modules, rows


@pytest.fixture
def archive(tmp_path):
    _, storage, _ = modules()
    root = tmp_path / "archive"
    storage.initialize(root)
    return root


def acquire(root, tmp_path, monkeypatch):
    _, _, sync = modules()
    install(monkeypatch, tmp_path, Mailbox())
    assert sync.synchronize(root, limit=None)["status"] == "complete"


def test_initialize_private_local_and_existing_refused(tmp_path):
    root = tmp_path / "archive"
    assert invoke("init", "--archive", root, "--json").exit_code == 0
    before = (root / ".gpb-gmail" / "catalog.sqlite3").read_bytes()
    assert invoke("init", "--archive", root, "--json").exit_code != 0
    assert (root / ".gpb-gmail" / "catalog.sqlite3").read_bytes() == before
    for path in (root, *root.rglob("*")):
        assert path.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)


@pytest.mark.parametrize("kind", ["symlink", "permissions", "fifo", "owner"])
def test_unsafe_root(tmp_path, monkeypatch, kind):
    _, storage, _ = modules()
    root = tmp_path / "unsafe"
    if kind == "symlink":
        root.symlink_to(tmp_path / "missing")
    elif kind == "fifo":
        os.mkfifo(root, 0o600)
    else:
        storage.initialize(root)
        if kind == "permissions":
            root.chmod(0o755)
        else:
            monkeypatch.setattr(os, "getuid", lambda: 99999999)
    assert invoke("verify", "--archive", root, "--json").exit_code != 0


def test_repo_and_existing_photos_or_mbox_refused(tmp_path):
    from pathlib import Path

    assert invoke("init", "--archive", Path.cwd() / "never-created", "--json").exit_code != 0
    for marker in (".gphotos-backup", "state.sqlite3", "sources"):
        root = tmp_path / marker.replace(".", "x")
        root.mkdir(mode=0o700)
        (root / marker).mkdir()
        assert invoke("init", "--archive", root, "--json").exit_code != 0


@pytest.mark.parametrize(
    "damage",
    [
        "hash",
        "missing",
        "orphan",
        "symlink",
        "relation",
        "schema",
        "schema_definition",
        "run",
        "metadata",
        "temp",
    ],
)
def test_verify_detects_without_repair(archive, tmp_path, monkeypatch, damage):
    _, _, _ = modules()
    acquire(archive, tmp_path, monkeypatch)
    obj = next((archive / "objects").rglob("*.eml"))
    catalogue = archive / ".gpb-gmail" / "catalog.sqlite3"
    if damage == "hash":
        obj.write_bytes(b"corrupt")
    elif damage == "missing":
        obj.unlink()
    elif damage == "symlink":
        obj.unlink()
        obj.symlink_to(tmp_path / "absent")
    elif damage == "orphan":
        raw = b"orphan"
        digest = hashlib.sha256(raw).hexdigest()
        path = archive / "objects" / "sha256" / digest[:2] / (digest + ".eml")
        path.parent.mkdir(mode=0o700, exist_ok=True)
        path.write_bytes(raw)
        path.chmod(0o600)
    elif damage == "temp":
        path = archive / ".gpb-gmail" / "tmp" / "leftover"
        path.write_bytes(b"unfinished")
        path.chmod(0o600)
    else:
        with sqlite3.connect(catalogue) as db:
            if damage == "relation":
                db.execute("UPDATE versions SET sha256=?", ("0" * 64,))
            elif damage == "schema":
                db.execute("PRAGMA user_version=999")
            elif damage == "schema_definition":
                db.execute("CREATE TABLE unexpected(x)")
            elif damage == "metadata":
                db.execute("UPDATE observations SET metadata='{}'")
            else:
                db.execute("UPDATE runs SET state='running',finished=NULL")
    before = catalogue.read_bytes()
    result = invoke("verify", "--archive", archive, "--json")
    assert result.exit_code != 0, result.output
    assert catalogue.read_bytes() == before


def test_lock_conflict_and_readers_do_not_mutate(archive):
    _, storage, _ = modules()
    with storage.Archive(archive, write=True):
        for command in ("sync", "verify", "report"):
            args = ["--all"] if command == "sync" else []
            result = invoke(command, "--archive", archive, *args, "--json")
            assert result.exit_code != 0 and "busy" in result.stdout


@pytest.mark.parametrize("failure", ["disk", "installed", "interrupt"])
def test_failure_install_before_commit_and_reuse(archive, tmp_path, monkeypatch, failure):
    _, storage, sync = modules()
    box = Mailbox(
        {None: {"messages": [{"id": "a"}, {"id": "b"}]}},
        {"a": message("a", b"From: a\n\none\n"), "b": message("b", b"From: b\n\ntwo\n")},
    )
    install(monkeypatch, tmp_path, box)
    original = storage.Archive.install
    count = 0

    def fail(self, raw):
        nonlocal count
        count += 1
        if count == 2:
            if failure == "installed":
                original(self, raw)
            if failure == "interrupt":
                raise KeyboardInterrupt()
            raise OSError(errno.ENOSPC, "SENTINEL-disk")
        return original(self, raw)

    monkeypatch.setattr(storage.Archive, "install", fail)
    result = sync.synchronize(archive, limit=2)
    assert result["status"] in {"incomplete", "interrupted"}
    assert rows(archive, "SELECT count(*) FROM versions") == [(1,)]
    assert result["validated"] == 1 and result["examined"] == 2
    monkeypatch.setattr(storage.Archive, "install", original)
    assert sync.synchronize(archive, limit=2)["status"] == "limited"
    assert rows(archive, "SELECT count(*) FROM versions") == [(2,)]
    assert storage.verify(archive)["status"] == "ok"


def test_error_and_report_do_not_leak(archive, tmp_path, monkeypatch, caplog):
    import logging

    import httpx

    caplog.set_level(logging.DEBUG)
    box = Mailbox(contents={"SENTINEL-id": httpx.Response(200, content=b"SENTINEL-raw-response")})
    install(monkeypatch, tmp_path, box)
    result = invoke("sync", "--archive", archive, "--all", "--json")
    assert result.exit_code != 0
    assert json.loads(result.stdout)["status"] == "incomplete"
    assert result.stderr == ""
    assert "SENTINEL" not in result.output + caplog.text
    report = invoke("report", "--archive", archive, "--json")
    assert "SENTINEL" not in report.output
    assert json.loads(report.stdout)["last_run"]["state"] == "incomplete"


def test_archive_inside_other_archive_refused(tmp_path):
    for marker in (".gphotos-backup", "state.sqlite3", ".gpb-gmail"):
        root = tmp_path / marker.replace(".", "x")
        root.mkdir(mode=0o700)
        (root / marker).mkdir()
        result = invoke("init", "--archive", root / "nested", "--json")
        assert result.exit_code != 0
        assert not (root / "nested").exists()


def test_installed_package_still_refuses_current_repository(tmp_path, monkeypatch):
    _, storage, _ = modules()
    repository = tmp_path / "checkout"
    repository.mkdir(mode=0o700)
    (repository / ".git").mkdir()
    monkeypatch.chdir(repository)
    monkeypatch.setattr(
        storage,
        "__file__",
        str(tmp_path / "installed" / "site-packages" / "gphotos_backup" / "gmail_archive.py"),
    )
    with pytest.raises(Exception, match="archive_in_repository"):
        storage.initialize(repository / "archive")
    assert not (repository / "archive").exists()


def test_hot_journal_account_guard_and_recovery(archive, tmp_path, monkeypatch):
    import subprocess
    import sys

    _, storage, sync = modules()
    box = Mailbox()
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(archive, limit=None)["status"] == "complete"
    catalogue = archive / ".gpb-gmail" / "catalog.sqlite3"
    code = """
import os,sqlite3,sys
def deny_network(event,args):
    if event.startswith('socket.'):
        raise RuntimeError('network forbidden')
sys.addaudithook(deny_network)
db=sqlite3.connect(sys.argv[1])
db.execute('PRAGMA cache_size=1')
db.execute('BEGIN IMMEDIATE')
db.execute("UPDATE runs SET state='running',finished=NULL WHERE id=1")
for index in range(1000):
    db.execute('INSERT INTO pages VALUES (1,99,?)',(str(index),))
os._exit(74)
"""
    child = subprocess.run([sys.executable, "-c", code, str(catalogue)], timeout=30)
    assert child.returncode == 74
    journal = catalogue.with_name(catalogue.name + "-journal")
    assert journal.read_bytes()[:8] != b"\x00" * 8
    before = catalogue.read_bytes(), journal.read_bytes()
    assert invoke("verify", "--archive", archive, "--json").exit_code != 0
    assert (catalogue.read_bytes(), journal.read_bytes()) == before
    box.account = "second@example.invalid"
    box.calls.clear()
    with pytest.raises(Exception, match="account_mismatch"):
        sync.synchronize(archive, limit=None)
    assert len(box.calls) == 1
    assert (catalogue.read_bytes(), journal.read_bytes()) == before
    box.account = "SENTINEL-private@example.invalid"
    assert sync.synchronize(archive, limit=None)["status"] == "complete"
    assert not journal.exists()
    assert storage.verify(archive)["status"] == "ok"


def test_wal_rejected_without_shared_memory_creation(archive):
    catalogue = archive / ".gpb-gmail" / "catalog.sqlite3"
    with sqlite3.connect(catalogue) as db:
        db.execute("PRAGMA journal_mode=WAL")
    # Close explicitly: sqlite3 context managers commit but don't close.
    db.close()
    before = catalogue.read_bytes()
    result = invoke("verify", "--archive", archive, "--json")
    assert result.exit_code != 0
    assert catalogue.read_bytes() == before
    assert not catalogue.with_name(catalogue.name + "-shm").exists()


def test_report_progress_can_be_disabled(archive):
    result = invoke("report", "--archive", archive, "--no-progress", "--json")
    assert result.exit_code == 0
    assert result.stderr == ""


def test_installed_package_refuses_target_gpb_checkout_from_elsewhere(tmp_path, monkeypatch):
    _, storage, _ = modules()
    outside = tmp_path / "other-checkout"
    outside.mkdir(mode=0o700)
    (outside / ".git").mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setattr(
        storage,
        "__file__",
        str(tmp_path / "installed" / "site-packages" / "gphotos_backup" / "gmail_archive.py"),
    )
    repository = tmp_path / "gpb-checkout"
    (repository / "src" / "gphotos_backup").mkdir(parents=True, mode=0o700)
    repository.chmod(0o700)
    (repository / ".git").write_text("gitdir: synthetic-unused-worktree")
    with pytest.raises(Exception, match="archive_in_repository"):
        storage.initialize(repository / "archive")
    assert not (repository / "archive").exists()
    # An unrelated Git marker is not evidence that a temporary is inside GPB.
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir(mode=0o700)
    (unrelated / ".git").mkdir()
    assert storage.initialize(unrelated / "archive")["status"] == "ok"
