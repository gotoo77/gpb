"""A8: real child signals/process death plus injected disk errors at named boundaries."""

from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from experiments.gmail_p01a.extractor import import_mbox
from experiments.gmail_p01a.fixtures import Example, encode, examples, sha
from experiments.gmail_p01a.integrity import verify_archive

CHILD = """
import sys
def deny(event, args):
    if event.startswith("socket."):
        raise RuntimeError("network forbidden in child")
sys.addaudithook(deny)
import errno, os, signal
from pathlib import Path
from experiments.gmail_p01a import extractor
source, root, wanted, mode, marker = sys.argv[1:]
def fault(phase):
    if phase == wanted:
        Path(marker).write_text(phase)
        if mode == "enospc":
            raise OSError(errno.ENOSPC, "injected disk full")
        os.kill(os.getpid(), signal.SIGINT if mode == "sigint" else signal.SIGKILL)
extractor.checkpoint = fault
extractor.import_mbox(Path(source), Path(root))
"""


@pytest.mark.parametrize("mode", ["sigint", "enospc", "kill"])
@pytest.mark.parametrize(
    "phase",
    [
        "copy-block",
        "database-empty",
        "initializing",
        "source-installed",
        "object-installed",
        "before-commit",
    ],
)
def test_interrupted_import_recovers_evidence_without_deleting_orphans(
    tmp_path: Path, mode: str, phase: str
) -> None:
    source = tmp_path / "input.mbox"
    values = (Example("body", examples()[0].eml + b"body line\n" * 20000), examples()[1])
    source.write_bytes(encode(values).mbox)
    source.chmod(0o600)
    source_hash = sha(source.read_bytes())
    root = tmp_path / "archive"
    seed_hash: str | None = None
    if phase not in {"database-empty", "initializing"}:
        seed = tmp_path / "seed.mbox"
        seed.write_bytes(encode(examples()[2:3]).mbox)
        seed_hash = import_mbox(seed, root).source_sha256
    marker = tmp_path / "boundary.txt"
    failed = subprocess.run(
        [sys.executable, "-c", CHILD, str(source), str(root), phase, mode, str(marker)],
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert marker.read_text() == phase
    assert failed.returncode != 0
    if mode == "kill":
        assert failed.returncode == -signal.SIGKILL
    finalized = {
        p: p.read_bytes() for name in ("sources", "objects") for p in (root / name).glob("*")
    }
    recovered = import_mbox(source, root)
    assert recovered.occurrences == recovered.valid == 2
    assert recovered.source_sha256 == source_hash
    assert source_hash == sha(source.read_bytes())
    for path, content in finalized.items():
        assert path.read_bytes() == content
    check = verify_archive(root)
    assert not check.errors
    assert recovered.orphans == check.orphans
    assert recovered.state == ("incomplete" if check.orphans else "complete")
    again = import_mbox(source, root)
    assert (again.added_objects, again.added_occurrences) == (0, 0)
    with sqlite3.connect(root / "state.sqlite3") as connection:
        if seed_hash:
            assert connection.execute(
                "SELECT COUNT(*) FROM occurrences WHERE source_sha256=?", (seed_hash,)
            ).fetchone() == (1,)


def test_killed_anomalous_import_replays_as_incomplete(tmp_path: Path) -> None:
    source = tmp_path / "mixed.mbox"
    source.write_bytes(encode(examples()).mbox)
    root = tmp_path / "archive"
    marker = tmp_path / "marker"
    result = subprocess.run(
        [sys.executable, "-c", CHILD, str(source), str(root), "before-commit", "kill", str(marker)],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == -signal.SIGKILL
    recovered = import_mbox(source, root)
    assert recovered.state == "incomplete"
    assert (recovered.occurrences, recovered.valid, len(recovered.anomalies)) == (37, 35, 2)
    assert not verify_archive(root).errors
