# GMAIL-P0.0 — Discovery and feasibility
[Français](GMAIL_P00_DISCOVERY.md) | [English](GMAIL_P00_DISCOVERY.en.md)

Study dated **December 9, 2026**. Reference: repository `gotoo77/gpb`, branch
`exp/gmail-p00-discovery`, commit `d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459`.
Initial state: clean working tree, no modified tracked files or untracked files.
Status: exploratory study; proposals are not accepted decisions.
Next: [proposal and advancement criteria](GMAIL_P00_PROPOSAL.en.md).

## 1. Scope and method

Read the ten Python modules, both test files, `pyproject.toml`, `uv.lock`, documentation and Git
inventory. Inspected the schema in an in-memory SQLite database, ran available checks and consulted
the public official sources below. Code references are relative to this document and apply to the
specified commit; symbol names make findings traceable if line numbers change.

**Repository fact** means inspected code; **official fact** means a documented capability;
**observed** means a local result; **hypothesis** means a property requiring an experiment;
**open** means an unresolved question. An official capability is not a tested GPB integration.

No Google account, personal library, token or secret was inspected. No Gmail, OAuth or Picker call
was made. Tests use temporary files and simulated transports. Only the four bilingual study
documents are added; no code, dependency, workflow or historical document is modified. Older
handoffs are not a current baseline and their personal-library statistics were not reassessed.

## 2. Baseline actually executed

Existing environment: `.venv`, Python **3.14.3**, SQLite **3.50.4**, pytest **9.1.1**,
Ruff **0.16.0**, mypy **2.3.0**, uv **0.10.9**. System Python is 3.10.12; it does not meet the
project's minimum 3.12 and was not used for checks. No dependencies were installed or synchronized.

| Command from the repository root | Observed result |
|---|---|
| `git status --short --branch`, `git rev-parse HEAD`, `git remote -v` | PASS — identity and initial state above |
| `.venv/bin/ruff check .` | PASS — no errors |
| `.venv/bin/ruff format --check .` | PASS — 31 files already formatted |
| `.venv/bin/mypy src` | PASS — ten source files, strict mode configured |
| `.venv/bin/pytest` | PASS — **50 tests**, 72.35 s |
| `.venv/bin/gpb --help` | PASS — commands match the inventory in §3 |
| `git diff --check` | PASS — initial check, followed by the closing documentation check |
| Documentation check using `.venv/bin/python` and `git diff --no-index --check /dev/null <document>` | PASS — four files, 56 local links, selectors, matching FR/EN sections, 27 sources and 12 criteria; includes untracked files |
| `.venv/bin/python` probe + `sqlite3.connect(':memory:')` | PASS — four tables, `user_version=0`, FTS5 creation and `MATCH 'ete'` finding `été pièce jointe` |
| Package build | NOT RUN — no canonical build check defined; `hatchling` is absent from the current environment, no installation requested |
| Python 3.12, other operating systems, live Google tests | NOT RUN — environment/account not used in this mission |
| Remote CI | NOT RUN — no tracked CI workflow in this repository |
| Clippy | NOT RUN — not applicable: Python repository, no Cargo manifest |

There is no tracked `Makefile`, `justfile`, central validation script or `.github/workflows/`.
Check tools are declared in [`pyproject.toml`](../../pyproject.toml), rather than an executed CI
pipeline. Commands above use installed tools directly, without network resolution. Local success
does not establish compatibility with every supported Python version or functionality on a real
account.

## 3. Actual architecture and reuse

The package is `gphotos_backup` version 0.1.0, installed by Hatchling from `src/`. Executables
`gpb` and `gphotos-backup` point to the same `cli:app`. Runtime dependencies: google-auth,
google-auth-oauthlib, httpx, Pydantic, Rich and Typer. SQLite, archives and hashing use the standard
library. No abstract backup engine or plugin system exists.

| Verified component | Actual behavior | Gmail reuse and boundary |
|---|---|---|
| [`cli.py`](../../src/gphotos_backup/cli.py), `app`, `_emit`, `_progress_label` | Typer; groups `auth`, `picker`, `takeout`; root commands `init`, `scan`, `verify`, `status`, `export-manifest`, `rebuild`, `report`, `doctor` | Reuse conventions and libraries; later add a `gmail` group without changing Photos commands |
| [`config.py`](../../src/gphotos_backup/config.py), `layout`, `discover`, `load` | `--library`, then `GPB_LIBRARY`, then ancestor search for `.gphotos-backup/config.toml`; Pydantic with `extra='forbid'` | Do not inject Gmail keys into Photos configuration; explicit Gmail root/state |
| [`models.py`](../../src/gphotos_backup/models.py), `LibraryConfig`, `Summary`, `PickedMedia` | Capture-date organization; dimensions, duration, media source; `jobs` bounded to 1–32 | Useful model/counter conventions; Photos domain types do not fit mail |
| [`util.py`](../../src/gphotos_backup/util.py), `sha256_file` | 1 MiB blocks, SHA-256, byte callback | Directly reusable for Gmail files |
| `util.safe_archive_name`, `sanitize` | Reject absolute paths, `..`, NUL; sanitize names | Useful defenses; attachment names must not become trusted paths |
| `util.destination`, `parse_time` | `media/YYYY/MM/date__name`, hash suffix on collision; Photos dates | Keep specific to Photos; neither classification nor the 1970 fallback fits message identity |
| [`takeout.py`](../../src/gphotos_backup/takeout.py), `Source`, `ZipSource`, `TarSource`, `DirectorySource`, `open_source` | Read ZIP/TAR/TGZ/directories without full extraction; filter ZIP/TAR links and check paths | Candidate container readers after tests; do not reuse Photos import logic |
| `takeout.import_takeout`, `_build_metadata_catalog`, `_capture` | Every non-JSON file is a “media item”; preserve JSON and associate across volumes; `photoTakenTime`/`creationTime` | Photos-specific: a MBOX would be archived as one media file, without parsing messages |
| [`db.py`](../../src/gphotos_backup/db.py), `Database` | SQLite media catalog, short transactions, runs and Picker sessions | SQLite and transaction principles useful; class/tables are not generic |
| [`auth.py`](../../src/gphotos_backup/auth.py), `SCOPE`, `login`, `get_credentials` | Desktop client, browser/local callback, one Picker scope, one token file per library | Reuse libraries and approach, not the token or hardcoded scope |
| [`picker.py`](../../src/gphotos_backup/picker.py), `PickerClient`, `download_session` | HTTPX, Picker pagination, bounded retries for selected statuses, sequential download | Useful HTTP examples; not a Gmail client or complete network recovery engine |
| [`maintenance.py`](../../src/gphotos_backup/maintenance.py), `rebuild_database`, `library_report` | Rebuild media catalog from JSONL; aggregate by year/extension/hash | Useful principles and JSONL format; leave Photos columns/procedures in place |

### SQLite and migrations

[`db.py:13`](../../src/gphotos_backup/db.py#L13) defines four tables:

- `media`: local UUID; `provider_id`, `source`, name and unique relative path; MIME, size and
  SHA-256; capture/creation/import dates; dimensions/duration; download and verification statuses;
  URL, provenance, sidecar, error and attempt count.
- `verification_cache`: media foreign key, size, `mtime_ns`, status and check date.
- `runs`: command, start/end, JSON counters, result and JSON errors.
- `picker_sessions`: identifier, URI, selection status and dates.

Partial unique index on `(source, provider_id)`; **non-unique** SHA-256 index. WAL on initialization,
foreign keys on every connection, main database file `0600`. `initialize()` uses
`CREATE ... IF NOT EXISTS`; verification cache is also created on demand. **No schema version,
ALTER migration, migration history, account/label/conversation model, Gmail cursor or FTS table.**
The probe confirms `user_version=0`. `Database.rows()` materializes the entire catalog: do not copy
this approach for a large mailbox. A cataloged SHA-256 does not prove that the file is still sound.

### Storage and deduplication

`config.layout()` creates `media/`, `metadata/`, `manifests/`, `quarantine/` and
`.gphotos-backup/logs/`. The last two are prepared directories without an implemented quarantine
pipeline or file logger in inspected code. Private state is `0700`, configuration/database/token
`0600`; media and sidecars do not all receive an explicit `chmod`. GPB does not encrypt storage.

Takeout copies into a random `.partial` under state, computes its hash, queries the database by
hash, then installs with `os.replace` and inserts the SQLite row. Identical bytes are deduplicated
even across sources; different contents with the same name are preserved using a hash suffix.
The hash is not a unique SQL constraint; the Takeout lock prevents concurrent Takeout imports but
does not cover every command. Additional duplicate occurrences/provenances are not recorded.
Sidecars are preserved separately with a hash in their name, without their own exhaustive integrity
inventory.

Import reads and temporarily copies candidates before identifying duplicates: result idempotence,
**not** low-I/O incremental import. `--dry-run` preserves no media, but temporarily writes and
creates a run/lock; it is not a disk-write-free operation. Per-member (100 GiB) and decompressed
archive (2 TiB) limits are configured; the media limit checks the declared size. The current JSON
preservation path does not apply the 64 MiB bound present in the older `_metadata` helper.
`check_takeout()` reads every member without applying `LibraryConfig` limits. These mechanisms
are not a universal sandbox for hostile archives.

### Integrity, interruption and recovery

- `cli.verify()` reads size and SHA-256; exit 1 if missing/corrupt. The size/`mtime_ns` cache speeds
  reruns; `verify --force` actually rereads every byte. A change preserving size and mtime can fool
  the cache. Neither signatures nor authentication of Google's source data are provided.
- `check_takeout()` decompresses volumes, checking ZIP CRCs in particular, and continues after
  damaged volumes. Cache uses path/size/mtime/inode/device; `--force` rereads. CRC and readable TAR
  data do not replace an independent cryptographic manifest.
- Takeout and reconcile use nonblocking `fcntl.flock`. Runs are finalized on caught failures or
  interruptions and current temporaries are cleaned up. Recovery reruns the whole import and skips
  hashes already cataloged; no stream offset or HTTP Range recovery.
- **Inspected limitation, not tested here with a forced crash:** rename and SQLite transaction are
  not one transaction. An abrupt stop after `os.replace` and before insertion can leave an orphan
  file; no explicit `fsync`. Reconcile commits moves already performed on a caught exception,
  which does not cover machine failure. `scan` can index orphan media without rebuilding all
  provenance.
- `cli.status()` also considers the latest `running` run active: after SIGKILL, this can be stale
  even without a held lock. Do not copy it as proof of liveness.
- Picker deduplicates by provider ID, then hash; it uses neither the Takeout lock nor `runs`.
  Streaming downloads bypass `PickerClient.request()`, so that stream has no retry. The client
  does not handle transport errors, `Retry-After`, mid-run 401 or 403 reasons as a future Gmail
  client should; OAuth refresh happens when the client is created.
- `export-manifest` atomically writes JSONL, omitting `remote_url`. It contains media rows, without
  a format version, runs, sessions, sidecar contents or secrets. `rebuild_database` validates
  fields/relative paths/existence/sizes in a temporary database, refuses an existing database
  without `--replace`, backs it up otherwise and resets statuses to `pending`. SHA-256
  recalculation belongs to `verify` after reconstruction, not `rebuild`.
- Ordinary media files are usable without GPB; there is no remote Photos restoration. Rebuilding
  restores a **local** catalog, not a Google account.

### CLI, tests and documentation

Rich displays progress on stderr; most commands offer readable counters or JSON,
`--progress/--no-progress`, error 2 and Takeout interruption 130. Conventions are not fully uniform:
`export-manifest` has no `--json`, interruption of `reconcile --json` remains textual, `auth login`
has neither option and the `takeout verify` alias does not expose `--force`. `--verbose` is stored
without an implemented detailed logging pipeline. `--jobs` does not introduce concurrency.

[`tests/test_core.py`](../../tests/test_core.py) covers idempotence, collisions, glob, ZIP/TAR and
links, cross-volume sidecars and anomalies, ZIP corruption, size limits, progress, real caught
SIGINT, injected ENOSPC, partials/locking, verification/cache, manifests, rebuilding and reporting.
[`tests/test_picker.py`](../../tests/test_picker.py) has four tests: URL parameters, paginated
transport, client pagination/429 retry and download progress. The 50 collected cases cover no real
OAuth, abrupt failure between disk and database, Gmail client, MBOX, integrated FTS5, long-running
network refresh or old-library migration.

Ruff selects E/F/I/B/UP/SIM/RUF; mypy is strict on source, with local exceptions for untyped OAuth
libraries. No minimum coverage or remote CI is configured.
[`README.en.md`](../../README.en.md), [`recovery.en.md`](../recovery.en.md),
[`security.en.md`](../security.en.md), [`limitations.en.md`](../limitations.en.md),
[`feasibility.en.md`](../feasibility.en.md), [`roadmap.en.md`](../roadmap.en.md) and the
[Photos ADR](../adr/0001-google-photos-access-strategy.en.md) describe the MVP and limitations.
Canonical French, `.en.md` English and selectors under titles: applied to this study. Some
historical statements about Photos export need the current qualification in §5.

## 4. Gmail qualification

### MBOX import, EML and attachments

**Official fact:** Gmail export preserves contents, headers, attachments and labels; encrypted
messages remain encrypted [S1]. Google documents `X-Gmail-Labels` in the download [S2]. This study
targets Takeout MBOX as requested; no real export was opened, and the consulted help pages do not
specify its byte-level dialect. This remains **open**, including `From ` separators, `>From `
escaping, line endings and optional Google headers.

**Technical fact:** MBOX combines messages and has several variants [S3]; Python supplies
`mailbox` and `email` without additional dependencies [S4]. Parsing MIME then serializing again
can change header folding and line endings. Preserve raw input, boundaries and extraction rules;
do not call a reconstruction the “SMTP original.”

**Proposal:** preserve an immutable, hashed source MBOX, extract EML without MIME serialization
and store metadata separately. Google itself supports downloading EML readable by desktop clients
[S5]. EML keeps MIME parts and their encoded bytes; extracting attachments is a derived convenience,
without needing to duplicate them initially. Drive links, remote images and other external
references do not become archived attachments. Do not automatically fetch these links, render
active HTML or load network resources. Offline reading of encrypted mail still requires the
user's keys.

ZIP/TGZ containers can use existing readers, but `mailbox.mbox` needs a local file supporting
the required accesses: for the first increment, choose an already extracted `.mbox`, without
claiming all containers can be streamed. Future staging needs bounded disk usage and hash checks.
Do not invent how messages are split across Takeout volumes.

### OAuth and token lifetime

**Official fact:** `gmail.readonly` is the minimum scope for archiving the entire mailbox's
contents; it is **restricted**, despite being read-only [S6]. `gmail.metadata` cannot use
`format=raw/full` [S7]. No `gmail.modify`, `gmail.send`, `mail.google.com` or Contacts/Drive scope
is needed for this backup. No OAuth scope is required for importing local MBOX.

The Desktop flow with system browser and loopback callback, already used for Picker, fits [S8].
Offline access needs a refresh token; check the scopes actually granted. Store a **separate**
Gmail token per explicit local account, without overwriting Picker. Do not derive the account
from a message's `From` header alone.

Access-token lifetime is supplied by `expires_in` (often roughly an hour, not a contractual
constant). A refresh token renews access but is not immortal: revocation, six months of inactivity,
password changes for Gmail scopes, token limits and administrator policies can invalidate it.
An external application in **Testing** receives a refresh token expiring after **seven days**
for these scopes [S8–S9]. The existing client only refreshes on loading: insufficient for a long
backup.

Restricted-scope verification and possible security assessments need qualification before
distribution. Google provides exceptions, including personal use and testing; they are not an
automatic exemption for a public application. Processing through third-party servers adds
requirements [S10–S11]. The proposed target is an autonomous local CLI without content telemetry
or a GPB server. No consent flow was tested here.

### Full and incremental synchronization

| Topic | Official fact | Proposed consequence for GPB |
|---|---|---|
| Inventory | `messages.list`: default 100, maximum 500; IDs and `threadId`, `nextPageToken`, estimated total; explicit `includeSpamTrash` [S12] | Read every page without label/date filters for full backup; include spam/trash; count IDs actually handled |
| Contents | `messages.get(format=raw)` returns the entire RFC 2822 message as base64url; `full` returns parsed MIME [S7, S13] | Decode raw to EML, preserve actual size/hash and metadata response; MIME parts included, no attachment-based reconstruction needed |
| State | Immutable `id`; `threadId`, `labelIds`, `internalDate` in ms, `historyId`; `internalDate` differs from `Date` [S13] | Remote key `(account, id)`; preserve both dates with provenance and cursor strings without arithmetic increments |
| Labels | System/user labels; associations belong to messages, which can differ within one thread [S14] | Capture ID/name dictionary and per-message associations; distinguish observed remote state from preserved history |
| Incremental | Paginated `history.list(startHistoryId)`; added/deleted/label events, noncontiguous IDs [S15–S16] | Apply events idempotently; never delete local bytes when Google reports deletion |
| Expiration | History usually available for a week or longer, sometimes only hours; invalid/old cursor: 404 [S15–S16] | No retention SLA; history 404 triggers additive full inventory without clearing the archive |
| Fundamental limit | The API reads the existing mailbox, not a vault of permanently deleted items [S1, S16] | A message added then deleted before retrieval can be unrecoverable; report the gap, never claim historical completeness |

**Proposed algorithm, not implemented:** capture an initial `historyId` through `getProfile`
[S17], inventory every ID and retrieve each message, then replay history from that boundary to
cover changes during inventory. This is not a transactional snapshot guaranteed by Gmail. Save
objects before committing their state; promote the cursor only once all pages and corresponding
work are durably complete. An error retains the previous boundary and a local pending-work queue;
recovery replays without loss.

A `pageToken` is a temporary continuation, not a guaranteed durable cursor. If rejected, restart
inventory/delta from the committed boundary. A message 404 between list/get is a disappearance to
report, distinct from history 404. A boundary expiring during a long full sync requires renewed
convergence; under heavy activity there is no universal catch-up guarantee. Drafts can change:
preserve acquired versions without promising editable-draft or scheduled-send restoration. The
initial scope is mail and its metadata, not every exportable Gmail setting.

### Quotas, errors and network recovery

**Current official fact:** REST documentation states 1,200,000 units/minute/project and
**6,000/minute/user/project**. Costs: list 5, get **60 for raw/full** (20 for minimal/metadata),
history.list 2, labels.list 1 [S18]. Do not reuse older 15,000 and get=5 values. At 60 units/raw,
theoretical capacity is 100 messages/minute before other calls; 100,000 messages require at least
roughly 1,000 minutes under that limit, excluding network/retries (capacity calculation, not a
performance measurement).

The official roadmap schedules tier/quota enforcement and billing changes on **April 1, 2027**
[S19]. The future project's actual quotas and tier must be checked in Cloud Console by the operator;
do not assume unlimited throughput or free usage. Separate MCP quotas must not be confused with
REST. No billing activation in this phase.

Google describes 401, 403 by `reason`, 429, 5xx and exponential backoff [S20]. **Proposal:** rate
limit, start sequentially, explicit timeouts, bounded retries with jitter for transport/429/5xx
and rate-related 403 reasons; respect `Retry-After` when supplied. Refresh once after 401, then
request reauthentication if needed. Permission denial, `invalid_grant` or exhausted daily quota
needs an explicit stop/later resumption, not an infinite loop. Partial JSON or invalid base64 must
never produce a “complete” object. Do not log bodies, subjects or bearer tokens.

### MBOX/API deduplication

**Verified fact:** GPB only supports byte equality through SHA-256 and Photos provider identity.
**No official guarantee found** of byte equality between Takeout MBOX and API raw, or that each
MBOX systematically includes a usable Gmail API ID. RFC `Message-ID` is distinct from Gmail `id`;
it may be absent, malformed or shared by multiple occurrences.

**Conservative proposal:** separate three concepts: immutable blob identified by exact SHA-256,
occurrence with provenance/source/account and optional logical matching. Two occurrences can share
an EML without losing labels or multiplicity. A normalized fingerprint (excluding export headers,
normalizing line endings and comparing MIME contents) would only be a **candidate**: preserve both
representations and matching evidence until a rule is demonstrated. No irreversible merging by
Message-ID, subject or date. The smallest increment should first establish extraction fidelity and
same-source idempotence.

### Local search and recovery

FTS5 is a SQLite text index [S21]; the local probe passes but GPB uses none. **Later proposal:**
derived, rebuildable index of addresses, subject and decoded MIME text, with SQL filters for dates,
labels and account. Detect FTS5 on each platform; never automatically download an extension.
Parameterized queries, size bounds and controlled syntax errors; offline HTML-to-text conversion.
No initial OCR or PDF/Office indexing. The index is as private as EML; losing it must not lose mail.

| Meaning of “restore” | Feasibility and limitations |
|---|---|
| Read/find locally | Standard EML and source MBOX usable without GPB; MIME and attachments preserved. Demonstrate readability in an independent client, not just the producing parser [S3–S5] |
| Rebuild the catalog | Feasible from objects and versioned metadata/manifests; EML alone does not carry every API ID, internal date and label |
| Reinsert into Gmail | Impossible with `gmail.readonly`. `messages.insert` or `messages.import` accept `gmail.insert`, narrower than `gmail.modify`; neither sends mail [S22–S23] |
| Exactly recreate the original account | Not guaranteed: new IDs/history, thread-association constraints, configurable internal dates, system labels, drafts, settings and special states. `insert` bypasses most scanning, `import` classifies and can process invitations; verify size limits [S13, S22–S23] |

Any reinsertion would be a separate mission with distinct write consent and a restoration journal;
no deletion or scope expansion in the backup path. Independent restoration first means local data
access and reuse with standard tools, not faithfully recreating the Gmail service.

## 5. Google Photos: current incremental exports

**Current official fact: YES.** Takeout help offers exports every two months for one year and
states that Photos alone can export new/updated data; scheduled exports are unavailable with
Advanced Protection [S2]. The Photos team's June 1, 2026 announcement describes a first full export
of the selection, followed by items uploaded, backed up, created or edited since the last successful
export; it mentioned gradual rollout [S24]. This is neither an arbitrary “since date” filter nor
a Gmail delta.

**Compatibility inferred from code, not certification using real exports:**

- ZIP/TGZ/directories containing media and JSON match supported inputs. A new photo should be
  added; unchanged content should match by hash; modified content should remain distinct without
  deleting the older version.
- Unchanged content with changed metadata will be skipped after hashing; new JSON may be
  preserved without updating the existing row. `reconcile` requires media bytes to associate by
  hash: a **JSON-only** delta is insufficient.
- No stable Takeout ID or export-chain tracking is cataloged. Album moves, variants, isolated
  sidecars, duplicates and renames are not certified. A missed delta is not detected by hashes of
  received files. Local verification does not prove Google exported everything expected.

**Realistic permitted automation:** the user configures Takeout's schedule and downloads official
volumes; GPB can then check/import/reconcile/verify local files with existing commands. A local timer
outside GPB would be possible, but no unit or folder watcher is currently supplied. Links expire
roughly seven days after creation; Google may require authentication again [S2]. Do not interpret
“successful export at Google” as “successful local download and backup.”

No public API for controlling Photos Takeout was established by the consulted sources; do not
automate the browser, reuse cookies or bypass authentication. Library API remains limited to
app-created data since March 31, 2025 [S25]. Picker requires user selection and has representation/
URL limits [S26]. The consulted Data Portability scope list includes neither the Google Photos
library nor Gmail; Maps photos are a different resource [S27]. Incremental Takeout does not remove
these API restrictions.

Historical ADR/feasibility documents remain unchanged; read them alongside this dated finding
about official scheduling. Before any product promise, test an initial export plus deltas,
including changed media, metadata-only changes and a missed export.

## 6. Risks, unknowns and verdict

| Risk or open question | Impact | Minimum mitigation |
|---|---|---|
| MBOX dialect, escaping and truncation | Fidelity loss or incorrect message boundaries | Adversarial synthetic corpus, preserved raw source and anomaly report |
| Cross-format deduplication | False matching and lost provenance | Exact hashes for blobs; only explainable, reversible associations |
| Disk/database crash window | Orphan EML, cursor advanced too soon | Immutable installation, orphan reconciliation and tested fault points |
| Restricted scope and Testing token | Frequent reauthentication, blocked distribution | MBOX first; qualify distribution model before OAuth |
| historyId expiration and throughput | Expensive catch-up, historical gaps | Additive full sync, visible errors, large-account measurement later |
| Private local data | Exposure through files, FTS or logs | Private directories, no transmitted contents, documented system protections |
| Photos compatibility | Schema/configuration/command regression | Separate Gmail state, retained existing regression tests |
| Missed Photos delta or JSON-only changes | Incomplete local archive without current warning | Preserve the chain; do not claim exhaustive compatibility |
| EML/independent client equivalence | Merely theoretical restoration | Independent verification before qualifying the future increment |

**Conditional GO for GMAIL-P0.1**, limited to the offline proof described in the proposal.
Existing primitives and formats permit a reasonable extension without a generic framework.
**NO-GO at this stage** for promising complete automatic Gmail backup, lossless MBOX/API merging
or faithful account restoration. Storage, source retention and P0.1 scope remain subject to human
validation; this recommendation initiates no implementation.

## 7. Official sources consulted on December 9, 2026

Findings paraphrase the documents; no user community answer is treated as a specification.
S24 is an announcement by the Google Photos team, corroborated by help page S2.

- **S1** — [Google: export Gmail data](https://support.google.com/mail/answer/10016932?hl=en) — contents, attachments, states and encryption.
- **S2** — [Google: download your data](https://support.google.com/accounts/answer/3024190?hl=en) — labels, Photos scheduling, delivery, expiration and snapshot limitations.
- **S3** — [RFC 4155: application/mbox](https://www.rfc-editor.org/rfc/rfc4155) — container and variants.
- **S4** — [Python 3.14: mailbox](https://docs.python.org/3.14/library/mailbox.html) — MBOX reading, binary API and limitations.
- **S5** — [Gmail: download EML messages](https://support.google.com/mail/answer/9261412?hl=en).
- **S6** — [Gmail: scopes](https://developers.google.com/workspace/gmail/api/auth/scopes).
- **S7** — [Gmail: formats](https://developers.google.com/workspace/gmail/api/reference/rest/v1/Format).
- **S8** — [OAuth for Desktop applications](https://developers.google.com/identity/protocols/oauth2/native-app).
- **S9** — [OAuth: refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration).
- **S10** — [Restricted scope verification and exceptions](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification).
- **S11** — [Google Workspace user data policy](https://developers.google.com/workspace/workspace-api-user-data-developer-policy).
- **S12** — [Gmail: messages.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list).
- **S13** — [Gmail: Message resource](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages).
- **S14** — [Gmail: manage labels](https://developers.google.com/workspace/gmail/api/guides/labels).
- **S15** — [Gmail: synchronize clients](https://developers.google.com/workspace/gmail/api/guides/sync).
- **S16** — [Gmail: history.list](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.history/list).
- **S17** — [Gmail: getProfile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile).
- **S18** — [Gmail: REST and MCP quotas](https://developers.google.com/workspace/gmail/api/guides/quotas).
- **S19** — [Google Workspace: tier and quota rollout](https://developers.google.com/workspace/guides/quota-usage-tiers).
- **S20** — [Gmail: error handling](https://developers.google.com/workspace/gmail/api/guides/handle-errors).
- **S21** — [SQLite: FTS5](https://sqlite.org/fts5.html).
- **S22** — [Gmail: messages.insert](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/insert).
- **S23** — [Gmail: messages.import](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/import).
- **S24** — [Google Photos team: incremental exports, June 1, 2026](https://support.google.com/photos/thread/438190838/schedule-regular-exports-of-changes-to-your-photos-library?hl=en-GB).
- **S25** — [Google Photos: API updates](https://developers.google.com/photos/support/updates).
- **S26** — [Picker: media retrieval](https://developers.google.com/photos/picker/guides/media-items).
- **S27** — [Data Portability: available scope list](https://developers.google.com/data-portability/user-guide/scopes).
