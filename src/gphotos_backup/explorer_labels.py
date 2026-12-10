"""Explicit read-only Gmail label refresh; local display never uses the network."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CACHE = "gmail-labels.json"
MAX_CACHE = 32 * 1024**2
MAX_LABELS = 10000
MAX_HISTORY = 50000


def valid_label_text(value: str) -> bool:
    return all(
        ord(char) >= 32 and ord(char) != 127 and not 0xD800 <= ord(char) <= 0xDFFF for char in value
    )


def parse_labels(data: object) -> dict[str, str]:
    if not isinstance(data, dict):
        raise ValueError("Réponse de libellés invalide")
    entries = data.get("labels")
    if not isinstance(entries, list) or len(entries) > MAX_LABELS:
        raise ValueError("Liste de libellés invalide")
    result: dict[str, str] = {}
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError("Libellé invalide")
        identifier, name = item.get("id"), item.get("name")
        if (
            not isinstance(identifier, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", identifier)
            or identifier in result
            or not isinstance(name, str)
            or not 1 <= len(name) <= 1024
            or not valid_label_text(name)
        ):
            raise ValueError("Identité ou nom de libellé invalide")
        result[identifier] = name
    return result


def read_private_json(path: Path, limit: int = MAX_CACHE) -> Any:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Fichier d'état non privé")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Fichier d'état trop volumineux")
    return json.loads(data)


def read_cache(state: Path, account: str) -> dict[str, Any] | None:
    try:
        data = read_private_json(state / CACHE)
    except FileNotFoundError:
        return None
    if (
        not isinstance(data, dict)
        or data.get("version") != 1
        or data.get("account") != account
        or not isinstance(data.get("observed_at"), str)
        or not valid_label_text(data["observed_at"])
        or len(data["observed_at"]) > 64
        or not isinstance(data.get("entries"), dict)
        or len(data["entries"]) > MAX_HISTORY
    ):
        raise ValueError("Dictionnaire de libellés incompatible")
    for identifier, item in data["entries"].items():
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", identifier)
            or not isinstance(item, dict)
            or not isinstance(item.get("name"), str)
            or not 1 <= len(item["name"]) <= 1024
            or not valid_label_text(item["name"])
            or type(item.get("present")) is not bool
        ):
            raise ValueError("Dictionnaire de libellés invalide")
    return data


def merge_labels(
    account: str, previous: dict[str, Any] | None, names: dict[str, str]
) -> dict[str, Any]:
    if previous is not None and previous.get("account") != account:
        raise ValueError("Compte Gmail différent")
    entries: dict[str, Any] = {
        key: {**value, "present": False}
        for key, value in (previous["entries"].items() if previous else ())
    }
    observed = datetime.now(UTC).isoformat(timespec="seconds")
    for key, name in names.items():
        entries[key] = {"name": name, "present": True, "last_seen": observed}
    if len(entries) > MAX_HISTORY:
        raise ValueError("Historique de libellés trop volumineux")
    return {"version": 1, "account": account, "observed_at": observed, "entries": entries}


def publish_cache(state: Path, data: dict[str, Any]) -> None:
    payload = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
    if len(payload) > MAX_CACHE:
        raise ValueError("Dictionnaire trop volumineux")
    fd, name = tempfile.mkstemp(dir=state, prefix="labels-", suffix=".partial")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, state / CACHE)
        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def index_account(db: sqlite3.Connection) -> str:
    row = db.execute("SELECT value FROM info WHERE key='mail_account'").fetchone()
    return str(row[0]) if row and row[0] else ""


def label_display(
    state: Path, db: sqlite3.Connection, defaults: dict[str, str]
) -> tuple[dict[str, str], str]:
    names = dict(defaults)
    account = index_account(db)
    if not account:
        return names, ""
    try:
        cache = read_cache(state, account)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return names, "Dictionnaire local illisible ou incompatible ; IDs conservés."
    if cache is None:
        return names, "Noms personnalisés non récupérés."
    for identifier, item in cache["entries"].items():
        if identifier not in defaults:
            suffix = "" if item["present"] else " (dernier nom connu)"
            names[identifier] = str(item["name"]) + suffix
    return names, "Noms observés le " + cache["observed_at"] + " ; pas un état distant en direct."


def refresh_labels(archive_path: Path, state_path: Path) -> dict[str, object]:
    # Imports are deliberately lazy: the offline HTTP server never needs OAuth.
    from . import gmail_api, gmail_archive, gmail_auth
    from .explorer import check_state_location, open_under, private_directory, readonly

    archive_path = archive_path.expanduser().absolute()
    state_path = state_path.expanduser().absolute()
    if not state_path.is_dir():
        raise ValueError("Lancer Explorer une première fois")
    check_state_location(state_path, [archive_path])
    state = private_directory(state_path)
    with open_under(state, ".lock") as lease:
        try:
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Arrêter Explorer avant de récupérer les libellés") from None
        root = archive_path.stat()
        binding = read_private_json(state / "roots.json", 65536)
        expected = [str(archive_path), root.st_dev, root.st_ino]
        if not isinstance(binding, dict) or binding.get("mail") != expected:
            raise ValueError("Archive Gmail différente du dossier Explorer")
        with open_under(state, "index.sqlite3"), readonly(state / "index.sqlite3") as index:
            account = index_account(index)
            row = index.execute("SELECT value FROM info WHERE key='roots'").fetchone()
            if not row or json.loads(row[0]).get("mail") != expected or not account:
                raise ValueError("Index Gmail incompatible")
        previous = read_cache(state, account)
        # Use the existing strict archive reader and exact account binding.
        with gmail_archive.Archive(archive_path) as archive:
            row = archive.connection.execute(
                "SELECT address FROM account WHERE singleton=1"
            ).fetchone()
            if not row or row[0] != account:
                raise ValueError("Compte de l'archive différent de l'index")
            with (
                gmail_auth.Store() as store,
                store.lock(),
                gmail_auth._quiet(),
                gmail_auth.http_client(
                    timeout=gmail_auth.HTTP_TIMEOUT, follow_redirects=False, trust_env=False
                ) as client,
            ):
                api = gmail_api.Gmail(gmail_auth.AccessToken(store, bounded=True), client)
                if api.profile() != account:
                    raise gmail_auth.AuthError("account_mismatch")
                names = parse_labels(api.labels())
        data = merge_labels(account, previous, names)
        publish_cache(state, data)
    return {
        "status": "ok",
        "labels_current": len(names),
        "labels_historical": len(data["entries"]) - len(names),
        "messages_downloaded": 0,
        "reindex_required": False,
    }
