# GMAIL-P0.3a — API acquisition and local archive

[Français](GMAIL_P03A_ACQUISITION.md) | [English](GMAIL_P03A_ACQUISITION.en.md)

## Mandate and prior evidence

Required branch `exp/gmail-p03-acquisition`, exact baseline
`a4b2836ab1f7355b7e728005e53570ef3f10283b`, initially clean tree: checked before modifications.
Local work with synthetic data only. The agent did not access the operator's account, private
configuration, real tokens, archives or downloads. No commit/push/PR/merge. Photos, dependencies,
lock and CI unchanged; no production import of the experimental MBOX parser.

P0.2 qualified real consent and GET profile through the operator, 77 OAuth tests and push/PR CI.
Remote refresh remains **NOT RUN** and PR #2 is not integrated. `login/status/check/logout` remain;
`AccessToken` shares only credential validation and refresh using `Store`, locking, exact scope,
fixed transport and atomic persistence. `check` keeps its no-retry policy and does not interpret
the profile. Acquisition adds a bounded HTTP reader without changing historical request behavior.
P0.1 proved principles for a frozen synthetic MBOX dialect with explicit ceilings and reread costs;
its contract, schema and synthetic Thunderbird recovery do not qualify real Gmail or this API archive.

## Commands and identity

```sh
gpb gmail init --archive /private/path/api-archive
gpb gmail sync --archive /private/path/api-archive --limit 20
gpb gmail sync --archive /private/path/api-archive --all
gpb gmail verify --archive /private/path/api-archive --json
gpb gmail report --archive /private/path/api-archive --json
```

Examples for a future operator intervention, **NOT executed against real data**. `init`, `status`,
`verify`, `report` are local; only `sync` authorizes acquisition here. `sync` requires exactly one
of `--limit N` (strictly positive integer) or `--all`, before any network. No default archive,
`~` expansion, symlink resolution or dependency on `GPB_LIBRARY`. Supply an absolute Linux path
outside the repository with an existing parent. `init` accepts only an absent or entirely empty
root and refuses reinitialization. Photos, P0.1 MBOX and API archives remain separate, including
nested archive paths. Wheel installations also exclude the working Git repository and target
ancestors bearing `.git` and `src/gphotos_backup`, without reading Git configuration.
After review, the future smoke test covers `init`, `sync --limit 20`, `verify` and `report`.
`--all` illustrates syntax; this document does not authorize real full backup.

On first sync, GET profile supplies `emailAddress`. It is stored only in private SQLite and compared
**exactly**, case sensitively, with no trim, normalization, alias conversion or account matching.
A different account is refused before list/get and before modifying the existing catalogue.
Addresses may change: a future operator decision is required; there is no automatic bypass.
Token refresh may occur before this comparison but does not modify the archive catalogue.

## Network and byte contract

Only `https://www.googleapis.com/auth/gmail.readonly`. Besides the OAuth refresh POST, only GET
profile, messages.list and messages.get with `format=RAW` are available. Fixed hosts and paths;
opaque IDs are validated ASCII alphanumerics, `_` or `-`, at most 1,024 characters, then URL segment
encoded and never used as local paths. No implicit consent, arbitrary endpoint, inherited proxy,
redirect or raw HTTP logging. Sequential downloading.

Every page requests `maxResults=100`, **`includeSpamTrash=true`**, with no query or label filter:
the scan includes spam and trash. All continuation pages are followed, including after an empty
page. SQLite tracks duplicate IDs. Token hashes per attempt detect pagination cycles. Opaque page
tokens accept printable ASCII, at most 4,096 characters. Invalid pages/responses fail explicitly.
`resultSizeEstimate` is validated but never used as an exact count, progress target or coverage proof.

Per-request bounds: HTTPX timeout of 15 seconds per network operation and Linux total deadline of
45 seconds per GET/refresh exchange. Profile/list/error JSON bodies: 1 MiB; RAW JSON response:
46 MiB; acquisition OAuth response: 65,536 bytes; decoded EML: **32 MiB**. Reads use 64 KiB blocks
and check both Content-Length and actual bytes read. HTTP compression is rejected **before
decompression**, even if the server ignores `Accept-Encoding: identity`; a compressed encoding is
an error. These ceilings are local policy, not claims about Gmail's maximum message size.

Strict base64url allows complete canonical padding or no padding; alphabet, length, padding bits
and nonempty output are checked. Store exactly the decoded bytes: no MIME/HTML parsing/rendering,
LF/CRLF normalization, reencoding or separate attachment downloading. An oversized message is a
counted error, never a silent omission. `sizeEstimate` is not treated as an exact size.

HTTP 429, 5xx, transport failures and 403 with `rateLimitExceeded`, `userRateLimitExceeded` or
`quotaExceeded`: at most three retries, 1/2/4-second backoff, numeric/date Retry-After clamped to
0–30 seconds. A 401 permits at most one controlled refresh and retry per GET; an initial refresh
required by that same GET already consumes this allowance. No retry for permanent errors. Each
refresh performs one POST. Tests inject sleeping and never wait for backoff. A message GET 404
means disappeared/inaccessible and remains a failure. A scan is never an atomic mailbox snapshot.

## Storage and transactions

Linux only: directories 0700, files 0600, current UID checked. Path components never follow symlinks;
nonregular files are rejected. Requires `dir_fd`, `O_NOFOLLOW`, exclusive hardlink publication on
the same filesystem, `/proc/self/fd` and nonblocking `flock`. Cooperating processes keep the lock
inode; never delete `.lock` while in use. Readers take a shared lock without creating/modifying
files. A writer holds an exclusive lock throughout sync. SQLite is anchored to the metadata
directory descriptor. Assumptions: local Linux filesystem, exclusive operator access and no hostile
same-UID writer. Windows, DrvFS, network filesystems and power-loss durability are unqualified.

```text
objects/sha256/<first 2 characters>/<sha256>.eml
.gpb-gmail/catalog.sqlite3
.gpb-gmail/.lock
.gpb-gmail/tmp/<random temporary>
```

SQLite has `application_id`, `user_version=1`, checked DDL and `foreign_keys=ON`. Unknown versions
or schemas are rejected before opening for writing. Minimal tables: `account`, `objects`,
`versions`, `runs`, `items` (reservations/progress), `observations`, `pages`. Metadata preserves only
present `id`, `threadId`, `labelIds`, `internalDate`, `historyId`. Every observation separately
records GET RAW provenance, available list metadata and local observation time. No label names
are claimed. historyId is an observation, never an advanced synchronization cursor.

The SQLite header is checked without side effects; WAL and its sidecars are rejected before
opening SQLite. A pending rollback journal causes `recovery_required` for verify/report, without
mutation. Sync first inspects static schema/account using immutable reads, matches the remote
profile, then enables normal SQLite transaction recovery. It rechecks schema/account and recomputes
the resumable run after recovery. This relies on the fixed schema and unchanged local account,
invariants of this version.

Physical identity is SHA-256 of exact EML bytes. Association is `(Gmail ID, SHA-256)`; two IDs with
identical bytes have two associations and one object. RFC Message-ID does not cause merging.
Changed bytes for one Gmail ID add a version while retaining the previous one and a new observation.
Metadata changes are also retained. Remote absence never removes local associations, observations
or bytes. No garbage collection.

Write and flush/fsync a private EML temporary, publish without replacement, then reread its hash
and size. Existing objects are also reread before association. A single SQLite transaction publishes
logical object, version, observation and successful acquisition after physical installation.
A crash between installation and commit leaves a detectable orphan, reusable only if exact.
Abandoned temporaries are reported, never implicitly repaired/deleted. Failed init can leave a
partial root that reinitialization refuses; diagnosis and an operator decision are needed.

## Limit, restart and coverage

`--limit N` caps **distinct IDs reserved for that run**, whether known or new to the archive.
Reservation is durable before GET; errors/404 and interruption during GET consume a slot. Retries
of that ID do not consume additional slots. Listing may encounter other IDs without reserving or
downloading them, especially to find unfinished reservations. A limited run never claims full
coverage, even when it reaches the final page before N.

A crash-left `running`, `interrupted` or `incomplete` run resumes with exactly the same mode/limit;
otherwise `resume_mode_mismatch` fails before network. Each attempt starts pagination from scratch,
never reusing an old page token. Only IDs validated **within that run** are skipped, after local
rehashing; other reservations are retried. New IDs never take reserved slots when remote order
changes. An unfinished reservation missing from the new traversal keeps the run incomplete
(`unresolved_reservations` for pending entries), without exceeding N or claiming success.
P0.3a provides no automatic abandon command.
Timing exception: with a journal present, resume-mode checking occurs after profile verification
and recovery, because the apparent pre-rollback state is not committed evidence.

After terminal `limited` or `complete`, the next sync creates a new scan and downloads known IDs
again. Resuming a run differs from a fresh synchronization. Already committed acquisitions remain
accessible after interruption.

| State | Meaning |
| --- | --- |
| `running` | Durable active run; restart candidate after a crash |
| `interrupted` | Handled user cancellation; CLI exit 130 |
| `incomplete` | Errors, unresolved reservations or failed traversal; exit 1 |
| `limited` | Explicitly limited run without failures, limited coverage; exit 0 |
| `complete` | Unlimited traversal to the final page without failures; exit 0 |

`complete` does not mean absolute completeness at a single instant or permission to purge.
Failures before run creation/resumption (credentials, profile, account, path, lock) do not create
a false acquisition result.

## Verification, reporting and progress

`verify` recalculates object hashes/sizes and checks SQLite integrity, DDL, foreign keys,
associations/observations, metadata/provenance, account, run states/limits, missing/changed/orphan/
unexpected files, temporaries and symlinks. No content, IDs or private paths are printed. Unfinished
runs or inconsistencies cause nonzero exit. `report` includes objects, distinct messages, versions,
unique bytes, last run, coverage and error counters; it summarizes the catalogue without certifying
physical integrity. Always `purge_ready=false`.

`sync`, `verify` and `report` offer `--progress/--no-progress`, phase, global position and private-safe item
ordinal, with activity during network waits. Under `--all`, the denominator remains unknown.
`--json` disables animation and keeps stdout JSON and stderr free of private data. Errors use
categories rather than raw exceptions/responses.

## Recovery and future gates

Minimum **proposed** API-specific strategy: versioned portable JSONL manifest with format/version/
private account header, object records (hash/size/canonical path), ID/version associations,
observations/provenance and runs/reservations. Export from a coherent transaction with bounded
record/line sizes, unique keys, private exclusive publication and whole-manifest hash. Rebuild in
a new destination: validate schema/relations/paths, rehash every object, reconstruct without the
old SQLite, verify, then publish atomically. Preserve incomplete states without converting them
to full coverage. The MBOX manifest relies on source/ordinal/envelope identity and must not be reused.

Export/rebuild implementation and independent validation: **NOT RUN**, deferred to P0.3b,
**blocking GO for real full backup and purge**. Independent copy and Thunderbird restoration of
the API archive: **NOT RUN**, also blocking. Local verify cannot replace them. P0.3a adds no FTS,
web UI, real Takeout import, scheduler, parallelism, upload, watch/history or local/remote deletion.
Stop after P0.3a; no P0.3b/P0.4 implementation.

## Local qualification

Modified files: `src/gphotos_backup/cli.py`, `src/gphotos_backup/gmail_auth.py`.
Added: `src/gphotos_backup/gmail_api.py`, `gmail_archive.py`, `gmail_sync.py`;
`tests/test_gmail_acquisition.py`, `test_gmail_archive.py`, `test_gmail_resources.py`,
`gmail_resource_worker.py`; this document and its French counterpart.

Baseline: `uv sync --locked --dev`, Ruff lint/format and both mypy checks PASS; production tests:
127 PASS (50 Photos + 77 OAuth), experiments: 117 PASS and one expected A12 skip. Validations use
synthetic HOME/XDG/cache under `/tmp`. The existing socket guard is retained, verified in new tests
and explicitly installed in workers. HTTP tests use MockTransport and fictional responses only.

Dedicated API resource campaign: **3 PASS** (real process crash + 32/128 MiB), 151.26 seconds.
Unique 1 MiB messages generated on demand by a fake transport releasing buffers on close;
interruption after half the installations, then resumption of the same run. RSS is the Linux
maximum of a fresh process, including runtime/fixtures. Disk volumes sum final logical file sizes;
they do not represent allocated blocks or peak temporary usage.

| EML volume | Maximum RSS, KiB | Final disk, bytes | First half, seconds | Resume, seconds | Resume GETs |
| --- | ---: | ---: | ---: | ---: | ---: |
| 33,554,432 bytes (32 messages) | 86,548 | 33,615,872 | 19.097567 | 17.782600 | 16 |
| 134,217,728 bytes (128 messages) | 86,548 | 134,356,992 | 47.660531 | 47.783565 | 64 |

Observed memory does not grow with cumulative downloaded bytes across these two points. Resume
rehashes validated objects and fetches unfinished reservations; time includes these reads,
pagination and commits, with no network-throughput claim. Tested budget: RSS <128 MiB for these
1 MiB-message workers. Actual 32 MiB RAW decoding is accepted and 32 MiB + 1 byte rejected in a
separate test; that case is outside the workers' memory budget. JSON bounds are also tested with
reduced injected ceilings and adverse streams; refresh rejects an actual 65,537-byte response,
additional scopes, compression and malformed JSON while preserving the previous token.
Unmeasured: instantaneous disk peak, millions
of IDs, 1 GiB API campaign, real networking and other platforms.

Qualification issues corrected: ByteStream buffer retention in fake HTTP streams (isolated without
GPB: 134,656,758 retained bytes before GC, 1,145,882 after), wheel repository exclusion, historical
check validation/refresh/progress ordering, hot SQLite journals and WAL side effects. No existing
test or budget was weakened. Initial build failed on build-Python DNS resolution; dedicated
authorization allowed download with synthetic HOME/XDG/cache. A subsequent sandbox build passed.

| Command actually executed | Result |
| --- | --- |
| `uv sync --locked --dev` | PASS |
| `uv run --no-sync ruff check .` | PASS |
| `uv run --no-sync ruff format --check .` | PASS — 71 files |
| `uv run --no-sync mypy src` | PASS — 14 files |
| `MYPYPATH=src uv run --no-sync mypy --explicit-package-bases src experiments/gmail_p01a` | PASS — 28 files |
| `uv run --no-sync python -m pytest tests -rs` | Running — 234 collected tests |
| `uv run --no-sync python -m pytest experiments/gmail_p01a -rs` | PASS — 117 PASS, 1 expected A12 skip, 475.48 seconds |
| `uv build` | PASS — sdist and wheel after resolved initial DNS failure |
| `uv run --no-sync gpb gmail --help` | PASS |
| `git diff --check` | PASS — final recheck pending |
| `git status --short --branch`, `git rev-parse HEAD` | PASS — unchanged branch/HEAD, expected scope |

Additional PASS checks: Photos/experimental files, 77 historical OAuth tests, network guard, CI,
dependencies and lock unchanged; nine new files audited with no large artifact or identified
secret; new modules present in wheel with no EML/token/SQLite state; bilingual selectors/links
valid. A separate code review identified the installed-wheel repository boundary; regression
tests were added and pass. Final qualification also includes the hot-journal and WAL corrections;
synchronous filesystem waits make campaign timings variable.

P0.3a review verdict: waiting for the final production suite.

Real P0.2 OAuth refresh, remote P0.3a CI, real mailbox, full backup, independent copy,
API manifest/reconstruction, real restoration and manual A12: **NOT RUN**. Clippy: **NOT RUN**,
inapplicable to this Python repository; no Rust code/manifests changed.

Official sources consulted on 9 December 2026:
[list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list),
[get](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get),
[Message/RAW](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages),
[profile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile),
[synchronization](https://developers.google.com/workspace/gmail/api/guides/sync).

## Final qualification update

The following results supersede the corresponding historical statuses:

- Final production suite: 234 tests PASS.
- Ruff lint and format: PASS.
- Production mypy: PASS.
- API acquisition against a real Gmail mailbox: complete traversal,
  no failed or pending items.
- Full verification of the real archive: PASS.
- Local report on the real archive: PASS.

Two unexpected files with the `:OECustomProperty` suffix, consistent
with Windows metadata materialized under WSL, were detected by the
verifier and quarantined outside the archive.
Subsequent verification reported no inconsistencies.
No security checks were modified.

Avoid browsing archived EML objects through Windows Explorer.

Complete coverage describes the observed API traversal,
not a guaranteed exhaustive point-in-time snapshot.

Portable reconstruction, independent copy, real restoration,
remote CI and purge authorization remain unvalidated.
`purge_ready=false` remains mandatory.
