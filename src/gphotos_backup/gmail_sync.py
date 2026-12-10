"""Sequential acquisition and durable, bounded reservations for restartable scans."""

from __future__ import annotations

import errno
import hashlib
import json
from pathlib import Path
from typing import Any

from . import gmail_api as api
from . import gmail_archive as storage
from . import gmail_auth as auth


def category(error: BaseException) -> str:
    if isinstance(error, auth.AuthError):
        return error.category
    if isinstance(error, KeyboardInterrupt):
        return "cancelled"
    if isinstance(error, OSError):
        return "disk_full" if error.errno == errno.ENOSPC else "filesystem"
    return str(auth.safe_error(error)["error"])


def synchronize(
    path: Path,
    *,
    limit: int | None,
    progress: storage.Progress = lambda *_: None,
) -> dict[str, Any]:
    if limit is not None and (type(limit) is not int or limit <= 0):
        raise auth.AuthError("invalid_limit")
    with storage.Archive(path, write=True) as archive:
        db = archive.connection
        previous = (
            db.execute(
                "SELECT id,limit_n,attempt FROM runs "
                "WHERE state IN ('running','interrupted','incomplete') "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not archive.recovery_needed
            else None
        )
        if previous and previous[1] != limit:
            raise auth.AuthError("resume_mode_mismatch")
        # Check required local directories before any network.
        with storage.directory(archive.meta, "tmp"), storage.directory(archive.fd, "objects"):
            pass
        with (
            auth.Store() as store,
            store.lock(),
            auth._quiet(),
            auth.http_client(
                timeout=auth.HTTP_TIMEOUT,
                follow_redirects=False,
                trust_env=False,
            ) as client,
        ):
            progress(0, limit, "Profil du compte")
            gmail = api.Gmail(auth.AccessToken(store, bounded=True), client)
            address = gmail.profile()
            account = db.execute("SELECT address FROM account WHERE singleton=1").fetchone()
            if account and account[0] != address:
                raise auth.AuthError("account_mismatch")
            archive.enable_write()
            db = archive.connection
            # A rolled-back transaction may have changed the apparent run state.
            previous = db.execute(
                "SELECT id,limit_n,attempt FROM runs "
                "WHERE state IN ('running','interrupted','incomplete') "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if previous and previous[1] != limit:
                raise auth.AuthError("resume_mode_mismatch")
            account = db.execute("SELECT address FROM account WHERE singleton=1").fetchone()
            if account and account[0] != address:
                raise auth.AuthError("account_mismatch")
            with db:
                if account is None:
                    db.execute("INSERT INTO account VALUES (1,?)", (address,))
                if previous:
                    run, _, attempt = previous
                    attempt += 1
                    db.execute(
                        "UPDATE runs SET state='running',finished=NULL,error=NULL,attempt=? "
                        "WHERE id=?",
                        (attempt, run),
                    )
                else:
                    attempt = 1
                    cursor = db.execute(
                        "INSERT INTO runs(limit_n,state,started,attempt) VALUES (?,'running',?,1)",
                        (limit, storage.now()),
                    )
                    run = cursor.lastrowid
                    assert run is not None
            try:
                # Previously validated acquisitions remain accessible and are rehashed before reuse.
                for digest, size in db.execute(
                    "SELECT i.sha256,o.size FROM items i JOIN objects o ON o.sha256=i.sha256 "
                    "WHERE i.run_id=? AND i.state='ok'",
                    (run,),
                ):
                    if archive.hash_object(digest) != (digest, size):
                        raise auth.AuthError("object_mismatch")
                state = _scan(archive, gmail, run, attempt, limit, progress)
                with db:
                    db.execute(
                        "UPDATE runs SET state=?,finished=? WHERE id=?", (state, storage.now(), run)
                    )
            except (Exception, KeyboardInterrupt) as error:
                state = "interrupted" if isinstance(error, KeyboardInterrupt) else "incomplete"
                with db:
                    db.execute(
                        "UPDATE runs SET state=?,finished=?,error=? WHERE id=?",
                        (state, storage.now(), category(error), run),
                    )
            result = storage.run_summary(db, run)
            progress(result["examined"], limit, "Fin du parcours")
            return result


def _scan(
    archive: storage.Archive,
    gmail: api.Gmail,
    run: int,
    attempt: int,
    limit: int | None,
    progress: storage.Progress,
) -> str:
    db = archive.connection
    token = None
    examined, validated = db.execute(
        "SELECT count(*),coalesce(sum(state='ok'),0) FROM items WHERE run_id=?",
        (run,),
    ).fetchone()
    while True:
        if limit is not None and examined >= limit and examined == validated:
            return "limited"
        token_hash = hashlib.sha256((token or "").encode()).hexdigest()
        with db:
            if db.execute(
                "SELECT 1 FROM pages WHERE run_id=? AND attempt=? AND token_hash=?",
                (run, attempt, token_hash),
            ).fetchone():
                raise auth.AuthError("pagination_cycle")
            db.execute("INSERT INTO pages VALUES (?,?,?)", (run, attempt, token_hash))
        progress(examined, limit, "Pagination des messages")
        entries, following = gmail.page(token)
        for listing in entries:
            identifier = listing["id"]
            item = db.execute(
                "SELECT state,attempt FROM items WHERE run_id=? AND message_id=?", (run, identifier)
            ).fetchone()
            if item and (item[0] == "ok" or item[1] == attempt):
                continue
            if not item and limit is not None and examined >= limit:
                # Preserve slots for unfinished reservations even if the order has changed.
                continue
            with db:
                if not item:
                    db.execute(
                        "INSERT INTO items VALUES (?,?,'pending',NULL,NULL,?)",
                        (run, identifier, attempt),
                    )
                    examined += 1
                else:
                    db.execute(
                        "UPDATE items SET state='pending',error=NULL,attempt=? "
                        "WHERE run_id=? AND message_id=?",
                        (attempt, run, identifier),
                    )
            progress(examined, limit, "Acquisition élément (ordinal privé)")
            try:
                raw, observed = gmail.message(identifier)
                digest, size = archive.install(raw)
                # EML installed and rehashed before publishing any successful association.
                with db:
                    db.execute("INSERT OR IGNORE INTO objects VALUES (?,?)", (digest, size))
                    existing = db.execute(
                        "SELECT size FROM objects WHERE sha256=?", (digest,)
                    ).fetchone()
                    if existing != (size,):
                        raise auth.AuthError("object_mismatch")
                    db.execute("INSERT OR IGNORE INTO versions VALUES (?,?)", (identifier, digest))
                    db.execute(
                        "UPDATE items SET state='ok',sha256=?,error=NULL "
                        "WHERE run_id=? AND message_id=?",
                        (digest, run, identifier),
                    )
                    listing_meta = {
                        key: listing[key] for key in ("id", "threadId") if key in listing
                    }
                    db.execute(
                        "INSERT INTO observations VALUES (?,?,?,?,?,?,?)",
                        (
                            run,
                            identifier,
                            digest,
                            json.dumps(observed),
                            json.dumps(listing_meta),
                            "gmail.messages.get/RAW+list",
                            storage.now(),
                        ),
                    )
                validated += 1
                del raw
            except auth.AuthError as error:
                with db:
                    db.execute(
                        "UPDATE items SET state='error',sha256=NULL,error=? "
                        "WHERE run_id=? AND message_id=?",
                        (error.category, run, identifier),
                    )
            except OSError as error:
                with db:
                    db.execute(
                        "UPDATE items SET state='error',sha256=NULL,error=? "
                        "WHERE run_id=? AND message_id=?",
                        (category(error), run, identifier),
                    )
                raise
            if limit is not None and examined >= limit and examined == validated:
                return "limited"
        if following is None:
            if db.execute(
                "SELECT 1 FROM items WHERE run_id=? AND state='pending' LIMIT 1", (run,)
            ).fetchone():
                raise auth.AuthError("unresolved_reservations")
            unfinished = db.execute(
                "SELECT 1 FROM items WHERE run_id=? AND state!='ok' LIMIT 1", (run,)
            ).fetchone()
            return "incomplete" if unfinished else ("limited" if limit is not None else "complete")
        token = following
