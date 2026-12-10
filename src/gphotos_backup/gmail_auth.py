"""Local Gmail OAuth only. No Photos state or message APIs."""

from __future__ import annotations

import io
import json
import logging
import os
import secrets
import signal
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stderr, suppress
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any

import httpx
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore[import-untyped]

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
TOKEN_URI = "https://oauth2.googleapis.com/token"
AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
PROFILE_URI = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
HTTP_TIMEOUT = 15
LOGIN_TIMEOUT = 180
http_client = httpx.Client


class AuthError(Exception):
    """Only fixed categories may cross the CLI boundary."""

    def __init__(self, category: str, http_status: int | None = None):
        super().__init__(category)
        self.category = category
        self.http_status = http_status


def _metadata(info: os.stat_result, *, directory: bool = False) -> None:
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    mode = 0o700 if directory else 0o600
    if not kind(info.st_mode):
        raise AuthError("unsafe_file")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != mode:
        raise AuthError("permissions")


class Store:
    """Linux dirfd operations; no symlinks in any path component.

    The persistent lock inode must never be unlinked by cooperating commands.
    Atomic readers need no lock; all writers hold flock through the operation.
    """

    def __init__(self, *, create: bool = False):
        if sys.platform != "linux":
            raise AuthError("unsupported_platform")
        base = os.environ.get("XDG_CONFIG_HOME")
        if base is not None and (not base or not Path(base).is_absolute()):
            raise AuthError("invalid_config")
        path = (Path(base) if base else Path.home() / ".config") / "gpb" / "gmail"
        if not path.is_absolute() or ".." in path.parts:
            raise AuthError("invalid_config")
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for index, part in enumerate(path.parts[1:], 1):
                try:
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise AuthError("absent") from None
                    with suppress(FileExistsError):
                        os.mkdir(part, 0o700, dir_fd=fd)
                    child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
                if index >= len(path.parts) - 2:
                    _metadata(os.fstat(fd), directory=True)
            self.fd = fd
        except BaseException:
            os.close(fd)
            raise

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *_args: object) -> None:
        os.close(self.fd)

    def inspect(self, name: str) -> bool:
        try:
            info = os.stat(name, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return False
        _metadata(info)
        return True

    def read(self, name: str) -> dict[str, Any]:
        if not self.inspect(name):
            raise AuthError("absent")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)
        with os.fdopen(fd, "r", encoding="utf-8") as source:
            _metadata(os.fstat(source.fileno()))
            payload = source.read(65537)
            if len(payload) > 65536:
                raise AuthError("invalid")
            value = json.loads(payload)
        if not isinstance(value, dict):
            raise AuthError("invalid")
        return value

    @contextmanager
    def lock(self) -> Iterator[None]:
        import fcntl

        self.inspect(".lock")
        fd = os.open(
            ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=self.fd
        )
        try:
            _metadata(os.fstat(fd))
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AuthError("busy") from None
            # Validate both sensitive files even when this operation won't read them.
            self.inspect("client_secret.json")
            self.inspect("token.json")
            yield
        finally:
            os.close(fd)

    def save(self, data: dict[str, Any]) -> None:
        _credentials(data)
        payload = json.dumps(data)
        if len(payload) > 65536:
            raise AuthError("invalid")
        self.inspect("token.json")
        name = ".token-" + secrets.token_hex(16)
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self.fd
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as target:
                _metadata(os.fstat(target.fileno()))
                target.write(payload)
                target.flush()
                os.fsync(target.fileno())
            self.inspect("token.json")
            os.replace(name, "token.json", src_dir_fd=self.fd, dst_dir_fd=self.fd)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(name, dir_fd=self.fd)


def _exact_scope(value: object) -> None:
    scopes = value.split() if isinstance(value, str) else value
    if scopes != [SCOPE]:
        raise AuthError("scope_mismatch")


def _credentials(data: dict[str, Any]) -> Credentials:
    _exact_scope(data.get("requested_scopes"))
    _exact_scope(data.get("granted_scopes"))
    if data.get("version") != 1 or data.get("scope_evidence") not in {
        "server_response",
        "oauth_omitted",
    }:
        raise AuthError("invalid")
    for key in ("token", "refresh_token", "client_id", "client_secret", "expiry"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise AuthError("invalid")
    # Construct only from validated fields. Loading library-supplied scopes is no grant proof.
    expiry = datetime.strptime(data["expiry"], "%Y-%m-%dT%H:%M:%SZ")
    return Credentials(
        data["token"],  # type: ignore[no-untyped-call]
        refresh_token=data["refresh_token"],
        client_id=data["client_id"],
        client_secret=data["client_secret"],
        token_uri=TOKEN_URI,
        scopes=[SCOPE],
        expiry=expiry,
    )


def _serialize(credentials: Credentials, evidence: str) -> dict[str, Any]:
    if not credentials.valid or not credentials.refresh_token or credentials.expiry is None:
        raise AuthError("unusable_token")
    data = {
        "version": 1,
        "token": credentials.token,
        "refresh_token": credentials.refresh_token,
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
        "expiry": credentials.expiry.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "requested_scopes": [SCOPE],
        "granted_scopes": [SCOPE],
        "scope_evidence": evidence,
    }
    _credentials(data)
    return data


def _grant(response: dict[str, Any]) -> str:
    # OAuth 2.0 §5.1: omitted scope means identical to request; on refresh §6
    # it means unchanged. This is a protocol inference, not an observed scope claim.
    if "scope" not in response:
        return "oauth_omitted"
    _exact_scope(response["scope"])
    return "server_response"


class _DiscardStderr(io.TextIOBase):
    def write(self, text: str) -> int:
        return len(text)


class _DeadlineExpired(BaseException):
    pass


@contextmanager
def _quiet() -> Iterator[None]:
    # Dependencies log callback URLs, authorization URLs and token responses at DEBUG/INFO.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        # WSGI/socketserver may print exceptions directly, outside Python logging.
        with redirect_stderr(_DiscardStderr()):
            yield
    finally:
        logging.disable(previous)


@contextmanager
def _deadline(seconds: int = LOGIN_TIMEOUT) -> Iterator[Callable[[], None]]:
    # run_local_server's timeout only bounds accept(), not an accepted HTTP connection.
    # Bound the entire login on Linux, including browser startup and token exchange.
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGALRM"):
        raise AuthError("unsupported_platform")
    if signal.getitimer(signal.ITIMER_REAL) != (0.0, 0.0):
        raise AuthError("timer_busy")
    previous = signal.getsignal(signal.SIGALRM)

    expired = False

    def ensure_time() -> None:
        if expired:
            raise AuthError("timeout")

    def timed_out(_signum: int, _frame: Any) -> None:
        nonlocal expired
        expired = True
        # Escape socketserver except Exception. Repeated alarms also interrupt
        # WSGI error handling if its bare except swallows the first signal.
        raise _DeadlineExpired()

    signal.signal(signal.SIGALRM, timed_out)
    signal.setitimer(signal.ITIMER_REAL, seconds, 0.1)
    try:
        yield ensure_time
        ensure_time()
    except BaseException:
        if expired:
            raise AuthError("timeout") from None
        raise
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class DesktopFlow(InstalledAppFlow):  # type: ignore[misc]
    """Keep OAuth, PKCE and state checking entirely in the locked libraries."""

    show_url = False
    ensure_time: Callable[[], None] = staticmethod(lambda: None)

    def authorization_url(self, **kwargs: Any) -> tuple[str, str]:
        url, state = super().authorization_url(**kwargs)
        if self.show_url:
            # The operator explicitly requested this URL; never send it to logging.
            print("URL opérateur (confidentielle) : " + url, flush=True)
        return str(url), str(state)

    def fetch_token(self, **kwargs: Any) -> Any:
        self.ensure_time()
        return super().fetch_token(**kwargs, timeout=HTTP_TIMEOUT)


def _client_config(store: Store) -> dict[str, Any]:
    data = store.read("client_secret.json")
    if "web" in data or not isinstance(data.get("installed"), dict):
        raise AuthError("invalid_config")
    config = data["installed"]
    for key in ("client_id", "client_secret"):
        if not isinstance(config.get(key), str) or not config[key].strip():
            raise AuthError("invalid_config")
    if config.get("auth_uri") != AUTH_URI or config.get("token_uri") != TOKEN_URI:
        raise AuthError("invalid_config")
    redirects = config.get("redirect_uris")
    if (
        not isinstance(redirects, list)
        or not redirects
        or any(
            uri
            not in {
                "http://localhost",
                "http://localhost/",
                "http://127.0.0.1",
                "http://127.0.0.1/",
            }
            for uri in redirects
        )
    ):
        raise AuthError("invalid_config")
    return {
        "installed": {
            key: config[key]
            for key in ("client_id", "client_secret", "auth_uri", "token_uri", "redirect_uris")
        }
    }


def login(
    *,
    no_browser: bool = False,
    show_url: bool = True,
    phase: Callable[[int, str], None] = lambda *_: None,
) -> dict[str, object]:
    with Store(create=True) as store, store.lock(), _quiet(), _deadline() as ensure_time:
        phase(0, "Consentement OAuth (1/3) — attente opérateur, maximum 180 s")
        flow = DesktopFlow.from_client_config(
            _client_config(store), [SCOPE], autogenerate_code_verifier=True
        )
        flow.ensure_time = ensure_time
        flow.oauth2session.trust_env = False
        # fetch_token forwards extra kwargs into the form, so set this on request itself.
        flow.oauth2session.request = partial(flow.oauth2session.request, allow_redirects=False)
        flow.show_url = no_browser and show_url
        evidence = "oauth_omitted"

        def validate_response(response: Any) -> Any:
            nonlocal evidence
            if response.status_code != 200:
                raise AuthError("oauth", response.status_code)
            evidence = _grant(response.json())
            return response

        flow.oauth2session.register_compliance_hook("access_token_response", validate_response)
        try:
            credentials = flow.run_local_server(
                host="127.0.0.1",
                bind_addr="127.0.0.1",
                port=0,
                open_browser=not no_browser,
                timeout_seconds=LOGIN_TIMEOUT,
                authorization_prompt_message=None,
                success_message="Réponse reçue. Consultez le terminal pour le résultat.",
                access_type="offline",
                include_granted_scopes="false",
            )
            ensure_time()
            phase(1, "Validation locale (2/3) — grant et renouvellement")
            data = _serialize(credentials, evidence)
            phase(2, "Stockage privé (3/3) — token.json")
            store.save(data)
        finally:
            flow.oauth2session.close()
        phase(3, "Terminé (3/3)")
    return {"status": "login_completed", "remote_verified": False, "scope_evidence": evidence}


def status() -> dict[str, object]:
    try:
        with Store() as store:
            store.inspect("client_secret.json")
            data = store.read("token.json")
            credentials = _credentials(data)
        return {
            "status": "locally_valid" if credentials.valid else "expired_refreshable",
            "remote_verified": False,
            "scope_evidence": data["scope_evidence"],
        }
    except AuthError as error:
        return {"status": error.category, "remote_verified": False}
    except (ValueError, OSError, TypeError, UnicodeError):
        return {"status": "invalid", "remote_verified": False}


def bounded_body(response: httpx.Response, maximum: int) -> bytes:
    """Identity encoding only: reject compression before invoking any decompressor."""
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise AuthError("content_encoding")
    length = response.headers.get("content-length")
    if length is not None and (not length.isdecimal() or int(length) > maximum):
        raise AuthError("response_too_large")
    content = bytearray()
    for block in response.iter_raw(chunk_size=65536):
        if len(content) + len(block) > maximum:
            raise AuthError("response_too_large")
        content.extend(block)
    return bytes(content)


class RefreshRequest:
    """google-auth transport with one POST, fixed host, bounded time and raw grant check."""

    def __init__(self, client: httpx.Client, evidence: str, *, bounded: bool = False):
        self.client = client
        self.evidence = evidence
        self.called = False
        self.bounded = bounded

    def __call__(
        self,
        url: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        **_kwargs: Any,
    ) -> Any:
        if self.called or method != "POST" or url != TOKEN_URI:
            raise AuthError("unexpected_request")
        self.called = True
        if self.bounded:
            with self.client.stream(
                "POST",
                TOKEN_URI,
                content=body,
                headers={**(headers or {}), "Accept-Encoding": "identity"},
            ) as incoming:
                payload = bounded_body(incoming, 65536)
                response = httpx.Response(incoming.status_code, content=payload)
        else:
            response = self.client.post(TOKEN_URI, content=body, headers=headers)
        if response.status_code != 200:
            raise AuthError("oauth", response.status_code)
        self.evidence = _grant(response.json())
        # google-auth's public transport response protocol: status, data, headers.
        from types import SimpleNamespace

        return SimpleNamespace(
            status=response.status_code, data=response.content, headers=response.headers
        )


class AccessToken:
    """Shared token mechanics. Caller holds Store.lock and suppresses raw diagnostics."""

    def __init__(self, store: Store, *, bounded: bool = False):
        self.store = store
        data = store.read("token.json")
        self.credentials = _credentials(data)
        self.evidence = data["scope_evidence"]
        self.bounded = bounded

    def refresh(
        self,
        client: httpx.Client,
        *,
        before_save: Callable[[], None] = lambda: None,
    ) -> None:
        request = RefreshRequest(client, self.evidence, bounded=self.bounded)
        self.credentials.refresh(request)  # type: ignore[no-untyped-call]
        self.evidence = request.evidence
        before_save()
        self.store.save(_serialize(self.credentials, self.evidence))


def check(*, phase: Callable[[int, str], None] = lambda *_: None) -> dict[str, object]:
    with Store() as store, store.lock(), _quiet(), _deadline(45):
        phase(0, "Validation locale (1/4) — token.json")
        access = AccessToken(store)
        credentials = access.credentials
        with http_client(timeout=HTTP_TIMEOUT, follow_redirects=False, trust_env=False) as client:
            if not credentials.valid:
                phase(1, "Renouvellement (2/4) — OAuth Google")
                access.refresh(
                    client, before_save=lambda: phase(2, "Stockage privé (3/4) — token.json")
                )
            phase(3, "Vérification (4/4) — GET users/me/profile")
            # Never parse, display or persist the profile response body.
            with client.stream(
                "GET", PROFILE_URI, headers={"Authorization": f"Bearer {credentials.token}"}
            ) as response:
                code = response.status_code
        if code != 200:
            raise AuthError("http", code)
    phase(4, "Terminé (4/4)")
    return {"status": "ok", "http_status": code, "scope_evidence": access.evidence}


def logout() -> dict[str, object]:
    try:
        with Store() as store, store.lock():
            if store.inspect("token.json"):
                os.unlink("token.json", dir_fd=store.fd)
    except AuthError as error:
        if error.category != "absent":
            raise
    return {"status": "logged_out", "remote_revoked": False}


def safe_error(error: BaseException) -> dict[str, object]:
    category = "invalid"
    code = None
    if isinstance(error, AuthError):
        category, code = error.category, error.http_status
    elif isinstance(error, (httpx.TimeoutException, TimeoutError)):
        category = "timeout"
    elif isinstance(error, KeyboardInterrupt):
        category = "cancelled"
    elif isinstance(error, httpx.HTTPError):
        category = "network"
    result: dict[str, object] = {"status": "error", "error": category}
    if code is not None:
        result["http_status"] = code
    return result
