"""Deterministic byte oracle built BEFORE MBOX transport encoding; no extractor imports."""

from __future__ import annotations

import base64
import hashlib
import quopri
import re
from dataclasses import dataclass

ENVELOPE = b"From fixture@example.invalid Sat Jan 01 00:00:00 2022\n"
BINARY = bytes(range(256)) + b"\x00\xffsynthetic attachment\n"
QP = "pièce jointe synthétique\n".encode()


@dataclass(frozen=True)
class Example:
    name: str
    eml: bytes
    attachment_hashes: tuple[str, ...] = ()
    anomaly: str | None = None
    omit_separator: bool = False


@dataclass(frozen=True)
class Encoded:
    examples: tuple[Example, ...]
    mbox: bytes
    # Expected boundaries computed by construction, never by extraction.
    bounds: tuple[tuple[int, int, int, int], ...]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def message(headers: bytes, body: bytes, eol: bytes = b"\n") -> bytes:
    return (
        b"From: fixture@example.invalid\nTo: reader@example.invalid\n" + headers + b"\n" + body
    ).replace(b"\n", eol)


def examples() -> tuple[Example, ...]:
    values = []
    for index in range(24):
        extra = b""
        if index == 21:
            extra = "X-Note: été\n\tvaleur pliée\n".encode()
        elif index == 22:
            extra = b'X-Gmail-Labels: "comma,label", a,,b\nX-Gmail-Labels: second\n'
        elif index == 23:
            extra = b'Content-Type: text/plain; charset="x-unknown-fixture"\n'
        values.append(
            Example(
                f"text-{index:02}",
                message(
                    f"Message-ID: <{index}@example.invalid>\nSubject: fixture-{index}\n".encode()
                    + extra,
                    f"Synthetic body {index}.\n\n".encode(),
                    b"\r\n" if index % 2 else b"\n",
                ),
            )
        )
    for eol, name in ((b"\n", "escape-lf"), (b"\r\n", "escape-crlf")):
        values.append(
            Example(name, message(b"Subject: escapes\n", b"From a\n>From b\n>>From c\n", eol))
        )
    nested = (
        b"--outer\nContent-Type: multipart/mixed; boundary=inner\n\n"
        b"--inner\nContent-Type: application/octet-stream\n"
        b"Content-Disposition: attachment; filename=bytes.bin\n"
        b"Content-Transfer-Encoding: base64\n\n"
        + base64.encodebytes(BINARY)
        + b"--inner--\n--outer--\n"
    )
    values.append(
        Example(
            "nested-base64",
            message(b"MIME-Version: 1.0\nContent-Type: multipart/mixed; boundary=outer\n", nested),
            (sha(BINARY),),
        )
    )
    values.append(
        Example(
            "quoted-printable",
            message(
                b"Content-Type: application/octet-stream\n"
                b"Content-Disposition: attachment; filename=quoted.txt\n"
                b"Content-Transfer-Encoding: quoted-printable\n",
                quopri.encodestring(QP),
            ),
            (sha(QP),),
        )
    )
    child = message(
        b"Content-Type: application/octet-stream\n"
        b"Content-Disposition: attachment; filename=child.bin\n"
        b"Content-Transfer-Encoding: base64\n",
        base64.encodebytes(BINARY[::-1]),
    )
    values.append(
        Example(
            "attached-message",
            message(b"Content-Type: message/rfc822\n", child),
            (sha(BINARY[::-1]),),
        )
    )
    values.append(Example("missing-id", message(b"Subject: no ID\n", b"No ID.\n")))
    for payload in (b"one", b"two"):
        values.append(
            Example(
                "collision-" + payload.decode(),
                message(b"Message-ID: <shared@example.invalid>\n", payload + b"\n"),
            )
        )
    values.append(Example("duplicate", values[0].eml))
    raw = message(b"Message-ID: <pair@example.invalid>\nSubject: pair\n", b"Same body.\n")
    values.extend(
        (
            Example("export-representation", b"X-Gmail-Labels: Inbox\n" + raw),
            Example("api-like-representation", raw),
            Example("bad-header", b"not a header\n\nbody\n", anomaly="headers"),
            Example(
                "truncated",
                b"Subject: incomplete\n\ncut midway",
                anomaly="separator",
                omit_separator=True,
            ),
        )
    )
    return tuple(values)


def encode(values: tuple[Example, ...]) -> Encoded:
    # Transport generator is intentionally separate from extraction. Oracle EML
    # already exists; literal transport vectors in tests check this generator.
    source = bytearray()
    bounds = []
    for value in values:
        start = len(source)
        source.extend(ENVELOPE)
        content = len(source)
        for line in value.eml.splitlines(keepends=True):
            # Only LF is a physical separator. Binary fixture payload is encoded.
            source.extend(b">" + line if re.match(rb"^>*From ", line) else line)
        separator = len(source)
        if not value.omit_separator:
            source.extend(b"\n")
        bounds.append((start, content, separator, len(source)))
    return Encoded(values, bytes(source), tuple(bounds))
