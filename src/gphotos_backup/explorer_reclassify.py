"""Reclassify the published attachment index without reading any EML."""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import sqlite3
import stat
import tempfile
import time
from collections import Counter
from pathlib import Path

from .explorer_attachments import family_from_metadata


def _regular(path: Path, *, private: bool = True) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or (private and info.st_mode & 0o077)
    ):
        raise ValueError(f"Fichier d'état non privé ou non régulier : {path.name}")


def reclassify(state: Path, *, dry_run: bool = False) -> dict[str, object]:
    start = time.monotonic()
    state = state.expanduser().absolute()
    if state.resolve(strict=True) != state:
        raise ValueError("Dossier Explorer avec symlink ou composant relatif")
    info = state.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Dossier Explorer non privé")
    if any((p / ".git").exists() for p in (state, *state.parents)):
        raise ValueError("Dossier Explorer dans un dépôt Git")
    lock = state / ".lock"
    _regular(lock, private=False)
    fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as lease:
        if not stat.S_ISREG(os.fstat(lease.fileno()).st_mode):
            raise ValueError("Verrou invalide")
        try:
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("Arrêter Explorer avant la reclassification") from error
        result = _locked_reclassify(state, dry_run)
    result["elapsed_seconds"] = round(time.monotonic() - start, 3)
    return result


def _locked_reclassify(state: Path, dry_run: bool) -> dict[str, object]:
    index = state / "index.sqlite3"
    config = state / "roots.json"
    _regular(index)
    _regular(config)
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(str(index) + suffix):
            raise ValueError("Journal SQLite présent : ne pas modifier l'index")
    roots = json.loads(config.read_text(encoding="utf-8"))
    if not isinstance(roots, dict) or "mail" not in roots:
        raise ValueError("Archive Gmail non configurée")
    for binding in roots.values():
        if not isinstance(binding, list) or not binding or not isinstance(binding[0], str):
            raise ValueError("Configuration des archives invalide")
        root = Path(binding[0])
        if not root.is_absolute() or state.is_relative_to(root) or root.is_relative_to(state):
            raise ValueError("Index non indépendant des archives")
    temp: Path | None = None
    try:
        with contextlib.closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as src:
            src.execute("PRAGMA query_only=ON")
            row = src.execute("SELECT value FROM info WHERE key='roots'").fetchone()
            if row is None or json.loads(row[0]) != roots:
                raise ValueError("Index et configuration désynchronisés")
            # Classifications are derived exclusively from the indexed extension and MIME.
            groups = src.execute(
                "SELECT family,extension,mime,count(*) FROM mail_attachment "
                "GROUP BY family,extension,mime"
            ).fetchall()
            before: Counter[str] = Counter()
            after: Counter[str] = Counter()
            updates: list[tuple[str, str, str, str]] = []
            changed = 0
            for family, ext, mime, count in groups:
                target = family_from_metadata(ext, mime)
                before[family] += count
                after[target] += count
                if target != family:
                    updates.append((target, family, ext, mime))
                    changed += count
            result: dict[str, object] = {
                "status": "dry_run" if dry_run else "unchanged",
                "indexed_attachments": sum(before.values()),
                "changed": changed,
                "before": dict(sorted(before.items())),
                "after": dict(sorted(after.items())),
                "eml_reads": 0,
            }
            if dry_run or not updates:
                return result
            fd, name = tempfile.mkstemp(prefix="reclassify-", suffix=".partial", dir=state)
            os.close(fd)
            temp = Path(name)
            with contextlib.closing(sqlite3.connect(temp)) as dst:
                src.backup(dst)
                if dst.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise ValueError("Mode journal SQLite inattendu")
                with dst:
                    cursor = dst.executemany(
                        "UPDATE mail_attachment SET family=? "
                        "WHERE family=? AND extension=? AND mime=?",
                        updates,
                    )
                    if cursor.rowcount != changed:
                        raise ValueError("Nombre de lignes reclassées incohérent")
                actual = dict(
                    dst.execute("SELECT family,count(*) FROM mail_attachment GROUP BY family")
                )
                if actual != dict(after):
                    raise ValueError("Comptage final incohérent")
                if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise ValueError("Contrôle SQLite de l'index candidat échoué")
        assert temp is not None
        with temp.open("rb") as f:
            os.fsync(f.fileno())
        os.replace(temp, index)
        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        result["status"] = "published"
        return result
    finally:
        if temp is not None:
            for suffix in ("", "-journal", "-wal", "-shm"):
                Path(str(temp) + suffix).unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/share/gpb/explorer")
    parser.add_argument("--dry-run", action="store_true", help="Calculer sans publier")
    args = parser.parse_args()
    try:
        result = reclassify(args.state_dir, dry_run=args.dry_run)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"Reclassification impossible : {error}\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
