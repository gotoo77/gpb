"""Contract-driven tests, with byte expectations independent of the extractor."""

from __future__ import annotations

import json
import mailbox
import os
import resource
import socket
import sqlite3
import stat
import time
from collections.abc import Iterator
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import BinaryIO

import pytest

from experiments.gmail_p01a import extractor
from experiments.gmail_p01a.fixtures import ENVELOPE, Example, encode, examples, sha
from gphotos_backup.config import write_config
from gphotos_backup.db import Database


@pytest.fixture
def corpus(tmp_path: Path) -> tuple[Path, Path]:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()).mbox)
    source.chmod(0o600)
    return source, tmp_path / "archive"


def rows(root: Path, table: str) -> list[sqlite3.Row]:
    assert table in {"sources", "objects", "occurrences"}
    with sqlite3.connect(root / "state.sqlite3") as connection:
        connection.row_factory = sqlite3.Row
        return list(connection.execute(f"SELECT * FROM {table}"))


def attachments(eml: bytes) -> Iterator[str]:
    parsed = BytesParser(policy=policy.default).parsebytes(eml)
    for part in parsed.walk():
        if part.get_content_disposition() == "attachment" and not part.is_multipart():
            content = part.get_payload(decode=True)
            assert isinstance(content, bytes)
            yield sha(content)


def test_oracle_has_literal_transport_vector() -> None:
    # Detect a generator that escapes only From but corrupts existing >From.
    value = Example("literal", b"Subject: x\n\nFrom a\n>From b\n>>From c\n\n")
    assert encode((value,)).mbox == (ENVELOPE + b"Subject: x\n\n>From a\n>>From b\n>>>From c\n\n\n")
    assert len(examples()) == 37
    assert sum(value.anomaly is None for value in examples()) == 35
    assert len({value.eml for value in examples() if value.anomaly is None}) == 34


def test_mailbox_binary_apis_leave_mboxrd_escapes(tmp_path: Path) -> None:
    # Characterize both binary APIs, including CRLF and trailing empty lines.
    expected = b"Subject: x\r\n\r\nFrom a\r\n>From b\r\n>>From c\r\n\r\n"
    source = tmp_path / "binary.mbox"
    source.write_bytes(encode((Example("binary", expected),)).mbox)
    box = mailbox.mbox(source, create=False)
    try:
        key = next(iter(box.keys()))
        raw = box.get_bytes(key)
        with box.get_file(key) as stream:
            file_bytes = stream.read()
        want = b"Subject: x\r\n\r\n>From a\r\n>>From b\r\n>>>From c\r\n\r\n"
        assert raw == file_bytes == want
        assert raw != expected
    finally:
        box.close()


def test_preserved_source_and_all_valid_emls_match_oracle(corpus: tuple[Path, Path]) -> None:
    # Detect any newline/escape/header normalization or incorrect MIME extraction.
    source, root = corpus
    before = source.read_bytes()
    result = extractor.import_mbox(source, root)
    assert source.read_bytes() == before
    assert result.source_sha256 == sha(before)
    assert result.source_size == len(before)
    assert (root / "sources" / f"{sha(before)}.mbox").read_bytes() == before
    assert result.state == "incomplete"
    assert (result.occurrences, result.valid, result.objects) == (37, 35, 34)
    assert len(result.anomalies) == 2
    actual = sorted(rows(root, "occurrences"), key=lambda row: row["ordinal"])
    oracle = encode(examples())
    for index, (row, value, bounds) in enumerate(
        zip(actual, oracle.examples, oracle.bounds, strict=True), start=1
    ):
        assert row["ordinal"] == index
        assert tuple(row[key] for key in ("start", "content_start", "separator", "end")) == bounds
        assert row["envelope"] == ENVELOPE
        if value.anomaly:
            assert row["object_sha256"] is None
            assert value.anomaly in json.loads(row["anomalies_json"])
        else:
            eml = (root / "objects" / f"{row['object_sha256']}.eml").read_bytes()
            assert eml == value.eml
            assert row["object_sha256"] == sha(value.eml)
            assert tuple(attachments(eml)) == value.attachment_hashes
    with sqlite3.connect(root / "state.sqlite3") as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)


def test_valid_source_is_complete_and_preserves_duplicate_occurrences(tmp_path: Path) -> None:
    values = tuple(value for value in examples() if value.anomaly is None)
    source = tmp_path / "valid.mbox"
    source.write_bytes(encode(values).mbox)
    root = tmp_path / "archive"
    first = extractor.import_mbox(source, root)
    second = extractor.import_mbox(source, root)
    third = extractor.import_mbox(source, root)
    assert first.state == second.state == third.state == "complete"
    assert first.added_objects == 34 and first.added_occurrences == 35
    assert second.added_objects == third.added_objects == 0
    assert second.added_occurrences == third.added_occurrences == 0
    assert len(rows(root, "objects")) == 34
    assert len(rows(root, "occurrences")) == 35
    digest = sha(values[0].eml)
    assert sum(row["object_sha256"] == digest for row in rows(root, "occurrences")) == 2
    pair = [value for value in values if "representation" in value.name]
    assert pair[0].eml.split(b"\n", 1)[1] == pair[1].eml
    assert sha(pair[0].eml) != sha(pair[1].eml)
    object_ids = {row["sha256"] for row in rows(root, "objects")}
    assert all(sha(value.eml) in object_ids for value in values if "collision" in value.name)


def test_incomplete_source_reimports_keep_anomaly_and_occurrence_identity(
    corpus: tuple[Path, Path],
) -> None:
    source, root = corpus
    first = extractor.import_mbox(source, root)
    for _ in range(2):
        again = extractor.import_mbox(source, root)
        assert again.state == "incomplete"
        assert again.anomalies == first.anomalies
        assert (again.added_objects, again.added_occurrences) == (0, 0)
        assert (again.objects, again.occurrences) == (34, 37)


def test_copy_inconsistency_is_refused(
    corpus: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, root = corpus
    before = source.read_bytes()
    real_copy = extractor.copy_blocks

    def damage_copy(incoming: BinaryIO, outgoing: BinaryIO) -> tuple[str, int]:
        outcome = real_copy(incoming, outgoing)
        outgoing.seek(0)
        outgoing.write(b"X")
        return outcome

    monkeypatch.setattr(extractor, "copy_blocks", damage_copy)
    with pytest.raises(extractor.SourceChanged, match="copy disagrees"):
        extractor.import_mbox(source, root)
    assert source.read_bytes() == before
    assert not list((root / "sources").iterdir())
    assert not (root / "state.sqlite3").exists()


@pytest.mark.parametrize(
    ("limit", "code"), [("MAX_ENTRY", "entry-limit"), ("MAX_HEADERS", "header-limit")]
)
def test_message_bounds_refuse_silent_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str, code: str
) -> None:
    monkeypatch.setattr(extractor, limit, 12)
    source = tmp_path / "bounded.mbox"
    source.write_bytes(ENVELOPE + b"Subject: synthetic\n\nbody\n\n")
    root = tmp_path / "archive"
    result = extractor.import_mbox(source, root)
    assert result.state == "incomplete"
    assert result.valid == result.objects == 0
    assert any(f.code == code for f in result.anomalies)


def test_source_bound_rejects_before_catalogue(
    corpus: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source, root = corpus
    monkeypatch.setattr(extractor, "MAX_SOURCE", 12)
    with pytest.raises(ValueError, match="source-limit at offset 0"):
        extractor.import_mbox(source, root)
    assert not (root / "state.sqlite3").exists()
    assert not list((root / "sources").iterdir())


@pytest.mark.parametrize("phase", ["copy", "extraction"])
def test_source_mutation_refuses_success(
    corpus: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, phase: str
) -> None:
    source, root = corpus
    original = source.read_bytes()
    stamp = source.stat()
    if phase == "copy":
        real_copy = extractor.copy_blocks

        def mutate_copy(incoming: BinaryIO, outgoing: BinaryIO) -> tuple[str, int]:
            outcome = real_copy(incoming, outgoing)
            source.write_bytes(original.replace(b"fixture-0", b"changed-0", 1))
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return outcome

        monkeypatch.setattr(extractor, "copy_blocks", mutate_copy)
    else:
        real_extract = extractor.extract

        def mutate_extract(
            frozen: Path, archive: Path, connection: sqlite3.Connection, source_hash: str
        ) -> tuple[list[extractor.Finding], int]:
            source.write_bytes(original + b"changed\n")
            return real_extract(frozen, archive, connection, source_hash)

        monkeypatch.setattr(extractor, "extract", mutate_extract)
    with pytest.raises(extractor.SourceChanged):
        extractor.import_mbox(source, root)
    if (root / "state.sqlite3").exists():
        assert not rows(root, "sources")
        assert not rows(root, "occurrences")


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        (b"preamble\n" + ENVELOPE + b"Subject: x\n\nx\n\n", "preamble"),
        (b"From other@example.invalid\nSubject: x\n\nx\n\n", "envelope"),
        (ENVELOPE + b"Subject: x\r\n\r\nx\n\n", "line-endings"),
        (ENVELOPE + b" continuation\n\nx\n\n", "headers"),
        (ENVELOPE + b"Subject: x\n\nx\n", "separator"),
        (b"", "empty"),
        (ENVELOPE + b"Subject: x\n\n" + b"a" * 65537 + b"\n\n", "line-limit"),
    ],
)
def test_outside_contract_is_localized_and_incomplete(
    tmp_path: Path, payload: bytes, code: str
) -> None:
    source = tmp_path / "invalid.mbox"
    source.write_bytes(payload)
    root = tmp_path / "archive"
    result = extractor.import_mbox(source, root)
    assert result.state == "incomplete"
    assert any(item.code == code and item.offset >= 0 for item in result.anomalies)
    assert (root / "sources" / f"{sha(payload)}.mbox").read_bytes() == payload


def test_undetectable_truncation_has_no_universal_detection_claim(tmp_path: Path) -> None:
    # These bytes are also a legitimate shorter message under contract v1.
    source = tmp_path / "short.mbox"
    source.write_bytes(ENVELOPE + b"Subject: x\n\nfirst line\n\n")
    result = extractor.import_mbox(source, tmp_path / "archive")
    assert result.state == "complete"


def test_oversized_envelope_is_preserved_in_full_without_promoting_entry(tmp_path: Path) -> None:
    envelope = b"From " + b"x" * 65536 + b"\n"
    source = tmp_path / "oversized-envelope.mbox"
    source.write_bytes(envelope + b"Subject: synthetic\n\nbody\n\n")
    root = tmp_path / "archive"
    result = extractor.import_mbox(source, root)
    assert result.state == "incomplete"
    assert result.objects == 0
    assert any(f.code == "line-limit" for f in result.anomalies)
    row = rows(root, "occurrences")[0]
    assert row["envelope"] == envelope
    assert row["content_start"] - row["start"] == len(row["envelope"])


def test_permissions_and_no_private_content_in_logs(
    corpus: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    source, root = corpus
    previous_umask = os.umask(0)
    try:
        extractor.import_mbox(source, root)
    finally:
        os.umask(previous_umask)
    for path in (root, *root.rglob("*")):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    assert capsys.readouterr() == ("", "")


def test_network_guard_blocks_before_socket_creation() -> None:
    with pytest.raises(RuntimeError, match="network forbidden"):
        socket.socket()


def snapshot(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (path.stat().st_mode, sha(path.read_bytes()))
        for path in root.rglob("*")
        if path.is_file()
    }


def test_photos_witness_is_byte_for_byte_unchanged(corpus: tuple[Path, Path]) -> None:
    source, root = corpus
    photos = source.parent / "photos"
    write_config(photos)
    db = Database(photos)
    db.initialize()
    media = photos / "media" / "witness.jpg"
    media.write_bytes(b"synthetic Photos witness")
    db.add_media(
        {
            "source": "local",
            "original_name": media.name,
            "local_path": "media/witness.jpg",
            "size": media.stat().st_size,
            "sha256": sha(media.read_bytes()),
        }
    )
    before = snapshot(photos)
    for _ in range(3):
        extractor.import_mbox(source, root)
    assert snapshot(photos) == before


def test_small_corpus_measurement(corpus: tuple[Path, Path]) -> None:
    source, root = corpus
    start = time.perf_counter()
    before = Path("/proc/self/io").read_text()
    result = extractor.import_mbox(source, root)
    elapsed = time.perf_counter() - start
    after = Path("/proc/self/io").read_text()

    def io_counter(text: str, key: str) -> int:
        return int(
            next(line.split(":")[1] for line in text.splitlines() if line.startswith(key + ":"))
        )

    print(
        json.dumps(
            {
                "elapsed_seconds": round(elapsed, 6),
                "peak_process_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                "source_bytes": result.source_size,
                "objects": result.objects,
                "occurrences": result.occurrences,
                "logical_source_eml_bytes_written": result.bytes_written,
                "write_bytes_delta": io_counter(after, "write_bytes")
                - io_counter(before, "write_bytes"),
                "wchar_delta": io_counter(after, "wchar") - io_counter(before, "wchar"),
                "retained_file_bytes": sum(
                    p.stat().st_size for p in root.rglob("*") if p.is_file()
                ),
            },
            sort_keys=True,
        )
    )
