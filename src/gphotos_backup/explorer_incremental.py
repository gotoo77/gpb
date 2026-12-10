"""Update the derived Gmail index without rereading already indexed immutable EML."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sqlite3
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .explorer import (
    MAIL_INDEX_CONTRACT,
    MISSING_LABELS_WARNING,
    SCHEMA,
    check_state_location,
    index_mail_row,
    mail_catalog_fields,
    mail_catalog_rows,
    object_id,
    private_directory,
    readonly,
    snapshot,
    utcnow,
)
from .explorer_attachments import family_from_metadata
from .explorer_reclassify import _regular


@dataclass(frozen=True)
class MetadataChange:
    key: str
    date: str
    thread: str
    labels: list[str]
    warning: str
    latest: int
    observed: str
    labels_changed: bool


@dataclass(frozen=True)
class Plan:
    new: list[sqlite3.Row]
    changed: list[MetadataChange]
    reused: int
    account: str
    account_changed: bool


def _schema(db: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        tuple(row)
        for row in db.execute(
            "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL "
            "ORDER BY type,name"
        )
    ]


def _info(db: sqlite3.Connection, key: str) -> str | None:
    row = db.execute("SELECT value FROM info WHERE key=?", (key,)).fetchone()
    return str(row[0]) if row else None


def _check_contract(db: sqlite3.Connection) -> bool:
    # The unversioned index from Explorer A may be reused only with the exact current schema.
    with contextlib.closing(sqlite3.connect(":memory:")) as reference:
        reference.executescript(SCHEMA)
        if _schema(db) != _schema(reference):
            raise ValueError("Schéma d'index incompatible : reconstruction complète requise")
    version = _info(db, "mail_index_contract")
    if version != MAIL_INDEX_CONTRACT and not (version is None and MAIL_INDEX_CONTRACT == "1"):
        raise ValueError("Version d'index incompatible : reconstruction complète requise")
    for ext, mime, family in db.execute(
        "SELECT DISTINCT extension,mime,family FROM mail_attachment"
    ):
        if family_from_metadata(ext, mime) != family:
            raise ValueError("Classification obsolète : lancer explorer_reclassify d'abord")
    return version is None


def _bound_roots(state: Path, db: sqlite3.Connection) -> dict[str, Path]:
    roots = json.loads((state / "roots.json").read_text(encoding="utf-8"))
    indexed = _info(db, "roots")
    if (
        not isinstance(roots, dict)
        or "mail" not in roots
        or set(roots) - {"mail", "photo"}
        or indexed is None
        or json.loads(indexed) != roots
    ):
        raise ValueError("Index et configuration des archives désynchronisés")
    result: dict[str, Path] = {}
    for kind, binding in roots.items():
        if not isinstance(binding, list) or len(binding) != 3 or not isinstance(binding[0], str):
            raise ValueError("Configuration d'archive invalide")
        root = Path(binding[0])
        if not root.is_absolute() or root.resolve(strict=True) != root or not root.is_dir():
            raise ValueError("Racine invalide ou symlink")
        info = root.stat()
        if [info.st_dev, info.st_ino] != binding[1:]:
            raise ValueError("Racine déplacée ou remplacée")
        if kind == "mail" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise ValueError("Racine Gmail non privée")
        result[kind] = root
    check_state_location(state, list(result.values()))
    return result


def _plan(source: sqlite3.Connection, old: sqlite3.Connection) -> Plan:
    account_row = source.execute("SELECT address FROM account WHERE singleton=1").fetchone()
    account = str(account_row[0]) if account_row else ""
    old_account = _info(old, "mail_account")
    previous = {
        str(row["id"]): row
        for row in old.execute(
            "SELECT id,message_id,sha,path,size,date,thread,labels,warning,latest,observed "
            "FROM mail"
        )
    }
    if old_account is None or (old_account != account and (old_account or previous)):
        raise ValueError("Compte Gmail différent ou non identifié")
    total = int(source.execute("SELECT count(*) FROM versions").fetchone()[0])
    if total and not account:
        raise ValueError("Catalogue Gmail sans compte identifié")
    seen: set[str] = set()
    new: list[sqlite3.Row] = []
    changed: list[MetadataChange] = []
    reused = 0
    for row in mail_catalog_rows(source):
        mid, sha = str(row["message_id"]), str(row["sha256"])
        key = object_id(mid, sha)
        if key in seen:
            raise ValueError("Version dupliquée dans le catalogue Gmail")
        seen.add(key)
        prior = previous.get(key)
        if prior is None:
            new.append(row)
            continue
        if (
            prior["message_id"] != mid
            or prior["sha"] != sha
            or prior["size"] != row["size"]
            or prior["path"] != f"objects/sha256/{sha[:2]}/{sha}.eml"
        ):
            raise ValueError("Identité ou taille d'une version modifiée : reconstruction requise")
        if str(prior["warning"]).startswith("EML non indexé"):
            raise ValueError("Ancien EML non indexé : reconstruction complète requise")
        date, thread, labels, label_warning, latest, observed = mail_catalog_fields(row)
        warning = str(prior["warning"]).removesuffix(MISSING_LABELS_WARNING) + label_warning
        label_json = json.dumps(labels)
        actual = (date, thread, label_json, warning, latest, observed)
        old_fields = tuple(
            prior[field] for field in ("date", "thread", "labels", "warning", "latest", "observed")
        )
        if actual != old_fields:
            changed.append(
                MetadataChange(
                    key,
                    date,
                    thread,
                    labels,
                    warning,
                    latest,
                    observed,
                    label_json != prior["labels"],
                )
            )
        reused += 1
    if len(seen) != total or not previous.keys() <= seen:
        raise ValueError("Catalogue incomplet ou version retirée : aucune suppression implicite")
    return Plan(new, changed, reused, account, old_account != account)


def _apply(dst: sqlite3.Connection, root: Path, plan: Plan) -> None:
    with dst:
        for row in plan.new:
            warning = index_mail_row(root, dst, row)
            if warning.startswith("EML non indexé"):
                raise ValueError("Nouvel EML non indexé : publication annulée")
        for change in plan.changed:
            cursor = dst.execute(
                "UPDATE mail SET date=?,thread=?,labels=?,warning=?,latest=?,observed=? WHERE id=?",
                (
                    change.date,
                    change.thread,
                    json.dumps(change.labels),
                    change.warning,
                    change.latest,
                    change.observed,
                    change.key,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("Mise à jour des métadonnées incohérente")
            if change.labels_changed:
                dst.execute("DELETE FROM mail_label WHERE id=?", (change.key,))
                dst.executemany(
                    "INSERT OR IGNORE INTO mail_label VALUES(?,?)",
                    ((change.key, label) for label in change.labels),
                )
        for key, value in (
            ("mail_account", plan.account),
            ("mail_index_contract", MAIL_INDEX_CONTRACT),
            ("indexed_at", utcnow()),
        ):
            dst.execute(
                "INSERT INTO info VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
    expected = plan.reused + len(plan.new)
    if dst.execute("SELECT count(*) FROM mail").fetchone()[0] != expected:
        raise ValueError("Nombre de versions incohérent")
    if dst.execute("SELECT count(*) FROM mail_fts").fetchone()[0] != expected:
        raise ValueError("Nombre de lignes FTS incohérent")
    if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("Contrôle SQLite de l'index candidat échoué")


def _seconds(start: float) -> float:
    return round(time.monotonic() - start, 3)


def _locked_incremental(state: Path, dry_run: bool) -> dict[str, object]:
    index = state / "index.sqlite3"
    _regular(index)
    _regular(state / "roots.json")
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(index) + suffix):
            raise ValueError("Journal SQLite présent : ne pas modifier l'index")
    temp: Path | None = None
    phases: dict[str, float] = {}
    try:
        started = time.monotonic()
        with readonly(index) as old:
            roots = _bound_roots(state, old)
            legacy = _check_contract(old)
            phases["contract"] = _seconds(started)
            started = time.monotonic()
            with snapshot(roots["mail"], "mail") as source:
                phases["snapshot"] = _seconds(started)
                started = time.monotonic()
                plan = _plan(source, old)
            phases["planning"] = _seconds(started)
            result: dict[str, object] = {
                "status": "dry_run" if dry_run else "unchanged",
                "new_versions": len(plan.new),
                "metadata_changed": len(plan.changed),
                "reused_versions": plan.reused,
                "eml_reads": 0,
                "account_changed": plan.account_changed,
                "legacy_unstamped": legacy,
                "photos": "unchanged" if "photo" in roots else "not_configured",
                "phases_seconds": phases,
            }
            if dry_run or not (plan.new or plan.changed or plan.account_changed):
                return result
            started = time.monotonic()
            fd, name = tempfile.mkstemp(prefix="incremental-", suffix=".partial", dir=state)
            os.close(fd)
            temp = Path(name)
            with contextlib.closing(sqlite3.connect(temp)) as dst:
                old.backup(dst)
                if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise ValueError("Mode journal SQLite inattendu")
                phases["copy"] = _seconds(started)
                started = time.monotonic()
                _apply(dst, roots["mail"], plan)
                phases["apply_and_check"] = _seconds(started)
        assert temp is not None
        started = time.monotonic()
        with temp.open("rb") as candidate:
            os.fsync(candidate.fileno())
        os.replace(temp, index)
        fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        except OSError as error:
            raise ValueError("Index publié, synchronisation du dossier non confirmée") from error
        finally:
            os.close(fd)
        phases["publish"] = _seconds(started)
        result["status"] = "published"
        result["eml_reads"] = len(plan.new)
        result["legacy_unstamped"] = False
        return result
    finally:
        if temp is not None:
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(str(temp) + suffix).unlink(missing_ok=True)


def incremental(state: Path, *, dry_run: bool = False) -> dict[str, object]:
    start = time.monotonic()
    state = state.expanduser().absolute()
    if not state.is_dir():
        raise ValueError("Index Explorer absent : construire l'index d'abord")
    check_state_location(state, [])
    private_directory(state)
    lock = state / ".lock"
    _regular(lock, private=False)
    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as lease:
        try:
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Arrêter Explorer avant l'indexation incrémentale") from error
        result = _locked_incremental(state, dry_run)
    result["elapsed_seconds"] = _seconds(start)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/share/gpb/explorer")
    parser.add_argument(
        "--dry-run", action="store_true", help="Calculer sans publier ni lire les EML"
    )
    args = parser.parse_args()
    try:
        result = incremental(args.state_dir, dry_run=args.dry_run)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Indexation incrémentale impossible : {error}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
