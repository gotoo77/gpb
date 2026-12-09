"""Bounded synthetic mboxrd/1 experiment, deliberately not a Takeout importer."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO

CONTRACT = "gpb-synth-mboxrd/1"
ENVELOPE = b"From fixture@example.invalid Sat Jan 01 00:00:00 2022\n"
BLOCK = 64 * 1024
MAX_SOURCE = 32 * 1024**2
MAX_ENTRY = 8 * 1024**2
MAX_HEADERS = 64 * 1024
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


def copy_blocks(incoming: IO[bytes], outgoing: IO[bytes]) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while block := incoming.read(BLOCK):
        outgoing.write(block)
        digest.update(block)
        size += len(block)
        if size > MAX_SOURCE:
            raise SourceChanged("source grew beyond limit")
    return digest.hexdigest(), size


def _hash_stream(stream: IO[bytes]) -> tuple[str, int]:
    stream.seek(0)
    digest = hashlib.sha256()
    size = 0
    while block := stream.read(BLOCK):
        digest.update(block)
        size += len(block)
        if size > MAX_SOURCE:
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
        if end - self.content_start > MAX_ENTRY:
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
            if _install(self.temporary, root / "objects" / f"{digest}.eml", (digest, size)):
                written = size
            connection.execute("INSERT OR IGNORE INTO objects VALUES (?, ?)", (digest, size))
        cursor = connection.execute(
            "INSERT OR IGNORE INTO occurrences VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
        if cursor.rowcount == 1 and len(self.envelope) != envelope_size:
            # Keep even an invalid oversized envelope intact without holding its
            # entire physical line in memory or silently storing a prefix.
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
                temporary = stack.enter_context(tempfile.NamedTemporaryFile(dir=root / "partials"))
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
    return findings, written


def import_mbox(source: Path, root: Path) -> Report:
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
    _directory(root)
    for name in ("sources", "objects", "partials"):
        _directory(root / name)
    with _regular(source) as incoming:
        identity = _identity(os.fstat(incoming.fileno()))
        if identity[2] > MAX_SOURCE:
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
        created = not database.exists()
        if created:
            descriptor = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
        if database.is_symlink() or stat.S_IMODE(database.stat().st_mode) != 0o600:
            raise ValueError("private database required")
        with closing(sqlite3.connect(database)) as connection, connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version != (0 if created else 1):
                raise ValueError("unknown experimental schema version")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.executescript(SCHEMA)
            connection.execute("PRAGMA user_version=1")
            connection.execute("BEGIN IMMEDIATE")
            previous_objects = connection.execute("SELECT COUNT(*) FROM objects").fetchone()[0]
            previous_occurrences = connection.execute(
                "SELECT COUNT(*) FROM occurrences WHERE source_sha256=?", (digest[0],)
            ).fetchone()[0]
            connection.execute(
                "INSERT OR IGNORE INTO sources VALUES (?, ?, ?, 'incomplete', '[]')",
                (digest[0], digest[1], CONTRACT),
            )
            findings, object_bytes = extract(frozen, root, connection, digest[0])
            if _hash_file(frozen) != digest:
                raise SourceChanged("stabilized copy changed")
            _unchanged(source, incoming, identity, digest)
            state = "incomplete" if findings else "complete"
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
            connection.commit()
            return result
