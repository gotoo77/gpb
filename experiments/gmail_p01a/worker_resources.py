"""Fresh resource worker: install network/descendant guard before other imports."""

from __future__ import annotations

import sys

_scratch_registry: str | None = None


def _guard(event: str, _args: tuple[object, ...]) -> None:
    if event.startswith("socket."):
        raise RuntimeError("network forbidden in A12 worker")
    if event in {
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.fork",
        "os.forkpty",
    }:
        raise RuntimeError("descendant processes forbidden in A12 worker")
    if event == "tempfile.mkdtemp" and _scratch_registry is not None:
        name = _args[0]
        if not isinstance(name, str) or "\n" in name:
            raise ValueError("unexpected worker scratch path")
        with open(_scratch_registry, "a", encoding="utf-8") as registry:
            registry.write(name + "\n")


sys.addaudithook(_guard)


def _io() -> dict[str, int]:
    from pathlib import Path

    return {
        key: int(value)
        for line in Path("/proc/self/io").read_text(encoding="ascii").splitlines()
        for key, value in [line.split(":", 1)]
    }


def _reread(root_name: str) -> dict[str, object]:
    import hashlib
    from pathlib import Path

    root = Path(root_name)
    count = 0
    total = 0
    for directory, suffix in (("sources", "*.mbox"), ("objects", "*.eml")):
        for path in (root / directory).glob(suffix):
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                while block := stream.read(64 * 1024):
                    digest.update(block)
                    total += len(block)
            if digest.hexdigest() != path.stem:
                raise ValueError("retained bytes failed checksum")
            count += 1
    return {"explicit_reread_bytes": total, "explicit_reread_files": count}


def _metadata(root_name: str) -> dict[str, object]:
    import sqlite3
    from pathlib import Path

    root = Path(root_name)
    counts: dict[str, object] = {}
    with sqlite3.connect(f"file:{root / 'state.sqlite3'}?mode=ro", uri=True) as connection:
        for table in ("sources", "objects", "occurrences"):
            # Iteration consumes every row without materializing the catalogue.
            count = sum(1 for _row in connection.execute(f"SELECT * FROM {table}"))
            counts[f"metadata_{table}_rows"] = count
    return counts


def _operation(source: str, root: str, phase: str, profile: str) -> dict[str, object]:
    if phase == "guard-probe":
        import socket
        import subprocess

        try:
            socket.socket()
        except RuntimeError:
            pass
        else:
            raise AssertionError("network guard did not block socket creation")
        try:
            subprocess.Popen([sys.executable, "-c", "raise SystemExit(99)"])
        except RuntimeError:
            return {"socket_creation_blocked": True, "descendant_creation_blocked": True}
        raise AssertionError("guard did not block descendant creation")
    if phase == "reread":
        return _reread(root)
    if phase == "metadata":
        return _metadata(root)
    from pathlib import Path

    from experiments.gmail_p01a import extractor

    outcome = extractor.import_mbox(
        Path(source), Path(root), limits=extractor.A12_LIMITS if profile == "extended" else None
    )
    return {
        "contract": extractor.CONTRACT,
        "configured_source_limit_bytes": (
            extractor.A12_LIMITS.source if profile == "extended" else extractor.MAX_SOURCE
        ),
        "configured_entry_limit_bytes": (
            extractor.A12_LIMITS.entry if profile == "extended" else extractor.MAX_ENTRY
        ),
        "source_bytes": outcome.source_size,
        "state": outcome.state,
        "occurrences": outcome.occurrences,
        "valid": outcome.valid,
        "objects": outcome.objects,
        "added_objects": outcome.added_objects,
        "added_occurrences": outcome.added_occurrences,
        "logical_source_eml_bytes_written": outcome.bytes_written,
        "anomaly_count": len(outcome.anomalies),
        "entry_limit_findings": sum(item.code == "entry-limit" for item in outcome.anomalies),
    }


def run(arguments: list[str]) -> int:
    global _scratch_registry

    import json
    import resource
    import time
    from pathlib import Path

    if len(arguments) != 5:
        return 2
    phase, source_name, root_name, profile, _scratch_registry = arguments
    root = Path(root_name)
    before = _io()
    started = time.perf_counter()
    try:
        metrics = _operation(source_name, root_name, phase, profile)
    except Exception as error:
        # No traceback, exception message, paths, message IDs or content on pipes.
        print(json.dumps({"status": "error", "error_type": type(error).__name__}))
        return 1
    elapsed = time.perf_counter() - started
    after = _io()
    retained = 0
    metadata_bytes = 0
    file_count = 0
    for path in root.rglob("*"):
        if path.is_file():
            size = path.stat().st_size
            retained += size
            file_count += 1
            if path.name.startswith("state.sqlite3"):
                metadata_bytes += size
    metrics.update(
        phase=phase,
        profile=profile,
        elapsed_seconds=elapsed,
        peak_process_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        retained_file_bytes=retained,
        retained_file_count=file_count,
        retained_metadata_bytes=metadata_bytes,
        proc_io_delta={name: after[name] - value for name, value in before.items()},
        network_guard="socket-audit-before-import; descendant-processes-refused",
    )
    print(json.dumps(metrics, sort_keys=True))
    return 0
