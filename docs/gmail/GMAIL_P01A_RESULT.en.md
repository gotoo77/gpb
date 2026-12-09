# GMAIL-P0.1a — Local MBOX to EML fidelity result
[Français](GMAIL_P01A_RESULT.md) | [English](GMAIL_P01A_RESULT.en.md)

December 9, 2026. **GO to prepare P0.1b only. No overall P0.1 PASS.**
This spike is a synthetic experiment, not a production-ready Gmail importer.
The [P0.0 proposal](GMAIL_P00_PROPOSAL.en.md) is deliberately narrowed to the P0.1a scope here.

## Initial state and scope

- Repository `gotoo77/gpb`, **unchanged** branch `exp/gmail-p01a-mbox-fidelity`.
- Production: `d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459`.
- Actual documentation HEAD: `37247e9683a8de893f6b589a7223b059c8794804`
  (`docs: complete Gmail P0.0 discovery and feasibility`), direct child of production.
- Initially clean working tree. Before any writes, the guard verified exactly four additions
  since production: `docs/gmail/GMAIL_P00_{DISCOVERY,PROPOSAL}{,.en}.md`.
- Read all four P0.0 documents and relevant configuration, modules and tests. Initial baseline:
  Ruff lint/format PASS, mypy src PASS, **50 tests PASS in 84.51 s**.

Only [`experiments/gmail_p01a/`](../../experiments/gmail_p01a/) and these two result documents
are added. No changes to `src/`, `tests/`, configuration, CLI, dependencies, lockfile, workflows,
Photos schema/token or P0.0 documents. No commit/push/branch change. No network, real account,
personal archive, secrets, OAuth/API, ZIP/TGZ, FTS or restoration. All trial MBOX/EML/SQLite files
and measurements are generated in private temporary directories outside the repository. No binary
fixture is added to the repository.

## Contract frozen before the extractor

The [v1 contract](../../experiments/gmail_p01a/CONTRACT.en.md) was written and hashed before
extraction code. It was not changed to make tests pass.

- Identifier: `gpb-synth-mboxrd/1`; **no identification with real Takeout's dialect**.
- French contract SHA-256:
  `ca7f5b156aa0cf6636a971aa0896b7aec323c9f723e12f8061793b5734d30f41`.
- English contract SHA-256:
  `4c9fabbf6bca09ddfb55f6acd6711de2b7a5024ff770dbf6d8f2a8f9e0d20941`.

An entry starts with the exact LF envelope
`From fixture@example.invalid Sat Jan 01 00:00:00 2022`, followed by EML and one additional
separator LF, including at EOF. Each EML exclusively uses LF or CRLF; both styles may occur in
different entries. Extraction removes the envelope, **one** separator LF and **one** `>` from
`^>+From ` lines. Nothing else is normalized: folded headers, spaces, UTF-8 values, MIME and
trailing empty lines remain identical.

Purely synthetic example: EML lines `From a`, `>From b`, `>>From c` are transported as
`>From a`, `>>From b`, `>>>From c` and restored exactly. This vector is also written literally
in a test independent of transport generation.

Limits: 32 MiB source, 8 MiB encoded entry, 64 KiB lines/headers. Observable violations are
rejected or produce localized incomplete state without complete EML promotion. Source/entry/
header-bound tests lower constants inside tests only; excessive line/envelope cases actually
exceed 64 KiB. These are not A12 trials.

## Oracle and corpus

[`fixtures.py`](../../experiments/gmail_p01a/fixtures.py) builds expected EML **before** MBOX
encoding and never imports the extractor. Attachments exist as bytes before base64/quoted-printable;
expected SHA-256 values refer to those bytes, not parser output. The MBOX encoder is separate;
expected boundaries come from construction, not source parsing. Tests compare each complete EML
against reference bytes. The `email` parser only checks output attachments, never produces or
serializes EML. It is not proof of A9 independent reading.

Deterministic corpus: **37 occurrences**, **35 valid**, **34 distinct EMLs**, **three expected
attachments**. Addresses exclusively use `example.invalid`.

| Case | Evidence obtained |
|---|---|
| LF/CRLF, Unicode, folded header, trailing empty lines | Complete byte equality |
| `From `/`>From `/`>>From ` | Literal vector and exact extraction with both line-ending styles |
| Nested MIME, binary base64, quoted-printable, `message/rfc822` | EML equality and three recovered attachment hashes |
| Missing Message-ID; same Message-ID with two contents | Preserved representations without identifier-based merging |
| Two identical-byte occurrences | Two occurrence rows sharing one object |
| Ambiguous/repeated labels and unknown charset | Unchanged raw headers; no destructive interpretation |
| Synthetic “export” / “API-like” pair | Same body/identifier with an additional export header: different hashes, two objects |
| Malformed header and truncated last entry | Two expected anomalies, preserved source, incomplete state |

Reference source: **7,886 bytes**, SHA-256
`7c27c4d96e553c14c13f7cdc72302076076c1f92c11642f8c37597d1e5a4c949`.
Example binary-attachment hash before encoding, recovered after extraction:
`c4f455ba3bc42b5a57ca3e4b5eb66e51a6a5b6889103b1c28d619ee458835ef3`.

## Choices and observed results

Characterizing both `mailbox.mbox.get_bytes()` and `get_file()` on installed Linux Python shows
they leave mboxrd escapes in place. The vector's CRLF and empty lines are retained, but its bytes
are not yet the expected EML. These APIs are therefore not used as-is. Small explicit extraction
reads bounded lines and applies only contract v1. This establishes no behavior for every Python
version or other OS.

Source is opened as a regular file without following a symlink, hashed, copied by blocks and
compared with rereads of both input and copy. Inode/device, size, mtime_ns and ctime_ns are checked
before/after; input and copy are reread again before commit. Tests cover mutation after copying
while retaining size/mtime, mutation during extraction and a deliberately inconsistent copy.
None obtains success or committed occurrences. Normal processing leaves input identical. There
is no guarantee against hostile change-and-restore between observations; operators are assumed
not to modify the source concurrently.

Experimental storage: `sources/<sha>.mbox`, `objects/<sha>.eml`, `partials/`, `state.sqlite3`.
SQLite catalog **user_version=1**, three tables: `sources`, `objects`, `occurrences`. It does not
freeze a production model. An occurrence is `(source SHA-256, ordinal)` with zero-based/exclusive
end offsets, raw envelope and anomalies; ordinals start at one. Source retains bytes of invalid
entries, which have no complete object. Installation is exclusive, without overwriting; existing
objects are rehashed before reuse. No finalized source/blob deletion, only temporary cleanup.

| Main-corpus entry | Envelope start | Content start | Separator start | End | Result |
|---|---:|---:|---:|---:|---|
| 36, `bad-header` | 7727 | 7781 | 7800 | 7801 | `headers`, no object |
| 37, `truncated` | 7801 | 7855 | 7886 | 7886 | `separator`, no object |

The mixed corpus produces **37 occurrences, 35 valid, 34 objects, two anomalies**, state
`incomplete`. The corpus of only 35 valid entries produces `complete` under contract v1. For
both, **two additional reimports add zero objects and zero occurrences**; mixed-corpus anomalies
retain their identity.

Out-of-contract tests also cover preamble, other envelope, mixed line endings, isolated header
continuation, missing separator, empty source and limits. An oversized envelope is fully retained
in SQLite through block-based BLOB writing from the stabilized copy. Review exposed a truncated
metadata prefix in that case: reproducing failing test, correction, passing test and favorable
targeted rereview. The dialect did not change.

**Irreducible limit:** truncation after a complete line followed by a valid separator is also a
valid short message. One test demonstrates this ambiguity. Similar limits apply to an unescaped
`From ` resembling an envelope and certain final LFs. Neither these cases nor every form of MIME
corruption is claimed to be universally detectable.

## Privacy and isolation

Experimental tests install a Python audit hook rejecting `socket.*` events. A control test checks
socket creation is rejected **before** creation; no network connection probe is performed. Imports
and measurement run under this guard and emit no permitted network operation. Extraction code
uses no network library and starts no subprocess. Limits: this is neither packet capture nor kernel
isolation; it establishes nothing for native code bypassing audit or a future subprocess. None of
those paths is used by this spike.

Every output file/directory's permissions are actually read on the Linux filesystem: **0600/0700**,
including under test `umask(0)`. Temporaries are private. Import writes nothing to stdout/stderr;
the measurement test prints counters only. A synthetic Photos witness library (configuration,
SQLite, media) is snapshotted by path/mode/hash before and after three imports: **byte-identical**.
No production module imports the experiment; their contents remain those of the reference.

## Resources: first measurement, not A12 validation

`test_small_corpus_measurement`, Python 3.14.3, SQLite 3.50.4, Linux pytest process, mixed
7,886-byte corpus. Observed indicative measurement:

| Measurement | Value |
|---|---:|
| Import duration | 1.477952 s |
| Peak pytest process RSS, including runtime/plugins | 54,092 KiB |
| Retained unique EML | 5,668 bytes |
| New logical source + unique EML writes | 13,554 bytes, roughly 1.72 × MBOX |
| Retained archive files including SQLite | 50,418 bytes |
| `/proc/self/io` `wchar` delta | 135,206 bytes |
| `/proc/self/io` `write_bytes` delta | 319,488 bytes |

Process counters include temporary and SQLite/journal writes; logical bytes exclude these. Fixture
generation and original input MBOX are outside measurement. Tiny-catalog and test-protocol overhead
dominate proportional cost here: no throughput, RSS or disk-ratio extrapolation to 100 MiB/1 GiB.
Neither power-loss durability nor a 256 MiB RSS limit is validated.

## Validation and reproduction

From the root with the existing `.venv`, without network resolution:

```bash
task_tmp=$(mktemp -d /tmp/gpb-p01a.XXXXXX)
export PYTHONDONTWRITEBYTECODE=1
.venv/bin/ruff check --no-cache .
.venv/bin/ruff format --no-cache --check .
.venv/bin/mypy src --cache-dir "$task_tmp/mypy-src"
MYPYPATH=src .venv/bin/mypy --explicit-package-bases src experiments/gmail_p01a --cache-dir "$task_tmp/mypy-spike"
.venv/bin/pytest -o cache_dir="$task_tmp/cache-existing" --basetemp="$task_tmp/existing"
.venv/bin/python -m pytest experiments/gmail_p01a -o cache_dir="$task_tmp/cache-spike" --basetemp="$task_tmp/spike"
.venv/bin/python -m pytest experiments/gmail_p01a -k small_corpus_measurement -s -o cache_dir="$task_tmp/cache-measure" --basetemp="$task_tmp/measure"
git diff --check
```

Commands executed during the study use the same tools/options with `/tmp/gpb-p01a-*` caches and
pytest's default private trial directories. Use `python -m pytest` for the experiment: the `pytest`
executable alone does not necessarily add repository root to `sys.path` for this uninstalled
experimental package. No packaging change was made to address this.
Closing results: **50 existing tests PASS in 87.60 s**, **24 spike tests PASS in 44.50 s**,
Ruff lint/format **PASS**, mypy src **PASS** (10 files), src + spike **PASS** (15 files).

| Criterion | P0.1a status | Evidence and limitation |
|---|---|---|
| A1 | PASS | Production/existing tests unchanged; 50 existing tests; 24 explicitly run new tests; Ruff lint/format and strict mypy src + spike pass; identical Photos witness |
| A2 | PASS | Source/copy size/hash agree; rereads/stat; mutation/inconsistency refused in tested cases |
| A3 | PASS | 35 valid EMLs equal oracle, three attachment hashes; only admitted v1 transformations |
| A4 | PASS | Two localized corpus anomalies; tested unsupported cases/bounds; documented ambiguities; no universal detection |
| A5 | PASS | Two additional reimports add zero objects/occurrences, preserve multiplicity, valid/mixed corpora |
| A6 | PASS | 34 exact blobs, distinct colliding Message-IDs and unmerged synthetic pair; no normalized deduplication |
| A7 | NOT RUN | Corruption/missing-file verification campaign reserved for P0.1b; simple A2/A6 rehashing does not establish this criterion |
| A8 | NOT RUN | No Gmail-boundary SIGINT/ENOSPC/crash tests; existing Photos tests do not establish spike recovery |
| A9 | NOT RUN | No manifest, reconstruction or independent-client reading; reserved for P0.1b |
| A10 | PASS | Fictional corpus, Python network guard, checked Linux permissions, no content in logs; network proof limitations above |
| A11 | N/A | No spike CLI, only Python API called by pytest; no production command added |
| A12 | NOT RUN | Small measurement only; no 100 MiB/1 GiB corpus, large individual message or RSS threshold validation |

Clippy: **NOT RUN**, not applicable to Python. Remote CI/build: **NOT RUN**, no packaging/CI
change or dependency installation. Initial development collection/type/lint failures were corrected
without weakening rules. Fidelity test was observed failing on the stub before implementation;
the envelope defect was also reproduced with a failing test.

## Files and closing decision

Additions: `CONTRACT.md`, `CONTRACT.en.md`, `__init__.py`, `fixtures.py`, `extractor.py`,
`conftest.py`, `test_fidelity.py` under `experiments/gmail_p01a/`;
`docs/gmail/GMAIL_P01A_RESULT.md` and `GMAIL_P01A_RESULT.en.md`. Fixtures are generated by code,
never saved in the repository. Tracked diff from HEAD remains empty; since production it retains
only the four already-approved P0.0 documents, supplemented by these nine new uncommitted files.
Closing scope and link inspection performed separately.

**GO to prepare P0.1b**, under this synthetic contract and these limitations. No remaining blocker
to that preparation. Real Takeout dialect, fidelity with real data and independent restoration
are not established. P0.1b authorization/scope still need human validation: A7/A8/A9/A12, large
individual message and revalidation of other criteria. Stop here; no production release,
commit/push or P0.1b implementation.
