"""Synthetic tests only: isolated user config and no socket operations."""

from __future__ import annotations

import sys

import pytest


def deny_network(event: str, _args: tuple[object, ...]) -> None:
    if event.startswith("socket."):
        raise RuntimeError("network forbidden in tests")


sys.addaudithook(deny_network)


@pytest.fixture(autouse=True)
def isolated_user_config(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("GPB_LIBRARY", raising=False)
