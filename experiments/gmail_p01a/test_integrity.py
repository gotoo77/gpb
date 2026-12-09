"""A7: physical integrity is distinct from source-derived logical consistency."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

import pytest

from experiments.gmail_p01a.extractor import import_mbox
from experiments.gmail_p01a.fixtures import encode, examples, sha
from experiments.gmail_p01a.integrity import verify_archive


@pytest.mark.parametrize("damage", ["object-byte", "object-missing", "source-byte", "relation"])
def test_full_hash_and_relations_reject_damage(tmp_path: Path, damage: str) -> None:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()[:2]).mbox)
    root = tmp_path / "archive"
    import_mbox(source, root)
    assert verify_archive(root).ok
    target = next((root / ("sources" if damage == "source-byte" else "objects")).iterdir())
    if damage.endswith("byte"):
        before = target.read_bytes()
        target.write_bytes(bytes([before[0] ^ 1]) + before[1:])
    elif damage == "object-missing":
        target.unlink()  # Deliberate fault on this test's own generated blob only.
    else:
        with sqlite3.connect(root / "state.sqlite3") as connection:
            connection.execute("UPDATE occurrences SET source_sha256='absent'")
    result = verify_archive(root)
    assert not result.ok and result.errors
    structured = json.loads(json.dumps(asdict(result)))
    assert structured["errors"]
    with pytest.raises(ValueError):
        import_mbox(source, root)


def test_consistent_anomalies_and_orphans_are_distinct(tmp_path: Path) -> None:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()).mbox)
    root = tmp_path / "archive"
    import_mbox(source, root)
    consistent = verify_archive(root)
    assert consistent.ok and len(consistent.incomplete_sources) == 1
    orphan = root / "objects" / f"{sha(b'orphan')}.eml"
    orphan.write_bytes(b"orphan")
    orphan.chmod(0o600)
    result = verify_archive(root)
    assert not result.ok and not result.errors
    assert result.orphans == (str(orphan.relative_to(root)),)
    assert orphan.read_bytes() == b"orphan"


def test_missing_foreign_key_constraints_cannot_hide_occurrence(tmp_path: Path) -> None:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()[:1]).mbox)
    root = tmp_path / "archive"
    import_mbox(source, root)
    with sqlite3.connect(root / "state.sqlite3") as connection:
        connection.execute("ALTER TABLE occurrences RENAME TO old_occurrences")
        connection.execute(
            "CREATE TABLE occurrences (source_sha256 TEXT NOT NULL, ordinal INTEGER NOT NULL, "
            "start INTEGER NOT NULL, content_start INTEGER NOT NULL, separator INTEGER NOT NULL, "
            "end INTEGER NOT NULL, envelope BLOB NOT NULL, object_sha256 TEXT, "
            "anomalies_json TEXT NOT NULL, PRIMARY KEY(source_sha256,ordinal))"
        )
        connection.execute("INSERT INTO occurrences SELECT * FROM old_occurrences")
        connection.execute("DROP TABLE old_occurrences")
        connection.execute(
            "INSERT INTO occurrences VALUES (?,?,?,?,?,?,?,?,?)",
            ("f" * 64, 1, 0, 1, 1, 1, b"x", None, "[]"),
        )
        assert not connection.execute("PRAGMA foreign_key_check").fetchall()
    result = verify_archive(root)
    assert not result.ok and result.errors
    with pytest.raises(ValueError):
        import_mbox(source, root)


@pytest.mark.parametrize("name", ["sources", "objects", "partials"])
def test_verify_refuses_symlink_archive_directory(tmp_path: Path, name: str) -> None:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()[:1]).mbox)
    root = tmp_path / "archive"
    import_mbox(source, root)
    external = tmp_path / "external"
    directory = root / name
    directory.rename(external)
    directory.symlink_to(external, target_is_directory=True)
    result = verify_archive(root)
    assert not result.ok and result.errors
