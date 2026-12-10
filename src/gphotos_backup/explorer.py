"""Local, offline GPB archive explorer. Never changes source archives."""

from __future__ import annotations

import argparse
import contextlib
import email.policy
import fcntl
import hashlib
import html
import json
import mimetypes
import os
import re
import secrets
import shlex
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from email.message import EmailMessage, MIMEPart
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import IO, Any

from . import explorer_attachments as attachment_tools
from .explorer_render import RICH_TAGS, render_preference, safe_attributes
from .explorer_storage import (
    address_filter,
    register_storage_functions,
    storage_filter,
)
from .explorer_ux import ContactCache, MailSelection

PAGE = 50
RAW_LIMIT = 32 * 1024**2
INDEX_TEXT_LIMIT = 2 * 1024**2
SIDECAR_LIMIT = 8 * 1024**2
EXPORT_LIMIT = 512 * 1024**2
SCHEMA = """
CREATE TABLE info(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE mail(id TEXT PRIMARY KEY, message_id TEXT NOT NULL, sha TEXT NOT NULL,
 path TEXT NOT NULL, size INTEGER NOT NULL, date TEXT NOT NULL, sender TEXT NOT NULL,
 recipient TEXT NOT NULL, subject TEXT NOT NULL, thread TEXT NOT NULL,
 labels TEXT NOT NULL, attachments INTEGER NOT NULL, warning TEXT NOT NULL,
 latest INTEGER NOT NULL, observed TEXT NOT NULL);
CREATE INDEX mail_message ON mail(message_id,latest);
CREATE INDEX mail_thread ON mail(thread);
CREATE INDEX mail_date ON mail(date);
CREATE TABLE mail_label(id TEXT NOT NULL,label TEXT NOT NULL,PRIMARY KEY(id,label));
CREATE INDEX mail_label_name ON mail_label(label,id);
CREATE VIRTUAL TABLE mail_fts USING fts5(subject,sender,recipient,body,filenames,content='',
 tokenize='unicode61 remove_diacritics 2');
CREATE TABLE photo(id TEXT PRIMARY KEY,path TEXT NOT NULL,sha TEXT NOT NULL,size INTEGER NOT NULL,
 date TEXT NOT NULL,name TEXT NOT NULL,mime TEXT NOT NULL,description TEXT NOT NULL,
 sidecar TEXT NOT NULL,width INTEGER,height INTEGER,duration REAL, warning TEXT NOT NULL,
 fingerprint TEXT NOT NULL);
CREATE INDEX photo_date ON photo(date);
CREATE VIRTUAL TABLE photo_fts USING fts5(name,description,metadata,content='',
 tokenize='unicode61 remove_diacritics 2');
CREATE TABLE operation(id TEXT,command TEXT,started TEXT,finished TEXT,result TEXT);
"""
SCHEMA += attachment_tools.SCHEMA

ORG = """
CREATE TABLE IF NOT EXISTS tags(kind TEXT,id TEXT,tag TEXT,PRIMARY KEY(kind,id,tag));
CREATE TABLE IF NOT EXISTS flags(kind TEXT,id TEXT,favorite INTEGER DEFAULT 0,
 unread INTEGER DEFAULT 0,PRIMARY KEY(kind,id));
"""
LABELS = {
    "INBOX": "Réception",
    "SENT": "Envoyés",
    "STARRED": "Favoris Gmail",
    "UNREAD": "Non lus (Gmail)",
    "SPAM": "Spam",
    "TRASH": "Corbeille",
    "CATEGORY_PERSONAL": "Principal",
    "CATEGORY_PROMOTIONS": "Promotions",
    "CATEGORY_SOCIAL": "Réseaux sociaux",
    "CATEGORY_UPDATES": "Notifications",
    "CATEGORY_FORUMS": "Forums",
}
INLINE_MEDIA = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/avif",
    "video/mp4",
    "video/webm",
    "audio/mpeg",
    "audio/ogg",
    "audio/wav",
}


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def date_iso(value: object) -> str:
    try:
        if isinstance(value, str) and value.isdecimal():
            return datetime.fromtimestamp(int(value) / 1000, UTC).isoformat()
        if isinstance(value, str) and value:
            d = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return d.astimezone(UTC).isoformat() if d.tzinfo else d.isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return ""


def check_state_location(state: Path, roots: list[Path]) -> None:
    state = state.absolute()
    if any(
        state.is_relative_to(root.absolute()) or root.absolute().is_relative_to(state)
        for root in roots
    ):
        raise ValueError("L'index doit être indépendant des archives")
    if any((p / ".git").exists() for p in (state, *state.parents)):
        raise ValueError("Les données privées Explorer ne doivent pas être dans un dépôt Git")
    # Reject symlink ancestors before mkdir; same-UID races are out of scope.
    if state.resolve() != state:
        raise ValueError("Dossier Explorer avec symlink ou composant relatif")


def private_directory(path: Path) -> Path:
    path = path.absolute()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.resolve(strict=True) != path:
        raise ValueError("Chemin privé avec symlink ou composant relatif")
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Le dossier Explorer doit appartenir à l'utilisateur et être privé (0700)")
    return path


@contextlib.contextmanager
def open_under(root: Path, relative: str) -> Iterator[IO[bytes]]:
    parts = PurePosixPath(relative).parts
    if not parts or PurePosixPath(relative).is_absolute() or ".." in parts or "\\" in relative:
        raise ValueError("Chemin hors archive")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError("Fichier non régulier")
            yield source
    finally:
        os.close(fd)


def fingerprint(source: IO[bytes]) -> str:
    s = os.fstat(source.fileno())
    return f"{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}:{s.st_ctime_ns}"


def read_bounded(source: IO[bytes], limit: int) -> bytes:
    data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Limite de lecture dépassée")
    return data


@contextlib.contextmanager
def readonly(path: Path) -> Iterator[sqlite3.Connection]:
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        yield db


@contextlib.contextmanager
def snapshot(root: Path, kind: str) -> Iterator[sqlite3.Connection]:
    # Gmail objects are immutable; release its lock after the snapshot. Photos
    # retains the import/reconcile lease while recording file fingerprints.
    lock = ".gpb-gmail/.lock" if kind == "mail" else ".gphotos-backup/import.lock"
    catalog = ".gpb-gmail/catalog.sqlite3" if kind == "mail" else ".gphotos-backup/state.sqlite3"
    with contextlib.closing(sqlite3.connect(":memory:")) as copy, contextlib.ExitStack() as stack:
        try:
            handle = stack.enter_context(open_under(root, lock))
        except FileNotFoundError:
            if kind == "mail":
                raise
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        stack.enter_context(open_under(root, catalog))
        if kind == "mail":
            for suffix in ("-journal", "-wal", "-shm"):
                if os.path.lexists(root / (catalog + suffix)):
                    raise ValueError("Catalogue Gmail occupé ou récupération requise")
        # Photos WAL is read using SQLite, never immutable=1 or a raw DB copy.
        db = stack.enter_context(readonly(root / catalog))
        if kind == "mail" and (
            db.execute("PRAGMA application_id").fetchone()[0] != 0x47504D41
            or db.execute("PRAGMA user_version").fetchone()[0] != 1
        ):
            raise ValueError("Version de catalogue Gmail non prise en charge")
        deadline = time.monotonic() + 10

        def progress(_status: int, _remaining: int, _total: int) -> None:
            if time.monotonic() > deadline:
                raise TimeoutError("Snapshot catalogue trop long")

        db.backup(copy, pages=128, progress=progress, sleep=0.05)
        if kind == "mail":
            stack.close()
        copy.row_factory = sqlite3.Row
        yield copy


class SafeHTML(HTMLParser):
    """Allow only inert formatting; optional constrained presentation attributes."""

    TAGS = frozenset(
        (
            "p",
            "div",
            "br",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "b",
            "strong",
            "i",
            "em",
            "u",
            "s",
            "pre",
            "code",
            "blockquote",
            "ul",
            "ol",
            "li",
            "table",
            "tr",
            "td",
            "th",
            "hr",
        )
    )
    SKIP = frozenset(
        (
            "script",
            "style",
            "iframe",
            "object",
            "svg",
            "math",
            "head",
            "template",
            "noscript",
        )
    )
    VOID = frozenset(("br", "hr"))

    def __init__(self, *, rich: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.rich = rich
        self.out: list[str] = []
        self.plain: list[str] = []
        self.hidden: list[str] = []
        self.stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag in self.TAGS or (self.rich and tag in RICH_TAGS):
            attributes = safe_attributes(tag, attrs) if self.rich else ""
            self.out.append(f"<{tag}{attributes}>")
            if tag not in self.VOID:
                self.stack.append(tag)
            if tag in {"p", "div", "br", "li", "tr", "hr"}:
                self.plain.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if self.hidden[-1] == tag:
                self.hidden.pop()
            return
        if tag in self.stack:
            while self.stack:
                current = self.stack.pop()
                self.out.append(f"</{current}>")
                if current == tag:
                    break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.out.append(esc(data))
            self.plain.append(data)

    def finish(self) -> tuple[str, str]:
        self.close()
        return "".join(self.plain), "".join(self.out + [f"</{x}>" for x in reversed(self.stack)])


def mime_parts(
    raw: bytes,
    *,
    details: list[tuple[str, str, str, str, int, str]] | None = None,
    accept_html_render: bool | None = None,
    plain_view: list[str] | None = None,
) -> tuple[EmailMessage, str, str, list[tuple[str, bytes]], str]:
    msg = BytesParser(policy=email.policy.default).parsebytes(raw)
    if not isinstance(msg, EmailMessage):
        raise ValueError("MIME non pris en charge")
    texts: list[str] = []
    formatted: list[str] = []
    plain_parts: list[str] = []
    has_html = False
    attachments: list[tuple[str, bytes]] = []
    warnings: list[str] = []

    def walk(part: MIMEPart) -> Iterator[MIMEPart]:
        yield part
        if (
            part.is_multipart()
            and part.get_content_disposition() != "attachment"
            and not part.get_filename()
        ):
            for child in part.iter_parts():
                if isinstance(child, MIMEPart):
                    yield from walk(child)

    for i, part in enumerate(walk(msg)):
        if i >= 4096:
            warnings.append("Nombre de parties MIME plafonné ; original EML disponible")
            break
        if part.is_multipart():
            if part.get_content_disposition() == "attachment" or part.get_filename():
                warnings.append("Pièce jointe MIME imbriquée : original EML disponible")
            continue
        try:
            filename = part.get_filename()
            kind = part.get_content_type()
            if (
                filename
                or part.get_content_disposition() == "attachment"
                or kind not in {"text/plain", "text/html"}
            ):
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    attachments.append((str(filename or f"partie-{i}"), payload))
                    if details is not None:
                        details.append(attachment_tools.metadata(attachments[-1][0], kind, payload))
                continue
            value = part.get_content()
            if not isinstance(value, str):
                continue
            if kind == "text/html":
                parser = SafeHTML(rich=accept_html_render is True)
                parser.feed(value)
                text, safe = parser.finish()
                texts.append(text)
                if not has_html:
                    formatted.clear()
                    has_html = True
                if accept_html_render is True:
                    safe = f'<div class="mail-rich">{safe}</div>'
                formatted.append(safe)
            else:
                texts.append(value)
                plain_parts.append(value)
                if not has_html:
                    formatted.append(f'<pre class="mailtext">{esc(value)}</pre>')
        except (ValueError, LookupError, TypeError, UnicodeError, RecursionError):
            warnings.append("Partie MIME illisible")
    if msg.defects:
        warnings.append("MIME atypique")
    rendered = "\n".join(formatted)
    if accept_html_render is False or plain_view is not None:
        plain = "\n".join(plain_parts or texts)[:INDEX_TEXT_LIMIT]
        plain_markup = f'<pre class="mailtext">{esc(plain)}</pre>'
        if plain_view is not None:
            plain_view.append(plain_markup)
        if accept_html_render is False:
            rendered = plain_markup
    if len(rendered) > 4 * INDEX_TEXT_LIMIT:
        rendered = '<pre class="mailtext">' + esc("\n".join(texts)[:INDEX_TEXT_LIMIT]) + "</pre>"
        warnings.append("Aperçu tronqué ; original EML disponible")
    return msg, "\n".join(texts), rendered, attachments, "; ".join(warnings)


def mail_bytes(root: Path, path: str, sha: str, size: int) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or path != f"objects/sha256/{sha[:2]}/{sha}.eml":
        raise ValueError("Référence EML invalide")
    with open_under(root, path) as source:
        data = read_bounded(source, RAW_LIMIT)
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("Intégrité EML non confirmée")
    return data


def text_header(msg: EmailMessage, name: str) -> str:
    try:
        return str(msg.get(name, ""))
    except (ValueError, TypeError, UnicodeError):
        return ""


def object_id(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


MAIL_INDEX_CONTRACT = "1"
MISSING_LABELS_WARNING = "; Libellés non observés"


def mail_catalog_rows(source: sqlite3.Connection) -> Iterator[sqlite3.Row]:
    """Use the same observation ranking for full and incremental indexing."""
    rows = source.execute("""
        SELECT v.message_id,v.sha256,b.size,o.metadata,o.list_metadata,o.observed,
          ROW_NUMBER() OVER(PARTITION BY v.message_id,v.sha256
                            ORDER BY o.run_id DESC) AS version_rank,
          ROW_NUMBER() OVER(PARTITION BY v.message_id
                            ORDER BY o.run_id DESC) AS latest_rank
        FROM versions v JOIN objects b ON b.sha256=v.sha256
        JOIN observations o ON o.message_id=v.message_id AND o.sha256=v.sha256
        ORDER BY v.message_id,o.run_id DESC
    """)
    for row in rows:
        if row["version_rank"] == 1:
            yield row


def mail_catalog_fields(row: sqlite3.Row) -> tuple[str, str, list[str], str, int, str]:
    metadata = json.loads(row["metadata"])
    listing = json.loads(row["list_metadata"])
    labels = metadata.get("labelIds") or []
    return (
        date_iso(metadata.get("internalDate")),
        str(metadata.get("threadId") or listing.get("threadId") or ""),
        [str(x) for x in labels if isinstance(x, str)],
        "" if "labelIds" in metadata else MISSING_LABELS_WARNING,
        int(row["latest_rank"] == 1),
        str(row["observed"]),
    )


def index_mail_row(root: Path, target: sqlite3.Connection, row: sqlite3.Row) -> str:
    sha = str(row["sha256"])
    path = f"objects/sha256/{sha[:2]}/{sha}.eml"
    mid = str(row["message_id"])
    key = object_id(mid, sha)
    date, thread, labels, label_warning, latest, observed = mail_catalog_fields(row)
    subject = sender = recipient = text = filenames = warning = ""
    attachments = 0
    details: list[tuple[str, str, str, str, int, str]] = []
    try:
        msg, text, _, parts, warning = mime_parts(
            mail_bytes(root, path, sha, row["size"]), details=details
        )
        subject, sender, recipient = (text_header(msg, name) for name in ("Subject", "From", "To"))
        recipient = ", ".join(
            filter(None, (recipient, text_header(msg, "Cc"), text_header(msg, "Bcc")))
        )
        attachments = len(parts)
        filenames = "\n".join(p[0] for p in parts)
        if len(text) > INDEX_TEXT_LIMIT:
            text = text[:INDEX_TEXT_LIMIT]
            warning += "; Texte indexé partiellement"
    except (OSError, ValueError, UnicodeError, RecursionError) as error:
        details.clear()
        attachments = 0
        warning = f"EML non indexé ({type(error).__name__})"
    warning += label_warning
    cursor = target.execute(
        "INSERT INTO mail VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            key,
            mid,
            sha,
            path,
            row["size"],
            date,
            sender,
            recipient,
            subject,
            thread,
            json.dumps(labels),
            attachments,
            warning,
            latest,
            observed,
        ),
    )
    target.executemany(
        "INSERT OR IGNORE INTO mail_label VALUES(?,?)", ((key, label) for label in labels)
    )
    target.execute(
        "INSERT INTO mail_fts(rowid,subject,sender,recipient,body,filenames) VALUES(?,?,?,?,?,?)",
        (cursor.lastrowid, subject, sender, recipient, text, filenames),
    )
    target.executemany(
        "INSERT INTO mail_attachment VALUES(?,?,?,?,?,?,?,?)",
        ((key, i, *record) for i, record in enumerate(details)),
    )
    return warning


def index_mail(root: Path, target: sqlite3.Connection) -> None:
    with snapshot(root, "mail") as source:
        account = source.execute("SELECT address FROM account WHERE singleton=1").fetchone()
        target.execute(
            "INSERT INTO info VALUES('mail_account',?)", (account[0] if account else "",)
        )
        target.execute("INSERT INTO info VALUES('mail_index_contract',?)", (MAIL_INDEX_CONTRACT,))
        total = source.execute("SELECT count(*) FROM versions").fetchone()[0]
        started = time.monotonic()
        for indexed, row in enumerate(mail_catalog_rows(source), 1):
            index_mail_row(root, target, row)
            if indexed % 500 == 0 or indexed == total:
                elapsed = max(0.001, time.monotonic() - started)
                print(f"Gmail : {indexed}/{total} versions · {indexed / elapsed:.1f}/s", flush=True)


def index_photos(root: Path, target: sqlite3.Connection) -> None:
    with snapshot(root, "photo") as source:
        excluded = source.execute("SELECT count(*) FROM media WHERE source='picker'").fetchone()[0]
        target.execute("INSERT INTO info VALUES('picker_excluded',?)", (str(excluded),))
        total = source.execute(
            "SELECT count(*) FROM media WHERE source='takeout' AND download_status='complete'"
        ).fetchone()[0]
        for count, row in enumerate(
            source.execute(
                "SELECT * FROM media WHERE source='takeout' AND download_status='complete'"
            ),
            1,
        ):
            warning = ""
            metadata: dict[str, Any] = {}
            sidecar = str(row["sidecar_path"] or "")
            if sidecar:
                try:
                    if not sidecar.startswith("metadata/"):
                        raise ValueError("Sidecar hors métadonnées")
                    with open_under(root, sidecar) as f:
                        parsed = json.loads(read_bounded(f, SIDECAR_LIMIT))
                    if isinstance(parsed, dict):
                        metadata = parsed
                except (OSError, ValueError, UnicodeError, RecursionError):
                    warning = "Métadonnées indisponibles"
            fp = ""
            try:
                if not str(row["local_path"]).startswith("media/"):
                    raise ValueError("Chemin média invalide")
                with open_under(root, row["local_path"]) as f:
                    if os.fstat(f.fileno()).st_size != row["size"]:
                        raise ValueError("Taille différente")
                    fp = fingerprint(f)
            except (OSError, ValueError):
                warning += "; Original indisponible"
            name = str(row["original_name"])
            description = str(metadata.get("description") or "")[:INDEX_TEXT_LIMIT]
            mime = str(
                row["mime_type"] or mimetypes.guess_type(name)[0] or "application/octet-stream"
            )
            cursor = target.execute(
                "INSERT INTO photo VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    row["id"],
                    row["local_path"],
                    row["sha256"],
                    row["size"],
                    date_iso(row["capture_time"]),
                    name,
                    mime,
                    description,
                    sidecar,
                    row["width"],
                    row["height"],
                    row["duration_seconds"],
                    warning,
                    fp,
                ),
            )
            searchable = " ".join(
                str(metadata.get(k, "")) for k in ("title", "geoData", "geoDataExif")
            )[:INDEX_TEXT_LIMIT]
            target.execute(
                "INSERT INTO photo_fts(rowid,name,description,metadata) VALUES(?,?,?,?)",
                (cursor.lastrowid, name, description, searchable),
            )
            if count % 500 == 0 or count == total:
                print(f"Photos : {count}/{total} médias", flush=True)
        for row in source.execute(
            "SELECT id,command,started_at,finished_at,result FROM runs ORDER BY started_at DESC"
        ):
            target.execute("INSERT INTO operation VALUES(?,?,?,?,?)", tuple(row))


def size_filter(value: str) -> int:
    match = re.fullmatch(r"(\d{1,12})([kKmMgG]?)", value)
    if not match:
        raise ValueError("Taille attendue : 1000, 5M, 2G (unités décimales)")
    return int(match[1]) * {"": 1, "k": 1000, "m": 1000000, "g": 1000000000}[match[2].lower()]


def fts_term(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def search_sql(
    kind: str, query: str, label: str, tag: str, favorite: bool, sort: str
) -> tuple[str, list[Any]]:
    if kind not in {"mail", "photo"} or len(query) > 1024:
        raise ValueError("Recherche invalide")
    terms: list[str] = []
    args: list[Any] = []
    clauses = ["t.latest=1"] if kind == "mail" else ["1=1"]
    attachment_clauses: list[str] = []
    attachment_args: list[str] = []
    for word in shlex.split(query):
        if ":" not in word:
            if word:
                terms.append(fts_term(word))
            continue
        field, value = word.split(":", 1)
        if not value:
            raise ValueError("Filtre vide")
        if kind == "mail" and (
            field in {"sender", "with"} or (field in {"from", "to"} and "@" in value)
        ):
            clause, argument = address_filter(field, value)
            clauses.append(clause)
            args.append(argument)
        elif field in {"from", "to", "subject"} and kind == "mail":
            terms.append(
                {"from": "sender", "to": "recipient", "subject": "subject"}[field]
                + ":"
                + fts_term(value)
            )
        elif kind == "mail" and field in {"attachment", "filename"}:
            if field == "attachment":
                if value not in attachment_tools.FAMILIES:
                    raise ValueError("Famille de pièce jointe inconnue")
                attachment_clauses.append("a.family=?")
                attachment_args.append(value)
            else:
                ext = value.lower().lstrip(".")
                if not re.fullmatch(r"[a-z0-9]{1,16}", ext):
                    raise ValueError("Extension invalide")
                attachment_clauses.append("a.extension=?")
                attachment_args.append(ext)
        elif field in {"before", "after"}:
            parsed = datetime.strptime(value, "%Y-%m-%d").date().isoformat()
            clauses.append("t.date != '' AND t.date " + ("< ?" if field == "before" else ">= ?"))
            args.append(parsed)
        elif field in {"larger", "smaller"}:
            clauses.append("t.size " + ("> ?" if field == "larger" else "< ?"))
            args.append(size_filter(value))
        elif field == "has" and value == "attachment" and kind == "mail":
            clauses.append("t.attachments>0")
        elif field in {"label", "category"} and kind == "mail":
            category = (
                "CATEGORY_"
                + (
                    {"PRIMARY": "PERSONAL", "PRINCIPAL": "PERSONAL"}.get(
                        value.upper(), value.upper()
                    )
                )
                if field == "category"
                else value
            )
            clauses.append("EXISTS(SELECT 1 FROM mail_label l WHERE l.id=t.id AND l.label=?)")
            args.append(category)
        elif field == "version" and value == "all" and kind == "mail":
            if "t.latest=1" in clauses:
                clauses.remove("t.latest=1")
            if not clauses:
                clauses.append("1=1")
        elif field == "is" and value == "unread" and kind == "mail":
            clauses.append(
                "EXISTS(SELECT 1 FROM org.flags f WHERE f.kind='mail' AND "
                "f.id=t.message_id AND f.unread=1)"
            )
        elif field == "album" and kind == "photo":
            clauses.append(
                "EXISTS(SELECT 1 FROM org.tags g WHERE g.kind='photo' AND g.id=t.id AND g.tag=?)"
            )
            args.append(value)
        elif field in {"minwidth", "minheight", "duration"} and kind == "photo":
            column = {"minwidth": "width", "minheight": "height", "duration": "duration"}[field]
            if not re.fullmatch(r"[0-9]{1,9}", value):
                raise ValueError("Valeur entière attendue")
            clauses.append(f"t.{column}>=?")
            args.append(int(value))
        elif field == "date" and value == "unknown":
            clauses.append("t.date=''")
        elif field == "type" and kind == "photo" and value in {"image", "video", "audio"}:
            clauses.append("t.mime LIKE ?")
            args.append(value + "/%")
        elif field == "format" and kind == "photo":
            clauses.append("lower(t.name) LIKE ? ESCAPE '\\'")
            args.append(
                "%." + value.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
        elif field in {"senderkey", "storagecategory", "year", "attachmentstate"}:
            clause, argument = storage_filter(kind, field, value)
            clauses.append(clause)
            args.append(argument)
        else:
            raise ValueError(f"Filtre non reconnu : {field}")
    if attachment_clauses:
        clauses.append(
            "EXISTS(SELECT 1 FROM mail_attachment a WHERE a.mail_id=t.id AND "
            + " AND ".join(attachment_clauses)
            + ")"
        )
        args.extend(attachment_args)
    if terms:
        clauses.append(f"t.rowid IN(SELECT rowid FROM {kind}_fts WHERE {kind}_fts MATCH ?)")
        args.append(" AND ".join(terms))
    if label and kind == "mail":
        clauses.append("EXISTS(SELECT 1 FROM mail_label l WHERE l.id=t.id AND l.label=?)")
        args.append(label)
    # Organisation locale des mails par identité de message, pas par version EML.
    identity = "t.message_id" if kind == "mail" else "t.id"
    if tag:
        clauses.append(
            f"EXISTS(SELECT 1 FROM org.tags g WHERE g.kind=? AND g.id={identity} AND g.tag=?)"
        )
        args.extend([kind, tag])
    if favorite:
        clauses.append(
            f"EXISTS(SELECT 1 FROM org.flags f WHERE f.kind=? AND f.id={identity} AND f.favorite=1)"
        )
        args.append(kind)
    order = {
        "date": "t.date DESC",
        "old": "t.date ASC",
        "size": "t.size DESC",
        "name": "t.subject COLLATE NOCASE" if kind == "mail" else "t.name COLLATE NOCASE",
    }
    if kind == "mail":
        order["sender"] = "t.sender COLLATE NOCASE"
    return f"FROM {kind} t WHERE " + " AND ".join(clauses) + " ORDER BY " + order.get(
        sort, order["date"]
    ) + ",t.id", args


class Explorer:
    def __init__(self, mail: Path | None, photos: Path | None, state: Path) -> None:
        self.roots = {
            k: p.absolute() for k, p in (("mail", mail), ("photo", photos)) if p is not None
        }
        if not self.roots:
            raise ValueError("Configurer au moins une archive")
        for kind, root in self.roots.items():
            if root.resolve(strict=True) != root or not root.is_dir():
                raise ValueError("Racine invalide ou symlink")
            if kind == "mail" and (
                root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077
            ):
                raise ValueError("Racine Gmail non privée")
        state = state.absolute()
        check_state_location(state, list(self.roots.values()))
        self.state = private_directory(state)
        self.accept_html_render = render_preference(self.state)
        self.index = self.state / "index.sqlite3"
        self.org = self.state / "organisation.sqlite3"
        self.token = secrets.token_urlsafe(24)
        self.refresh_lock = threading.Lock()
        self._job_guard = threading.Lock()
        self._index_job: threading.Thread | None = None
        self._closing = False
        self.mail_selection = MailSelection()
        self.attachment_selection = MailSelection()
        self.contact_cache = ContactCache()
        self.thumb_lock = threading.Lock()
        self.status = "Index non construit"
        with contextlib.closing(sqlite3.connect(self.org)) as db:
            db.executescript(ORG)
        os.chmod(self.org, 0o600)
        self.binding = json.dumps(
            {k: [str(p), p.stat().st_dev, p.stat().st_ino] for k, p in self.roots.items()},
            sort_keys=True,
        )
        config = self.state / "roots.json"
        if config.exists():
            previous_roots = json.loads(config.read_text())
            current_roots = json.loads(self.binding)
            if any(current_roots.get(k) != v for k, v in previous_roots.items()):
                raise ValueError("Ce dossier Explorer appartient à d'autres archives")
        if not config.exists() or config.read_text() != self.binding:
            fd, name = tempfile.mkstemp(dir=self.state, prefix="roots-")
            with os.fdopen(fd, "w") as f:
                f.write(self.binding)
            os.replace(name, config)
        if self.index.exists():
            self.status = "Index disponible (dernière génération publiée)"

    @contextlib.contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with contextlib.closing(sqlite3.connect(self.index.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("ATTACH DATABASE ? AS org", (self.org.as_uri() + "?mode=ro",))
            register_storage_functions(db)
            db.execute("PRAGMA query_only=ON")
            yield db

    def rebuild(self) -> None:
        self._index_sync(full=True)

    def refresh(self) -> None:
        """Refresh under the process lease owned by the Explorer server."""
        self._index_sync(full=False)

    def _index_sync(self, *, full: bool) -> None:
        if not self.refresh_lock.acquire(blocking=False):
            return
        try:
            self._run_index_locked(full=full)
        finally:
            self.refresh_lock.release()

    def _run_index_locked(self, *, full: bool) -> None:
        if full or "mail" not in self.roots or not self.index.exists():
            self._rebuild_locked()
            return
        from .explorer_incremental import _locked_incremental

        started = time.monotonic()
        before = self.index.stat()
        self.status = "Actualisation Gmail incrémentale en cours ; ancienne génération accessible"
        try:
            report = _locked_incremental(self.state, False)
        except Exception as error:
            # A directory fsync can fail after os.replace. Do not claim rollback in that case.
            try:
                after = self.index.stat()
                intact = (before.st_dev, before.st_ino) == (after.st_dev, after.st_ino)
            except OSError:
                intact = False
            outcome = (
                "ancienne génération conservée" if intact else "état de publication à vérifier"
            )
            self.status = (
                f"Actualisation Gmail échouée ({type(error).__name__}) ; {outcome}. "
                "Arrêter Explorer et diagnostiquer avec explorer_incremental --dry-run."
            )
            raise
        state = "Index inchangé" if report["status"] == "unchanged" else "Index Gmail publié"
        photos = " ; Photos inchangées" if "photo" in self.roots else ""
        elapsed = time.monotonic() - started
        self.status = (
            f"{state} : {report['new_versions']} nouvelles versions, "
            f"{report['metadata_changed']} métadonnées actualisées, "
            f"{report['reused_versions']} versions réutilisées, "
            f"{report['eml_reads']} EML lus ; {elapsed:.3f} s{photos}"
        )
        print(self.status, flush=True)

    def start_index_job(self, *, full: bool) -> bool:
        """Reserve the existing refresh/export lock before starting a worker."""
        with self._job_guard:
            if self._closing or not self.refresh_lock.acquire(blocking=False):
                return False
            previous_status = self.status
            try:
                self.status = "Indexation demandée ; ancienne génération accessible"
                job = threading.Thread(
                    target=self._background_index_locked, args=(full,), daemon=False
                )
                self._index_job = job
                job.start()
            except BaseException:
                self._index_job = None
                self.status = previous_status
                self.refresh_lock.release()
                raise
            return True

    def _background_index_locked(self, full: bool) -> None:
        try:
            with contextlib.suppress(Exception):
                self._run_index_locked(full=full)
        finally:
            self.refresh_lock.release()

    def finish_index_jobs(self) -> None:
        """Refuse new work and join the publisher before releasing the process lease."""
        with self._job_guard:
            self._closing = True
            job = self._index_job
        if job is not None:
            job.join()

    def _rebuild_locked(self) -> None:
        temp: Path | None = None
        self.status = "Indexation en cours ; ancienne génération conservée"
        try:
            current_binding = json.dumps(
                {k: [str(p), p.stat().st_dev, p.stat().st_ino] for k, p in self.roots.items()},
                sort_keys=True,
            )
            if current_binding != self.binding:
                raise ValueError("Racine déplacée ou remplacée")
            fd, name = tempfile.mkstemp(prefix="index-", suffix=".partial", dir=self.state)
            os.close(fd)
            temp = Path(name)
            with contextlib.closing(sqlite3.connect(temp)) as db:
                db.executescript(SCHEMA)
                with db:
                    for kind, root in self.roots.items():
                        (index_mail if kind == "mail" else index_photos)(root, db)
                    db.execute("INSERT INTO info VALUES('indexed_at',?)", (utcnow(),))
                    db.execute("INSERT INTO info VALUES('roots',?)", (self.binding,))
                if self.index.exists() and "mail" in self.roots:
                    with self.connection() as old:
                        previous = old.execute(
                            "SELECT value FROM info WHERE key='mail_account'"
                        ).fetchone()
                    current = db.execute(
                        "SELECT value FROM info WHERE key='mail_account'"
                    ).fetchone()
                    if previous and previous[0] and current and previous[0] != current[0]:
                        raise ValueError("Compte Gmail différent")
            os.replace(temp, self.index)
            self.status = "Index publié : " + utcnow()
        except Exception as error:
            self.status = (
                f"Indexation échouée ({type(error).__name__}) ; ancienne génération conservée"
            )
            raise
        finally:
            if temp:
                temp.unlink(missing_ok=True)

    def background_rebuild(self) -> None:
        # Status is deliberately free of filenames and personal data.
        with contextlib.suppress(Exception):
            self.rebuild()

    def row(self, kind: str, key: str) -> sqlite3.Row:
        if kind not in self.roots or kind not in {"mail", "photo"}:
            raise ValueError("Archive non configurée")
        with self.connection() as db:
            row = db.execute(f"SELECT * FROM {kind} WHERE id=?", (key,)).fetchone()
        if not isinstance(row, sqlite3.Row):
            raise ValueError("Élément introuvable")
        return row

    @contextlib.contextmanager
    def media(self, row: sqlite3.Row) -> Iterator[IO[bytes]]:
        if not row["path"].startswith("media/") or not row["fingerprint"]:
            raise ValueError("Original indisponible")
        with open_under(self.roots["photo"], row["path"]) as source:
            if fingerprint(source) != row["fingerprint"]:
                raise ValueError("Original modifié ou déplacé : actualiser l'index")
            yield source

    def set_tag(self, kind: str, key: str, tag: str, action: str) -> None:
        row = self.row(kind, key)
        identity = row["message_id"] if kind == "mail" else row["id"]
        with contextlib.closing(sqlite3.connect(self.org)) as db, db:
            if action == "favorite":
                db.execute(
                    (
                        "INSERT INTO flags(kind,id,favorite) VALUES(?,?,1) ON "
                        "CONFLICT(kind,id) DO UPDATE SET favorite=1-favorite"
                    ),
                    (kind, identity),
                )
            elif action == "unread" and kind == "mail":
                db.execute(
                    (
                        "INSERT INTO flags(kind,id,unread) VALUES(?,?,1) ON "
                        "CONFLICT(kind,id) DO UPDATE SET unread=1-unread"
                    ),
                    (kind, identity),
                )
            elif action in {"add", "remove"} and 0 < len(tag.strip()) <= 80:
                if action == "add":
                    db.execute(
                        "INSERT OR IGNORE INTO tags VALUES(?,?,?)", (kind, identity, tag.strip())
                    )
                else:
                    db.execute(
                        "DELETE FROM tags WHERE kind=? AND id=? AND tag=?",
                        (kind, identity, tag.strip()),
                    )
            else:
                raise ValueError("Action locale invalide")

    def thumbnail(self, row: sqlite3.Row) -> bytes:
        formats = {
            "image/jpeg": "mjpeg",
            "image/png": "png_pipe",
            "image/webp": "webp_pipe",
            "image/gif": "gif",
            "video/mp4": "mov",
            "video/webm": "matroska",
        }
        fmt = formats.get(row["mime"])
        if fmt is None:
            raise ValueError("Aperçu non pris en charge")
        cache = private_directory(self.state / "thumbnails")
        key = object_id(row["sha"], row["fingerprint"], "v1-320") + ".jpg"
        with self.thumb_lock, self.media(row) as source:
            target = cache / key
            if target.is_file():
                return target.read_bytes()
            result = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-max_alloc",
                    "67108864",
                    "-threads",
                    "1",
                    "-filter_threads",
                    "1",
                    "-protocol_whitelist",
                    "pipe",
                    "-f",
                    fmt,
                    "-i",
                    "pipe:0",
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale=320:240:force_original_aspect_ratio=decrease",
                    "-f",
                    "image2pipe",
                    "-c:v",
                    "mjpeg",
                    "pipe:1",
                ],
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=12,
                check=True,
            )
            if not result.stdout.startswith(b"\xff\xd8") or len(result.stdout) > 1024**2:
                raise ValueError("Aperçu invalide")
            entries = sorted(cache.glob("*.jpg"), key=lambda p: p.stat().st_mtime_ns)
            total = sum(p.stat().st_size for p in entries)
            count = len(entries)
            for entry in entries:
                if total + len(result.stdout) <= 128 * 1024**2 and count < 4000:
                    break
                total -= entry.stat().st_size
                count -= 1
                entry.unlink()
            fd, temporary = tempfile.mkstemp(dir=cache)
            with os.fdopen(fd, "wb") as out:
                out.write(result.stdout)
            os.replace(temporary, target)
            return result.stdout


def serve(
    mail: Path | None,
    photos: Path | None,
    state: Path,
    port: int,
    refresh: bool = False,
    *,
    rebuild: bool = False,
) -> None:
    from .explorer_web import ExplorerServer

    if refresh and rebuild:
        raise ValueError("Choisir --refresh ou --rebuild, pas les deux")

    # Hold a single-process lease over the derived state (not source archives).
    check_state_location(state, [root for root in (mail, photos) if root is not None])
    state = private_directory(state)
    with (state / ".lock").open("a+b") as lease:
        try:
            fcntl.flock(lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(
                "Une instance GPB Explorer utilise déjà ce dossier. Arrêtez-la."
            ) from error
        app = Explorer(mail, photos, state)
        if not app.index.exists():
            app.rebuild()
        else:
            with app.connection() as db:
                previous = db.execute("SELECT value FROM info WHERE key='roots'").fetchone()
            if rebuild:
                app.rebuild()
            elif not previous or previous[0] != app.binding:
                if refresh:
                    raise ValueError("Racines modifiées : utiliser --rebuild explicitement")
                # Preserve the existing initialization behavior when adding a root.
                print("Racines modifiées : construction initiale du nouvel index", flush=True)
                app.rebuild()
            elif refresh:
                app.refresh()
        with ExplorerServer(app, port) as server:
            print(f"GPB Explorer : http://127.0.0.1:{server.server_port}/{app.token}/", flush=True)
            print("Ctrl+C pour quitter. Aucun accès Google.", flush=True)
            try:
                with contextlib.suppress(KeyboardInterrupt):
                    server.serve_forever()
            finally:
                # The process lease must outlive the background index publisher.
                app.finish_index_jobs()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gmail-archive", type=Path)
    parser.add_argument("--photos-library", type=Path)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local/share/gpb/explorer")
    parser.add_argument("--port", type=int, default=8782)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--refresh", action="store_true", help="Actualisation Gmail incrémentale")
    modes.add_argument("--rebuild", action="store_true", help="Reconstruction complète")
    args = parser.parse_args()
    serve(
        args.gmail_archive,
        args.photos_library,
        args.state_dir,
        args.port,
        args.refresh,
        rebuild=args.rebuild,
    )


if __name__ == "__main__":
    main()
