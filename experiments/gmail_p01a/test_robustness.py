"""P0.1b regressions: persisted evidence must agree with the original bytes."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from experiments.gmail_p01a import extractor
from experiments.gmail_p01a.fixtures import encode, examples, sha


@pytest.fixture
def valid_pair(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "pair.mbox"
    source.write_bytes(encode(examples()[:2]).mbox)
    source.chmod(0o600)
    return source, tmp_path / "archive"


def inventory(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (path.stat().st_mode, sha(path.read_bytes()))
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize(
    "damage",
    [
        "start",
        "content_start",
        "separator",
        "end",
        "null-object",
        "other-object",
        "occurrence-anomalies",
        "object-size",
        "source-size",
        "source-contract",
        "source-state",
        "source-anomalies",
        "joint",
    ],
)
def test_r1_reimport_refuses_divergent_catalogue(
    valid_pair: tuple[Path, Path], damage: str
) -> None:
    source, root = valid_pair
    extractor.import_mbox(source, root)
    with sqlite3.connect(root / "state.sqlite3") as connection:
        if damage in {"start", "content_start", "separator", "end"}:
            connection.execute(f"UPDATE occurrences SET {damage}={damage}+1 WHERE ordinal=1")
        elif damage == "null-object":
            connection.execute("UPDATE occurrences SET object_sha256=NULL WHERE ordinal=1")
        elif damage == "other-object":
            connection.execute(
                "UPDATE occurrences SET object_sha256=(SELECT object_sha256 FROM occurrences "
                "WHERE ordinal=2) WHERE ordinal=1"
            )
        elif damage == "occurrence-anomalies":
            connection.execute(
                "UPDATE occurrences SET anomalies_json='[\"headers\"]' WHERE ordinal=1"
            )
        elif damage == "object-size":
            connection.execute("UPDATE objects SET size=size+1")
        elif damage == "source-size":
            connection.execute("UPDATE sources SET size=size+1")
        elif damage == "source-contract":
            connection.execute("UPDATE sources SET contract='unrecognized'")
        elif damage == "source-state":
            connection.execute("UPDATE sources SET state='incomplete'")
        elif damage == "source-anomalies":
            connection.execute("UPDATE sources SET anomalies_json='[[1,0,\"headers\"]]'")
        else:
            connection.execute(
                "UPDATE occurrences SET start=start+1, end=end-1, object_sha256=NULL, "
                "anomalies_json='[\"headers\"]' WHERE ordinal=1"
            )
            connection.execute("UPDATE objects SET size=size+1")
            connection.execute("UPDATE sources SET size=size+1,contract='unrecognized'")
    before = inventory(root)
    with pytest.raises(ValueError):
        extractor.import_mbox(source, root)
    assert inventory(root) == before


def test_r2_pristine_empty_database_is_recoverable(valid_pair: tuple[Path, Path]) -> None:
    source, root = valid_pair
    root.mkdir(mode=0o700)
    database = root / "state.sqlite3"
    database.touch(mode=0o600)
    assert database.stat().st_size == 0
    assert extractor.import_mbox(source, root).state == "complete"


def test_r2_real_kill_at_empty_database_boundary_recovers(valid_pair: tuple[Path, Path]) -> None:
    source, root = valid_pair
    script = """
import os, signal, sys
def deny(event, args):
    if event.startswith("socket."):
        raise RuntimeError("network forbidden in child")
sys.addaudithook(deny)
from pathlib import Path
from experiments.gmail_p01a import extractor
real_open = os.open
def interrupt(path, flags, mode=0o777, **kwargs):
    descriptor = real_open(path, flags, mode, **kwargs)
    if Path(path).name == "state.sqlite3" and flags & os.O_CREAT:
        os.kill(os.getpid(), signal.SIGKILL)
    return descriptor
os.open = interrupt
extractor.import_mbox(Path(sys.argv[1]), Path(sys.argv[2]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(source), str(root)],
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == -signal.SIGKILL
    assert (root / "state.sqlite3").stat().st_size == 0
    assert extractor.import_mbox(source, root).state == "complete"


def test_r3_unknown_version_refused_before_any_archive_mutation(
    valid_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    source, root = valid_pair
    extractor.import_mbox(source, root)
    with sqlite3.connect(root / "state.sqlite3") as connection:
        connection.execute("PRAGMA user_version=9")
    new_source = tmp_path / "new.mbox"
    new_source.write_bytes(encode(examples()[2:3]).mbox)
    before = inventory(root)
    with pytest.raises(ValueError, match="version"):
        extractor.import_mbox(new_source, root)
    assert inventory(root) == before


def test_r3_unknown_version_in_uncheckpointed_wal_is_refused(
    valid_pair: tuple[Path, Path], tmp_path: Path
) -> None:
    source, root = valid_pair
    extractor.import_mbox(source, root)
    database = root / "state.sqlite3"
    connection = sqlite3.connect(database)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("PRAGMA user_version=9")
        connection.commit()
        assert int.from_bytes(database.read_bytes()[60:64], "big") == 1
        assert connection.execute("PRAGMA user_version").fetchone() == (9,)
        new_source = tmp_path / "new-wal.mbox"
        new_source.write_bytes(encode(examples()[2:3]).mbox)
        before = inventory(root)
        with pytest.raises(ValueError, match="version"):
            extractor.import_mbox(new_source, root)
        assert inventory(root) == before
    finally:
        connection.close()
