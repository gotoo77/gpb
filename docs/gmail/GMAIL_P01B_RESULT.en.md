# GMAIL-P0.1b — Robustness, integrity and recovery
[Français](GMAIL_P01B_RESULT.md) | [English](GMAIL_P01B_RESULT.en.md)

December 9, 2026. **NO-GO to prepare P0.2: A9 is not fully validated.**
Synthetic integrity, recovery and resource evidence is positive; faithful reading in an independent
tool remains unvalidated. **No overall P0.1 PASS.** No real account, real Takeout or production-ready
importer is qualified.

## 1. References, guard and baseline

- Required and retained branch: `exp/gmail-p01b-recovery`, initially clean working tree.
- Actually observed P0.1a HEAD: `b11bc26523a311a68f9b34dad6cf9db0de1d372b`.
- Verified ancestry of `37247e9683a8de893f6b589a7223b059c8794804` (P0.0) and
  `d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459` (production).
- Before any changes: exactly 13 additions since production, corresponding to P0.0 studies,
  P0.1a reports and seven spike files; no other changes.
- Read studies, reports, FR/EN contracts, spike and existing tests. Baseline:
  **50 Photos tests PASS in 105.45 s**, **24 spike tests PASS in 59.35 s**; Ruff lint/format
  and strict mypy src + spike PASS.

Python 3.14.3, SQLite 3.50.4, Linux, existing `.venv`. No network or installation.
The [v1 contract](../../experiments/gmail_p01a/CONTRACT.en.md), translation and all historical
reports remain unchanged. Their SHA-256 values match those recorded in
[P0.1a](GMAIL_P01A_RESULT.en.md). Production, the 50 Photos tests, configuration, dependencies,
packaging and CI remain unchanged. No commit, push, merge or branch change.

## 2. R1–R3: reproductions and corrections

Regression tests were written and observed failing before correction.

| Regression | Initial evidence | Resulting behavior |
|---|---|---|
| R1 | 13 failing variants: four separate offsets, NULL/another valid object, occurrence anomalies, object size, source size/contract/state/anomalies and joint alteration; reimport returned `complete` | Compare persisted evidence against source-byte replay; divergence means explicit refusal, unchanged inventory/hashes, no silent repair |
| R2 | Empty 0600 database refused; same refusal after real SIGKILL during creation | Absent/empty database or identifiable version-0 SQLite without objects: recoverable transactional initialization; unknown/corrupt database refused without deletion |
| R3 | Version 9 refused after installing a new MBOX: an extra file appeared | Preflight before copy, lock creation or SQLite recovery; no implicit migration |
| R3, WAL | Review finding reproduced: main header 1, effective version 9 in uncheckpointed WAL; import accepted | Explicit refusal of WAL/SHM files and WAL format before opening SQLite; additional effective `PRAGMA user_version` check |

The experimental catalog retains three tables and `user_version=1`. It writes with SQLite's
rollback journal, not WAL. Any WAL catalog, even legitimate, is **outside the supported profile
and refused**; the spike does not checkpoint it automatically. The regression keeps a WAL connection
open and compares all files, including sidecars, before/after refusal. Targeted rereview approved
the correction.

P0.1a tests were not modified. Two temporary initialization-order regressions were corrected in
code: oversized source or inconsistent copy still creates no catalog. No historical expectation
was weakened.

## 3. A7: two different kinds of evidence

[`integrity.py`](../../experiments/gmail_p01a/integrity.py), `verify_archive`, returns a structured
object serializable with `dataclasses.asdict`: `errors`, `orphans`, source/object counts,
`incomplete_sources` and `ok` property.

- **Physical:** existence, regular file without following symlinks, size and SHA-256 of every
  referenced source/blob; full reread, no cache.
- **Logical:** SQLite constraints/references and replay of every stabilized source in private
  scratch outside the archive. Offsets, ordinals, raw envelopes, object associations, sizes,
  anomalies, occurrence count and source state must agree with bytes.
- **Orphans:** unreferenced files in `sources/`, `objects/`, `partials/`, reported separately and
  preserved. An extraction anomaly faithfully recorded under the contract is not catalog corruption.

A changed byte with unchanged size, missing object, changed source and invalid relation are
detected. R1 also verifies refusal of purely logical inconsistencies even with physically sound
blobs. Imports refuse archives whose evidence disagrees; they do not automatically replace bad data.

`Verification.ok` requires no errors or orphans; a source with known anomalies can be consistent
but remains `incomplete`. SHA evidence authenticates neither Google nor an author: a coherently
replaced source/catalog set has no authenticity guarantee.

## 4. A8: protocol and fault points

Order: format/version preflight → exclusive lock → validate existing evidence → source copy/hashes →
exclusive installation → initialize if necessary → occurrence/metadata transaction → source/copy
rereads → commit validation. Finalized sources/objects are immutable by convention and never deleted.

| Observed child boundary | Real SIGINT | Injected ENOSPC | Real SIGKILL |
|---|---|---|---|
| During block copying | PASS | PASS | PASS |
| After empty database creation | PASS | PASS | PASS |
| During initialization transaction | PASS | PASS | PASS |
| After source installation | PASS | PASS | PASS |
| After blob installation, before catalog | PASS | PASS | PASS |
| Before occurrence/metadata commit | PASS | PASS | PASS |

All 18 combinations validate recovery, unchanged input, two expected occurrences, retention of
an already committed occurrence where applicable, finalized files and a reimport without additions.
A 19th test kills an anomalous import before commit and recovers 37 occurrences, 35 valid and both
expected anomalies without reporting a complete import. R2 adds a real interruption at the system
call creating the empty database.

Failure before commit can leave installed files without SQLite rows; rerun rehashes them and reuses
their exact identity. SIGKILL can also leave an abandoned temporary file. It is **preserved and
reported**: occurrences may recover while the overall report remains `incomplete` due to orphans.
The archive is not declared healthy in that case. No destructive automatic cleanup to manufacture
`complete` state.

The lock covers import writes; SQLite recovers compatible rollback journals. Every child installs
its network audit guard before importing experimental code. ENOSPC is injected at named boundaries,
not produced by filling a real disk. These are process failures: **no power-loss durability claim**.

## 5. A9: demonstrated reconstruction, independent reading unvalidated

[`recovery.py`](../../experiments/gmail_p01a/recovery.py) provides `export_manifest` and
`rebuild_archive`, without a CLI. JSON manifest `gpb-synth-recovery`, version 1: limits profile,
sources/blobs, canonical relative paths, SHA-256, sizes, occurrences, hexadecimal envelopes,
boundaries, associations and anomalies. No invented Gmail identifier or state.

Reconstruction copies files by blocks into private staging without the old database; it recreates
the catalog, checks hashes and replays sources to validate associations. Publication uses Linux
`renameat2(RENAME_NOREPLACE)`: a new destination is required, even a concurrently created empty
directory is refused. Refusal changes neither source bundle nor a preexisting destination.

40 tests cover database loss, multiple sources/shared objects, anomalies, oversized envelope,
forged references/offsets, corrupted bytes, duplicate JSON keys, absolute/traversal/symlink paths
and concurrent publication. Manifest is bounded to **64 MiB and 100,000 combined catalog rows**;
SQL checks budget before materializing envelopes. Profiles must match exactly; extended rebuild
requires an explicit argument. Export refuses an unverified archive, including one with orphans.

**Independent reading: NOT RUN with a suitable reader.** No suitable general reader was found
among inspected local executables/modules, including Thunderbird, mutt/neomutt, munpack, ripmime,
MIME::Parser, Email::MIME, mailparse or mailparser. No installation. This bounded search does not
prove that every possible reader is absent from the machine.

Offline counter-test using **Git 2.55.0**, an independent C MIME parser, in a private directory:

```bash
GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git -C "$task_tmp" mailinfo -n \
  "$task_tmp/message.txt" "$task_tmp/extracted.patch" < "$task_tmp/synthetic.eml"
```

Synthetic CRLF multipart with base64 patch attachment: **fidelity FAIL**. Payload prepared before
encoding is 142 bytes, SHA
`33ae3cbb3bc0a03212b68e2c0ed7476506cceae13ac5ef5636c7dc0601fdbdde`; output is 143 bytes,
SHA `2877c107559a5c5487b7c5a4716c8289692f8f01743d3483f7cee9f2d1f0281f`.
Git returns 0 but adds an LF; payloads with 0/1/2/3 final LFs each gain one LF.
`--quoted-cr=strip` does not fix this case. No byte was removed to make comparison pass.
This counter-test is not a spike extraction defect, but it does not validate A9.

Remaining operator trial: open the synthetic P0.1a `nested-base64` EML offline in an independent
tool, record its version and saved attachment, then compare SHA-256 with
`c4f455ba3bc42b5a57ca3e4b5eb66e51a6a5b6889103b1c28d619ee458835ef3`.
The Python parser used in A3 does not replace this trial.

## 6. A12: extended profile and actual measurements

| Explicit profile | Maximum source | Maximum encoded entry | Extraction rules |
|---|---:|---:|---|
| `v1`, default | 33,554,432 bytes | 8,388,608 bytes | Unchanged historical contract |
| `a12-extended/1` | 2,147,483,648 bytes | 33,554,432 bytes | Same envelopes, escapes, LF/CRLF, 64 KiB line/header bounds |

Parent generates by blocks **outside the measured process**. Exact 100 MiB and 1 GiB sources;
512 KiB messages in identical pairs, distinct bodies and headers between pairs. Data is not
deduplicated before writing. Two additional scenarios each use 2,000 distinct small messages or
2,000 anomalous entries. Each measured operation starts a fresh process; Python audit refuses
socket and descendant creation.

Preflight: **637,862,367,232 bytes available**, required minimum 8,589,934,592; rechecked before
each scenario. Insufficient space stops the campaign as NOT RUN before large-corpus generation.
Below: dedicated campaign passing in **125.93 s**; durations rounded to six decimals, byte/KiB
counters exact. No measurement is an average.

| Corpus | Source bytes | Occurrences / objects | Import seconds | Reimport seconds | Peak RSS KiB, import/reimport |
|---|---:|---:|---:|---:|---:|
| 100 MiB | 104,857,600 | 200 / 100 | 3.836744 | 5.314844 | 43,048 / 43,048 |
| 1 GiB | 1,073,741,824 | 2,048 / 1,024 | 36.350412 | 56.736189 | 43,048 / 43,048 |
| Small unique | 1,024,000 | 2,000 / 2,000 | 2.320922 | 1.863629 | 43,048 / 43,048 |
| Anomalies | 1,024,000 | 2,000 / 0 | 1.457205 | 1.041249 | 43,048 / 43,048 |

All four reimports add zero objects/occurrences. The last scenario preserves its 2,000 anomalies
and remains incomplete. **RSS strictly below 262,144 KiB** passes at both large sizes; no proportional
growth was observed between them. This is Linux-reported peak RSS for fresh Python processes,
including runtime, not an “extraction-only” estimate or guarantee for every possible corpus.

| Corpus | New source + EML bytes | Final archive volume | SQLite portion | Sampled temporary peak, import/reimport |
|---|---:|---:|---:|---:|
| 100 MiB | 157,280,900 | 157,391,492 | 110,592 | 104,857,600 / 104,857,600 |
| 1 GiB | 1,610,556,416 | 1,611,392,000 | 835,584 | 1,073,741,824 / 1,073,741,824 |
| Small unique | 1,938,000 | 2,908,752 | 970,752 | 917,504 / 457 |
| Anomalies | 1,024,000 | 1,601,536 | 577,536 | 262,144 / 457 |

Temporary peak is a **lower bound sampled every 20 ms**, including partials, SQLite journal and
child-registered audit scratch; not an instantaneous physical maximum. Final volume excludes
the original input MBOX. New logical writes exclude duplicate candidates and journals; they are
zero on reimport, but I/O remains substantial:

| Corpus / pass | `rchar` | `wchar` | `write_bytes` | `cancelled_write_bytes` |
|---|---:|---:|---:|---:|
| 100 MiB / import | 997,825,736 | 209,873,244 | 209,903,616 | 52,432,896 |
| 100 MiB / reimport | 1,680,233,260 | 314,550,828 | 314,580,992 | 314,576,896 |
| 1 GiB / import | 10,202,045,492 | 2,148,265,044 | 2,148,397,056 | 536,875,008 |
| 1 GiB / reimport | 17,184,966,134 | 3,221,000,220 | 3,221,233,664 | 2,445,283,328 |
| Small / import | 10,857,674 | 2,967,204 | 10,264,576 | 4,096 |
| Small / reimport | 512,925,398 | 2,852,028 | 17,416,192 | 17,412,096 |
| Anomalies / import | 9,775,738 | 2,557,588 | 9,854,976 | 8,196,096 |
| Anomalies / reimport | 507,594,902 | 2,852,028 | 17,416,192 | 17,412,096 |

`read_bytes` is zero on these passes except the 1 GiB reimport: **133,177,344** bytes. This
reflects warm system cache after generation in particular, not absence of reads. Separate
diagnostic scans reread all sources/EMLs, then iterate SQLite without materializing the catalog:

| Corpus | Source/EML reread seconds | Metadata scan seconds | Source / object / occurrence rows |
|---|---:|---:|---:|
| 100 MiB | 0.459873 | 0.001992 | 1 / 100 / 200 |
| 1 GiB | 4.404954 | 0.004170 | 1 / 1,024 / 2,048 |
| Small | 0.052090 | 0.005699 | 1 / 2,000 / 2,000 |
| Anomalies | 0.004174 | 0.006958 | 1 / 0 / 2,000 |

These scans do not decompose internal import time. Reread cost and metadata growth are measured
separately; the spike favors evidence over low-I/O resumption. Durations vary with filesystem and
concurrent checks.

Individual message: **9,437,184 encoded bytes**, refused in v1 with `entry-limit`, accepted in the
extended profile (one EML). An entry of **33,554,433 encoded bytes** is refused in the extended
profile, without a complete object and with preserved source. Its MBOX source additionally
includes the 54-byte envelope. No historical contract limit was removed.

## 7. A1–A12 criteria and limitations

| Criterion | Status | Evidence and scope |
|---|---|---|
| A1 | PASS | Production/Photos tests unchanged; 50 + 24 baseline; identical Photos witness; strict Ruff/mypy src/spike; extended suites executed |
| A2 | PASS | Verified source copy, hashes/sizes/stat before/after, mutation/inconsistency refusal; preserved historical tests |
| A3 | PASS | Independent P0.1a oracle, 35 valid EMLs and three attachments; no MIME serialization |
| A4 | PASS | Localized/preserved v1 anomalies, anomalous recovery and 2,000-anomaly scenario; contract ambiguities still apply |
| A5 | PASS | Reimports add no objects/occurrences, small/large corpora; preserved multiplicity |
| A6 | PASS | Exact identities, replay-checked associations, no Message-ID or normalized merging |
| A7 | PASS | Full physical hashing, relations/logical consistency; corruption/missing/R1 detected, orphans reported without deletion |
| A8 | PASS | 18 boundary/mode combinations + anomalous import and real empty-database creation; occurrences recovered, no false success with orphans; no power-loss guarantee |
| A9 | NOT RUN | Manifest/reconstruction positive/adversarial tests pass; faithful reading in a suitable independent tool not performed; Git attempt FAIL |
| A10 | PASS | Fictional data, private temporaries outside repository, checked Linux permissions, no content in logs, parent/child network guards |
| A11 | N/A | No product CLI; Python functions/private child instrumentation, unchanged Photos CLI |
| A12 | PASS | Real 100 MiB/1 GiB, cardinality/anomalies, >8 MiB message and bound refusal, fresh processes <256 MiB; explicitly qualified sampled temporary peak |

Network guards block Python socket events; resource workers also refuse descendants. They are
neither packet capture nor kernel isolation and establish nothing about hostile native code
bypassing audit. No such network path is used. Exclusive operator access is assumed; no guarantee
against hostile change-and-restore between observations. No real Google proof, all-OS compatibility,
power-loss durability or rebuild resource validation at the maximum manifest size.

## 8. Reproduction, validation and closure

From repository root using the existing environment, without synchronizing/installing dependencies:

```bash
task_tmp=$(mktemp -d /tmp/gpb-p01b.XXXXXX)
export PYTHONDONTWRITEBYTECODE=1
.venv/bin/ruff check --no-cache .
.venv/bin/ruff format --no-cache --check .
.venv/bin/mypy src --cache-dir "$task_tmp/mypy-src"
MYPYPATH=src .venv/bin/mypy --explicit-package-bases src experiments/gmail_p01a --cache-dir "$task_tmp/mypy"
.venv/bin/pytest -o cache_dir="$task_tmp/cache-photos" --basetemp="$task_tmp/photos"
GPB_A12=1 .venv/bin/python -m pytest experiments/gmail_p01a -s -o cache_dir="$task_tmp/cache-spike" --basetemp="$task_tmp/spike"
git diff --check
```

Without `GPB_A12=1`, the large trial is reported SKIP; that mode alone does not validate A12.
The dedicated activated campaign ran: **1 PASS**, eight other module tests deselected. Before
the final WAL regression, the full suite reported **112 PASS, 1 SKIP in 215.41 s**, complemented
by that campaign; the R2/R3 selection including WAL reports **4 PASS**. Closing Photos tests:
**50 PASS in 153.52 s**. Ruff lint/format and mypy src (10 files), src + spike (24 files) PASS.
The final full validation with A12 activated is recorded at closure.

**Final validation after the WAL correction: 114 spike tests PASS in 276.11 s, zero SKIP**,
with `GPB_A12=1`. This reruns the campaign within the entire suite. The second execution
confirms counts, refusals and budgets; it is not replaced by an average with the first.
Reported peak RSS is **64,840 KiB** for each import/reimport:

| Corpus, second execution | Import seconds | Reimport seconds | Import/reimport RSS KiB |
|---|---:|---:|---:|
| 100 MiB | 4.973521 | 4.173760 | 64,840 / 64,840 |
| 1 GiB | 51.209656 | 51.015074 | 64,840 / 64,840 |
| Small unique | 2.360996 | 1.597591 | 64,840 / 64,840 |
| Anomalies | 2.080788 | 1.300338 | 64,840 / 64,840 |

Second preflight: **634,697,416,704 bytes free**. Final volumes, SQLite sizes, counts and logical
writes agree with the first campaign. Sampled temporary peaks remain 100 MiB/1 GiB for large cases;
small/anomalous cases report 1,024,000 bytes for first import and 457 for reimport. Sampling
differences are neither averaged away nor presented as exact instantaneous maxima.

Clippy: **NOT RUN**, not applicable to Python. Remote CI/build: **NOT RUN**, no packaging/CI
change or dependency installation. Reproduction/integration failures were corrected within scope,
without hiding warnings or modifying historical expectations.

Closing checks **PASS**: branch/HEAD/ancestry, tracked/untracked Git scope, contract hashes,
12 local links, bilingual selectors/A1–A12 table, `git diff --check` and whitespace checks on new
untracked files. Generated caches were relocated outside the repository; no large artifact or
cache remains in the experiment.

Modified file: only `experiments/gmail_p01a/extractor.py`. Additions: `integrity.py`, `recovery.py`,
`resources.py`, `worker_resources.py`, `test_integrity.py`, `test_interruptions.py`,
`test_recovery.py`, `test_resources.py`, `test_robustness.py` in the same directory and both
`GMAIL_P01B_RESULT{,.en}.md` reports. No large generated artifact in the repository. Raw metrics
and trial corpora remain in private temporary storage, uncommitted.

**NO-GO P0.2** until A9 includes faithful independent-reader verification. Other evidence remains
synthetic and bounded. Remaining human validation: perform that offline trial, explicitly accept
observed limitations, then authorize any next mission. Stop after P0.1b; no production release
or P0.2 implementation.
