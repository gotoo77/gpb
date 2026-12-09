# GMAIL-P0.0 — Minimal proposal and advancement decision
[Français](GMAIL_P00_PROPOSAL.md) | [English](GMAIL_P00_PROPOSAL.en.md)

December 9, 2026. **Proposal, subject to human validation.**
Reference: `gotoo77/gpb`, `exp/gmail-p00-discovery`,
`d22a0fdd2d6e4a38bc13538ff6e9e66c3a302459`, initially clean working tree.
Facts, baseline and sources are detailed in the
[GMAIL-P0.0 audit](GMAIL_P00_DISCOVERY.en.md). Nothing below is implemented.

## 1. Recommendation

**Conditional GO for GMAIL-P0.1: an offline proof of MBOX → EML preservation and independent
recovery.** It should resolve uncertainty about bytes, message multiplicity and interruption
before connecting a Google account.

The first increment must not implement OAuth, synchronize Gmail or merge messages between Takeout
and the API. A negative extraction-fidelity result is still useful: preserve raw MBOX and revise
the contract before extending the product.

**NO-GO** for immediately promising continuous exhaustive Gmail archiving or exact account
restoration. APIs allow acquisition and catch-up, but do not guarantee recovery of data disappearing
before retrieval. Remote restoration requires another scope and consent. See
[audit sources S6–S23](GMAIL_P00_DISCOVERY.en.md#7-official-sources-consulted-on-december-9-2026).

## 2. Alternatives considered

| Option | Benefits | Costs and limitations | Proposed assessment |
|---|---|---|---|
| MBOX only, separate index | Preserve source format, few transformations, no OAuth | Harder individual access/recovery; depends on dialect and a large file | Keep as reference source, insufficient alone for the EML target |
| Source MBOX + EML objects + small separate Gmail catalog | Independent files, individual integrity, Photos coexistence; no apparent need for new dependencies | More disk space; precise extraction/provenance contract required | **Recommended**, starting with synthetic fixtures |
| API first | Stable IDs per account, labels and historyId delta | Restricted OAuth, quotas, errors, expiration, no history of already lost messages; Takeout matching remains unresolved | Defer until local proof |
| IMAP first | Widespread protocol, existing tools | Gmail IMAP OAuth requires broad `mail.google.com` according to the official restricted-scope list; folder/label semantics and recovery need qualification | Rejected for minimum backup permissions [Google list](https://support.google.com/cloud/answer/13464325) |
| Extend `media` or create a multi-provider engine | Apparent database/CLI reuse | Coupled Photos migrations, identities and commands; premature abstraction | Rejected: conflicts with avoiding regression and overengineering |

These assessments do not record a human choice. Renaming the package or executables is unnecessary
for experimenting with Gmail.

## 3. Invariants and concrete consequences

| Invariant | Proposed, verifiable contract |
|---|---|
| No Photos regression | No renaming Photos directories/tables/configuration/token; reference-library file hashes unchanged after Gmail commands; Photos tests retained |
| No remote deletion | API backup limited to necessary GET endpoints and `gmail.readonly`; no modify/trash/delete/send call or write scope |
| No deletion propagation | Remote disappearance becomes an observation, never local `unlink`; preserve objects and historical associations |
| No third-party transmission | Offline import, verification, search and viewing; only explicit Google connectivity for future acquisition; no contents, index or secrets in external telemetry/AI/logs |
| Minimum permissions | Zero OAuth for MBOX; later independent Gmail token with readonly only; private permissions for EML, metadata, database and temporaries |
| Existing-library compatibility | Gmail uses its own directory/state; Photos commands do not discover Gmail objects under `media/`; no automatic Photos migration |
| Idempotent imports | Same source + already committed occurrence: no additional EML or record; one blob for multiple identical occurrences, all provenance retained |
| Verifiable integrity | Stored-byte hash and size for every object/source; full check available; cache described as optimization, never equivalent to rehashing |
| Independent recovery | EML readable in an independent client, source MBOX preserved, open/versioned metadata and manifest; rebuild without old database |
| No overengineering | Explicit Gmail modules, existing sqlite3/email/mailbox/hashlib; no framework, service, event bus or multi-cloud abstraction |

## 4. Minimal target architecture, developed progressively

Later add modules under `src/gphotos_backup/gmail/`: MBOX reading, storage/catalog and commands;
an API client only at its dedicated stage. Reuse `util.sha256_file` and Typer/Rich/Pydantic/HTTPX
libraries. Do not turn private Takeout/Picker helpers into a common framework to obtain reuse.
Photos catalog/download remain owned by their current modules.

A future `gpb gmail` group receives an explicit archive root via `--archive PATH`. For an existing
library, users may choose `<library>/gmail`; Gmail-only use can select another directory. Do not
call Photos `gpb init` to initialize Gmail or change `GPB_LIBRARY`. None of this document's examples
is an available command today.

```text
gmail-archive/
  sources/<sha256>.mbox                # preserved immutable source
  objects/sha256/<prefix>/<sha256>.eml  # immutable raw extracted representation
  metadata/                           # portable observations and provenance
  manifests/                          # versioned JSON/JSONL inventories
  .gpb-gmail/
    state.sqlite3                     # dedicated, rebuildable catalog
    partials/                         # incomplete writes
    import.lock                       # Gmail-specific lock
```

Exact layout is **proposed**; no Photos migration/reorganization. Object names are hashes rather
than subjects, addresses or message-supplied MIME names. Private `0700` directory, sensitive files
`0600`; no application encryption added in the first increment. Disk encryption remains a
user-environment protection.

### Objects, occurrences and metadata

The initial conceptual schema can use only four Gmail tables:

- `sources`: source SHA-256, size, path, format and extraction-contract version.
- `objects`: exact EML SHA-256, path, size and verification status.
- `occurrences`: source + entry ordinal/boundaries, linked object, provenance, MBOX envelope,
  raw export headers and parsed metadata/anomalies.
- `runs`: command, phases, counters, errors and result.

An occurrence constraint prevents duplicates on rerun; hashing only deduplicates storage. Two
identical entries in one MBOX must remain two occurrences. Another export of the same message can
add provenance without duplicating the blob. Neither `Message-ID` nor a body hash uniquely identifies
a logical message. Do not claim a different source belongs to the same account based on addresses
in its headers.

When introducing the API, add local account identity and unique `(account, message_id)` key,
`threadId`, `historyId`, `internalDate`, synchronization state and label ID/name/associations.
Fields missing from MBOX remain unknown, without invented Google IDs. Ambiguous API/MBOX logical
matching may remain unresolved; keeping both EMLs is preferable to a lossy merge.

Do not create a relational history of every Gmail event in P0.1. Portable observations per import
suffice initially; the API adds state when required. Version the Gmail schema from introduction
(`PRAGMA user_version`) and reject unknown versions without modifying disk. Do not retroactively
apply this mechanism to Photos.

Metadata should preserve raw and parsed `Date` separately, Message-ID/References/In-Reply-To,
addresses, subject, raw export labels and parsed labels where interpretation is safe. For the API,
add internal date and label dictionary. A current dictionary does not replace an earlier
observation of a renamed/deleted label. Complex `X-Gmail-Labels` values remain raw with an anomaly
rather than arbitrary splitting.

### Fidelity, writing and recovery

Preservation authority is the unchanged source MBOX, followed by EML extracted under a documented
contract. Exclude the `From ` envelope from EML; specify escaping and trailing-separator treatment.
Never parse then serialize messages to produce the archive. `mailbox` is a candidate, not a
byte-fidelity guarantee: P0.1 must establish what it normalizes. If the contract fails, stop
advancement and preserve the source.

Envisaged order: Gmail lock; identify/freeze source; write temporary and hash; install object
without overwriting a different object; write metadata/occurrence; commit transaction; only then
advance recovery position. Never declare an incomplete object complete. On restart, identify
installed but uncataloged objects and complete finalization or report them; do not automatically
delete them. The lock must cover all concurrent Gmail catalog writes.

Atomic rename is not a transaction with SQLite. Test failures before/after installation and commit;
distinguish caught interruption from abrupt termination. Power-loss durability is not established
without a tested flush/fsync strategy. For P0.1, rerunning the source and recognizing committed
occurrences is sufficient; an optimized persistent offset index is optional. Positions can only
be reused for unchanged sources.

A versioned manifest must inventory sources, objects, occurrences and metadata links with
hashes/sizes and checked relative paths, without secrets. Together with files it must rebuild the
catalog and associations. FTS5, caches, tokens and current cursor are unnecessary to read messages.
Do not treat the current Photos manifest as able to reconstruct these entities.

### API and search: later stages only

Proposed full sync/delta, errors, quotas and `historyId` limitations are described in
[audit §4](GMAIL_P00_DISCOVERY.en.md#4-gmail-qualification). Keep the last fully committed cursor;
replay on failure and use additive full sync after expiration. Never infer completeness because
`resultSizeEstimate` matches a local count.

FTS5 would be a disposable decoded-text index, not mail storage. Its absence on a platform must
not prevent archiving; report search unavailability. Do not build an HTML browser, index Office/
PDF attachments or fetch external links in the first increment. P0.0's local FTS5 probe demonstrates
neither performance nor an integrated engine.

## 5. Smallest technical increment: GMAIL-P0.1

**Goal:** reproducible offline proof with synthetic data from an already extracted local MBOX.
A single import path, full verification and a manifest/recovery procedure suffice. No OAuth, REST,
ZIP/TGZ containers, FTS engine or remote restoration. Final CLI exposure may wait for the spike's
outcome; every exposed long-running command must follow the conventions below.

Proposed corpus: at least 30 deterministic occurrences covering text, Unicode/folded headers,
CRLF/LF, `From `/`>From ` body lines, nested multipart MIME, binary/base64 attachments,
quoted-printable, attached `message/rfc822`, missing/colliding Message-ID, repeated identical bytes,
changing/ambiguous labels, unknown encoding and malformed/truncated entries. Expected bytes and
attachment hashes must come from fixture generation or reference values independent of the parser
under test.

Add synthetic pairs “MBOX with export header” / “API raw without that header” to demonstrate hash
limitations and prevent false merges. They do not prove real Google export behavior; no guarantee
of cross-format deduplication is needed to pass P0.1. A later real-data trial requires separate
authorization and does not block this local proof.

### Measurable acceptance criteria

| ID | Required P0.1 measurement |
|---|---|
| A1 — boundary | No Photos schema/configuration/layout/token changes; all current commands and 50 tests remain available and pass |
| A2 — source | 100% of source bytes preserved; identical before/after SHA-256; source unchanged even on error |
| A3 — fidelity | Every valid corpus entry: EML matches reference bytes under extraction contract; 100% of expected attachment hashes recovered; no silent serialization |
| A4 — anomalies | Every invalid/ambiguous entry counted and locatable; no globally complete success if an entry cannot be interpreted; bytes recoverable from source |
| A5 — idempotence | Import same source twice: zero additional objects/occurrences; distinct identical corpus occurrences remain distinct |
| A6 — deduplication | Identical-byte copy uses one blob; same Message-ID with different bytes retains both blobs; no irreversible normalized MBOX/API merge |
| A7 — integrity | One modified EML byte, modified source and missing object each detected by full verification; nonzero result and machine-readable JSON |
| A8 — recovery | Inject SIGINT/ENOSPC during copying and terminate a subprocess after installation before commit: rerun without losing committed occurrences, adding duplicates or marking incomplete objects complete |
| A9 — recovery without GPB state | In a new directory, rebuild associations from files/manifest without old database; recover same occurrence counts/hashes; read at least one multipart and extract an attachment in an independent offline client, recording version/procedure |
| A10 — privacy | Zero network requests from spike, no real data/secrets; checked private permissions; no subject/body in normal logs |
| A11 — observability | For every exposed CLI: phase, global position, entry and measurable bytes/count; `--progress/--no-progress`, animation-free `--json`, final report with errors/provenance; nonzero exit on failure |
| A12 — resources | Block-based reading, no whole-MBOX loading; synthetic 100 MiB then 1 GiB trial: peak RSS below 256 MiB and not growing proportionally to file size, measured disk writes; explicit input limits without silent truncation |

A12 thresholds are **proposed budgets**, not measured performance today. Source plus EML may
nearly double volume; staging or a safety copy takes additional space. Record that cost and peak
temporary space. If the standard library cannot meet the budget, narrow scope or propose a
documented solution before adding a dependency. If the independent client is unavailable, A9
remains NOT RUN and the increment cannot be reported as validated.

## 6. Bounded roadmap and exit gates

| Phase | Envisaged deliverable | Exit gate |
|---|---|---|
| P0.0 — this study | FR/EN audit/proposal, baseline and dated sources | Human validation of next scope; current mission stops |
| P0.1 — local proof | Synthetic MBOX → EML/source/manifest, recovery and independent reading | A1–A12 established, or documented negative result and revised contract |
| P0.2 — usable local import | Bounded Gmail CLI, ZIP/TGZ and multiple sources if needed, metadata/labels, verify/rebuild | Repeated/cross-volume imports without loss; demonstrated independent local recovery and Photos compatibility |
| P0.3 — full API acquisition | Separate readonly OAuth, explicit account, paginated list/get raw, quota/recovery | Simulated HTTP tests including 401/403/429/5xx/transport, disk failure; account trial only after authorization; measured coverage/gaps |
| P0.4 — Gmail delta | Paginated history, convergence during full, expiration 404/additive rescan | Replay delta/failure without early cursor promotion; remote deletion retains archive; disappearance before get reported |
| P0.5 — viewing/matching | Rebuildable FTS5, filters and explainable MBOX/API candidates | Expected corpus results; zero false merges in adversarial cases; absent FTS loses no archive |
| Separate remote-restoration mission | Study, then possible insert/import with write consent | Human validation of scope, effects and limitations; never a backup dependency |

Each phase needs new work authorization. No timeline or deployment promised. Existing packaging
remains in place. Do not combine incremental Photos export qualification with introducing Gmail
OAuth: they require separate validation.

## 7. Residual risks and human validation

Validate before P0.1: MBOX+EML choice, durable MBOX retention/disk cost, separate Gmail root/state,
extraction contract, resource budgets and definition of independent local recovery. These are
proposals, not choices accepted on the user's behalf.

Decide before the API: personal use with a self-owned OAuth client versus public distribution,
verification obligations, account identity, synchronization frequency, spam/trash policy and
observation/draft-version retention. Real connectivity and reinsertion require their own
authorizations. Recheck quotas/tiers at implementation time, especially the April 1, 2027 rollout.

Unresolved in P0.0: exact real Takeout dialect, difficult label encoding, raw/MBOX equivalence,
faithful extraction with `mailbox`, large-account throughput/cost, convergence after long gaps,
independent reading of a produced corpus and Photos metadata-only deltas. None may be described
as already validated.

## 8. GMAIL-P0.0 closure

Baseline: Ruff lint/format **PASS**, mypy **PASS**, pytest **PASS** (50), CLI help and SQLite/FTS5
probe **PASS**. No tracked CI or aggregated canonical command. Build and Google trials **NOT RUN**;
Clippy **NOT RUN**, not applicable to this Python repository. Details/versions in audit §2.

Only `GMAIL_P00_DISCOVERY.md`, `GMAIL_P00_PROPOSAL.md` and both `.en.md` translations are created in
`docs/gmail/`. Closing checks: `git diff --check`, relative links/selectors and Git scope inspection.
**PASS**: four files, 56 local links, matching FR/EN sources and criteria; no tracked file modified.
Independent review found no major contradiction or blocking question for preparing the future plan.
No commit, push, dependency/CI change, account access or P0.1 work is performed.
