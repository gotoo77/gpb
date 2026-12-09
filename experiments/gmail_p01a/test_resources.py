"""Small self-contained checks, with the full A12 campaign explicitly opt-in."""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from experiments.gmail_p01a import extractor, resources


def test_stream_generator_exact_size_real_duplicates_and_unique_content(tmp_path: Path) -> None:
    source = tmp_path / "pairs.mbox"
    oracle = resources.generate_corpus(source, 4096, nominal_entry=1024)
    payload = source.read_bytes()
    messages = payload.split(resources.ENVELOPE)[1:]
    assert len(payload) == oracle.source_bytes == 4096
    assert len(messages) == oracle.occurrences == 4
    assert oracle.unique_objects == 2
    assert messages[0] == messages[1]
    assert messages[2] == messages[3]
    assert messages[0] != messages[2]
    assert messages[0].split(b"\n\n", 1)[1] != messages[2].split(b"\n\n", 1)[1]
    assert payload.endswith(b"\n\n")
    assert all(len(line) <= 64 * 1024 for line in payload.splitlines(keepends=True))
    assert stat.S_IMODE(source.stat().st_mode) == 0o600
    result = extractor.import_mbox(source, tmp_path / "archive")
    assert (result.state, result.occurrences, result.objects) == ("complete", 4, 2)
    assert result.bytes_written == oracle.source_bytes + oracle.distinct_eml_bytes


def test_generator_exact_non_multiple_source(tmp_path: Path) -> None:
    source = tmp_path / "remainder.mbox"
    oracle = resources.generate_corpus(source, 4251, nominal_entry=1024)
    assert source.stat().st_size == oracle.source_bytes == 4251
    # Last member of a repeated pair has a different size and hence different bytes.
    assert (oracle.occurrences, oracle.unique_objects) == (4, 3)
    result = extractor.import_mbox(source, tmp_path / "archive")
    assert (result.state, result.objects) == ("complete", oracle.unique_objects)
    assert result.bytes_written == oracle.source_bytes + oracle.distinct_eml_bytes


@pytest.mark.parametrize("anomalous", [False, True])
def test_many_small_and_many_anomalies_are_separate_scenarios(
    tmp_path: Path, anomalous: bool
) -> None:
    source = tmp_path / "many.mbox"
    oracle = resources.generate_many(source, count=20, anomalous=anomalous)
    result = extractor.import_mbox(source, tmp_path / "archive")
    assert result.occurrences == oracle.occurrences == 20
    assert result.objects == oracle.unique_objects
    assert len(result.anomalies) == oracle.anomalies
    assert result.state == ("incomplete" if anomalous else "complete")
    if anomalous:
        assert {finding.code for finding in result.anomalies} == {"headers"}


def test_measured_child_guards_network_before_import(tmp_path: Path) -> None:
    metrics = resources.measure_import(
        tmp_path / "unused.mbox", tmp_path / "unused", phase="guard-probe"
    )
    assert metrics["socket_creation_blocked"] is True
    assert metrics["descendant_creation_blocked"] is True
    assert metrics["network_guard"] == "socket-audit-before-import; descendant-processes-refused"
    assert isinstance(metrics["peak_process_rss_kib"], int)


def test_fresh_worker_import_reread_and_metadata_metrics(tmp_path: Path) -> None:
    source, archive = tmp_path / "small.mbox", tmp_path / "archive"
    oracle = resources.generate_corpus(source, 4096, nominal_entry=1024)
    first = resources.measure_import(source, archive)
    resources._check_import(first, oracle, repeated=False)
    again = resources.measure_import(source, archive)
    resources._check_import(again, oracle, repeated=True)
    reread = resources.measure_import(source, archive, phase="reread")
    metadata = resources.measure_import(source, archive, phase="metadata")
    assert reread["explicit_reread_bytes"] == oracle.source_bytes + oracle.distinct_eml_bytes
    assert reread["explicit_reread_files"] == 1 + oracle.unique_objects
    assert metadata["metadata_sources_rows"] == 1
    assert metadata["metadata_objects_rows"] == oracle.unique_objects
    assert metadata["metadata_occurrences_rows"] == oracle.occurrences
    assert isinstance(first["proc_io_delta"], dict)
    assert isinstance(first["retained_metadata_bytes"], int)
    assert isinstance(first["sampled_peak_temporary_bytes"], int)
    # Stats contain no input paths, Message-ID, subject or body bytes.
    serialized = json.dumps(first)
    assert str(tmp_path) not in serialized
    assert "fixture@example.invalid" not in serialized
    assert "synthetic resource fixture" not in serialized


def test_preflight_refuses_before_creating_corpus(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "campaign"
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(
        shutil,
        "disk_usage",
        lambda _path: type(usage)(usage.total, usage.used, resources.MIN_FREE_BYTES - 1),
    )
    with pytest.raises(resources.InsufficientSpace, match="NOT RUN"):
        resources.run_campaign(workspace)
    assert list(workspace.iterdir()) == []


def test_generator_never_overwrites_existing_source(tmp_path: Path) -> None:
    source = tmp_path / "existing.mbox"
    source.write_bytes(b"existing witness")
    with pytest.raises(FileExistsError):
        resources.generate_corpus(source, 4096, nominal_entry=1024)
    assert source.read_bytes() == b"existing witness"


@pytest.mark.skipif(os.environ.get("GPB_A12") != "1", reason="set GPB_A12=1 for 100 MiB/1 GiB A12")
def test_a12_full_resource_campaign(tmp_path: Path) -> None:
    try:
        outcome = resources.run_campaign(tmp_path / "a12")
    except resources.InsufficientSpace as error:
        pytest.skip(str(error))
    print(json.dumps(outcome, sort_keys=True))
    assert outcome["status"] == "PASS"
