"""Opt-in A12 resource campaign; synthetic bytes, temporary storage, no product CLI."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

ENVELOPE = b"From fixture@example.invalid Sat Jan 01 00:00:00 2022\n"
BLOCK = 64 * 1024
MIB = 1024**2
GIB = 1024**3
MIN_FREE_BYTES = 8 * GIB
RSS_BUDGET_KIB = 256 * 1024
SAMPLE_SECONDS = 0.02


@dataclass(frozen=True)
class Corpus:
    """Construction oracle, independent of extraction and MIME serialization."""

    source_bytes: int
    occurrences: int
    unique_objects: int
    anomalies: int
    distinct_eml_bytes: int
    maximum_entry_bytes: int


class InsufficientSpace(RuntimeError):
    """The campaign was not started because its workspace has insufficient space."""


def _private_file(path: Path) -> BinaryIO:
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    return os.fdopen(descriptor, "wb")


def _write_entry(stream: BinaryIO, size: int, identity: int, *, anomalous: bool) -> None:
    # size includes the envelope and the additional LF transport separator.
    tag = f"{identity:016x}".encode("ascii")
    headers = (
        b"From: fixture@example.invalid\n"
        b"Message-ID: <a12-" + tag + b"@example.invalid>\n"
        b"Subject: synthetic resource fixture\n\n"
    )
    if anomalous:
        headers = b"invalid-header-" + tag + b"\n\n"
    remaining = size - len(ENVELOPE) - len(headers) - 1
    if remaining < 1:
        raise ValueError("entry too small for synthetic headers and terminal LF")
    stream.write(ENVELOPE)
    stream.write(headers)
    block_number = 0
    while remaining:
        length = min(BLOCK, remaining)
        # ASCII avoids accidental From envelopes and embedded CR/LF. Every
        # content block depends on both message identity and block position.
        seed = tag + b":" + str(block_number).encode("ascii")
        body = hashlib.shake_256(seed).hexdigest((length + 1) // 2).encode("ascii")
        stream.write(body[: length - 1] + b"\n")
        remaining -= length
        block_number += 1
    stream.write(b"\n")


def generate_corpus(path: Path, size: int, *, nominal_entry: int = 512 * 1024) -> Corpus:
    """Stream an exact-size source, half unique messages and half repeated ones.

    Adjacent pairs have identical EML bytes; each new pair has distinct headers
    AND body content. Nothing is deduplicated before being written to the source.
    The campaign's 100 MiB and 1 GiB sizes divide the nominal entry size exactly.
    """
    if nominal_entry < 256 or size < nominal_entry:
        raise ValueError("source must contain at least one entry of at least 256 bytes")
    count, remainder = divmod(size, nominal_entry)
    sizes = [nominal_entry] * count
    sizes[-1] += remainder
    seen: set[tuple[int, int]] = set()
    distinct_bytes = 0
    with _private_file(path) as stream:
        for index, entry_size in enumerate(sizes):
            identity = index // 2
            _write_entry(stream, entry_size, identity, anomalous=False)
            key = identity, entry_size
            if key not in seen:
                seen.add(key)
                distinct_bytes += entry_size - len(ENVELOPE) - 1
    if path.stat().st_size != size:
        raise AssertionError("generator source size disagrees with construction")
    return Corpus(size, count, len(seen), 0, distinct_bytes, max(sizes) - len(ENVELOPE))


def generate_many(path: Path, *, count: int = 2000, anomalous: bool = False) -> Corpus:
    """A separate cardinality scenario: all messages are small and distinct."""
    if count < 1:
        raise ValueError("positive occurrence count required")
    entry_size = 512
    with _private_file(path) as stream:
        for identity in range(count):
            _write_entry(stream, entry_size, identity, anomalous=anomalous)
    return Corpus(
        count * entry_size,
        count,
        0 if anomalous else count,
        count if anomalous else 0,
        0 if anomalous else count * (entry_size - len(ENVELOPE) - 1),
        entry_size - len(ENVELOPE),
    )


def generate_single(path: Path, *, entry_bytes: int) -> Corpus:
    """entry_bytes includes the final separator, as the extractor's bound does."""
    size = len(ENVELOPE) + entry_bytes
    with _private_file(path) as stream:
        _write_entry(stream, size, 0, anomalous=False)
    return Corpus(size, 1, 1, 0, entry_bytes - 1, entry_bytes)


def _temporary_bytes(root: Path, scratch_roots: set[Path]) -> int:
    # Parent-side sampling does not add directory scans to the child's /proc IO.
    # This is sampled logical temporary volume, not an exact physical disk peak.
    paths = set((root / "partials").rglob("*"))
    paths.update(root.glob("state.sqlite3-*"))
    for scratch in scratch_roots:
        paths.update(scratch.rglob("*"))
    total = 0
    for path in paths:
        # A temporary file may disappear between enumeration and stat.
        with suppress(FileNotFoundError):
            if path.is_file():
                total += path.stat().st_size
    return total


def measure_import(
    source: Path,
    archive: Path,
    *,
    phase: str = "import",
    profile: str = "extended",
    timeout: float = 900,
) -> dict[str, object]:
    """Run one operation in a fresh guarded process; generation is excluded.

    phase='reread' measures an explicit bounded reread of retained source/EMLs;
    phase='metadata' measures a separate SQLite catalogue scan. These diagnostic
    scans are not estimates of time spent inside the importer. Import /proc IO
    includes its own repeated hashing, object validation and metadata writes.
    """
    if phase not in {"import", "reread", "metadata", "guard-probe"}:
        raise ValueError("unknown resource phase")
    if profile not in {"default", "extended"}:
        raise ValueError("unknown resource profile")
    repo = Path(__file__).resolve().parents[2]
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONPATH"] = str(repo)
    command = [
        sys.executable,
        "-B",
        "-c",
        "import sys; from experiments.gmail_p01a.worker_resources import run; "
        "raise SystemExit(run(sys.argv[1:]))",
        phase,
        str(source.resolve()),
        str(archive.resolve()),
        profile,
    ]
    started = time.monotonic()
    samples = 0
    peak = 0
    # The worker emits one small JSON object only after measurement, so its pipe
    # cannot fill while the parent samples temporary files.
    scratch_roots: set[Path] = set()
    with tempfile.TemporaryDirectory(prefix="gpb-a12-observe-", dir=source.parent) as control:
        registry = Path(control) / "scratch-paths"
        with _private_file(registry):
            pass
        command.append(str(registry))
        with subprocess.Popen(
            command, cwd=repo, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        ) as process:
            try:
                while process.poll() is None:
                    # The child's audit hook records mkdtemp before creation,
                    # including verify_archive's explicit /tmp scratch paths.
                    scratch_roots.update(
                        Path(line.rstrip("\n"))
                        for line in registry.read_text(encoding="utf-8").splitlines(keepends=True)
                        if line.endswith("\n")
                    )
                    peak = max(peak, _temporary_bytes(archive, scratch_roots))
                    samples += 1
                    if time.monotonic() - started > timeout:
                        raise TimeoutError("resource worker exceeded time budget")
                    time.sleep(SAMPLE_SECONDS)
                stdout, _stderr = process.communicate()
            except BaseException:
                process.kill()
                process.communicate()
                raise
    if process.returncode:
        # Never replay child output, which could contain private data if broken.
        raise RuntimeError(f"resource worker failed with exit status {process.returncode}")
    payload: object = json.loads(stdout)
    if not isinstance(payload, dict) or not all(isinstance(key, str) for key in payload):
        raise ValueError("invalid resource worker metrics")
    result: dict[str, object] = payload
    result.update(
        sampled_peak_temporary_bytes=peak,
        temporary_sampling_interval_seconds=SAMPLE_SECONDS,
        temporary_samples=samples,
        temporary_peak_is_sampled_lower_bound=True,
        audit_scratch_directories_observed=len(scratch_roots),
        temporary_sampling_scope="archive-partials+sqlite-journal+worker-audited-temp-directories",
        parent_elapsed_seconds=time.monotonic() - started,
    )
    return result


def _check_import(result: dict[str, object], oracle: Corpus, *, repeated: bool) -> None:
    expected: dict[str, object] = {
        "source_bytes": oracle.source_bytes,
        "occurrences": oracle.occurrences,
        "valid": oracle.occurrences - oracle.anomalies,
        "objects": oracle.unique_objects,
        "anomaly_count": oracle.anomalies,
        "state": "incomplete" if oracle.anomalies else "complete",
        "added_occurrences": 0 if repeated else oracle.occurrences,
        "added_objects": 0 if repeated else oracle.unique_objects,
        "logical_source_eml_bytes_written": (
            0 if repeated else oracle.source_bytes + oracle.distinct_eml_bytes
        ),
    }
    for name, value in expected.items():
        if result.get(name) != value:
            raise AssertionError(f"resource import disagrees with oracle: {name}")
    rss = result.get("peak_process_rss_kib")
    if not isinstance(rss, int) or rss >= RSS_BUDGET_KIB:
        raise AssertionError("fresh import worker exceeded 256 MiB RSS budget")


def run_campaign(workspace: Path) -> dict[str, object]:
    """Generate and measure opt-in A12 scenarios, returning content-free JSON data.

    The caller owns cleanup. No corpus is generated before the 8 GiB free-space
    preflight, and no existing input/archive is overwritten. Inputs and archives
    must remain in a private temporary directory outside the repository.
    """
    repo = Path(__file__).resolve().parents[2]
    location = workspace.resolve()
    if (
        workspace.is_symlink()
        or location.is_relative_to(repo)
        or not location.is_relative_to(Path(tempfile.gettempdir()).resolve())
    ):
        raise ValueError("campaign workspace must be temporary, outside repository")
    workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    if workspace.stat().st_mode & 0o777 != 0o700 or any(workspace.iterdir()):
        raise ValueError("campaign workspace must be private and empty")
    available = shutil.disk_usage(workspace).free
    if available < MIN_FREE_BYTES:
        raise InsufficientSpace("A12 NOT RUN: at least 8 GiB free required")
    cases: dict[str, object] = {}

    def progress(stage: str, case: str) -> None:
        temporary = workspace / "progress.partial"
        with _private_file(temporary) as stream:
            stream.write(
                json.dumps(
                    {"status": "RUNNING", "stage": stage, "case": case, "cases": cases}
                ).encode()
            )
        temporary.replace(workspace / "progress.json")

    for name, size in (("100MiB", 100 * MIB), ("1GiB", GIB), ("small", 0), ("anomalies", 0)):
        if shutil.disk_usage(workspace).free < max(3 * size, 256 * MIB):
            raise InsufficientSpace("A12 interrupted: insufficient remaining disk space")
        progress("generation", name)
        source = workspace / f"{name}.mbox"
        oracle = (
            generate_corpus(source, size)
            if size
            else generate_many(source, anomalous=name == "anomalies")
        )
        archive = workspace / f"{name}-archive"
        progress("first-import", name)
        first = measure_import(source, archive)
        cases[name] = {"construction_oracle": asdict(oracle), "first_import": first}
        _check_import(first, oracle, repeated=False)
        progress("repeat-import", name)
        again = measure_import(source, archive)
        _check_import(again, oracle, repeated=True)
        progress("diagnostics", name)
        cases[name] = {
            "construction_oracle": asdict(oracle),
            "first_import": first,
            "repeat_import": again,
            "explicit_retained_byte_reread": measure_import(source, archive, phase="reread"),
            "explicit_metadata_scan": measure_import(source, archive, phase="metadata"),
        }
    progress("entry-bounds", "entry_bounds")
    large_source = workspace / "entry-9MiB.mbox"
    large_oracle = generate_single(large_source, entry_bytes=9 * MIB)
    default_result = measure_import(large_source, workspace / "entry-default", profile="default")
    if default_result.get("valid") != 0 or default_result.get("entry_limit_findings") != 1:
        raise AssertionError("default 8 MiB bound was not preserved")
    extended_result = measure_import(large_source, workspace / "entry-extended")
    _check_import(extended_result, large_oracle, repeated=False)
    oversized = workspace / "entry-over-32MiB.mbox"
    generate_single(oversized, entry_bytes=32 * MIB + 1)
    oversized_result = measure_import(oversized, workspace / "entry-refused")
    if oversized_result.get("valid") != 0 or oversized_result.get("entry_limit_findings") != 1:
        raise AssertionError("extended 32 MiB entry bound was not enforced")
    cases["entry_bounds"] = {
        "default_9MiB_refused": default_result,
        "extended_9MiB_accepted": extended_result,
        "extended_over_32MiB_refused": oversized_result,
    }
    progress("complete", "all")
    return {
        "campaign": "a12-extended/1",
        "status": "PASS",
        "initial_available_bytes": available,
        "minimum_free_bytes": MIN_FREE_BYTES,
        "rss_budget_kib": RSS_BUDGET_KIB,
        "generation_outside_measured_worker": True,
        "cases": cases,
    }
