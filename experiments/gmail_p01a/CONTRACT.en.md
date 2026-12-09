# Synthetic extraction contract v1
[Français](CONTRACT.md) | [English](CONTRACT.en.md)

Identifier frozen before the extractor: **gpb-synth-mboxrd/1**. P0.1a experiment only,
with no claim about real Google Takeout. Expected evidence is equality with EML bytes built
before MBOX encoding, never MIME serialization.

## Grammar and transformations

- A source concatenates at least one entry, without a preamble.
- Each envelope is exactly `From fixture@example.invalid Sat Jan 01 00:00:00 2022`
  followed by LF. Every physical line starting with `From ` starts a candidate entry;
  any other envelope is an anomaly, never an implicit dialect extension.
- An EML has at least one `name: value` header, optional space/tab-indented continuations,
  an empty line separating headers from body and a final line ending. Header names use
  printable ASCII except colon; raw values are retained.
- Each EML uses exclusively LF or exclusively CRLF. Different entries may choose different
  styles. No bare CR. UTF-8 values are allowed without normalization.
- For mboxrd transport, each EML line starting with zero or more `>` followed by `From `
  receives exactly one additional `>`. Extraction removes exactly one `>` from every line
  matching `^>+From `. Other lines and all line endings remain unchanged.
- Exactly one additional LF follows the encoded EML, including at EOF. Extraction removes
  exactly that final LF, never all trailing empty lines.
- Spike limits: 32 MiB source, 8 MiB encoded entry, 64 KiB physical line, 64 KiB headers.
  Exceeding a limit means localized incomplete/error state, never accepted truncation.
  Large individual messages and large corpora belong to P0.1b.

## Anomalies and indeterminate cases

An invalid envelope, preamble, missing trailing separator, malformed headers, mixed line
endings or exceeded limit is anomalous when observable under this grammar. Each candidate
entry retains its ordinal (one-based), source offsets (zero-based, exclusive end), raw
envelope and anomaly codes. Invalid entries have no blob promoted as complete; their bytes
remain available in the preserved source.

A body cut after a complete line and followed by a valid separator can be indistinguishable
from a shorter message. An unescaped `From ` line resembling an envelope can be
indistinguishable from a boundary. A body's final empty LF line can hide a missing separator.
Without an external reference length/hash, no universal detection is claimed. The spike does
not validate all MIME grammar, signatures, declared charsets or `X-Gmail-Labels` semantics.
These bytes are retained without merging or destructive interpretation. Complete state
means compliance with this bounded contract only.

## Preservation and identity

Copy source by blocks into a private directory outside the repository. SHA-256 and size
before copying, during copying, by rereading input after copying and by rereading the copy
must agree. Compare descriptor/path inode/device identity, size, mtime_ns and ctime_ns before
and after; reread input once more after extraction before committing. Any disagreement
precludes success. No guarantee against a hostile writer able to change then restore bytes
between observations; exclusive operator access is assumed. The stabilized copy is the
extractor's only input.

A blob is identified by exact EML SHA-256. An occurrence is `(source sha256, ordinal)`;
identical bytes at two ordinals mean two occurrences and one blob. Preserve envelope start,
content start, separator start and entry end. Metadata uses an experimental SQLite catalog
with `user_version=1`, without Photos schema. Object existence alone is insufficient:
check hash/size before reuse. Exclusive installation without silent overwrite. No merging
by Message-ID or labels.

Files `0600`, directories `0700`, checked on Linux. The spike never deletes finalized
sources/objects. Unpromoted temporaries are cleaned up. Errors/anomalies can leave preserved
sources/blobs, without claiming a disk/SQLite transaction. No recovery engine, restoration,
power-loss guarantee or P0.1b manifest. No network or CLI; only Python calls from tests.
