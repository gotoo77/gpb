"""Synthetic subprocess only; no operator paths or live network."""

from __future__ import annotations

import base64
import json
import os
import resource
import socket
import sys
import time
from pathlib import Path

import httpx
import pytest
from conftest import deny_network
from test_gmail_acquisition import install, modules

sys.addaudithook(deny_network)


def peak_rss_kib():
    # ru_maxrss survives exec and can reflect the pytest parent's earlier corpus,
    # rather than this interpreter. VmHWM belongs to the current process image.
    with Path("/proc/self/status").open(encoding="ascii") as source:
        for line in source:
            if line.startswith("VmHWM:"):
                _, value, unit = line.split()
                assert unit == "kB"
                return int(value)
    raise AssertionError("Linux VmHWM unavailable")


def main():
    mode, location, count_text = sys.argv[1:]
    base = Path(location)
    count = int(count_text)
    os.environ["HOME"] = str(base)
    os.environ["XDG_CONFIG_HOME"] = str(base / "config")
    try:
        socket.socket()
    except RuntimeError:
        guard = True
    else:
        raise AssertionError("socket guard missing")

    # Do not let a dependency escape the Python socket guard through a descendant.
    def deny_descendants(event, _args):
        if event in {"subprocess.Popen", "os.system", "os.posix_spawn"}:
            raise RuntimeError("descendant forbidden")

    sys.addaudithook(deny_descendants)
    _, storage, sync = modules()
    root = base / "archive"
    storage.initialize(root)
    gets = 0
    raw_size = 1024**2

    def handler(request):
        nonlocal gets
        if request.url.path.endswith("/profile"):
            value = {"emailAddress": "resource@example.invalid"}
        elif request.url.path.endswith("/messages"):
            start = int(request.url.params.get("pageToken", "0"))
            stop = min(start + 100, count)
            value = {"messages": [{"id": str(index)} for index in range(start, stop)]}
            if stop < count:
                value["nextPageToken"] = str(stop)
        else:
            gets += 1
            identifier = request.url.path.rsplit("/", 1)[1]
            header = f"Message-ID: <{identifier}@example.invalid>\n\n".encode()
            raw = header + b"x" * (raw_size - len(header))
            value = {"id": identifier, "raw": base64.urlsafe_b64encode(raw).decode()}
        return httpx.Response(200, json=value)

    with pytest.MonkeyPatch.context() as monkeypatch:
        install(monkeypatch, base, handler)
        original = storage.Archive.install
        seen = 0

        def stop(self, raw):
            nonlocal seen
            seen += 1
            if mode == "crash":
                original(self, raw)
                os._exit(73)
            if seen == count // 2 + 1:
                raise KeyboardInterrupt()
            return original(self, raw)

        monkeypatch.setattr(storage.Archive, "install", stop)
        started = time.monotonic()
        first = sync.synchronize(root, limit=None)
        first_seconds = time.monotonic() - started
        assert first["status"] == "interrupted"
        monkeypatch.setattr(storage.Archive, "install", original)
        gets = 0
        started = time.monotonic()
        resumed = sync.synchronize(root, limit=None)
        resumed_seconds = time.monotonic() - started
        assert resumed["status"] == "complete" and resumed["validated"] == count
        assert gets == count - count // 2
        assert storage.verify(root)["status"] == "ok"
        report = storage.report(root)
        assert report["unique_bytes"] == count * raw_size
        disk = sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
        print(
            json.dumps(
                {
                    "count": count,
                    "raw_size": raw_size,
                    "unique_bytes": report["unique_bytes"],
                    "disk_bytes": disk,
                    "rss_kib": peak_rss_kib(),
                    "ru_maxrss_including_pre_exec_kib": resource.getrusage(
                        resource.RUSAGE_SELF
                    ).ru_maxrss,
                    "first_seconds": first_seconds,
                    "resume_seconds": resumed_seconds,
                    "resume_gets": gets,
                    "guard": guard,
                }
            )
        )


if __name__ == "__main__":
    main()
