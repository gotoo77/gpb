"""Offline recovery vectors, including catalog-free and adversarial bundles."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path

import pytest

from experiments.gmail_p01a import extractor, recovery
from experiments.gmail_p01a.fixtures import ENVELOPE, encode, examples, sha


def catalogue(root: Path) -> dict[str, list[tuple[object, ...]]]:
    with sqlite3.connect(root / "state.sqlite3") as connection:
        return {
            table: list(connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2"))
            for table in ("sources", "objects", "occurrences")
        }


def snapshot(root: Path) -> dict[str, tuple[int, str]]:
    return {
        str(path.relative_to(root)): (stat.S_IMODE(path.stat().st_mode), sha(path.read_bytes()))
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def exported(tmp_path: Path) -> tuple[Path, Path, Path]:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()).mbox)
    archive = tmp_path / "archive"
    extractor.import_mbox(source, archive)
    manifest = tmp_path / "manifest.json"
    recovery.export_manifest(archive, manifest)
    bundle = tmp_path / "bundle"
    bundle.mkdir(mode=0o700)
    for name in ("sources", "objects"):
        shutil.copytree(archive / name, bundle / name)
    return archive, manifest, bundle


def test_rebuild_uses_only_manifest_and_bytes_preserves_metadata_and_anomalies(
    exported: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    archive, manifest, bundle = exported
    before = snapshot(archive), snapshot(bundle), manifest.read_bytes()
    expected = catalogue(archive)
    restored = tmp_path / "restored"
    previous_umask = os.umask(0)
    try:
        assert recovery.rebuild_archive(manifest, bundle, restored) == restored
    finally:
        os.umask(previous_umask)
    assert catalogue(restored) == expected
    assert (snapshot(archive), snapshot(bundle), manifest.read_bytes()) == before
    assert not (bundle / "state.sqlite3").exists()
    for path in (restored, *restored.rglob("*")):
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    source_row = expected["sources"][0]
    assert source_row[3] == "incomplete"
    occurrences = expected["occurrences"]
    assert len(occurrences) == 37
    assert sum(row[7] is not None for row in occurrences) == 35
    hashes = [row[7] for row in occurrences if row[7] is not None]
    assert len(set(hashes)) == 34


def test_manifest_can_recover_after_original_catalogue_is_lost(
    exported: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    archive, manifest, bundle = exported
    expected = catalogue(archive)
    (archive / "state.sqlite3").unlink()
    restored = recovery.rebuild_archive(manifest, bundle, tmp_path / "restored")
    assert catalogue(restored) == expected


@pytest.mark.parametrize("kind", ["sources", "objects"])
def test_corrupt_bytes_refuse_publication(
    exported: tuple[Path, Path, Path], tmp_path: Path, kind: str
) -> None:
    _, manifest, bundle = exported
    path = next((bundle / kind).iterdir())
    path.write_bytes(b"corrupt")
    before = snapshot(bundle)
    target = tmp_path / "restored"
    with pytest.raises(ValueError):
        recovery.rebuild_archive(manifest, bundle, target)
    assert not target.exists()
    assert snapshot(bundle) == before
    assert not list(tmp_path.glob(".gpb-recovery-*"))


@pytest.mark.parametrize(
    "attack",
    [
        "traversal",
        "absolute",
        "wrong-path",
        "unknown-version",
        "extra-field",
        "source-duplicate",
        "object-duplicate",
        "occurrence-duplicate",
        "wrong-reference",
        "cross-associated-object",
        "wrong-occurrence-anomaly",
        "false-missing-object",
        "wrong-size",
        "wrong-offset",
        "wrong-envelope",
        "wrong-state",
        "wrong-anomaly",
        "missing-occurrence",
        "missing-source",
        "wrong-limits",
    ],
)
def test_manifest_tampering_refused_without_destination(
    exported: tuple[Path, Path, Path], tmp_path: Path, attack: str
) -> None:
    _, manifest, bundle = exported
    document = json.loads(manifest.read_text())
    source = document["sources"][0]
    occurrence = document["occurrences"][0]
    if attack == "traversal":
        source["path"] = "../input.mbox"
    elif attack == "absolute":
        source["path"] = str(bundle / source["path"])
    elif attack == "wrong-path":
        source["path"] = "sources/other.mbox"
    elif attack == "unknown-version":
        document["version"] = 999
    elif attack == "extra-field":
        occurrence["untrusted"] = True
    elif attack.endswith("-duplicate"):
        key = {"source-duplicate": "sources", "object-duplicate": "objects"}.get(
            attack, "occurrences"
        )
        document[key].append(document[key][0])
    elif attack == "wrong-reference":
        occurrence["object_sha256"] = "0" * 64
    elif attack == "cross-associated-object":
        occurrence["object_sha256"] = next(
            item["sha256"]
            for item in document["objects"]
            if item["sha256"] != occurrence["object_sha256"]
        )
    elif attack == "wrong-occurrence-anomaly":
        document["occurrences"][-1]["anomalies"] = []
    elif attack == "false-missing-object":
        occurrence["object_sha256"] = None
        occurrence["anomalies"] = ["headers"]
    elif attack == "wrong-size":
        source["size"] += 1
    elif attack == "wrong-offset":
        occurrence["start"] += 1
    elif attack == "wrong-envelope":
        occurrence["envelope_hex"] = b"From false\n".hex()
    elif attack == "wrong-state":
        source["state"] = "complete"
    elif attack == "wrong-anomaly":
        source["anomalies"] = []
    elif attack == "missing-occurrence":
        document["occurrences"].pop()
    elif attack == "missing-source":
        document["sources"] = []
    elif attack == "wrong-limits":
        document["limits"]["source"] *= 2
    else:
        raise AssertionError(attack)
    manifest.write_text(json.dumps(document))
    target = tmp_path / "restored"
    with pytest.raises(ValueError):
        recovery.rebuild_archive(manifest, bundle, target)
    assert not target.exists()


def test_duplicate_json_keys_are_rejected(
    exported: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    _, manifest, bundle = exported
    manifest.write_text(manifest.read_text().replace('"version":1', '"version":1,"version":1'))
    with pytest.raises(ValueError, match="duplicate"):
        recovery.rebuild_archive(manifest, bundle, tmp_path / "restored")


@pytest.mark.parametrize("kind", ["file", "directory", "destination", "parent"])
def test_symlinks_refused(exported: tuple[Path, Path, Path], tmp_path: Path, kind: str) -> None:
    _, manifest, bundle = exported
    target = tmp_path / "restored"
    if kind == "file":
        path = next((bundle / "objects").iterdir())
        moved = tmp_path / "moved.eml"
        path.rename(moved)
        path.symlink_to(moved)
    elif kind == "directory":
        path = bundle / "sources"
        moved = tmp_path / "moved-sources"
        path.rename(moved)
        path.symlink_to(moved, target_is_directory=True)
    elif kind == "destination":
        target.symlink_to(tmp_path / "absent")
    else:
        parent = tmp_path / "linked-parent"
        parent.symlink_to(tmp_path, target_is_directory=True)
        target = parent / "restored"
    with pytest.raises(ValueError):
        recovery.rebuild_archive(manifest, bundle, target)
    assert not target.is_dir()


def test_existing_destination_and_export_are_never_overwritten(
    exported: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    archive, manifest, bundle = exported
    old = manifest.read_bytes()
    with pytest.raises(ValueError):
        recovery.export_manifest(archive, manifest)
    assert manifest.read_bytes() == old
    destination = tmp_path / "existing"
    destination.mkdir()
    with pytest.raises(ValueError):
        recovery.rebuild_archive(manifest, bundle, destination)
    assert list(destination.iterdir()) == []


def test_metadata_budget_refuses_large_manifest_before_parsing(
    exported: tuple[Path, Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, manifest, bundle = exported
    monkeypatch.setattr(recovery, "MAX_MANIFEST_BYTES", 20)
    with pytest.raises(ValueError, match=r"manifest.*limit"):
        recovery.rebuild_archive(manifest, bundle, tmp_path / "restored")


def test_full_oversized_envelope_recovers_without_promotion(tmp_path: Path) -> None:
    source = tmp_path / "envelope.mbox"
    envelope = b"From " + b"x" * (len(ENVELOPE) + extractor.BLOCK) + b"\n"
    source.write_bytes(envelope + b"Subject: synthetic\n\nbody\n\n")
    root = tmp_path / "archive"
    extractor.import_mbox(source, root)
    manifest = recovery.export_manifest(root, tmp_path / "manifest.json")
    rebuilt = recovery.rebuild_archive(manifest, root, tmp_path / "rebuilt")
    assert catalogue(rebuilt) == catalogue(root)
    assert catalogue(rebuilt)["occurrences"][0][6] == envelope
    assert catalogue(rebuilt)["sources"][0][3] == "incomplete"


def test_extended_profile_requires_explicit_matching_choice(tmp_path: Path) -> None:
    source = tmp_path / "input.mbox"
    source.write_bytes(encode(examples()[:2]).mbox)
    root = tmp_path / "archive"
    with extractor.using_limits(extractor.A12_LIMITS):
        extractor.import_mbox(source, root)
    manifest = recovery.export_manifest(
        root, tmp_path / "manifest.json", limits=extractor.A12_LIMITS
    )
    target = tmp_path / "rebuilt"
    with pytest.raises(ValueError, match="limits"):
        recovery.rebuild_archive(manifest, root, target)
    assert not target.exists()
    recovery.rebuild_archive(manifest, root, target, limits=extractor.A12_LIMITS)
    assert catalogue(target) == catalogue(root)


def test_export_budget_failure_leaves_no_manifest(
    exported: tuple[Path, Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive, _, _ = exported
    target = tmp_path / "too-small.json"
    monkeypatch.setattr(recovery, "MAX_MANIFEST_BYTES", 20)

    def unexpected_audit(root: Path, limits: extractor.Limits) -> None:
        raise AssertionError("metadata budget must be checked before source audit")

    monkeypatch.setattr(recovery, "_require_verified", unexpected_audit)
    with pytest.raises(ValueError, match=r"manifest.*limit"):
        recovery.export_manifest(archive, target)
    assert not target.exists()


def test_concurrent_empty_destination_cannot_be_overwritten(
    exported: tuple[Path, Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, manifest, bundle = exported
    target = tmp_path / "restored"
    publish = recovery._publish

    def raced_publish(staging: Path, destination: Path) -> None:
        destination.mkdir(mode=0o700)
        publish(staging, destination)

    monkeypatch.setattr(recovery, "_publish", raced_publish)
    with pytest.raises(ValueError, match="overwrite refused"):
        recovery.rebuild_archive(manifest, bundle, target)
    assert target.is_dir() and list(target.iterdir()) == []
    assert not list(tmp_path.glob(".gpb-recovery-*"))


@pytest.mark.parametrize("payload", [b"", b"preamble only\n", ENVELOPE + b"Subject: x\n\nx\n\n"])
def test_complete_and_anomalous_sources_with_few_or_zero_occurrences(
    tmp_path: Path, payload: bytes
) -> None:
    source = tmp_path / "input.mbox"
    source.write_bytes(payload)
    archive = tmp_path / "archive"
    extractor.import_mbox(source, archive)
    manifest = recovery.export_manifest(archive, tmp_path / "manifest.json")
    restored = recovery.rebuild_archive(manifest, archive, tmp_path / "restored")
    assert catalogue(restored) == catalogue(archive)


def test_multiple_sources_preserve_shared_objects_and_occurrence_identity(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    for index, values in enumerate((examples()[:2], examples()[:1] + examples()[2:4])):
        source = tmp_path / f"input-{index}.mbox"
        source.write_bytes(encode(values).mbox)
        extractor.import_mbox(source, archive)
    manifest = recovery.export_manifest(archive, tmp_path / "manifest.json")
    restored = recovery.rebuild_archive(manifest, archive, tmp_path / "restored")
    assert catalogue(restored) == catalogue(archive)
    assert len(catalogue(restored)["sources"]) == 2
    assert len(catalogue(restored)["objects"]) == 4
    assert len(catalogue(restored)["occurrences"]) == 5


def test_export_rejects_symlink_blob_directory(
    exported: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    archive, _, _ = exported
    original = archive / "objects"
    moved = tmp_path / "moved-objects"
    original.rename(moved)
    original.symlink_to(moved, target_is_directory=True)
    manifest = tmp_path / "refused.json"
    with pytest.raises(ValueError, match="symlink"):
        recovery.export_manifest(archive, manifest)
    assert not manifest.exists()
