"""In-process network prohibition for experimental tests; never probes the network."""

from __future__ import annotations

import sys


def deny_network(event: str, _args: tuple[object, ...]) -> None:
    if event.startswith("socket."):
        raise RuntimeError("network forbidden in P0.1a tests")


sys.addaudithook(deny_network)
