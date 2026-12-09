"""Bounded synthetic mboxrd/1 experiment, deliberately not a Takeout importer."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import IO

CONTRACT = "gpb-synth-mboxrd/1"
ENVELOPE = b"From fixture@example.invalid Sat Jan 01 00:00:00 2022\n"
BLOCK = 64 * 1024
MAX_SOURCE = 32 * 1024**2
MAX_ENTRY = 8 * 1024**2
MAX_HEADERS = 64 * 1024


@dataclass(frozen=True)
class Limits:
    name: str
    source: int
    entry: int


DEFAULT_LIMITS = Limits("v1", MAX_SOURCE, MAX_ENTRY)
A12_LIMITS = Limits("a12-extended/1", 2 * 1024**3, 32 * 1024**2)
_limits: ContextVar[Limits | None] = ContextVar("limits", default=None)
_audit: ContextVar[bool] = ContextVar("audit", default=False)
_scratch: ContextVar[Path | None] = ContextVar("scratch", default=None)
_seen: ContextVar[int] = ContextVar("seen", default=0)


@contextmanager
def using_limits(limits: Limits | None) -> Iterator[None]:
    token = _limits.set(limits if limits is not None else _limits.get())
    try:
        yield
    finally:
        _limits.reset(token)


def selected_limits() -> Limits:
    return _limits.get() or Limits("v1", MAX_SOURCE, MAX_ENTRY)


def checkpoint(_phase: str) -> None:
    """Protocol observation point, replaced only by fault-injection workers."""


class CatalogueMismatch(ValueError):
    """Persisted evidence disagrees with source bytes; explicit rebuild required."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
 sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, contract TEXT NOT NULL,
 state TEXT NOT NULL, anomalies_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS objects (
 sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS occurrences (
 source_sha256 TEXT NOT NULL REFERENCES sources(sha256), ordinal INTEGER NOT NULL,
 start INTEGER NOT NULL, content_start INTEGER NOT NULL, separator INTEGER NOT NULL,
 end INTEGER NOT NULL, envelope BLOB NOT NULL,
 object_sha256 TEXT REFERENCES objects(sha256), anomalies_json TEXT NOT NULL,
 PRIMARY KEY(source_sha256, ordinal)
);
"""


class SourceChanged(ValueError):
    """The observed input or its frozen copy was inconsistent."""


@dataclass(frozen=True)
class Finding:
    ordinal: int | None
    offset: int
    code: str


@dataclass(frozen=True)
class Report:
    source_sha256: str
    source_size: int
    state: str
    occurrences: int
    valid: int
    objects: int
    added_objects: int
    added_occurrences: int
    bytes_written: int
    anomalies: tuple[Finding, ...]
    orphans: tuple[str, ...] = ()


def copy_blocks(incoming: IO[bytes], outgoing: IO[bytes]) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while block := incoming.read(BLOCK):
        outgoing.write(block)
        checkpoint("copy-block")
        digest.update(block)
        size += len(block)
        if size > selected_limits().source:
            raise SourceChanged("source grew beyond limit")
    return digest.hexdigest(), size


def _hash_stream(stream: IO[bytes]) -> tuple[str, int]:
    stream.seek(0)
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(BLOCK):
        digest.update(block)
        size += len(block)
        if size > selected_limits().source:
            raise SourceChanged("file grew beyond limit")
    return digest.hexdigest(), size


@contextmanager
def _regular(path: Path) -> Iterator[IO[bytes]]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("regular file required")
        yield stream


def _hash_file(path: Path) -> tuple[str, int]:
    with _regular(path) as stream:
        return _hash_stream(stream)


def _identity(value: os.stat_result) -> tuple[int, ...]:
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or stat.S_IMODE(path.stat().st_mode) != 0o700:
        raise ValueError("private directory required")


def _install(temporary: Path, target: Path, expected: tuple[str, int]) -> bool:
    try:
        os.link(temporary, target, follow_symlinks=False)
    except FileExistsError:
        if _hash_file(target) != expected or stat.S_IMODE(target.stat().st_mode) != 0o600:
            raise ValueError("existing object disagrees; overwrite refused") from None
        return False
    checkpoint("source-installed" if target.suffix == ".mbox" else "object-installed")
    return True


def _unchanged(
    path: Path, stream: IO[bytes], identity: tuple[int, ...], digest: tuple[str, int]
) -> None:
    if (
        _identity(os.fstat(stream.fileno())) != identity
        or _identity(path.stat(follow_symlinks=False)) != identity
        or _hash_stream(stream) != digest
        or _identity(os.fstat(stream.fileno())) != identity
        or _identity(path.stat(follow_symlinks=False)) != identity
    ):
        raise SourceChanged("input changed during observation")


def _validate_eml(path: Path) -> list[str]:
    issues: set[str] = set()
    eol: bytes | None = None
    headers = True
    seen_header = False
    header_bytes = 0
    with path.open("rb") as stream:
        for line in stream:
            ending = b"\r\n" if line.endswith(b"\r\n") else b"\n"
            body = line[: -len(ending)]
            if not line.endswith(b"\n") or b"\r" in body or (eol and eol != ending):
                issues.add("line-endings")
            eol = ending
            if not headers:
                continue
            header_bytes += len(line)
            if header_bytes > MAX_HEADERS:
                issues.add("header-limit")
            if not body:
                headers = False
            elif body.startswith((b" ", b"\t")):
                if not seen_header:
                    issues.add("headers")
            elif re.fullmatch(rb"[!-9;-~]+:.*", body):
                seen_header = True
            else:
                issues.add("headers")
    if headers or not seen_header:
        issues.add("headers")
    return sorted(issues)


@dataclass
class Candidate:
    ordinal: int
    start: int
    content_start: int
    envelope: bytes
    temporary: Path
    output: IO[bytes]
    issues: set[str]
    pending: bytes = b""

    def line(self, line: bytes, end: int) -> None:
        if end - self.content_start > selected_limits().entry:
            self.issues.add("entry-limit")
        if len(line) > BLOCK:
            self.issues.add("line-limit")
        if self.pending and not self.issues:
            decoded = self.pending[1:] if re.match(rb"^>+From ", self.pending) else self.pending
            self.output.write(decoded)
        self.pending = line

    def finish(
        self, end: int, root: Path, connection: sqlite3.Connection, source_hash: str
    ) -> tuple[list[Finding], int]:
        separator = end
        if self.pending == b"\n":
            separator = end - 1
        else:
            self.issues.add("separator")
        self.output.flush()
        self.issues.update(_validate_eml(self.temporary))
        codes = sorted(self.issues)
        digest: str | None = None
        written = 0
        if not codes:
            digest, size = _hash_file(self.temporary)
            row = connection.execute(
                "SELECT size FROM objects WHERE sha256=?", (digest,)
            ).fetchone()
            if row is not None and row[0] != size:
                raise CatalogueMismatch("object size evidence disagrees")
            if _audit.get():
                if row is None:
                    raise CatalogueMismatch("object relation missing")
            else:
                if _install(self.temporary, root / "objects" / f"{digest}.eml", (digest, size)):
                    written = size
                if row is None:
                    connection.execute("INSERT INTO objects VALUES (?, ?)", (digest, size))
        expected = (
            self.start,
            self.content_start,
            separator,
            end,
            self.content_start - self.start,
            digest,
            codes,
        )
        row = connection.execute(
            "SELECT rowid,start,content_start,separator,end,length(envelope),object_sha256,"
            "anomalies_json,typeof(envelope) FROM occurrences "
            "WHERE source_sha256=? AND ordinal=?",
            (source_hash, self.ordinal),
        ).fetchone()
        if row is not None:
            actual = (*row[1:7], json.loads(row[7]))
            if actual != expected or row[8] != "blob":
                raise CatalogueMismatch("occurrence evidence disagrees")
            with (
                connection.blobopen("occurrences", "envelope", row[0], readonly=True) as blob,
                _regular(root / "sources" / f"{source_hash}.mbox") as original,
            ):
                original.seek(self.start)
                remaining = self.content_start - self.start
                while remaining:
                    block = original.read(min(BLOCK, remaining))
                    if not block or blob.read(len(block)) != block:
                        raise CatalogueMismatch("envelope evidence disagrees")
                    remaining -= len(block)
        elif _audit.get():
            raise CatalogueMismatch("occurrence evidence missing")
        else:
            cursor = connection.execute(
                "INSERT INTO occurrences VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    source_hash,
                    self.ordinal,
                    self.start,
                    self.content_start,
                    separator,
                    end,
                    self.envelope,
                    digest,
                    json.dumps(codes),
                ),
            )
            envelope_size = self.content_start - self.start
            if len(self.envelope) != envelope_size:
                rowid = cursor.lastrowid
                assert rowid is not None
                connection.execute(
                    "UPDATE occurrences SET envelope=zeroblob(?) WHERE rowid=?",
                    (envelope_size, rowid),
                )
                with (
                    connection.blobopen("occurrences", "envelope", rowid) as blob,
                    _regular(root / "sources" / f"{source_hash}.mbox") as original,
                ):
                    original.seek(self.start)
                    remaining = envelope_size
                    while remaining:
                        block = original.read(min(BLOCK, remaining))
                        if not block:
                            raise SourceChanged("envelope source became short")
                        blob.write(block)
                        remaining -= len(block)
        return [Finding(self.ordinal, self.start, code) for code in codes], written


def extract(
    source: Path, root: Path, connection: sqlite3.Connection, source_hash: str
) -> tuple[list[Finding], int]:
    """Read only stabilized bytes; decode one bounded line at a time."""
    findings: list[Finding] = []
    written = 0
    candidate: Candidate | None = None
    ordinal = 0
    with source.open("rb") as stream, ExitStack() as stack:
        while True:
            start = stream.tell()
            line = stream.readline(BLOCK + 1)
            if not line:
                break
            oversized = len(line) > BLOCK
            if oversized:
                last = line
                while last and not last.endswith(b"\n"):
                    last = stream.readline(BLOCK)
            if line.startswith(b"From "):
                if candidate:
                    issues, size = candidate.finish(start, root, connection, source_hash)
                    findings.extend(issues)
                    written += size
                    stack.close()
                ordinal += 1
                temporary = stack.enter_context(
                    tempfile.NamedTemporaryFile(dir=_scratch.get() or root / "partials")
                )
                codes = set() if line == ENVELOPE else {"envelope"}
                if oversized:
                    codes.add("line-limit")
                candidate = Candidate(
                    ordinal, start, stream.tell(), line, Path(temporary.name), temporary.file, codes
                )
            elif candidate:
                candidate.line(line, stream.tell())
            elif not findings:
                findings.append(Finding(None, start, "preamble"))
        if candidate:
            issues, size = candidate.finish(stream.tell(), root, connection, source_hash)
            findings.extend(issues)
            written += size
        elif not findings:
            findings.append(Finding(None, 0, "empty"))
    _seen.set(ordinal)
    return findings, written


def _import_mbox(source: Path, root: Path) -> Report:
    """One experimental import; no CLI, discovery, network, or recovery engine."""
    repo = Path(__file__).resolve().parents[2]
    temporary_root = Path(tempfile.gettempdir()).resolve()
    if (
        root.is_symlink()
        or root.resolve().is_relative_to(repo)
        or not root.resolve().is_relative_to(temporary_root)
        or not source.resolve().is_relative_to(temporary_root)
    ):
        raise ValueError("experiment inputs and outputs must be temporary, outside repository")
    with _regular(source) as incoming:
        identity = _identity(os.fstat(incoming.fileno()))
        if identity[2] > selected_limits().source:
            raise ValueError("source-limit at offset 0")
        digest = _hash_stream(incoming)
        incoming.seek(0)
        with tempfile.NamedTemporaryFile(dir=root / "partials") as temporary:
            copied = copy_blocks(incoming, temporary.file)
            temporary.flush()
            if copied != digest or _hash_file(Path(temporary.name)) != digest:
                raise SourceChanged("copy disagrees with source")
            _unchanged(source, incoming, identity, digest)
            frozen = root / "sources" / f"{digest[0]}.mbox"
            source_written = digest[1] if _install(Path(temporary.name), frozen, digest) else 0
        database = root / "state.sqlite3"
        initialize_database(root)
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            previous_objects = connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
            previous_occurrences = connection.execute(
                "SELECT COUNT(*) FROM occurrences WHERE source_sha256=?", (digest[0],)
            ).fetchone()[0]
            previous_source = connection.execute(
                "SELECT size,contract,state,anomalies_json FROM sources WHERE sha256=?",
                (digest[0],),
            ).fetchone()
            if previous_source is None:
                connection.execute(
                    "INSERT INTO sources VALUES (?, ?, ?, 'incomplete', '[]')",
                    (digest[0], digest[1], CONTRACT),
                )
            findings, object_bytes = extract(frozen, root, connection, digest[0])
            if _hash_file(frozen) != digest:
                raise SourceChanged("stabilized copy changed")
            _unchanged(source, incoming, identity, digest)
            state = "incomplete" if findings else "complete"
            canonical = (
                digest[1],
                CONTRACT,
                state,
                [(f.ordinal, f.offset, f.code) for f in findings],
            )
            if previous_source is not None:
                previous = (
                    *previous_source[:3],
                    [tuple(item) for item in json.loads(previous_source[3])],
                )
                if previous != canonical:
                    raise CatalogueMismatch("source evidence disagrees")
            connection.execute(
                "UPDATE sources SET state=?, anomalies_json=? WHERE sha256=?",
                (
                    state,
                    json.dumps([(f.ordinal, f.offset, f.code) for f in findings]),
                    digest[0],
                ),
            )
            count, valid = connection.execute(
                "SELECT COUNT(*), COUNT(object_sha256) FROM occurrences WHERE source_sha256=?",
                (digest[0],),
            ).fetchone()
            objects = connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
            result = Report(
                digest[0],
                digest[1],
                state,
                count,
                valid,
                objects,
                objects - previous_objects,
                count - previous_occurrences,
                source_written + object_bytes,
                tuple(findings),
            )
            checkpoint("before-commit")
            connection.commit()
            checkpoint("committed")
            return result


def inspect_database(database: Path) -> int:
    """Read version without SQLite side effects, before archive mutations."""
    # This experiment writes rollback journals only. Opening a WAL database even
    # read-only may touch shared-memory files, and its main header can be stale.
    # Refuse the unsupported format rather than checkpoint/migrate it implicitly.
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{database}{suffix}")
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError("unsupported WAL/version evidence; no archive mutation")
    if not database.exists():
        if database.is_symlink():
            raise ValueError("database symlink refused")
        return 0
    if database.is_symlink() or stat.S_IMODE(database.stat().st_mode) != 0o600:
        raise ValueError("private database required")
    with _regular(database) as stream:
        header = stream.read(100)
    if not header:
        return 0
    if len(header) < 100 or header[:16] != b"SQLite format 3\x00":
        raise ValueError("corrupt experimental database")
    if header[18:20] != b"\x01\x01":
        raise ValueError("unsupported SQLite journal/version format")
    version = int.from_bytes(header[60:64], "big")
    if version not in (0, 1):
        raise ValueError("unknown experimental schema version")
    return version


def initialize_database(root: Path) -> None:
    database = root / "state.sqlite3"
    version = inspect_database(database)
    if not database.exists():
        descriptor = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        checkpoint("database-empty")
    with closing(sqlite3.connect(database)) as connection, connection:
        if connection.execute("PRAGMA user_version").fetchone() != (version,):
            raise ValueError("effective schema version disagrees with preflight")
        if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise ValueError("database integrity failure")
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
            )
        }
        if version == 0:
            if tables:
                raise ValueError("unknown unversioned database")
            connection.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            connection.execute("PRAGMA user_version=1")
            checkpoint("initializing")
            connection.commit()
        elif tables != {"sources", "objects", "occurrences"}:
            raise ValueError("unknown experimental schema")


def import_mbox(source: Path, root: Path, *, limits: Limits | None = None) -> Report:
    """Guard -> lock -> init/recover -> audit -> stage -> publish -> commit."""
    from .integrity import orphan_files, verify_archive

    repo = Path(__file__).resolve().parents[2]
    if root.is_symlink() or root.resolve().is_relative_to(repo):
        raise ValueError("experiment output must be outside repository")
    if not root.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        raise ValueError("experiment output must be temporary")
    # Unknown versions are refused BEFORE mkdir, lock, source copy or SQLite recovery.
    version = inspect_database(root / "state.sqlite3")
    database = root / "state.sqlite3"
    if version == 0 and database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            if c.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("unknown unversioned database")
    _directory(root)
    lock_fd = os.open(root / "writer.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "r+b") as lock, using_limits(limits):
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ("sources", "objects", "partials"):
            _directory(root / name)
        with _regular(source) as incoming:
            if os.fstat(incoming.fileno()).st_size > selected_limits().source:
                raise ValueError("source-limit at offset 0")
        if version == 1:
            initialize_database(root)
            audit = verify_archive(root, limits=limits)
            if audit.errors:
                raise CatalogueMismatch(
                    "archive evidence disagrees; explicit reconstruction required"
                )
        result = _import_mbox(source, root)
        orphans = orphan_files(root)
        # Source evidence is committed independently of unrelated preserved debris.
        # Report overall incomplete state rather than hide these files as success.
        return replace(result, orphans=orphans, state="incomplete" if orphans else result.state)
