"""Synthetic API qualification. The autouse socket guard also applies here."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import sqlite3
from email import policy
from email.parser import BytesParser

import httpx
import pytest
from typer.testing import CliRunner

from gphotos_backup import gmail_auth
from gphotos_backup.cli import app

ACCOUNT = "SENTINEL-private@example.invalid"
PRIVATE_ID = "SENTINEL-id"
TOKEN = "SENTINEL-token"
ATTACHMENT = bytes(range(256)) + b"\x00\xff"
# An oracle created independently of acquisition; preserve mixed non-ASCII and line endings.
RAW = (
    b"Message-ID: <same@example.invalid>\r\n"
    b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=X\r\n\r\n"
    b"--X\r\nContent-Type: text/plain; charset=utf-8\r\n\r\ncaf\xc3\xa9\r\n"
    b"--X\r\nContent-Type: application/octet-stream\r\n"
    b"Content-Disposition: attachment; filename=bytes.bin\r\n"
    b"Content-Transfer-Encoding: base64\r\n\r\n" + base64.b64encode(ATTACHMENT) + b"\r\n--X--\r\n"
)


def modules():
    from gphotos_backup import gmail_api, gmail_archive, gmail_sync

    return gmail_api, gmail_archive, gmail_sync


def install(monkeypatch, tmp_path, handler, *, expired=False):
    directory = tmp_path / "config" / "gpb" / "gmail"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    directory.parent.chmod(0o700)
    path = directory / "token.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "token": TOKEN,
                "refresh_token": "SENTINEL-refresh",
                "client_id": "synthetic",
                "client_secret": "SENTINEL-secret",
                "expiry": "2000-01-01T00:00:00Z" if expired else "2099-01-01T00:00:00Z",
                "requested_scopes": [gmail_auth.SCOPE],
                "granted_scopes": [gmail_auth.SCOPE],
                "scope_evidence": "server_response",
            }
        )
    )
    path.chmod(0o600)
    original = httpx.Client

    class BodyStream(httpx.SyncByteStream):
        # A closed network stream does not retain the entire HTTP response body.
        # ByteStream does, through HTTPX's response/stream reference cycle; using
        # it for a volume campaign measures delayed GC of the test corpus.
        def __init__(self, body):
            self.body = body

        def __iter__(self):
            for start in range(0, len(self.body), 65536):
                yield self.body[start : start + 65536]

        def close(self):
            self.body = b""

    def streamed(request):
        response = handler(request)
        if response.is_stream_consumed:
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=BodyStream(response.content),
            )
        return response

    def factory(**kwargs):
        assert kwargs == {"timeout": 15, "follow_redirects": False, "trust_env": False}
        return original(**kwargs, transport=httpx.MockTransport(streamed))

    monkeypatch.setattr(gmail_auth, "http_client", factory)
    return path


def message(identifier, raw=RAW, **metadata):
    return {"id": identifier, "raw": base64.urlsafe_b64encode(raw).decode(), **metadata}


class Mailbox:
    def __init__(self, pages=None, contents=None):
        self.pages = pages or {None: {"messages": [{"id": PRIVATE_ID}]}}
        self.contents = contents or {PRIVATE_ID: message(PRIVATE_ID)}
        self.account = ACCOUNT
        self.calls = []

    def __call__(self, request):
        self.calls.append(request)
        assert request.method == "GET"
        assert request.url.host == "gmail.googleapis.com"
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": self.account, "historyId": "1"})
        if request.url.path.endswith("/messages"):
            assert request.url.params["includeSpamTrash"] == "true"
            assert "q" not in request.url.params and "labelIds" not in request.url.params
            data = self.pages[request.url.params.get("pageToken")]
        else:
            assert request.url.params["format"] == "RAW"
            data = self.contents[request.url.path.rsplit("/", 1)[1]]
        if isinstance(data, BaseException):
            raise data
        return data if isinstance(data, httpx.Response) else httpx.Response(200, json=data)


def invoke(*args):
    result = CliRunner().invoke(app, ["gmail", *map(str, args)])
    for sentinel in (ACCOUNT, PRIVATE_ID, TOKEN, "SENTINEL-secret", "SENTINEL-refresh", "café"):
        assert sentinel not in result.output
    return result


@pytest.fixture
def archive(tmp_path):
    _, storage, _ = modules()
    root = tmp_path / "archive"
    storage.initialize(root)
    return root


def rows(root, query):
    with sqlite3.connect(root / ".gpb-gmail" / "catalog.sqlite3") as connection:
        return connection.execute(query).fetchall()


def test_commands_exist_and_network_guard():
    help_result = invoke("--help")
    for name in ("init", "sync", "verify", "report"):
        assert name in help_result.stdout
    with pytest.raises(RuntimeError, match="network forbidden"):
        socket.socket()


def test_pagination_raw_identity_versions_and_absence(archive, tmp_path, monkeypatch):
    _, storage, sync = modules()
    box = Mailbox(
        {
            None: {"messages": [{"id": "a"}, {"id": "a"}], "nextPageToken": "p1"},
            "p1": {"nextPageToken": "p2", "resultSizeEstimate": 0},
            "p2": {"messages": [{"id": "b"}, {"id": "c"}], "resultSizeEstimate": 9999},
        },
        {
            "a": message(
                "a",
                threadId="thread",
                labelIds=["INBOX", "Label_1"],
                historyId="123",
                internalDate="456",
            ),
            "b": message("b"),
            "c": message("c", RAW.replace(b"caf\xc3\xa9", b"different")),
        },
    )
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=None)
    assert result["status"] == "complete" and result["validated"] == 3
    assert rows(archive, "SELECT count(*) FROM objects") == [(2,)]
    assert rows(archive, "SELECT count(*) FROM versions") == [(3,)]
    objects = list((archive / "objects").rglob("*.eml"))
    eml = next(p for p in objects if p.read_bytes() == RAW)
    assert eml.stem == hashlib.sha256(RAW).hexdigest()
    parts = list(BytesParser(policy=policy.default).parsebytes(eml.read_bytes()).iter_attachments())
    assert (
        hashlib.sha256(parts[0].get_payload(decode=True)).digest()
        == hashlib.sha256(ATTACHMENT).digest()
    )
    metadata = json.loads(
        rows(archive, "SELECT metadata FROM observations WHERE message_id='a'")[0][0]
    )
    assert metadata == {
        "id": "a",
        "threadId": "thread",
        "labelIds": ["INBOX", "Label_1"],
        "historyId": "123",
        "internalDate": "456",
    }
    box.pages = {None: {"messages": [{"id": "a"}]}}
    box.contents["a"] = message(
        "a", b"Message-ID: <same@example.invalid>\n\nchanged\xff\n", labelIds=[]
    )
    assert sync.synchronize(archive, limit=None)["status"] == "complete"
    assert rows(archive, "SELECT count(*) FROM versions") == [(4,)]
    assert rows(archive, "SELECT count(DISTINCT message_id) FROM versions") == [(3,)]
    assert storage.verify(archive)["status"] == "ok"
    assert sync.synchronize(archive, limit=None)["status"] == "complete"
    assert rows(archive, "SELECT count(*) FROM versions") == [(4,)]


@pytest.mark.parametrize(
    "encoded,want", [("_w==", b"\xff"), ("_w", b"\xff"), ("YWJj", b"abc"), ("YWI=", b"ab")]
)
def test_strict_raw_valid(encoded, want):
    api, _, _ = modules()
    assert api.decode_raw(encoded) == want


@pytest.mark.parametrize(
    "encoded",
    ["", "Z", "YQ=", "YQ===", "YR==", "YR", "+w==", "/w==", "Y Q==", "YQ==\n", None, 12, "é"],
)
def test_strict_raw_invalid(encoded):
    api, _, _ = modules()
    with pytest.raises(gmail_auth.AuthError):
        api.decode_raw(encoded)


def test_raw_size_cap(monkeypatch):
    api, _, _ = modules()
    monkeypatch.setattr(api, "MAX_MESSAGE_BYTES", 2)
    with pytest.raises(gmail_auth.AuthError, match="message_too_large"):
        api.decode_raw("YWJj")


@pytest.mark.parametrize(
    "options", [[], ["--all", "--limit", "1"], ["--limit", "0"], ["--limit", "-1"]]
)
def test_explicit_mode_before_network(tmp_path, options):
    result = invoke("sync", "--archive", tmp_path / "missing", *options, "--json")
    assert result.exit_code != 0
    assert not (tmp_path / "missing").exists()


def test_limit_and_resume_reservation(archive, tmp_path, monkeypatch):
    _, _, sync = modules()
    box = Mailbox(
        {None: {"messages": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}},
        {"a": message("a"), "b": KeyboardInterrupt(), "c": message("c")},
    )
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=2)
    assert result["status"] == "interrupted" and result["examined"] == 2
    assert result["validated"] == 1
    box.contents["b"] = message("b")
    # New IDs ahead of the reserved unfinished ID must not take its slot.
    box.pages = {None: {"messages": [{"id": "c"}, {"id": "a"}, {"id": "b"}]}}
    result = sync.synchronize(archive, limit=2)
    assert result["status"] == "limited" and result["examined"] == 2
    assert result["validated"] == 2
    gets = [r.url.path.rsplit("/", 1)[1] for r in box.calls if "/messages/" in r.url.path]
    assert gets == ["a", "b", "b"]
    assert rows(archive, "SELECT count(*) FROM runs") == [(1,)]
    assert sync.synchronize(archive, limit=1)["status"] == "limited"


def test_account_mismatch_no_catalogue_mutation(archive, tmp_path, monkeypatch):
    _, _, sync = modules()
    box = Mailbox()
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(archive, limit=1)["status"] == "limited"
    catalogue = archive / ".gpb-gmail" / "catalog.sqlite3"
    before = catalogue.read_bytes()
    box.account = "second@example.invalid"
    box.calls.clear()
    with pytest.raises(gmail_auth.AuthError, match="account_mismatch"):
        sync.synchronize(archive, limit=None)
    assert len(box.calls) == 1 and box.calls[0].url.path.endswith("/profile")
    assert catalogue.read_bytes() == before


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"messages": None},
        {"messages": [{}]},
        {"nextPageToken": ""},
        {"resultSizeEstimate": "1"},
    ],
)
def test_invalid_page_is_incomplete(archive, tmp_path, monkeypatch, data):
    _, _, sync = modules()
    box = Mailbox({None: data})
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(archive, limit=None)["status"] == "incomplete"


def test_pagination_cycle(archive, tmp_path, monkeypatch):
    _, _, sync = modules()
    box = Mailbox({None: {"nextPageToken": "p"}, "p": {"nextPageToken": "p"}})
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=None)
    assert result["status"] == "incomplete" and result["error"] == "pagination_cycle"


@pytest.mark.parametrize("code", [400, 403, 404, 302])
def test_permanent_get_error_no_retry(archive, tmp_path, monkeypatch, code):
    _, _, sync = modules()
    box = Mailbox(contents={PRIVATE_ID: httpx.Response(code, content=b"SENTINEL-raw-response")})
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=None)
    assert result["status"] == "incomplete" and result["failed"] == 1
    assert len(box.calls) == 3
    assert rows(archive, "SELECT count(*) FROM versions") == [(0,)]


@pytest.mark.parametrize("code", [429, 500, 503])
def test_bounded_retry_and_resume(archive, tmp_path, monkeypatch, code):
    api, _, sync = modules()
    waits = []
    monkeypatch.setattr(api, "sleep", waits.append)
    box = Mailbox(contents={PRIVATE_ID: httpx.Response(code, headers={"Retry-After": "999999"})})
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=None)
    assert result["status"] == "incomplete" and result["failed"] == 1
    assert len(waits) == 3 and all(0 <= n <= 30 for n in waits)
    box.contents[PRIVATE_ID] = message(PRIVATE_ID)
    assert sync.synchronize(archive, limit=None)["status"] == "complete"
    assert rows(archive, "SELECT count(*) FROM runs") == [(1,)]


@pytest.mark.parametrize("always_401", [False, True])
def test_401_refresh_once(archive, tmp_path, monkeypatch, always_401):
    _, _, sync = modules()
    box = Mailbox()
    posts = []

    def handler(request):
        if request.method == "POST":
            posts.append(request)
            assert str(request.url) == gmail_auth.TOKEN_URI
            return httpx.Response(
                200, json={"access_token": "new", "expires_in": 3600, "scope": gmail_auth.SCOPE}
            )
        if request.headers["authorization"] == "Bearer " + TOKEN or always_401:
            return httpx.Response(401)
        return box(request)

    install(monkeypatch, tmp_path, handler)
    if always_401:
        with pytest.raises(gmail_auth.AuthError):
            sync.synchronize(archive, limit=None)
    else:
        assert sync.synchronize(archive, limit=None)["status"] == "complete"
    assert len(posts) == 1


def test_local_commands_private_and_no_credentials(archive):
    for command in ("verify", "report"):
        result = invoke(command, "--archive", archive, "--json")
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["status"] == "ok"
        assert result.stderr == ""
    result = invoke("sync", "--archive", archive, "--all", "--json")
    assert result.exit_code != 0 and json.loads(result.stdout)["error"] == "absent"


@pytest.mark.parametrize(
    "kind", ["declared", "streamed", "compressed", "duplicate_json", "deep_json"]
)
def test_response_bounds_and_invalid_json(archive, tmp_path, monkeypatch, kind):
    api, _, sync = modules()
    monkeypatch.setattr(api, "MAX_SMALL_BYTES", 128)

    class Chunks(httpx.SyncByteStream):
        def __iter__(self):
            for _ in range(10):
                yield b"x" * 64

    def handler(request):
        if kind == "declared":
            return httpx.Response(200, headers={"Content-Length": "129"}, stream=Chunks())
        if kind == "compressed":
            # Invalid gzip too: rejection must precede invoking its decompressor.
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=Chunks())
        if kind == "streamed":
            return httpx.Response(200, stream=Chunks())
        content = (
            b'{"emailAddress":"x@y","emailAddress":"z@y"}'
            if kind == "duplicate_json"
            else b"[" * 2000
        )
        return httpx.Response(200, stream=httpx.ByteStream(content))

    install(monkeypatch, tmp_path, handler)
    with pytest.raises(gmail_auth.AuthError):
        sync.synchronize(archive, limit=None)
    assert rows(archive, "SELECT count(*) FROM account") == [(0,)]


@pytest.mark.parametrize(
    "changes",
    [
        {"raw": ""},
        {"raw": "YQ="},
        {"id": "wrong"},
        {"labelIds": "INBOX"},
        {"historyId": 10},
        {"threadId": "../x"},
    ],
)
def test_malformed_message_counted(archive, tmp_path, monkeypatch, changes):
    _, _, sync = modules()
    box = Mailbox(contents={PRIVATE_ID: message(PRIVATE_ID) | changes})
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=None)
    assert result["status"] == "incomplete" and result["failed"] == 1
    assert rows(archive, "SELECT count(*) FROM versions") == [(0,)]


def test_oversized_message_is_counted(archive, tmp_path, monkeypatch):
    api, _, sync = modules()
    monkeypatch.setattr(api, "MAX_MESSAGE_BYTES", 16)
    install(monkeypatch, tmp_path, Mailbox())
    result = sync.synchronize(archive, limit=None)
    assert result["errors"] == {"message_too_large": 1}
    assert result["status"] == "incomplete"


@pytest.mark.parametrize(
    "reason,attempts",
    [
        ("rateLimitExceeded", 4),
        ("userRateLimitExceeded", 4),
        ("quotaExceeded", 4),
        ("forbidden", 1),
    ],
)
def test_403_quota_only_retry(archive, tmp_path, monkeypatch, reason, attempts):
    api, _, sync = modules()
    waits = []
    monkeypatch.setattr(api, "sleep", waits.append)
    box = Mailbox(
        contents={
            PRIVATE_ID: httpx.Response(
                403,
                json={"error": {"errors": [{"reason": reason}]}},
                headers={"Retry-After": "Wed, 01 Jan 2099 00:00:00 GMT"},
            )
        }
    )
    install(monkeypatch, tmp_path, box)
    result = sync.synchronize(archive, limit=None)
    assert result["failed"] == 1
    assert len(box.calls) == 2 + attempts
    assert all(0 <= delay <= 30 for delay in waits)


def test_timeout_bounded_and_expired_refresh_scope_preserved(archive, tmp_path, monkeypatch):
    api, _, sync = modules()
    waits = []
    monkeypatch.setattr(api, "sleep", waits.append)
    box = Mailbox(contents={PRIVATE_ID: httpx.ReadTimeout("SENTINEL-network")})
    posts = []

    def handler(request):
        if request.method == "POST":
            posts.append(request)
            return httpx.Response(
                200, json={"access_token": "new", "expires_in": 3600, "scope": gmail_auth.SCOPE}
            )
        return box(request)

    install(monkeypatch, tmp_path, handler, expired=True)
    assert sync.synchronize(archive, limit=None)["status"] == "incomplete"
    assert len(posts) == 1 and len(waits) == 3


def test_resume_mode_and_missing_reservation(archive, tmp_path, monkeypatch):
    _, _, sync = modules()
    box = Mailbox(contents={PRIVATE_ID: KeyboardInterrupt()})
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(archive, limit=1)["status"] == "interrupted"
    calls = len(box.calls)
    with pytest.raises(gmail_auth.AuthError, match="resume_mode_mismatch"):
        sync.synchronize(archive, limit=2)
    assert len(box.calls) == calls
    box.pages = {None: {}}
    result = sync.synchronize(archive, limit=1)
    assert result["status"] == "incomplete" and result["pending"] == 1
    assert result["error"] == "unresolved_reservations"


@pytest.mark.parametrize("identifier", ["..", "../id", "/id", "a?x=1", "a%2fb", "a\\b", "", 1])
def test_unsafe_opaque_id_never_get(archive, tmp_path, monkeypatch, identifier):
    _, _, sync = modules()
    box = Mailbox({None: {"messages": [{"id": identifier}]}})
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(archive, limit=None)["status"] == "incomplete"
    assert len(box.calls) == 2


def test_check_validates_before_client_construction(tmp_path, monkeypatch):
    path = install(monkeypatch, tmp_path, Mailbox())
    data = json.loads(path.read_text())
    data["granted_scopes"] = [gmail_auth.SCOPE, "extra"]
    path.write_text(json.dumps(data))

    def forbidden(**_kwargs):
        raise AssertionError("client constructed before token validation")

    monkeypatch.setattr(gmail_auth, "http_client", forbidden)
    with pytest.raises(gmail_auth.AuthError, match="scope_mismatch"):
        gmail_auth.check()


def test_check_refresh_precedes_storage_phase(tmp_path, monkeypatch):
    events = []

    def handler(request):
        events.append(request.method)
        if request.method == "POST":
            return httpx.Response(
                200, json={"access_token": "new", "expires_in": 3600, "scope": gmail_auth.SCOPE}
            )
        return httpx.Response(200)

    install(monkeypatch, tmp_path, handler, expired=True)
    gmail_auth.check(phase=lambda index, _: events.append(index))
    assert events == [0, 1, "POST", 2, 3, "GET", 4]


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_raw_oracle_line_endings_exact(archive, tmp_path, monkeypatch, ending):
    _, storage, sync = modules()
    raw = ending.join([b"Message-ID: <lf@example.invalid>", b"", b"\xff\x00UTF8:\xc3\xa9", b""])
    box = Mailbox(contents={PRIVATE_ID: message(PRIVATE_ID, raw)})
    install(monkeypatch, tmp_path, box)
    assert sync.synchronize(archive, limit=None)["status"] == "complete"
    path = next((archive / "objects").rglob("*.eml"))
    assert path.read_bytes() == raw
    assert path.stem == hashlib.sha256(raw).hexdigest()
    assert storage.verify(archive)["status"] == "ok"


def test_actual_32mib_raw_boundary():
    api, _, _ = modules()
    raw = b"x" * (32 * 1024**2)
    encoded = base64.urlsafe_b64encode(raw).decode()
    assert api.decode_raw(encoded) == raw
    del encoded
    oversized = base64.urlsafe_b64encode(raw + b"x").decode()
    with pytest.raises(gmail_auth.AuthError, match="message_too_large"):
        api.decode_raw(oversized)


@pytest.mark.parametrize("failure", ["scope", "compressed", "oversized", "malformed"])
def test_bounded_refresh_failure_keeps_previous_token(archive, tmp_path, monkeypatch, failure):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "POST" and str(request.url) == gmail_auth.TOKEN_URI
        if failure == "compressed":
            return httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"invalid gzip")
            )
        if failure == "oversized":
            return httpx.Response(200, stream=httpx.ByteStream(b"x" * 65537))
        if failure == "malformed":
            return httpx.Response(200, content=b"SENTINEL-raw-response")
        return httpx.Response(
            200,
            json={"access_token": "new", "expires_in": 3600, "scope": gmail_auth.SCOPE + " extra"},
        )

    path = install(monkeypatch, tmp_path, handler, expired=True)
    before = path.read_bytes()
    result = invoke("sync", "--archive", archive, "--all", "--json")
    assert result.exit_code == 1 and json.loads(result.stdout)["status"] == "error"
    assert path.read_bytes() == before and len(calls) == 1
    assert rows(archive, "SELECT count(*) FROM account") == [(0,)]


def test_explorer_label_refresh_readonly(archive, tmp_path, monkeypatch):
    import fcntl

    from gphotos_backup.explorer import Explorer
    from gphotos_backup.explorer_labels import CACHE, read_cache

    with sqlite3.connect(archive / ".gpb-gmail/catalog.sqlite3") as db:
        db.execute("INSERT INTO account VALUES(1,?)", (ACCOUNT,))
    state = tmp_path / "explorer-state"
    explorer = Explorer(archive, None, state)
    explorer.rebuild()
    (state / ".lock").touch(mode=0o600)
    original_index = explorer.index.read_bytes()
    original_catalog = (archive / ".gpb-gmail/catalog.sqlite3").read_bytes()
    calls = []
    address = ACCOUNT

    def handler(request):
        assert request.method == "GET"
        assert request.url.host == "gmail.googleapis.com"
        assert not request.url.params
        calls.append(request.url.path)
        if request.url.path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": address})
        assert request.url.path == "/gmail/v1/users/me/labels"
        return httpx.Response(200, json={"labels": [{"id": "Label_1", "name": "Famille"}]})

    install(monkeypatch, tmp_path, handler)
    args = ("labels", "--archive", archive, "--state-dir", state, "--json")
    result = invoke(*args)
    assert result.exit_code == 0, result.output
    assert calls == ["/gmail/v1/users/me/profile", "/gmail/v1/users/me/labels"]
    assert json.loads(result.output)["messages_downloaded"] == 0
    cache = read_cache(state, ACCOUNT)
    assert cache is not None and cache["entries"]["Label_1"]["name"] == "Famille"
    original_cache = (state / CACHE).read_bytes()
    address = "other@example.invalid"
    calls.clear()
    assert invoke(*args).exit_code != 0
    assert calls == ["/gmail/v1/users/me/profile"]
    calls.clear()
    with (state / ".lock").open("rb") as lease:
        fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert invoke(*args).exit_code != 0
    assert calls == []
    assert (state / CACHE).read_bytes() == original_cache
    assert explorer.index.read_bytes() == original_index
    assert (archive / ".gpb-gmail/catalog.sqlite3").read_bytes() == original_catalog
