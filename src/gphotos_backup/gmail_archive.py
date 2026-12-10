"""Private Linux API archive, immutable objects and transactional observations.

No MBOX import, deletion, implicit repair or recovery-manifest implementation.
Cooperating processes obey flock; hostile processes of the same UID are out of scope.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any

from . import gmail_api as api
from .gmail_auth import AuthError, _metadata

APPLICATION_ID = 0x47504D41
VERSION = 1
SCHEMA = """
CREATE TABLE account (singleton INTEGER PRIMARY KEY CHECK(singleton=1), address TEXT NOT NULL);
CREATE TABLE objects (
 sha256 TEXT PRIMARY KEY CHECK(length(sha256)=64), size INTEGER NOT NULL CHECK(size>0)
);
CREATE TABLE versions (
 message_id TEXT NOT NULL, sha256 TEXT NOT NULL REFERENCES objects(sha256),
 PRIMARY KEY(message_id,sha256)
);
CREATE TABLE runs (
 id INTEGER PRIMARY KEY, limit_n INTEGER CHECK(limit_n>0),
 state TEXT NOT NULL CHECK(state IN ('running','interrupted','incomplete','limited','complete')),
 started TEXT NOT NULL, finished TEXT, attempt INTEGER NOT NULL CHECK(attempt>0), error TEXT
);
CREATE TABLE items (
 run_id INTEGER NOT NULL REFERENCES runs(id), message_id TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('pending','ok','error')),
 sha256 TEXT, error TEXT, attempt INTEGER NOT NULL,
 PRIMARY KEY(run_id,message_id),
 FOREIGN KEY(message_id,sha256) REFERENCES versions(message_id,sha256),
 CHECK((state='ok' AND sha256 IS NOT NULL AND error IS NULL)
       OR (state!='ok' AND sha256 IS NULL))
);
CREATE TABLE observations (
 run_id INTEGER NOT NULL, message_id TEXT NOT NULL, sha256 TEXT NOT NULL,
 metadata TEXT NOT NULL, list_metadata TEXT NOT NULL,
 provenance TEXT NOT NULL CHECK(provenance='gmail.messages.get/RAW+list'), observed TEXT NOT NULL,
 PRIMARY KEY(run_id,message_id),
 FOREIGN KEY(run_id,message_id) REFERENCES items(run_id,message_id),
 FOREIGN KEY(message_id,sha256) REFERENCES versions(message_id,sha256)
);
CREATE TABLE pages (
 run_id INTEGER NOT NULL REFERENCES runs(id), attempt INTEGER NOT NULL,
 token_hash TEXT NOT NULL, PRIMARY KEY(run_id,attempt,token_hash)
);
"""
Progress = Callable[[int, int | None, str], None]


def now() -> str:
    return datetime.now(UTC).isoformat()


def digest_name(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise AuthError("catalogue")
    return value


@contextmanager
def directory(parent: int, name: str, *, create: bool = False) -> Iterator[int]:
    if create:
        with suppress(FileExistsError):
            os.mkdir(name, 0o700, dir_fd=parent)
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        _metadata(os.fstat(fd), directory=True)
        yield fd
    finally:
        os.close(fd)


def root_fd(path: Path, *, create: bool = False) -> int:
    if sys.platform != "linux":
        raise AuthError("unsupported_platform")
    # No expanduser/resolve: inspect only the explicitly supplied archive path.
    if not path.is_absolute() or ".." in path.parts or path == Path("/"):
        raise AuthError("archive_path")
    repo = Path(__file__).absolute().parents[2]
    if path.is_relative_to(repo):
        raise AuthError("archive_in_repository")
    # A wheel's module location is no longer the source checkout. Also exclude the
    # working Git repository without invoking git or reading its configuration.
    working = Path.cwd()
    for candidate in (working, *working.parents):
        try:
            (candidate / ".git").lstat()
        except FileNotFoundError:
            continue
        if path.is_relative_to(candidate):
            raise AuthError("archive_in_repository")
        break
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, part in enumerate(path.parts[1:], 1):
            last = index == len(path.parts) - 1
            # A wheel can be invoked elsewhere while targeting a GPB checkout.
            # Unrelated Git roots (including temporary test parents) are allowed.
            with suppress(FileNotFoundError):
                os.stat(".git", dir_fd=fd, follow_symlinks=False)
                source_fd = os.open("src", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    info = os.stat("gphotos_backup", dir_fd=source_fd, follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        raise AuthError("archive_in_repository")
                finally:
                    os.close(source_fd)
            for marker in (".gphotos-backup", "state.sqlite3", ".gpb-gmail"):
                try:
                    os.stat(marker, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                raise AuthError("archive_nested")
            if last and create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        _metadata(os.fstat(fd), directory=True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def inspect_file(fd: int, name: str) -> None:
    _metadata(os.stat(name, dir_fd=fd, follow_symlinks=False))


@cache
def expected_schema() -> list[tuple[str, str, str, str]]:
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(SCHEMA)
        return schema_rows(connection)


def schema_rows(connection: sqlite3.Connection) -> list[tuple[str, str, str, str]]:
    return connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
    ).fetchall()


def check_schema(connection: sqlite3.Connection) -> None:
    if (
        connection.execute("PRAGMA user_version").fetchone()[0] != VERSION
        or connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
        or schema_rows(connection) != expected_schema()
    ):
        raise AuthError("schema")


def initialize(path: Path) -> dict[str, object]:
    fd = root_fd(path, create=True)
    try:
        with os.scandir(fd) as entries:
            if next(entries, None) is not None:
                raise AuthError("archive_not_empty")
        with directory(fd, ".gpb-gmail", create=True) as meta:
            for name in (".lock", "catalog.sqlite3"):
                descriptor = os.open(
                    name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=meta
                )
                os.close(descriptor)
            with directory(meta, "tmp", create=True):
                pass
            with (
                closing(sqlite3.connect(f"/proc/self/fd/{meta}/catalog.sqlite3")) as connection,
                connection,
            ):
                connection.executescript(SCHEMA)
                connection.execute(f"PRAGMA user_version={VERSION}")
                connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
        with (
            directory(fd, "objects", create=True) as objects,
            directory(objects, "sha256", create=True),
        ):
            pass
    finally:
        os.close(fd)
    return {"status": "ok", "operation": "initialized", "purge_ready": False}


class Archive:
    def __init__(self, path: Path, *, write: bool = False):
        self.path = path
        self.write = write
        self.fd = -1
        self.meta = -1
        self.lock_fd = -1
        self.db: sqlite3.Connection | None = None
        self.recovery_needed = False

    def __enter__(self) -> Archive:
        import fcntl

        try:
            self.fd = root_fd(self.path)
            self.meta = os.open(
                ".gpb-gmail", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fd
            )
            _metadata(os.fstat(self.meta), directory=True)
            self.lock_fd = os.open(
                ".lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.meta
            )
            _metadata(os.fstat(self.lock_fd))
            try:
                fcntl.flock(
                    self.lock_fd, (fcntl.LOCK_EX if self.write else fcntl.LOCK_SH) | fcntl.LOCK_NB
                )
            except BlockingIOError:
                raise AuthError("busy") from None
            inspect_file(self.meta, "catalog.sqlite3")
            for name in ("catalog.sqlite3-wal", "catalog.sqlite3-shm"):
                with suppress(FileNotFoundError):
                    inspect_file(self.meta, name)
                    raise AuthError("unsupported_journal")
            descriptor = os.open("catalog.sqlite3", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=self.meta)
            with os.fdopen(descriptor, "rb") as source:
                header = source.read(100)
            if (
                len(header) != 100
                or header[:16] != b"SQLite format 3\x00"
                or header[18:20] != b"\x01\x01"
                or int.from_bytes(header[60:64], "big") != VERSION
                or int.from_bytes(header[68:72], "big") != APPLICATION_ID
            ):
                raise AuthError("schema")
            with suppress(FileNotFoundError):
                inspect_file(self.meta, "catalog.sqlite3-journal")
                self.recovery_needed = True
            if self.recovery_needed and not self.write:
                raise AuthError("recovery_required")
            # Inspect static schema/account without replaying a journal. Only sync,
            # after matching the account, may enable normal SQLite crash recovery.
            self.db = sqlite3.connect(
                f"file:/proc/self/fd/{self.meta}/catalog.sqlite3?mode=ro&immutable=1", uri=True
            )
            self._configure()
            check_schema(self.db)
            return self
        except BaseException:
            self.__exit__()
            raise

    def __exit__(self, *_args: object) -> None:
        if self.db is not None:
            self.db.close()
        for fd in (self.lock_fd, self.meta, self.fd):
            if fd >= 0:
                os.close(fd)

    @property
    def connection(self) -> sqlite3.Connection:
        assert self.db is not None
        return self.db

    def _configure(self) -> None:
        db = self.connection
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-2048")

    def enable_write(self) -> None:
        if not self.write:
            raise AuthError("read_only")
        self.connection.close()
        self.db = sqlite3.connect(
            f"file:/proc/self/fd/{self.meta}/catalog.sqlite3?mode=rw", uri=True
        )
        self._configure()
        check_schema(self.connection)

    @contextmanager
    def bucket(self, digest: str, *, create: bool = False) -> Iterator[int]:
        digest_name(digest)
        with (
            directory(self.fd, "objects") as objects,
            directory(objects, "sha256") as hashes,
            directory(hashes, digest[:2], create=create) as bucket,
        ):
            yield bucket

    def hash_object(self, digest: str) -> tuple[str, int]:
        with self.bucket(digest) as bucket:
            return hash_file(bucket, digest + ".eml")

    def install(self, raw: bytes) -> tuple[str, int]:
        digest = hashlib.sha256(raw).hexdigest()
        size = len(raw)
        with directory(self.meta, "tmp") as temporary, self.bucket(digest, create=True) as bucket:
            name = secrets.token_hex(16)
            fd = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=temporary
            )
            try:
                with os.fdopen(fd, "wb") as target:
                    target.write(raw)
                    target.flush()
                    os.fsync(target.fileno())
                with suppress(FileExistsError):
                    os.link(
                        name,
                        digest + ".eml",
                        src_dir_fd=temporary,
                        dst_dir_fd=bucket,
                        follow_symlinks=False,
                    )
                if hash_file(bucket, digest + ".eml") != (digest, size):
                    raise AuthError("object_mismatch")
            finally:
                os.unlink(name, dir_fd=temporary)
        return digest, size


def hash_file(parent: int, name: str) -> tuple[str, int]:
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    digest = hashlib.sha256()
    size = 0
    with os.fdopen(fd, "rb") as source:
        before = os.fstat(source.fileno())
        _metadata(before)
        if before.st_size > api.MAX_MESSAGE_BYTES:
            raise AuthError("object_size")
        while block := source.read(65536):
            digest.update(block)
            size += len(block)
            if size > api.MAX_MESSAGE_BYTES:
                raise AuthError("object_size")
        after = os.fstat(source.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ctime_ns,
        ):
            raise AuthError("object_changed")
    return digest.hexdigest(), size


def run_summary(db: sqlite3.Connection, run: int) -> dict[str, Any]:
    state, limit_n, error = db.execute(
        "SELECT state,limit_n,error FROM runs WHERE id=?", (run,)
    ).fetchone()
    examined, validated, failed, pending = db.execute(
        "SELECT count(*),coalesce(sum(state='ok'),0),coalesce(sum(state='error'),0),"
        "coalesce(sum(state='pending'),0) FROM items WHERE run_id=?",
        (run,),
    ).fetchone()
    categories = dict(
        db.execute(
            "SELECT error,count(*) FROM items WHERE run_id=? AND error IS NOT NULL GROUP BY error",
            (run,),
        )
    )
    result = {
        "status": state,
        "examined": examined,
        "validated": validated,
        "failed": failed,
        "pending": pending,
        "limit": limit_n,
        "errors": categories,
        "purge_ready": False,
    }
    if error:
        result["error"] = error
    return result


def _report(archive: Archive, progress: Progress = lambda *_: None) -> dict[str, Any]:
    db = archive.connection
    progress(0, 4, "Comptage des objets")
    objects, size = db.execute("SELECT count(*),coalesce(sum(size),0) FROM objects").fetchone()
    progress(1, 4, "Comptage des messages")
    messages = db.execute("SELECT count(DISTINCT message_id) FROM versions").fetchone()[0]
    progress(2, 4, "Comptage des versions")
    versions = db.execute("SELECT count(*) FROM versions").fetchone()[0]
    progress(3, 4, "Lecture du dernier run")
    last = db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    last_run = None
    if last:
        last_run = run_summary(db, last[0])
        last_run["state"] = last_run.pop("status")
    progress(4, 4, "Rapport terminé")
    return {
        "status": "ok",
        "objects": objects,
        "messages": messages,
        "versions": versions,
        "unique_bytes": size,
        "last_run": last_run,
        "coverage": last_run["state"] if last_run else "none",
        "purge_ready": False,
        "portable_recovery": "NOT RUN",
    }


def report(path: Path, *, progress: Progress = lambda *_: None) -> dict[str, Any]:
    with Archive(path) as archive:
        return _report(archive, progress)


def verify(path: Path, *, progress: Progress = lambda *_: None) -> dict[str, Any]:
    issues: dict[str, int] = {}

    def issue(category: str) -> None:
        issues[category] = issues.get(category, 0) + 1

    with Archive(path) as archive:
        db = archive.connection
        result = _report(archive)
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            issue("sqlite_integrity")
        for _row in db.execute("PRAGMA foreign_key_check"):
            issue("relation")
        total = result["objects"]
        for index, (digest, size) in enumerate(db.execute("SELECT sha256,size FROM objects"), 1):
            progress(index, total, "Vérification objet")
            try:
                if archive.hash_object(digest) != (digest, size):
                    issue("object_mismatch")
            except (AuthError, OSError):
                issue("object_unsafe_or_missing")
        for mid, digest in db.execute("SELECT message_id,sha256 FROM versions"):
            try:
                api.opaque(mid)
                digest_name(digest)
            except AuthError:
                issue("version")
        for mid, digest, metadata, listing, provenance in db.execute(
            "SELECT message_id,sha256,metadata,list_metadata,provenance FROM observations"
        ):
            try:
                data = api.json_object(metadata.encode())
                if api.metadata(data, mid) != data or provenance != "gmail.messages.get/RAW+list":
                    raise AuthError("metadata")
                listed = api.json_object(listing.encode())
                if listed.get("id") != mid or set(listed) - {"id", "threadId"}:
                    raise AuthError("metadata")
                api.opaque(listed.get("id"))
                if "threadId" in listed:
                    api.opaque(listed["threadId"])
                digest_name(digest)
            except (AuthError, ValueError, AttributeError):
                issue("metadata")
        for (count,) in db.execute(
            "SELECT count(*) FROM items i LEFT JOIN observations o "
            "ON i.run_id=o.run_id AND i.message_id=o.message_id "
            "WHERE (i.state='ok' AND (o.sha256 IS NULL OR o.sha256!=i.sha256)) "
            "OR (i.state!='ok' AND o.sha256 IS NOT NULL)"
        ):
            if count:
                issue("observation_relation")
        for state, limit_n, finished, examined, unfinished in db.execute(
            "SELECT r.state,r.limit_n,r.finished,count(i.message_id),"
            "coalesce(sum(i.state!='ok'),0) FROM runs r "
            "LEFT JOIN items i ON i.run_id=r.id GROUP BY r.id"
        ):
            if state not in {"complete", "limited"}:
                issue("unfinished_run")
            if (
                (limit_n is not None and examined > limit_n)
                or (state == "complete" and limit_n is not None)
                or (state == "limited" and limit_n is None)
                or (state in {"complete", "limited"} and (unfinished or finished is None))
                or (state == "running" and finished is not None)
            ):
                issue("run_state")
        for (address,) in db.execute("SELECT address FROM account"):
            if not isinstance(address, str) or address.count("@") != 1:
                issue("account")
        if (
            db.execute("SELECT count(*) FROM runs").fetchone()[0]
            and not db.execute("SELECT 1 FROM account").fetchone()
        ):
            issue("account")
        for table, clause in (
            ("objects", "NOT EXISTS (SELECT 1 FROM versions v WHERE v.sha256=objects.sha256)"),
            (
                "versions",
                "NOT EXISTS (SELECT 1 FROM observations o "
                "WHERE o.message_id=versions.message_id AND o.sha256=versions.sha256)",
            ),
        ):
            if db.execute(f"SELECT 1 FROM {table} WHERE {clause} LIMIT 1").fetchone():
                issue("unassociated_record")
        # Walk anchored directories incrementally; never materialize a file/ID set.
        with directory(archive.fd, "objects") as objects, directory(objects, "sha256") as hashes:
            with os.scandir(objects) as entries:
                for entry in entries:
                    if entry.name != "sha256":
                        issue("unexpected_file")
            with os.scandir(hashes) as buckets:
                for bucket in buckets:
                    try:
                        if re.fullmatch(r"[0-9a-f]{2}", bucket.name) is None:
                            raise AuthError("unsafe_file")
                        with (
                            directory(hashes, bucket.name) as bucket_fd,
                            os.scandir(bucket_fd) as entries,
                        ):
                            for entry in entries:
                                digest = entry.name.removesuffix(".eml")
                                try:
                                    digest_name(digest)
                                    if entry.name != digest + ".eml" or digest[:2] != bucket.name:
                                        raise AuthError("unsafe_file")
                                    actual = hash_file(bucket_fd, entry.name)
                                    if actual[0] != digest:
                                        issue("object_mismatch")
                                    if not db.execute(
                                        "SELECT 1 FROM objects WHERE sha256=?", (digest,)
                                    ).fetchone():
                                        issue("orphan")
                                except (AuthError, OSError):
                                    issue("unsafe_object")
                    except (AuthError, OSError):
                        issue("unsafe_directory")
        with directory(archive.meta, "tmp") as temporary, os.scandir(temporary) as entries:
            for _entry in entries:
                issue("temporary_orphan")
        for parent, allowed in (
            (archive.fd, {"objects", ".gpb-gmail"}),
            (archive.meta, {"catalog.sqlite3", ".lock", "tmp"}),
        ):
            with os.scandir(parent) as entries:
                for entry in entries:
                    if entry.name not in allowed:
                        issue("unexpected_file")
        result.update(
            status="error" if issues else "ok", errors=issues, inconsistent=sum(issues.values())
        )
        return result
