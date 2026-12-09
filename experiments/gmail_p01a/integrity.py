"""Full physical hashing and source-derived logical verification, without repair."""

from __future__ import annotations

import json
import re
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from . import extractor as ex


@dataclass(frozen=True)
class Issue:
    category: str
    path: str
    reason: str


@dataclass(frozen=True)
class Verification:
    errors: tuple[Issue, ...]
    orphans: tuple[str, ...]
    sources: int
    objects: int
    incomplete_sources: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors and not self.orphans


def _digest_name(value: object) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("invalid digest identity")
    return value


def orphan_files(root: Path, referenced: set[str] | None = None) -> tuple[str, ...]:
    if referenced is None:
        uri = (root / "state.sqlite3").resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            referenced = {
                f"{directory}/{digest}.{suffix}"
                for table, directory, suffix in (
                    ("sources", "sources", "mbox"),
                    ("objects", "objects", "eml"),
                )
                for (digest,) in connection.execute(f"SELECT sha256 FROM {table}")
            }
    return tuple(
        sorted(
            str(path.relative_to(root))
            for name in ("sources", "objects", "partials")
            for path in (root / name).rglob("*")
            if (path.is_file() or path.is_symlink())
            and str(path.relative_to(root)) not in referenced
        )
    )


def verify_archive(root: Path, *, limits: ex.Limits | None = None) -> Verification:
    """An incomplete but faithfully cataloged source is consistent, not complete."""
    for directory in (root, root / "sources", root / "objects", root / "partials"):
        if directory.is_symlink() or not directory.is_dir():
            issue = Issue("physical", str(directory), "missing or symbolic archive directory")
            return Verification((issue,), (), 0, 0, ())
    errors: list[Issue] = []
    incomplete: list[str] = []
    referenced: set[str] = set()
    sources = objects = 0
    try:
        if ex.inspect_database(root / "state.sqlite3") != 1:
            raise ValueError("archive database not initialized")
        uri = (root / "state.sqlite3").resolve().as_uri() + "?mode=ro"
        with (
            closing(sqlite3.connect(uri, uri=True)) as connection,
            ex.using_limits(limits),
            tempfile.TemporaryDirectory(prefix="gpb-audit-") as temporary,
        ):
            if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise ValueError("SQLite integrity check failed")
            relations = {
                (row[2], row[3], row[4])
                for row in connection.execute("PRAGMA foreign_key_list(occurrences)")
            }
            if relations != {
                ("sources", "source_sha256", "sha256"),
                ("objects", "object_sha256", "sha256"),
            }:
                raise ValueError("unexpected occurrence foreign-key schema")
            if list(connection.execute("PRAGMA foreign_key_check")):
                errors.append(Issue("logical", "state.sqlite3", "foreign-key relation"))
            scratch_token = ex._scratch.set(Path(temporary))
            audit_token = ex._audit.set(True)
            try:
                for digest_raw, size in connection.execute("SELECT sha256,size FROM objects"):
                    objects += 1
                    try:
                        digest = _digest_name(digest_raw)
                        relative = f"objects/{digest}.eml"
                        referenced.add(relative)
                        if ex._hash_file(root / relative) != (digest, size):
                            raise ValueError("object size/hash mismatch")
                    except (OSError, ValueError) as error:
                        errors.append(Issue("physical", str(digest_raw), str(error)))
                for row in connection.execute(
                    "SELECT sha256,size,contract,state,anomalies_json FROM sources"
                ):
                    sources += 1
                    try:
                        digest = _digest_name(row[0])
                        relative = f"sources/{digest}.mbox"
                        referenced.add(relative)
                        if ex._hash_file(root / relative) != (digest, row[1]):
                            raise ValueError("source size/hash mismatch")
                        findings, _written = ex.extract(root / relative, root, connection, digest)
                        expected_state = "incomplete" if findings else "complete"
                        expected_anomalies = [(f.ordinal, f.offset, f.code) for f in findings]
                        actual_anomalies = [tuple(item) for item in json.loads(row[4])]
                        if (
                            row[2] != ex.CONTRACT
                            or row[3] != expected_state
                            or actual_anomalies != expected_anomalies
                        ):
                            raise ex.CatalogueMismatch("source metadata evidence disagrees")
                        count = connection.execute(
                            "SELECT COUNT(*) FROM occurrences WHERE source_sha256=?", (digest,)
                        ).fetchone()[0]
                        if count != ex._seen.get():
                            raise ex.CatalogueMismatch("occurrence count evidence disagrees")
                        if findings:
                            incomplete.append(digest)
                    except (OSError, ValueError, TypeError) as error:
                        errors.append(Issue("logical", str(row[0]), str(error)))
                for (digest,) in connection.execute(
                    "SELECT sha256 FROM objects o WHERE NOT EXISTS "
                    "(SELECT 1 FROM occurrences c WHERE c.object_sha256=o.sha256)"
                ):
                    errors.append(Issue("logical", str(digest), "object has no occurrence"))
            finally:
                ex._audit.reset(audit_token)
                ex._scratch.reset(scratch_token)
    except (OSError, ValueError, sqlite3.Error) as error:
        errors.append(Issue("database", "state.sqlite3", str(error)))
    orphans = orphan_files(root, referenced)
    return Verification(tuple(errors), orphans, sources, objects, tuple(incomplete))
