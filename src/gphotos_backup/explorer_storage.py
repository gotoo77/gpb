"""Read-only storage analytics over an existing Explorer index."""

from __future__ import annotations

import hashlib
import html
import json
import re
import shlex
import sqlite3
from collections.abc import Callable
from email.utils import getaddresses
from functools import lru_cache

CATEGORIES = {
    "CATEGORY_PERSONAL": "Principal",
    "CATEGORY_PROMOTIONS": "Promotions",
    "CATEGORY_SOCIAL": "Réseaux sociaux",
    "CATEGORY_UPDATES": "Notifications",
    "CATEGORY_FORUMS": "Forums",
    "multiple": "Plusieurs catégories",
    "unknown": "Sans catégorie connue",
}
GROUPS = {
    "sender": ("Expéditeur", "sender_key(sender)", "min(sender)"),
    "year": ("Année", "substr(date,1,4)", "substr(date,1,4)"),
    "category": ("Catégorie", "mail_category(labels)", "mail_category(labels)"),
    "attachment": (
        "Pièces jointes",
        "CASE WHEN attachments>0 THEN 'yes' ELSE 'unknown' END",
        "CASE WHEN attachments>0 THEN 'yes' ELSE 'unknown' END",
    ),
}


def escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def sender_address(header: str) -> str:
    # Do not merge aliases, plus tags, different local parts or multiple mailboxes.
    if not header or len(header) > 4096 or "\n" in header or "\r" in header:
        return ""
    try:
        addresses = getaddresses([header])
    except (ValueError, IndexError, UnicodeError):
        return ""
    if len(addresses) != 1:
        return ""
    address = addresses[0][1]
    local, sep, domain = address.rpartition("@")
    if not sep or not local or not domain or any(c.isspace() for c in address):
        return ""
    return local + "@" + domain.lower()


def exact_address(value: str) -> str:
    """Normalize ordinary mailbox addresses, without merging local parts or aliases."""
    if not value or len(value) > 320 or not value.isprintable():
        return ""
    if not re.fullmatch(r"[^@\s<>,;:\x22\\()\[\]]+@[A-Za-z0-9.-]+", value):
        return ""
    local, domain = value.rsplit("@", 1)
    if local.startswith(".") or local.endswith(".") or ".." in local:
        return ""
    if any(
        not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", part)
        for part in domain.split(".")
    ):
        return ""
    return local + "@" + domain.lower()


def header_addresses(header: str) -> tuple[str, ...]:
    if len(header) > 4096 or "\n" in header or "\r" in header:
        return ()
    return _header_addresses(header)


@lru_cache(maxsize=4096)
def _header_addresses(header: str) -> tuple[str, ...]:
    try:
        parsed = getaddresses([header])
    except (ValueError, IndexError, UnicodeError):
        return ()
    return tuple(dict.fromkeys(address for _, value in parsed if (address := exact_address(value))))


def contains_address(header: str, address: str) -> int:
    return int(address in header_addresses(header))


def address_filter(field: str, value: str) -> tuple[str, str]:
    address = exact_address(value)
    if not address:
        raise ValueError("Adresse mail invalide ou non prise en charge")
    if field == "sender":
        return "sender_key(t.sender)=?", sender_key(address)
    if field == "from":
        return "contains_address(t.sender,?)=1", address
    if field == "to":
        return "contains_address(t.recipient,?)=1", address
    if field == "with":
        return "contact_address(t.sender,t.recipient,?)=1", address
    raise ValueError("Filtre de correspondant inconnu")


def contact_address(sender: str, recipient: str, address: str) -> int:
    return int(address in header_addresses(sender) or address in header_addresses(recipient))


def sender_key(header: str) -> str:
    if len(header) > 4096:
        return hashlib.sha256(("header:" + header).encode()).hexdigest()
    return _sender_key(header)


@lru_cache(maxsize=4096)
def _sender_key(header: str) -> str:
    address = sender_address(header)
    identity = "address:" + address if address else "header:" + header
    return hashlib.sha256(identity.encode()).hexdigest()


def mail_category(labels: str) -> str:
    if len(labels) > 4096:
        return "unknown"
    return _mail_category(labels)


@lru_cache(maxsize=1024)
def _mail_category(labels: str) -> str:
    try:
        values = json.loads(labels)
    except (ValueError, TypeError):
        return "unknown"
    if not isinstance(values, list):
        return "unknown"
    known = {
        value
        for value in values
        if isinstance(value, str) and value in CATEGORIES and value.startswith("CATEGORY_")
    }
    if len(known) > 1:
        return "multiple"
    return str(next(iter(known), "unknown"))


def register_storage_functions(db: sqlite3.Connection) -> None:
    db.create_function("contains_address", 2, contains_address, deterministic=True)
    db.create_function("contact_address", 3, contact_address, deterministic=True)
    db.create_function("sender_key", 1, sender_key, deterministic=True)
    db.create_function("mail_category", 1, mail_category, deterministic=True)


def storage_filter(kind: str, field: str, value: str) -> tuple[str, str]:
    if field == "year" and kind in {"mail", "photo"}:
        if value == "unknown":
            return "substr(t.date,1,4)=?", ""
        if re.fullmatch(r"[0-9]{4}", value):
            return "substr(t.date,1,4)=?", value
    if kind == "mail":
        if field == "senderkey" and re.fullmatch(r"[a-f0-9]{64}", value):
            return "sender_key(t.sender)=?", value
        if field == "storagecategory" and value in CATEGORIES:
            return "mail_category(t.labels)=?", value
        if field == "attachmentstate" and value in {"yes", "unknown"}:
            return "(CASE WHEN t.attachments>0 THEN 'yes' ELSE 'unknown' END)=?", value
    raise ValueError("Filtre de stockage invalide")


def storage_rows(db: sqlite3.Connection, group: str) -> list[sqlite3.Row]:
    # SQL expressions are selected only from the fixed map, never from user input.
    if group not in GROUPS:
        raise ValueError("Regroupement inconnu")
    _, key, sample = GROUPS[group]
    sql = (
        f"SELECT {key} AS bucket, {sample} AS sample, count(*) AS n, sum(size) AS volume "
        "FROM mail WHERE latest=1 GROUP BY bucket ORDER BY volume DESC,bucket"
    )
    return db.execute(sql).fetchall()


def bucket_label(group: str, key: str, sample: str) -> str:
    if group == "sender":
        return sender_address(sample) or sample[:200] or "Expéditeur inconnu"
    if group == "category":
        return CATEGORIES[key]
    if group == "attachment":
        return "Pièces jointes détectées" if key == "yes" else "Aucune détectée / inconnue"
    return key or "Date inconnue"


def bucket_query(group: str, key: str, sample: str = "") -> str:
    if group == "sender":
        address = sender_address(sample)
        if address and exact_address(address) == address and sender_key(address) == key:
            return "sender:" + shlex.quote(address)
    field = {
        "sender": "senderkey",
        "year": "year",
        "category": "storagecategory",
        "attachment": "attachmentstate",
    }[group]
    return field + ":" + shlex.quote(key or "unknown")


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if value < 1000 or unit == "To":
            return f"{value:.1f} {unit}"
        value /= 1000
    return str(size)


def storage_page(
    db: sqlite3.Connection, roots: set[str], url: Callable[..., str], group: str
) -> str:
    if group not in GROUPS:
        raise ValueError("Regroupement inconnu")
    body = (
        '<p class="warning">Volumes des originaux indexés, pas le quota Google. '
        'Aucune autorisation de suppression distante.</p><div class="cards">'
    )
    for kind, label in (("mail", "Gmail"), ("photo", "Photos")):
        if kind not in roots:
            body += f'<div class="card"><h2>{label}</h2><p>Archive non configurée.</p></div>'
            continue
        count, logical = db.execute(f"SELECT count(*),coalesce(sum(size),0) FROM {kind}").fetchone()
        unique = db.execute(
            f"SELECT coalesce(sum(size),0) FROM (SELECT max(size) size FROM {kind} GROUP BY sha)"
        ).fetchone()[0]
        body += (
            f'<div class="card"><h2>{label}</h2><div class="big">{human_size(unique)}</div>'
            f"<small>Contenu unique indexé</small><p>{count:,} références · "
            f"{human_size(logical)} logique (toutes versions)</p>"
            f'<a href="{escape(url(kind, sort="size"))}">Voir les plus volumineux</a></div>'
        )
    body += "</div>"
    if "mail" in roots:
        body += '<h2>Analyse Gmail</h2><div class="bar">Regrouper par : '
        for key, (title, _, _) in GROUPS.items():
            selected = ' aria-current="page" style="font-weight:bold"' if key == group else ""
            body += (
                f'<a class="pill"{selected} href="{escape(url("storage", by=key))}">'
                f"{escape(title)}</a>"
            )
        body += "</div>"
        rows = storage_rows(db, group)
        total = sum(int(r["volume"]) for r in rows)
        count = sum(int(r["n"]) for r in rows)
        limit = 30
        shown = rows[:limit]
        body += (
            f"<p>{count:,} messages (dernière version) · {human_size(total)} logique. "
            "Cliquer sur un groupe ouvre exactement les messages correspondants.</p>"
            "<table><tr><th>Groupe</th><th>Messages</th><th>Volume</th><th>Part du total</th></tr>"
        )
        for row in shown:
            key = str(row["bucket"])
            label = bucket_label(group, key, str(row["sample"]))
            share = 100 * int(row["volume"]) / total if total else 0
            href = escape(url("mail", q=bucket_query(group, key, str(row["sample"])), sort="size"))
            body += (
                f'<tr><td><a href="{href}">{escape(label)}</a></td><td>{row["n"]:,}</td>'
                f'<td>{human_size(row["volume"])}</td><td><a href="{href}">'
                f'<meter min="0" max="100" value="{share:.5f}" '
                f'aria-label="{share:.1f} %"></meter> {share:.1f} %</a></td></tr>'
            )
        body += "</table>"
        if len(rows) > limit:
            body += (
                f'<p class="muted">{len(rows) - limit:,} autres groupes : '
                f"{sum(int(r['n']) for r in rows[limit:]):,} messages, "
                f"{human_size(sum(int(r['volume']) for r in rows[limit:]))}. "
                "Les 30 groupes les plus volumineux sont affichés.</p>"
            )
        if group == "sender":
            body += (
                '<p class="muted">Une adresse unique est regroupée indépendamment du nom '
                "affiché ; les alias et adresses différentes restent distincts.</p>"
            )
        if group == "attachment":
            body += (
                '<p class="muted">Le volume est celui des EML, pas des pièces jointes seules.</p>'
            )
    if "photo" in roots:
        body += (
            "<h2>Photos par année</h2><table><tr><th>Année</th><th>Médias</th><th>Volume</th></tr>"
        )
        for year, count, size in db.execute(
            "SELECT substr(date,1,4),count(*),sum(size) FROM photo "
            "GROUP BY substr(date,1,4) ORDER BY 1 DESC"
        ):
            href = escape(url("photo", q=bucket_query("year", year), sort="size"))
            body += (
                f'<tr><td><a href="{href}">{escape(year or "Inconnue")}</a></td>'
                f"<td>{count:,}</td><td>{human_size(size)}</td></tr>"
            )
        body += "</table>"
    return body
