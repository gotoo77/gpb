from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from gphotos_backup.cli import app


def test_status_absent_without_photos_or_network(tmp_path):
    result = CliRunner().invoke(app, ["gmail", "status", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"status": "absent", "remote_verified": False}
    assert not (tmp_path / "config").exists()


SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
SECRET = "SENTINEL-PRIVATE-TOKEN"
PROFILE = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
TOKEN_URI = "https://oauth2.googleapis.com/token"


def auth_module():
    from gphotos_backup import gmail_auth

    return gmail_auth


def write_private(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.parent.parent.chmod(0o700)
    path.write_text(json.dumps(data))
    path.chmod(0o600)


def token_data(**changes):
    return {
        "version": 1,
        "token": SECRET,
        "refresh_token": "SENTINEL-REFRESH",
        "client_id": "synthetic.apps.googleusercontent.com",
        "client_secret": "SENTINEL-CLIENT",
        "expiry": "2099-01-01T00:00:00Z",
        "requested_scopes": [SCOPE],
        "granted_scopes": [SCOPE],
        "scope_evidence": "server_response",
    } | changes


@pytest.fixture
def directory(tmp_path):
    return tmp_path / "config" / "gpb" / "gmail"


@pytest.fixture
def configured(directory):
    write_private(
        directory / "client_secret.json",
        {
            "installed": {
                "client_id": "synthetic.apps.googleusercontent.com",
                "client_secret": "SENTINEL-CLIENT",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": TOKEN_URI,
                "redirect_uris": ["http://localhost"],
            }
        },
    )
    return directory


def invoke(*args):
    result = CliRunner().invoke(app, ["gmail", *args])
    for private in (SECRET, "SENTINEL-REFRESH", "SENTINEL-CLIENT", "private@example.test"):
        assert private not in result.output
    return result


@pytest.mark.parametrize(
    ("changes", "state"),
    [
        ({}, "locally_valid"),
        ({"expiry": "2000-01-01T00:00:00Z"}, "expired_refreshable"),
        ({"refresh_token": ""}, "invalid"),
        ({"granted_scopes": []}, "scope_mismatch"),
        ({"granted_scopes": [SCOPE, "https://mail.google.com/"]}, "scope_mismatch"),
        ({"requested_scopes": ["https://www.googleapis.com/auth/gmail.modify"]}, "scope_mismatch"),
        ({"scope_evidence": "invented"}, "invalid"),
    ],
)
def test_local_status(directory, changes, state):
    write_private(directory / "token.json", token_data(**changes))
    result = invoke("status", "--json")
    data = json.loads(result.stdout)
    assert data["status"] == state
    assert data["remote_verified"] is False
    assert result.exit_code == (0 if state in {"locally_valid", "expired_refreshable"} else 1)


def test_no_injected_scopes_accepted(directory):
    data = token_data()
    del data["granted_scopes"]
    write_private(directory / "token.json", data)
    assert json.loads(invoke("status", "--json").stdout)["status"] == "scope_mismatch"


@pytest.mark.parametrize("value", ["{broken", "[]", "null", '{"token":"SENTINEL-PRIVATE-TOKEN"}'])
def test_malformed_token(directory, value):
    write_private(directory / "token.json", {})
    (directory / "token.json").write_text(value)
    assert json.loads(invoke("status", "--json").stdout)["status"] in {"invalid", "scope_mismatch"}


@pytest.mark.parametrize("target", ["token.json", "client_secret.json", ".lock", "directory"])
def test_unsafe_permissions_refused(configured, target):
    write_private(configured / "token.json", token_data())
    path = configured if target == "directory" else configured / target
    if target == ".lock":
        write_private(path, {})
    path.chmod(0o755 if target == "directory" else 0o644)
    result = invoke("login", "--no-browser", "--no-progress")
    assert result.exit_code == 1
    assert "permissions" in result.output
    assert path.stat().st_mode & 0o777 == (0o755 if target == "directory" else 0o644)


@pytest.mark.parametrize("name", ["token.json", "client_secret.json", ".lock"])
def test_symlinks_refused(configured, name):
    path = configured / name
    if path.exists():
        path.unlink()
    path.symlink_to(configured.parent / "missing")
    result = invoke("login", "--no-browser", "--no-progress")
    assert result.exit_code == 1
    assert path.is_symlink()


def test_logout_idempotent_and_photos_unchanged(configured, tmp_path, monkeypatch):
    photos = tmp_path / "photos" / ".gphotos-backup" / "token.json"
    write_private(photos, {"token": "photos-sentinel"})
    monkeypatch.setenv("GPB_LIBRARY", str(tmp_path / "photos"))
    write_private(configured / "token.json", token_data())
    client = (configured / "client_secret.json").read_bytes()
    for _ in range(2):
        assert invoke("logout", "--json").exit_code == 0
    assert not (configured / "token.json").exists()
    assert (configured / "client_secret.json").read_bytes() == client
    assert json.loads(photos.read_text()) == {"token": "photos-sentinel"}


def fake_login(monkeypatch, *, scope=SCOPE, refresh="SENTINEL-REFRESH", error=None):
    module = auth_module()
    from datetime import datetime
    from types import SimpleNamespace

    from google.oauth2.credentials import Credentials

    def run(flow, **kwargs):
        assert flow.oauth2session.scope == [SCOPE]
        assert flow.autogenerate_code_verifier is True
        assert kwargs["host"] == kwargs["bind_addr"] == "127.0.0.1"
        assert kwargs["port"] == 0
        assert kwargs["timeout_seconds"] == 180
        assert kwargs["open_browser"] is False
        assert kwargs["authorization_prompt_message"] is None
        assert kwargs["access_type"] == "offline"
        assert kwargs["include_granted_scopes"] == "false"
        assert "prompt" not in kwargs
        url, state = flow.authorization_url(
            **{key: kwargs[key] for key in ("access_type", "include_granted_scopes")}
        )
        from urllib.parse import parse_qs, urlsplit

        query = parse_qs(urlsplit(url).query)
        assert query["code_challenge_method"] == ["S256"]
        assert query["scope"] == [SCOPE]
        assert query["state"] == [state]
        response_data = {"access_token": SECRET}
        if scope is not None:
            response_data["scope"] = scope
        response = SimpleNamespace(json=lambda: response_data, status_code=200)
        for hook in flow.oauth2session.compliance_hook["access_token_response"]:
            hook(response)
        if error:
            raise error
        return Credentials(
            SECRET,
            refresh_token=refresh,
            client_id="synthetic.apps.googleusercontent.com",
            client_secret="SENTINEL-CLIENT",
            token_uri=TOKEN_URI,
            scopes=[SCOPE],
            expiry=datetime(2099, 1, 1),
        )

    monkeypatch.setattr(module.DesktopFlow, "run_local_server", run)


@pytest.mark.parametrize("scope", [SCOPE, None])
def test_login_success_and_scope_provenance(configured, monkeypatch, scope):
    fake_login(monkeypatch, scope=scope)
    result = invoke("login", "--no-browser", "--no-progress")
    assert result.exit_code == 0, result.output
    data = json.loads((configured / "token.json").read_text())
    assert data["requested_scopes"] == [SCOPE]
    assert data["granted_scopes"] == [SCOPE]
    assert data["scope_evidence"] == ("server_response" if scope else "oauth_omitted")
    assert (configured / "token.json").stat().st_mode & 0o777 == 0o600
    assert not list(configured.glob(".token-*"))


@pytest.mark.parametrize(
    "options",
    [
        {"scope": ""},
        {"scope": SCOPE + " https://mail.google.com/"},
        {"scope": "https://www.googleapis.com/auth/gmail.modify"},
        {"refresh": None},
        {"error": RuntimeError(SECRET)},
        {"error": KeyboardInterrupt()},
    ],
)
def test_failed_login_preserves_previous_token(configured, monkeypatch, options):
    write_private(configured / "token.json", token_data())
    before = (configured / "token.json").read_bytes()
    fake_login(monkeypatch, **options)
    result = invoke("login", "--no-browser", "--no-progress")
    assert result.exit_code == 1
    assert (configured / "token.json").read_bytes() == before
    assert not list(configured.glob(".token-*"))


def test_writer_conflict(configured):
    module = auth_module()
    with module.Store(create=True) as store, store.lock():
        for command in ("login", "logout", "check"):
            args = [command, "--no-progress"] if command == "login" else [command, "--json"]
            result = invoke(*args)
            assert result.exit_code == 1
            assert "busy" in result.output


def install_transport(monkeypatch, handler):
    import httpx

    module = auth_module()
    original = httpx.Client

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        assert kwargs["timeout"] == 15
        return original(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(module, "http_client", client)


@pytest.mark.parametrize("code", [200, 401, 403, 429, 500, 302])
def test_check_only_get_profile_and_private_output(directory, monkeypatch, code):
    import httpx

    write_private(directory / "token.json", token_data())
    before = (directory / "token.json").read_bytes()
    calls = []

    def handler(request):
        calls.append(request)
        assert request.method == "GET"
        assert str(request.url) == PROFILE
        assert request.headers["authorization"] == "Bearer " + SECRET
        return httpx.Response(
            code,
            json={"emailAddress": "private@example.test"},
            headers={"Location": "https://evil.test/"},
        )

    install_transport(monkeypatch, handler)
    result = invoke("check", "--json")
    assert result.exit_code == (0 if code == 200 else 1)
    assert len(calls) == 1
    assert json.loads(result.stdout)["http_status"] == code
    assert (directory / "token.json").read_bytes() == before


@pytest.mark.parametrize("scope", [SCOPE, None, SCOPE + " extra", ""])
def test_refresh_validates_raw_scope_and_is_atomic(directory, monkeypatch, scope):
    import httpx

    write_private(directory / "token.json", token_data(expiry="2000-01-01T00:00:00Z"))
    before = (directory / "token.json").read_bytes()
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            assert request.method == "POST"
            assert str(request.url) == TOKEN_URI
            from urllib.parse import parse_qs

            body = parse_qs(request.content.decode())
            assert body["scope"] == [SCOPE]
            assert body["grant_type"] == ["refresh_token"]
            data = {"access_token": "refreshed", "expires_in": 3600, "token_type": "Bearer"}
            if scope is not None:
                data["scope"] = scope
            return httpx.Response(200, json=data)
        assert request.method == "GET" and str(request.url) == PROFILE
        assert request.headers["authorization"] == "Bearer refreshed"
        return httpx.Response(200, json={"emailAddress": "private@example.test"})

    install_transport(monkeypatch, handler)
    result = invoke("check", "--json")
    if scope in (SCOPE, None):
        assert result.exit_code == 0, result.output
        assert len(calls) == 2
        evidence = "server_response" if scope else "oauth_omitted"
        assert json.loads(result.stdout)["scope_evidence"] == evidence
        assert json.loads((directory / "token.json").read_text())["scope_evidence"] == evidence
        assert json.loads((directory / "token.json").read_text())["token"] == "refreshed"
    else:
        assert result.exit_code == 1
        assert len(calls) == 1
        assert (directory / "token.json").read_bytes() == before


@pytest.mark.parametrize("failure", ["timeout", "http", "redirect", "malformed"])
def test_refresh_failure_preserves_old_file(directory, monkeypatch, failure):
    import httpx

    write_private(directory / "token.json", token_data(expiry="2000-01-01T00:00:00Z"))
    before = (directory / "token.json").read_bytes()
    calls = []

    def handler(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout(SECRET)
        if failure == "malformed":
            return httpx.Response(200, content=SECRET)
        return httpx.Response(
            503 if failure == "http" else 302,
            headers={"Location": "https://evil.test/"},
            content=SECRET,
        )

    install_transport(monkeypatch, handler)
    result = invoke("check", "--json")
    assert result.exit_code == 1
    assert len(calls) == 1
    assert (directory / "token.json").read_bytes() == before
    assert not list(directory.glob(".token-*"))


def test_atomic_replace_failure_cleans_temp(configured, monkeypatch):
    import os

    write_private(configured / "token.json", token_data())
    before = (configured / "token.json").read_bytes()
    fake_login(monkeypatch)

    def fail(*args, **kwargs):
        assert len(list(configured.glob(".token-*"))) == 1
        assert next(iter(configured.glob(".token-*"))).stat().st_mode & 0o777 == 0o600
        assert (configured / "token.json").read_bytes() == before
        raise OSError(SECRET)

    monkeypatch.setattr(os, "replace", fail)
    assert invoke("login", "--no-browser", "--no-progress").exit_code == 1
    assert not list(configured.glob(".token-*"))
    assert (configured / "token.json").read_bytes() == before


@pytest.mark.parametrize("outcome", ["ok", "denied", "wrong_state", "timeout", "redirect"])
def test_library_loopback_exchange_and_state(monkeypatch, configured, outcome, caplog):
    """Real InstalledAppFlow/OAuth2Session, fake browser, listener and HTTP adapter."""
    import io
    import logging
    import webbrowser
    import wsgiref.simple_server
    from urllib.parse import parse_qs, urlsplit
    from wsgiref.util import setup_testing_defaults

    import requests
    import requests.adapters

    capture = {}
    requests_seen = []

    class Browser:
        def open(self, url, **kwargs):
            capture["url"] = url
            return True

    class Server:
        server_port = 32123
        timeout = None

        def __init__(self, app):
            self.app = app

        def handle_request(self):
            assert self.timeout == 180
            if outcome == "timeout":
                return
            query = parse_qs(urlsplit(capture["url"]).query)
            assert query["code_challenge_method"] == ["S256"]
            assert query["redirect_uri"] == ["http://127.0.0.1:32123/"]
            assert query["scope"] == [SCOPE]
            assert query["access_type"] == ["offline"]
            assert query["include_granted_scopes"] == ["false"]
            state = "wrong" if outcome == "wrong_state" else query["state"][0]
            environ = {}
            setup_testing_defaults(environ)
            environ.update(
                HTTP_HOST="127.0.0.1:32123",
                SERVER_PORT="32123",
                QUERY_STRING="state="
                + state
                + ("&error=access_denied" if outcome == "denied" else "&code=synthetic-code"),
                **{"wsgi.input": io.BytesIO()},
            )
            list(self.app(environ, lambda *_: None))

        def server_close(self):
            capture["closed"] = True

    def make_server(host, port, app, **kwargs):
        assert host == "127.0.0.1" and port == 0
        return Server(app)

    def send(adapter, request, **kwargs):
        requests_seen.append(request)
        assert request.method == "POST" and request.url == TOKEN_URI
        assert kwargs["timeout"] == 15
        body = parse_qs(request.body)
        assert body["code"] == ["synthetic-code"]
        assert "code_verifier" in body
        assert "allow_redirects" not in body
        import base64
        import hashlib

        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"][0].encode()).digest())
            .decode()
            .rstrip("=")
        )
        assert parse_qs(urlsplit(capture["url"]).query)["code_challenge"] == [challenge]
        response = requests.Response()
        response.status_code = 302 if outcome == "redirect" else 200
        response.headers["Location"] = "https://evil.test/"
        response._content = json.dumps(
            {
                "access_token": SECRET,
                "refresh_token": "SENTINEL-REFRESH",
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": SCOPE,
            }
        ).encode()
        response.request = request
        return response

    monkeypatch.setattr(webbrowser, "get", lambda *_: Browser())
    monkeypatch.setattr(wsgiref.simple_server, "make_server", make_server)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    caplog.set_level(logging.DEBUG)
    result = invoke("login", "--no-progress")
    assert result.exit_code == (0 if outcome == "ok" else 1), result.output
    assert capture["closed"]
    assert len(requests_seen) == (1 if outcome in {"ok", "redirect"} else 0)
    assert (configured / "token.json").exists() == (outcome == "ok")
    assert SECRET not in caplog.text
    assert "synthetic-code" not in caplog.text
    assert "code_challenge=" not in caplog.text


def test_profile_timeout_redacted(directory, monkeypatch):
    import httpx

    write_private(directory / "token.json", token_data())

    def handler(request):
        raise httpx.ReadTimeout("private@example.test " + SECRET)

    install_transport(monkeypatch, handler)
    result = invoke("check", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {"status": "error", "error": "timeout"}


@pytest.mark.parametrize("name", ["token.json", "client_secret.json", ".lock"])
@pytest.mark.parametrize("kind", ["directory", "fifo"])
def test_nonregular_files_rejected(configured, name, kind):
    import os

    path = configured / name
    if path.exists():
        path.unlink()
    if kind == "directory":
        path.mkdir(mode=0o700)
    else:
        os.mkfifo(path, 0o600)
    assert invoke("login", "--no-progress").exit_code == 1
    assert path.exists()


def test_directory_symlink_rejected(tmp_path, monkeypatch):
    target = tmp_path / "actual"
    target.mkdir(mode=0o700)
    (tmp_path / "link").symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "link"))
    assert invoke("status", "--json").exit_code == 1
    assert not list(target.iterdir())


def test_wrong_owner_rejected(configured, monkeypatch):
    import os

    write_private(configured / "token.json", token_data())
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    result = invoke("status", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["status"] == "permissions"


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"web": {}},
        {"installed": {}},
        {"installed": {"token_uri": "https://evil.test"}},
        {
            "installed": {
                "client_id": "id",
                "client_secret": "secret",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": TOKEN_URI,
                "redirect_uris": ["urn:ietf:wg:oauth:2.0:oob"],
            }
        },
    ],
)
def test_invalid_desktop_config_rejected(configured, config):
    write_private(configured / "client_secret.json", config)
    result = invoke("login", "--no-progress")
    assert result.exit_code == 1
    assert "invalid_config" in result.output
    assert not (configured / "token.json").exists()


@pytest.mark.parametrize("xdg", ["", "relative/path"])
def test_invalid_xdg_rejected(monkeypatch, xdg):
    monkeypatch.setenv("XDG_CONFIG_HOME", xdg)
    assert json.loads(invoke("status", "--json").stdout)["status"] == "invalid_config"


def test_default_path_is_independent_of_photos(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME")
    directory = tmp_path / ".config" / "gpb" / "gmail"
    write_private(directory / "token.json", token_data())
    assert json.loads(invoke("status", "--json").stdout)["status"] == "locally_valid"


def test_refresh_unusable_token_preserves_previous(directory, monkeypatch):
    import httpx

    write_private(directory / "token.json", token_data(expiry="2000-01-01T00:00:00Z"))
    before = (directory / "token.json").read_bytes()
    install_transport(
        monkeypatch,
        lambda _: httpx.Response(
            200, json={"access_token": "", "expires_in": 3600, "scope": SCOPE}
        ),
    )
    assert invoke("check", "--json").exit_code == 1
    assert (directory / "token.json").read_bytes() == before


def test_login_deadline_releases_lock_and_timer(configured, monkeypatch):
    import signal

    module = auth_module()
    previous = signal.getsignal(signal.SIGALRM)

    def timeout(*args, **kwargs):
        signal.raise_signal(signal.SIGALRM)

    monkeypatch.setattr(module.DesktopFlow, "run_local_server", timeout)
    result = invoke("login", "--no-progress")
    assert result.exit_code == 1
    assert "timeout" in result.output
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) == previous
    assert invoke("logout", "--json").exit_code == 0


def test_status_does_not_instantiate_network_clients(directory, monkeypatch):
    module = auth_module()
    write_private(directory / "token.json", token_data(expiry="2000-01-01T00:00:00Z"))
    before = (directory / "token.json").read_bytes()

    def forbidden(*args, **kwargs):
        pytest.fail("status must not refresh or create a network client")

    monkeypatch.setattr(module, "http_client", forbidden)
    from google.oauth2.credentials import Credentials

    monkeypatch.setattr(Credentials, "refresh", forbidden)
    assert invoke("status", "--json").exit_code == 0
    assert (directory / "token.json").read_bytes() == before
    assert not (directory / ".lock").exists()


def test_creation_modes_are_private_at_open(configured, monkeypatch):
    import os

    original = os.open
    created = []

    def checked(path, flags, mode=0o777, **kwargs):
        if flags & os.O_CREAT:
            assert mode == 0o600
            created.append(path)
        return original(path, flags, mode, **kwargs)

    fake_login(monkeypatch)
    monkeypatch.setattr(os, "open", checked)
    assert invoke("login", "--no-browser", "--no-progress").exit_code == 0
    assert ".lock" in created and any(name.startswith(".token-") for name in created)


@pytest.mark.parametrize("stage", ["parse", "wsgi"])
def test_accepted_callback_timeout_is_redacted(configured, monkeypatch, stage):
    import io
    import signal
    import socketserver
    import wsgiref.handlers
    import wsgiref.simple_server

    module = auth_module()

    class Server(socketserver.BaseServer):
        server_port = 32123
        timeout = None

        def __init__(self):
            pass

        def get_request(self):
            return object(), ("127.0.0.1", 12345)

        def verify_request(self, *args):
            return True

        def shutdown_request(self, *args):
            pass

        def process_request(self, *args):
            if stage == "parse":
                signal.raise_signal(signal.SIGALRM)
            else:
                handler = wsgiref.handlers.SimpleHandler(
                    io.BytesIO(), io.BytesIO(), __import__("sys").stderr, {}, multithread=False
                )

                def application(environ, start_response):
                    signal.raise_signal(signal.SIGALRM)

                handler.run(application)

        def handle_request(self):
            self._handle_request_noblock()

        def server_close(self):
            pass

    monkeypatch.setattr(wsgiref.simple_server, "make_server", lambda *a, **k: Server())
    result = invoke("login", "--no-browser", "--no-progress")
    assert result.exit_code == 1
    assert "Traceback" not in result.output
    assert "timeout" in result.output
    assert not (configured / "token.json").exists()
    assert invoke("logout", "--json").exit_code == 0
    assert module.status()["status"] == "absent"


def test_check_reports_refresh_save_and_profile_phases(directory, monkeypatch):
    import httpx

    module = auth_module()
    write_private(directory / "token.json", token_data(expiry="2000-01-01T00:00:00Z"))
    install_transport(
        monkeypatch,
        lambda request: httpx.Response(
            200, json={"access_token": "refreshed", "expires_in": 3600, "scope": SCOPE}
        ),
    )
    phases = []
    module.check(phase=lambda index, label: phases.append((index, label)))
    assert [index for index, _ in phases] == [0, 1, 2, 3, 4]
    assert "Renouvellement" in phases[1][1]
    assert "Stockage" in phases[2][1]
    assert "profile" in phases[3][1]


def test_periodic_deadline_escapes_blocked_wsgi_error_handler():
    import io
    import signal
    import sys
    import threading
    import time
    import wsgiref.handlers

    module = auth_module()
    previous = signal.getsignal(signal.SIGALRM)
    entered_error_handler = []

    class Handler(wsgiref.handlers.SimpleHandler):
        def handle_error(self):
            entered_error_handler.append(True)
            # The first alarm was swallowed by BaseHandler.run's bare except.
            # A second alarm must escape this blocked error handler.
            threading.Event().wait(5)

    def application(environ, start_response):
        threading.Event().wait(5)

    started = time.monotonic()
    with pytest.raises(module.AuthError, match="timeout"), module._quiet(), module._deadline(0.02):
        handler = Handler(io.BytesIO(), io.BytesIO(), sys.stderr, {}, multithread=False)
        handler.run(application)
    assert entered_error_handler == [True]
    assert time.monotonic() - started < 2
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    assert signal.getsignal(signal.SIGALRM) == previous


def test_oversized_token_cannot_hide_malformed_suffix(directory):
    write_private(directory / "token.json", token_data())
    path = directory / "token.json"
    path.write_text(path.read_text() + " " * 65537 + "malformed suffix")
    result = invoke("status", "--json")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["status"] == "invalid"


def test_oversized_save_preserves_previous_token(configured):
    module = auth_module()
    path = configured / "token.json"
    write_private(path, token_data())
    before = path.read_bytes()
    with module.Store() as store, store.lock(), pytest.raises(module.AuthError, match="invalid"):
        store.save(token_data(token="x" * 65537))
    assert path.read_bytes() == before
    assert not list(configured.glob(".token-*"))
