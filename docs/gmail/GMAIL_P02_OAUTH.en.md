# GMAIL-P0.2 — Local read-only OAuth

[Français](GMAIL_P02_OAUTH.md) | [English](GMAIL_P02_OAUTH.en.md)

## Scope and status

P0.2 only adds `gpb gmail login/status/check/logout`, usable without an initialized
Photos library. No messages, threads or labels are read, imported, downloaded or
modified. P0.1 MBOX experiments, Photos, business models, dependencies, lock file and
CI remain unchanged. The agent has performed no real OAuth flow or Gmail access.
Cloud setup performed by the operator does not grant Gmail authorization.
The real smoke test remains **NOT RUN**, for the operator after review.

## Operator setup

Supported environment: Linux, including WSL, with the CLI running in its main thread.
The implementation uses `dir_fd`, `O_NOFOLLOW`, `flock` and `SIGALRM`. Gmail rejects
other platforms; Photos commands remain independent.

The default directory is `~/.config/gpb/gmail/`. When set, `XDG_CONFIG_HOME` must be
absolute and nonempty; the directory becomes `$XDG_CONFIG_HOME/gpb/gmail/`.
It is independent of `GPB_LIBRARY` and Photos OAuth files.

The operator prepares a personal Google Cloud **Desktop** client, enables the Gmail
API, and installs `client_secret.json` in this directory. GPB reads this file without
modifying it. Web clients, OOB and noncanonical endpoints are rejected. Accepted
configured redirect URIs are `http://localhost` or `http://127.0.0.1`, with or without
a trailing slash; execution exclusively uses `http://127.0.0.1:<free port>/`.

`gpb/` and `gmail/` must be private (0700). Sensitive files `client_secret.json`,
`token.json` and `.lock` must be 0600 and owned by the current UID. Ancestor directories
may retain their ordinary permissions. No path component may be a symbolic link.
Nonregular files are rejected. JSON input files are limited to 65,536 characters. Existing permissions are never silently repaired:
the operator must check and adjust them.

`login` can create missing directories with mode 0700; it never creates a Desktop
client. Token and lock files are created with mode 0600. Writes use a private temporary
file in the same directory, validation, file flush/fsync and atomic replacement.
Failure before replacement preserves the previous token and removes the temporary
file. `.lock` remains in place; do not remove it during a command. Concurrent writes
between GPB commands are rejected (`busy`) without waiting. `status` creates no file
and may read either the old or the new atomic version.

## Commands

```sh
gpb gmail login
gpb gmail login --no-browser
gpb gmail status --json
gpb gmail check --json
gpb gmail logout --json
```

`login` is the explicit interactive consent request. It uses `InstalledAppFlow`,
PKCE S256 and OAuthlib's `state` verification. It requests `access_type=offline`,
disables incremental grants (`include_granted_scopes=false`), and does not add
`prompt=consent`. No silent repeat attempt forces consent. A locally valid access
token, expiry and nonempty refresh token are required before saving. Presence of a
refresh token cannot guarantee it has not been invalidated remotely; its ability to
refresh is observed by a `check` that requires renewal. If Google omits it, login fails
without replacing the old token. The operator may inspect/revoke the Google grant
and explicitly rerun `login`; GPB never does this automatically.

For WSL, `--no-browser` displays the confidential authorization URL only in the operator
terminal. Never copy this URL, callbacks, OAuth responses or tokens into reports,
issues or commits. This option provides neither OOB nor a code to copy back.
The browser must reach the WSL loopback; otherwise the command times out.
`--json` disables animation and URL display; combining it with `--no-browser` is rejected.
`login` and `check` provide `--progress/--no-progress`.

The entire login is limited to 180 seconds by a Linux timer, including accepted
loopback connections, browser startup and code exchange. Each HTTP exchange has a
15-second timeout. `check` has a 45-second overall limit. An existing SIGALRM timer is
rejected rather than replaced. Timers and handlers are restored on exit.

`status` never contacts a server or refreshes a token. It reports `remote_verified=false`
and one of these local states:

| State | Local meaning | Exit code |
| --- | --- | --- |
| `absent` | No token or directory | 0 |
| `locally_valid` | Usable according to local fields and expiry | 0 |
| `expired_refreshable` | Renewal required; refresh token present | 0 |
| `invalid` | Invalid JSON/fields or missing refresh token | 1 |
| `scope_mismatch` | Missing or additional scopes | 1 |
| `permissions` / `unsafe_file` | Rejected permissions, owner or file type | 1 |

A path-opening error may also be classified as `invalid`. None of these local states
certifies authentication of the remote account.

`check` explicitly authorizes network access. If needed, it performs a single refresh
through `google-auth` with a bounded HTTPX transport, then exclusively
`GET https://gmail.googleapis.com/gmail/v1/users/me/profile`. OAuth endpoints are fixed
to Google; no HTTP redirects are followed and no retry is performed. The profile
response is closed without interpretation or persistence. Output contains only status,
optional HTTP code, error category and scope provenance. No address, profile data or
raw HTTP/OAuth exception is displayed. Failure exits nonzero. A successful refresh may
be saved even if the subsequent GET fails; a failed refresh preserves the old file.

`logout` idempotently deletes only `token.json`. It preserves the Desktop client,
lock and Photos. It **does not revoke** Google authorization; the operator can revoke
it in their Google account security settings.

## Scopes and verification limits

The only requested and accepted scope is exactly:

```text
https://www.googleapis.com/auth/gmail.readonly
```

Inspected locked versions: `google-auth` 2.56.2 and `google-auth-oauthlib` 1.4.0.
`Credentials.from_authorized_user_info(..., scopes=...)` and `session.scope` do not
prove granted scopes. GPB therefore checks `scope` in the raw response through a
compliance hook before OAuthlib normalization. Refresh uses the public
`Credentials.refresh` API and validates the raw response in its transport before
updating credentials. Missing or extra scopes in a present field, including an empty
field, are rejected.

OAuth 2.0 RFC 6749 §5.1 permits omitting `scope` when the grant matches the request;
§6 permits retaining the previous scope on refresh. GPB accepts these cases with
`scope_evidence=oauth_omitted`, explicitly an **OAuth protocol inference**, not an
independent observation of remote permissions. An explicit exact field produces
`scope_evidence=server_response`. Each token response replaces this evidence,
including refresh responses omitting `scope`. The local token separately stores
`requested_scopes`, `granted_scopes` and this evidence. An old file containing only
injected scopes is rejected. No introspection or scope expansion endpoint is added.
A successful GET cannot prove the absence of additional rights undeclared by the server.

Python logging is temporarily disabled during sensitive exchanges, including dependency
DEBUG logs and loopback callbacks. Raw dependency stderr is also suppressed to prevent
WSGI error tracebacks. CLI progress uses an explicitly bound output stream. This CLI
component is not intended for a multithreaded host running other tasks concurrently.
It does not protect against another process with the same UID. Power-loss durability
and non-Linux filesystems are not qualified. An abrupt termination can leave a private
temporary file; cleanup covers handled exceptions.

## Offline validation and later smoke test

P0.2 tests use temporary HOME/XDG directories, forbidden network access, simulated HTTP
transports, a fake browser and a simulated loopback server. They also exercise the real
`InstalledAppFlow`/OAuthlib for PKCE, state, denial and redirects. Private sentinels must
not appear in stdout/stderr or logs. A12 remains manual; its skip is expected in the
ordinary experimental campaign.

Validation commands (actual results are in the delivery report):

```sh
uv sync --locked --dev
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
MYPYPATH=src uv run --no-sync mypy --explicit-package-bases src experiments/gmail_p01a
uv run --no-sync python -m pytest tests -rs
uv run --no-sync python -m pytest experiments/gmail_p01a -rs
uv build
uv run --no-sync gpb gmail --help
git diff --check
git status --short
```

Only after review, the operator runs `gpb gmail login` (or `--no-browser`), checks that
the Google consent screen lists read-only Gmail access, then runs
`gpb gmail status --json` and `gpb gmail check --json`. Verify local output makes no
remote authentication claim, then check returns `ok` and HTTP 200. Record only statuses,
HTTP codes and categories, never URLs or secrets. An immediate check does not force
expiry and may therefore not exercise refresh. To test real renewal, wait for expiry
and explicitly rerun check. Then run `logout` twice and `status` (`absent`) if local
removal is desired. This procedure does not qualify real Takeout or P0.3.

References: [Desktop OAuth](https://developers.google.com/identity/protocols/oauth2/native-app),
[Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes),
[users.getProfile](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/getProfile),
[RFC 6749 §5.1](https://www.rfc-editor.org/rfc/rfc6749#section-5.1) and
[§6](https://www.rfc-editor.org/rfc/rfc6749#section-6).
