from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_gmail_acquisition import Mailbox, install, message, modules, rows

WORKER = Path(__file__).with_name("gmail_resource_worker.py")


def test_real_process_crash_after_install(tmp_path, monkeypatch):
    result = subprocess.run(
        [sys.executable, str(WORKER), "crash", str(tmp_path), "1"],
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 73, result.stderr
    _, storage, sync = modules()
    root = tmp_path / "archive"
    assert rows(root, "SELECT state FROM runs") == [("running",)]
    assert rows(root, "SELECT count(*) FROM versions") == [(0,)]
    assert storage.verify(root)["errors"]["orphan"] == 1
    raw = b"Message-ID: <0@example.invalid>\n\n"
    raw += b"x" * (1024**2 - len(raw))
    box = Mailbox({None: {"messages": [{"id": "0"}]}}, {"0": message("0", raw)})
    box.account = "resource@example.invalid"
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(root, limit=None)["status"] == "complete"
    assert len(list((root / "objects").rglob("*.eml"))) == 1
    assert storage.verify(root)["status"] == "ok"


@pytest.mark.parametrize("count", [32, 128])
def test_synthetic_volume_and_resume(tmp_path, count):
    result = subprocess.run(
        [sys.executable, str(WORKER), "measure", str(tmp_path), str(count)],
        capture_output=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stderr
    measurements = json.loads(result.stdout)
    assert measurements["count"] == count and measurements["guard"]
    assert measurements["unique_bytes"] == count * 1024**2
    assert measurements["rss_kib"] < 128 * 1024
    assert measurements["resume_gets"] == count // 2
    print("GMAIL_P03A_RESOURCES " + json.dumps(measurements, sort_keys=True))
