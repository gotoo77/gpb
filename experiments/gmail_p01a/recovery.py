"""Versioned synthetic recovery manifest; no CLI, network, or Takeout support.

Only metadata is materialized: the JSON is capped at 64 MiB and 100,000 records.
That explicit experimental ceiling also bounds hex-encoded envelope metadata;
larger catalogues are refused, never truncated. Sources and EMLs use block I/O.
Publication requires Linux renameat2(RENAME_NOREPLACE), failing closed elsewhere.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from experiments.gmail_p01a import extractor
from experiments.gmail_p01a.integrity import verify_archive

FORMAT = "gpb-synth-recovery"
VERSION = 1
MAX_MANIFEST_BYTES = 64 * 1024**2
MAX_RECORDS = 100_000
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_SOURCE_KEYS = {"sha256", "size", "path", "contract", "state", "anomalies"}
_OBJECT_KEYS = {"sha256", "size", "path"}
_OCCURRENCE_KEYS = {
    "source_sha256",
    "ordinal",
    "start",
    "content_start",
    "separator",
    "end",
    "envelope_hex",
    "object_sha256",
    "anomalies",
}


@dataclass(frozen=True)
class _Manifest:
    limits: extractor.Limits
    sources: tuple[dict[str, object], ...]
    objects: tuple[dict[str, object], ...]
    occurrences: tuple[dict[str, object], ...]


def _limits(value: extractor.Limits | None) -> extractor.Limits:
    selected = extractor.DEFAULT_LIMITS if value is None else value
    if selected not in (extractor.DEFAULT_LIMITS, extractor.A12_LIMITS):
        raise ValueError("unsupported manifest limits profile")
    return selected


def _temporary_path(path: Path) -> Path:
    """Reject every symlink component, including dangling links and parents."""
    path = Path(os.path.abspath(path))
    for component in (*reversed(path.parents), path):
        if component.is_symlink():
            raise ValueError("symlink path forbidden")
    repo = Path(__file__).resolve().parents[2]
    if not path.is_relative_to(Path(tempfile.gettempdir()).resolve()) or path.is_relative_to(repo):
        raise ValueError("experiment paths must be temporary, outside repository")
    return path


def _new_path(path: Path) -> Path:
    checked = _temporary_path(path)
    if checked.exists():
        raise ValueError("existing destination; overwrite refused")
    if not checked.parent.is_dir():
        raise ValueError("destination parent must exist")
    return checked


def _mapping(value: object, keys: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError("manifest fields disagree with version")
    return {str(key): item for key, item in value.items()}


def _integer(value: object, maximum: int, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid manifest integer")
    return value


def _hash(value: object) -> str:
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise ValueError("invalid SHA-256 reference")
    return value


def _array(value: object) -> list[object]:
    if not isinstance(value, list) or len(value) > MAX_RECORDS:
        raise ValueError("manifest record limit or invalid array")
    return list(value)


def _records(value: object, keys: set[str]) -> tuple[dict[str, object], ...]:
    return tuple(_mapping(record, keys) for record in _array(value))


def _anomalies(value: object, source: bool, limits: extractor.Limits) -> None:
    for anomaly in _array(value):
        code = anomaly
        if source:
            fields = _array(anomaly)
            if len(fields) != 3:
                raise ValueError("invalid source anomaly")
            ordinal, offset, code = fields
            if ordinal is not None:
                _integer(ordinal, limits.source, minimum=1)
            _integer(offset, limits.source)
        if not isinstance(code, str) or not 1 <= len(code) <= 64:
            raise ValueError("invalid anomaly code")


def _validate(document: object, limits: extractor.Limits | None) -> _Manifest:
    selected = _limits(limits)
    root = _mapping(document, {"format", "version", "limits", "sources", "objects", "occurrences"})
    if root["format"] != FORMAT or type(root["version"]) is not int or root["version"] != VERSION:
        raise ValueError("unsupported recovery manifest version")
    profile = _mapping(root["limits"], {"name", "source", "entry"})
    # An extended bundle requires an explicit matching argument from the caller.
    if profile != {"name": selected.name, "source": selected.source, "entry": selected.entry}:
        raise ValueError("manifest limits do not match explicitly selected profile")
    _integer(profile["source"], selected.source, minimum=selected.source)
    _integer(profile["entry"], selected.entry, minimum=selected.entry)
    sources = _records(root["sources"], _SOURCE_KEYS)
    objects = _records(root["objects"], _OBJECT_KEYS)
    occurrences = _records(root["occurrences"], _OCCURRENCE_KEYS)
    if len(sources) + len(objects) + len(occurrences) > MAX_RECORDS:
        raise ValueError("manifest record limit")
    source_ids: set[str] = set()
    object_ids: set[str] = set()
    for kind, records, seen in (("sources", sources, source_ids), ("objects", objects, object_ids)):
        for record in records:
            digest = _hash(record["sha256"])
            suffix = "mbox" if kind == "sources" else "eml"
            if record["path"] != f"{kind}/{digest}.{suffix}":
                raise ValueError("noncanonical or unsafe manifest relative path")
            if digest in seen:
                raise ValueError("duplicate manifest hash")
            seen.add(digest)
            _integer(record["size"], selected.source if kind == "sources" else selected.entry)
            if kind == "sources":
                if record["contract"] != extractor.CONTRACT or record["state"] not in (
                    "complete",
                    "incomplete",
                ):
                    raise ValueError("invalid source contract or state")
                _anomalies(record["anomalies"], True, selected)
    seen_occurrences: set[tuple[str, int]] = set()
    for occurrence in occurrences:
        source_hash = _hash(occurrence["source_sha256"])
        ordinal = _integer(occurrence["ordinal"], selected.source, minimum=1)
        if source_hash not in source_ids or (source_hash, ordinal) in seen_occurrences:
            raise ValueError("invalid or duplicate occurrence source reference")
        seen_occurrences.add((source_hash, ordinal))
        object_hash = occurrence["object_sha256"]
        if object_hash is not None and _hash(object_hash) not in object_ids:
            raise ValueError("unknown occurrence object reference")
        bounds = [
            _integer(occurrence[key], selected.source)
            for key in ("start", "content_start", "separator", "end")
        ]
        if bounds != sorted(bounds):
            raise ValueError("unordered occurrence boundaries")
        envelope = occurrence["envelope_hex"]
        if (
            not isinstance(envelope, str)
            or len(envelope) != 2 * (bounds[1] - bounds[0])
            or re.fullmatch(r"[0-9a-f]*", envelope) is None
        ):
            raise ValueError("invalid envelope encoding or boundaries")
        _anomalies(occurrence["anomalies"], False, selected)
    return _Manifest(selected, sources, objects, occurrences)


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON manifest field")
        result[key] = value
    return result


def _read_manifest(path: Path, limits: extractor.Limits | None) -> _Manifest:
    with extractor._regular(path) as stream:
        if os.fstat(stream.fileno()).st_size > MAX_MANIFEST_BYTES:
            raise ValueError("manifest byte limit")
        content = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(content) > MAX_MANIFEST_BYTES:
            raise ValueError("manifest byte limit")
    try:
        document: object = json.loads(content, object_pairs_hook=_unique_pairs)
        return _validate(document, limits)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError("invalid recovery JSON") from error


def _require_verified(root: Path, limits: extractor.Limits) -> None:
    if not verify_archive(root, limits=limits).ok:
        raise ValueError("archive physical or logical verification failed")


def export_manifest(root: Path, output: Path, *, limits: extractor.Limits | None = None) -> Path:
    """Create a private, nonoverwriting metadata manifest for a verified archive."""
    selected = _limits(limits)
    archive = _temporary_path(root)
    target = _new_path(output)
    if target.is_relative_to(archive):
        raise ValueError("manifest must be outside archived source directory")
    for name in ("sources", "objects", "partials", "state.sqlite3"):
        _temporary_path(archive / name)
    document: dict[str, object] = {
        "format": FORMAT,
        "version": VERSION,
        "limits": {"name": selected.name, "source": selected.source, "entry": selected.entry},
    }
    budget = 1024
    count = 0
    database = _temporary_path(archive / "state.sqlite3")
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        connection.execute("BEGIN")
        # Inspect BLOB lengths in SQLite before materializing any envelope. A12
        # permits large sources, while the metadata ceiling remains unchanged.
        envelope_bytes = connection.execute(
            "SELECT COALESCE(SUM(length(envelope)),0) FROM occurrences"
        ).fetchone()[0]
        anomaly_bytes = sum(
            connection.execute(
                f"SELECT COALESCE(SUM(length(CAST(anomalies_json AS BLOB))),0) FROM {table}"
            ).fetchone()[0]
            for table in ("sources", "occurrences")
        )
        row_count = sum(
            connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("sources", "objects", "occurrences")
        )
        if (
            envelope_bytes * 2 + anomaly_bytes + budget > MAX_MANIFEST_BYTES
            or row_count > MAX_RECORDS
        ):
            raise ValueError("manifest metadata limit")
        _require_verified(archive, selected)
        for table, keys in (
            ("sources", ("sha256", "size", "contract", "state", "anomalies_json")),
            ("objects", ("sha256", "size")),
            (
                "occurrences",
                (
                    "source_sha256",
                    "ordinal",
                    "start",
                    "content_start",
                    "separator",
                    "end",
                    "envelope",
                    "object_sha256",
                    "anomalies_json",
                ),
            ),
        ):
            records: list[dict[str, object]] = []
            for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2"):
                record: dict[str, object] = dict(zip(keys, row, strict=True))
                if table in ("sources", "objects"):
                    suffix = "mbox" if table == "sources" else "eml"
                    record["path"] = f"{table}/{record['sha256']}.{suffix}"
                if "anomalies_json" in record:
                    raw = record.pop("anomalies_json")
                    if not isinstance(raw, str):
                        raise ValueError("invalid catalogue anomaly encoding")
                    record["anomalies"] = json.loads(raw)
                if "envelope" in record:
                    envelope = record.pop("envelope")
                    if not isinstance(envelope, bytes):
                        raise ValueError("invalid catalogue envelope")
                    record["envelope_hex"] = envelope.hex()
                budget += len(json.dumps(record, separators=(",", ":")).encode()) + 1
                count += 1
                if budget > MAX_MANIFEST_BYTES or count > MAX_RECORDS:
                    raise ValueError("manifest metadata limit")
                records.append(record)
            document[table] = records
    _validate(document, selected)
    encoded = json.dumps(document, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest byte limit")
    # Verify again so export cannot silently publish a changed logical snapshot.
    _require_verified(archive, selected)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".gpb-manifest-") as temporary:
        temporary.write(encoded)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, target, follow_symlinks=False)
        except FileExistsError:
            raise ValueError("existing manifest; overwrite refused") from None
    return target


def _copy_verified(
    incoming_path: Path, outgoing_path: Path, digest: str, expected_size: int, maximum: int
) -> None:
    _temporary_path(incoming_path)
    with extractor._regular(incoming_path) as incoming:
        identity = extractor._identity(os.fstat(incoming.fileno()))
        if identity[2] != expected_size or expected_size > maximum:
            raise ValueError("bundle size disagrees with manifest")
        with outgoing_path.open("xb") as outgoing:
            outgoing_path.chmod(0o600)
            hashed = hashlib.sha256()
            size = 0
            while block := incoming.read(extractor.BLOCK):
                size += len(block)
                if size > expected_size:
                    raise ValueError("bundle file grew")
                hashed.update(block)
                outgoing.write(block)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        if (hashed.hexdigest(), size) != (digest, expected_size):
            raise ValueError("bundle SHA-256 disagrees with manifest")
        if (
            extractor._identity(os.fstat(incoming.fileno())) != identity
            or extractor._identity(incoming_path.stat(follow_symlinks=False)) != identity
        ):
            raise ValueError("bundle source changed while copying")


@contextmanager
def _catalogue(root: Path) -> Iterator[sqlite3.Connection]:
    path = root / "state.sqlite3"
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(extractor.SCHEMA)
        connection.execute("PRAGMA user_version=1")
        yield connection


def _publish(staging: Path, destination: Path) -> None:
    """Atomic publication that cannot replace even a concurrent empty directory."""
    library = ctypes.CDLL(None, use_errno=True)
    rename = getattr(library, "renameat2", None)
    if rename is None:
        raise ValueError("atomic nonoverwriting directory publication unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    result = rename(-100, os.fsencode(staging), -100, os.fsencode(destination), 1)
    if result != 0:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise ValueError("existing destination; overwrite refused")
        raise ValueError("atomic nonoverwriting directory publication failed")


def rebuild_archive(
    manifest: Path,
    bundle_root: Path,
    destination: Path,
    *,
    limits: extractor.Limits | None = None,
) -> Path:
    """Rebuild a new catalogue from metadata and verified bytes, without an old DB.

    The default profile is v1. A12 manifests require ``limits=A12_LIMITS`` on
    export and reconstruction. Anomalies and incomplete states are preserved.
    Any validation failure removes private staging and leaves no destination.
    """
    target = _new_path(destination)
    bundle = _temporary_path(bundle_root)
    source_manifest = _temporary_path(manifest)
    if target.is_relative_to(bundle):
        raise ValueError("reconstruction must be outside bundle directory")
    document = _read_manifest(source_manifest, limits)
    if not bundle.is_dir():
        raise ValueError("bundle directory required")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".gpb-recovery-") as temporary:
        stage_parent = Path(temporary)
        staging = stage_parent / "archive"
        staging.mkdir(mode=0o700)
        for name in ("sources", "objects", "partials"):
            (staging / name).mkdir(mode=0o700)
        for records, maximum in (
            (document.sources, document.limits.source),
            (document.objects, document.limits.entry),
        ):
            for record in records:
                relative = str(record["path"])
                _copy_verified(
                    bundle / relative,
                    staging / relative,
                    _hash(record["sha256"]),
                    _integer(record["size"], maximum),
                    maximum,
                )
        with _catalogue(staging) as connection:
            for source in document.sources:
                connection.execute(
                    "INSERT INTO sources VALUES (?,?,?,?,?)",
                    (
                        source["sha256"],
                        source["size"],
                        source["contract"],
                        source["state"],
                        json.dumps(source["anomalies"]),
                    ),
                )
            for blob in document.objects:
                connection.execute(
                    "INSERT INTO objects VALUES (?,?)", (blob["sha256"], blob["size"])
                )
            for occurrence in document.occurrences:
                envelope = occurrence["envelope_hex"]
                assert isinstance(envelope, str)
                connection.execute(
                    "INSERT INTO occurrences VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        occurrence["source_sha256"],
                        occurrence["ordinal"],
                        occurrence["start"],
                        occurrence["content_start"],
                        occurrence["separator"],
                        occurrence["end"],
                        bytes.fromhex(envelope),
                        occurrence["object_sha256"],
                        json.dumps(occurrence["anomalies"]),
                    ),
                )
        _require_verified(staging, document.limits)
        _new_path(target)
        _publish(staging, target)
    return destination
