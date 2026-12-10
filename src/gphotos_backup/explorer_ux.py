"""Server-rendered mailbox workspace, address analysis and explicit selection snapshots."""

from __future__ import annotations

import html
import re
import shlex
import sqlite3
import threading
from _thread import LockType
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .explorer_storage import exact_address, header_addresses

if TYPE_CHECKING:
    from .explorer import Explorer

MAX_SELECTION = 50_000
EXPORT_BATCH = 500

CSS = """
main:has(.mail-workspace){max-width:none;padding:12px 18px}
.workspace h1{margin:0 0 8px;font-size:21px}
.mail-workspace{display:grid;grid-template-columns: minmax(170px,220px) minmax(300px,38%)
 minmax(280px,1fr);gap:10px;height:calc(100dvh - 150px);min-height:320px}
.mail-pane{min-width:0;min-height:0;overflow:auto;border:1px solid var(--border);
 border-radius:9px;padding:12px;overscroll-behavior:contain}
.mail-pane h2{margin:0 0 8px}.mail-pane aside{display:block}
.mail-nav a{display:block;overflow-wrap:anywhere;padding:4px 6px;border-radius:4px}
.mail-nav a[aria-current=page]{background:var(--panel);font-weight:bold}
.mail-nav details{margin:5px 0}.mail-nav summary{cursor:pointer;overflow-wrap:anywhere}
.label-children{padding-left:12px;border-left:1px solid var(--border);margin-left:5px}
.mail-search{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-bottom:8px}
.mail-search input[type=search]{flex:1;min-width:160px}.mail-search select{max-width:100%}
.mail-workspace button,.mail-workspace input,.mail-workspace select{font-size:13px}
.mail-workspace .bar{margin:8px 0}.mail-workspace .body{max-width:100%;padding:12px}
.mail-row{display:grid;grid-template-columns:24px minmax(0,1fr);gap:6px;padding:8px 4px;
 border-bottom:1px solid var(--border);align-items:start}
.mail-row[aria-current=true]{background:var(--panel);border-left:3px solid var(--accent)}
.mail-row input{margin-top:5px}.mail-row-main{min-width:0;overflow-wrap:anywhere}
.mail-row .subject-button{display:block;text-align:left;border:0;padding:2px 0;
 background:transparent;font-weight:600;width:100%;overflow-wrap:anywhere}
.mail-row .subject-button:hover{text-decoration:underline}
.mail-row-meta{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}
.filter-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:7px}
.filter-grid label{display:grid;gap:3px;font-size:12px}
.filter-grid input,.filter-grid select{min-width:0;width:100%}
.filter-chips{display:flex;flex-wrap:wrap;gap:4px}
.filter-chips a{overflow-wrap:anywhere;max-width:100%}
.selection-box{border:1px solid var(--border);padding:8px;border-radius:6px;margin:8px 0}
.mail-reader .body img{max-width:100%}.mail-reader .body table{max-width:100%}
.mail-reader .body pre{white-space:pre-wrap;overflow-wrap:anywhere}
.mail-reader h2{overflow-wrap:anywhere}.mail-reader .bar input{min-width:0;max-width:100%}
.contact-scroll{max-width:100%;overflow:auto}.contact-table{min-width:720px}
.contact-table td,.contact-table th{font-size:13px}
@media(max-width:1050px){.mail-workspace{grid-template-columns:175px minmax(250px,1fr)}
 .mail-reader{grid-column:1/-1;min-height:300px}.mail-workspace{height:auto;min-height:0}
 .mail-nav,.mail-list{max-height:65vh}}
@media(max-width:650px){main:has(.mail-workspace){padding:10px}.mail-workspace{display:block}
 .mail-pane{max-height:none;margin-bottom:10px}.mail-nav{max-height:30vh}.mail-list{max-height:65vh}
 .mail-reader{min-height:0}}
"""


def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def one(q: dict[str, list[str]], key: str) -> str:
    return q.get(key, [""])[0]


def hidden(values: dict[str, object]) -> str:
    return "".join(
        f'<input type="hidden" name="{esc(key)}" value="{esc(value)}">'
        for key, value in values.items()
    )


def filter_group(term: str) -> str:
    key, _, value = term.partition(":")
    if key in {"from", "to", "with"} and exact_address(value):
        return "address"
    if key in {"after", "before", "larger"} and value:
        return key
    if key in {"attachment", "filename"} and value:
        return "attachment_family" if key == "attachment" else "attachment_ext"
    if term == "has:attachment":
        return "attachment"
    return ""


def merge_filters(q: dict[str, list[str]]) -> str:
    query = one(q, "q")
    changes: dict[str, str] = {}
    address = one(q, "address")
    if address:
        normalized = exact_address(address)
        direction = one(q, "direction") or "with"
        if not normalized or direction not in {"from", "to", "with"}:
            raise ValueError("Filtre de correspondant invalide")
        changes["address"] = direction + ":" + normalized
    for name in ("after", "before", "larger"):
        value = one(q, name)
        if value:
            if name == "larger" and (unit := one(q, "size_unit")):
                if unit not in {"B", "K", "M", "G"} or not re.fullmatch(r"[0-9]{1,12}", value):
                    raise ValueError("Taille entière et unité attendues")
                value += "" if unit == "B" else unit
            changes[name] = name + ":" + value
    if one(q, "attachment") == "1":
        changes["attachment"] = "has:attachment"
    elif one(q, "edit_filters") == "1":
        changes["attachment"] = ""
    for key, operator in (("attachment_family", "attachment"), ("attachment_ext", "filename")):
        value = one(q, key)
        if value:
            changes[key] = operator + ":" + value
        elif one(q, "edit_filters") == "1":
            changes[key] = ""
    if not changes:
        return query
    terms = [term for term in shlex.split(query) if filter_group(term) not in changes]
    terms.extend(value for value in changes.values() if value)
    return shlex.join(terms)


@dataclass(frozen=True)
class MailQuery:
    query: str = ""
    label: str = ""
    tag: str = ""
    favorite: bool = False
    sort: str = "date"
    page: int = 1
    opened: str = ""

    @classmethod
    def parse(cls, q: dict[str, list[str]]) -> MailQuery:
        query = merge_filters(q)
        return cls(
            query,
            one(q, "label"),
            one(q, "tag"),
            one(q, "favorite") == "1",
            one(q, "sort") or "date",
            max(1, min(100000, int(one(q, "page") or 1))),
            one(q, "open"),
        )

    def filter_tools(self, url: Callable[..., str]) -> str:
        from .explorer_attachments import FAMILIES, select_html

        terms = shlex.split(self.query)
        groups: dict[str, list[str]] = {}
        for term in terms:
            group = filter_group(term)
            if group:
                groups.setdefault(group, []).append(term)

        def value(group: str) -> str:
            values = groups.get(group, [])
            return values[0].partition(":")[2] if len(values) == 1 else ""

        addresses = groups.get("address", [])
        direction = addresses[0].partition(":")[0] if len(addresses) == 1 else "with"
        size = re.fullmatch(r"([0-9]{1,12})([kKmMgG]?)", value("larger"))
        amount = size[1] if size else ""
        unit = (size[2].upper() or "B") if size else "M"
        scope = self.params(opened=False)
        scope.pop("page")
        result = "<details><summary>Filtres avancés</summary>"
        result += f'<form action="{esc(url("mail"))}">'
        result += hidden({**scope, "edit_filters": 1}) + '<div class="filter-grid">'
        result += (
            '<label>Correspondant<input name="address" type="email" maxlength="320" '
            f'value="{esc(value("address"))}" placeholder="adresse@exemple.fr"></label>'
            '<label>Sens<select name="direction">'
        )
        for key, name in (
            ("with", "Tous les échanges"),
            ("from", "Expéditeur"),
            ("to", "Destinataire"),
        ):
            selected = " selected" if direction == key else ""
            result += f'<option value="{key}"{selected}>{name}</option>'
        result += "</select></label>"
        for key, name in (("after", "Depuis (inclus)"), ("before", "Avant (exclu)")):
            result += (
                f'<label>{name}<input type="date" name="{key}" value="{esc(value(key))}"></label>'
            )
        result += (
            '<label>Plus grand que<input name="larger" type="number" min="0" '
            f'max="999999999999" step="1" value="{esc(amount)}" placeholder="5"></label>'
            '<label>Unité<select name="size_unit">'
        )
        for key, name in (("B", "octets"), ("K", "Ko"), ("M", "Mo"), ("G", "Go")):
            selected = " selected" if unit == key else ""
            result += f'<option value="{key}"{selected}>{name}</option>'
        result += "</select></label><label>Type de pièce jointe"
        result += (
            select_html(
                "attachment_family",
                value("attachment_family"),
                [
                    ("", "Tous"),
                    *((k, f"{icon} {name}") for k, (icon, name) in FAMILIES.items()),
                ],
            )
            + "</label>"
        )
        result += (
            '<label>Extension<input name="attachment_ext" placeholder="mp3" maxlength="16" '
            f'value="{esc(value("attachment_ext"))}"></label>'
        )
        checked = " checked" if groups.get("attachment") else ""
        result += (
            '<label>Pièces jointes<input type="checkbox" '
            f'name="attachment" value="1"{checked}></label></div>'
            '<div class="bar"><button>Appliquer les filtres</button></div>'
            "<small>Les champs remplis remplacent le critère du même type. "
            "Les champs vides le conservent ; utilisez les croix pour le retirer. "
            "Décochez Pièces jointes pour retirer ce filtre.</small></form></details>"
        )
        if terms:
            result += '<div class="bar filter-chips" aria-label="Filtres actifs">'
            for i, term in enumerate(terms):
                params = {**scope, "q": shlex.join(terms[:i] + terms[i + 1 :])}
                href = esc(url("mail", **params))
                result += (
                    f'<a class="pill" href="{href}" title="Retirer ce critère" '
                    f'aria-label="Retirer {esc(term)}">{esc(term)} &times;</a>'
                )
            result += "</div>"
        return result

    def params(self, *, opened: bool = True) -> dict[str, object]:
        result: dict[str, object] = {
            "q": self.query,
            "label": self.label,
            "tag": self.tag,
            "favorite": int(self.favorite),
            "sort": self.sort,
            "page": self.page,
        }
        if opened and self.opened:
            result["open"] = self.opened
        return result

    def sql(self) -> tuple[str, list[object]]:
        from .explorer import search_sql

        return search_sql("mail", self.query, self.label, self.tag, self.favorite, self.sort)


def index_generation(path: Path) -> str:
    st = path.stat()
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


@dataclass
class MailSelection:
    """One local in-memory basket per Explorer session, tied to index generation."""

    generation: str = ""
    revision: int = 0
    items: dict[str, int] = field(default_factory=dict)
    lock: LockType = field(default_factory=threading.Lock, repr=False)

    def view(self, generation: str) -> tuple[int, dict[str, int], bool]:
        with self.lock:
            stale = bool(self.items and generation != self.generation)
            return self.revision, dict(self.items), stale

    def change(
        self,
        generation: str,
        revision: int,
        mode: str,
        page: dict[str, int],
        checked: Iterable[str],
    ) -> None:
        with self.lock:
            if revision != self.revision:
                raise ValueError("Sélection modifiée dans un autre onglet ; actualiser la page")
            if mode != "clear" and self.items and generation != self.generation:
                raise ValueError("Index actualisé ; vider la sélection avant de poursuivre")
            if mode == "clear":
                updated: dict[str, int] = {}
            elif mode == "all":
                updated = dict(page)
            elif mode == "page":
                selected = set(checked)
                if not selected <= page.keys():
                    raise ValueError("Élément hors page")
                updated = {key: size for key, size in self.items.items() if key not in page}
                updated.update((key, page[key]) for key in page if key in selected)
            else:
                raise ValueError("Action de sélection inconnue")
            if len(updated) > MAX_SELECTION:
                raise ValueError("Sélection trop grande ; affiner les filtres")
            if updated != self.items or generation != self.generation:
                self.items = updated
                self.generation = generation
                self.revision += 1


def export_batches(items: dict[str, int], byte_limit: int) -> list[list[str]]:
    """Deterministic batches, every selected ID exactly once, no silent truncation."""
    batches: list[list[str]] = []
    current: list[str] = []
    total = 0
    for key, size in items.items():
        if not 0 <= size <= byte_limit:
            raise ValueError("Message trop volumineux ; télécharger individuellement")
        if current and (len(current) >= EXPORT_BATCH or total + size > byte_limit):
            batches.append(current)
            current, total = [], 0
        current.append(key)
        total += size
    if current:
        batches.append(current)
    return batches


def selection_page(db: sqlite3.Connection, query: MailQuery, limit: int) -> dict[str, int]:
    sql, args = query.sql()
    rows = db.execute(
        "SELECT t.id,t.size " + sql + " LIMIT ? OFFSET ?", [*args, limit, (query.page - 1) * limit]
    )
    return {str(row[0]): int(row[1]) for row in rows}


def selection_all(db: sqlite3.Connection, query: MailQuery) -> dict[str, int]:
    sql, args = query.sql()
    rows = db.execute("SELECT t.id,t.size " + sql + " LIMIT ?", [*args, MAX_SELECTION + 1])
    result = {str(row[0]): int(row[1]) for row in rows}
    if len(result) > MAX_SELECTION:
        raise ValueError("Plus de 50 000 résultats ; affiner les filtres")
    return result


@dataclass
class LabelNode:
    ids: list[tuple[str, str]] = field(default_factory=list)
    children: dict[str, LabelNode] = field(default_factory=dict)


def label_tree(
    labels: Iterable[str],
    names: dict[str, str],
    active: str,
    url: Callable[[str], str],
) -> str:
    root = LabelNode()
    for key in labels:
        name = names.get(key) or key + " (nom inconnu)"
        parts = name.split("/", 16)
        # Empty components are not treated as actual folder names.
        if any(not part for part in parts):
            parts = [name]
        node = root
        for part in parts:
            node = node.children.setdefault(part, LabelNode())
        node.ids.append((key, name))

    def has_active(node: LabelNode) -> bool:
        return any(key == active for key, _ in node.ids) or any(
            has_active(child) for child in node.children.values()
        )

    def render(node: LabelNode) -> str:
        result = ""
        for part, child in sorted(node.children.items(), key=lambda item: item[0].casefold()):
            links = "".join(
                f'<a href="{esc(url(key))}" title="{esc(name)}"'
                + (' aria-current="page"' if key == active else "")
                + f">{esc(part if len(child.ids) == 1 else name + ' [' + key + ']')}</a>"
                for key, name in child.ids
            )
            if child.children:
                opened = " open" if has_active(child) else ""
                result += (
                    f"<details{opened}><summary>{esc(part)}</summary>"
                    f'<div class="label-children">{links}{render(child)}</div></details>'
                )
            else:
                result += links
        return result

    return render(root)


@dataclass
class Contact:
    address: str
    messages: int = 0
    as_sender: int = 0
    as_recipient: int = 0
    attachments: int = 0
    volume: int = 0
    newest: str = ""


def contacts(db: sqlite3.Connection) -> list[Contact]:
    row = db.execute("SELECT value FROM info WHERE key='mail_account'").fetchone()
    account = exact_address(str(row[0])) if row else ""
    result: dict[str, Contact] = {}
    rows = db.execute("SELECT sender,recipient,size,date,attachments FROM mail WHERE latest=1")
    for item in rows:
        senders = set(header_addresses(item[0]))
        recipients = set(header_addresses(item[1]))
        for address in (senders | recipients) - {account}:
            entry = result.setdefault(address, Contact(address))
            entry.messages += 1
            entry.as_sender += int(address in senders)
            entry.as_recipient += int(address in recipients)
            entry.attachments += int(item[4] > 0)
            entry.volume += int(item[2])
            entry.newest = max(entry.newest, str(item[3]))
        if len(result) > MAX_SELECTION:
            raise ValueError("Annuaire trop volumineux")
    return list(result.values())


@dataclass
class ContactCache:
    generation: str = ""
    entries: tuple[Contact, ...] = ()
    lock: LockType = field(default_factory=threading.Lock, repr=False)

    def get(self, app: Explorer) -> tuple[Contact, ...]:
        with self.lock:
            generation = index_generation(app.index)
            if generation != self.generation:
                with app.connection() as db:
                    entries = tuple(contacts(db))
                if generation != index_generation(app.index):
                    raise ValueError("Index actualisé pendant le calcul ; réessayer")
                self.entries = entries
                self.generation = generation
            return self.entries


def contact_page(
    app: Explorer,
    q: dict[str, list[str]],
    url: Callable[..., str],
    human_size: Callable[[int], str],
) -> str:
    needle = one(q, "q").casefold().strip()
    order = one(q, "sort") or "volume"
    page = max(1, min(100000, int(one(q, "page") or 1)))
    rows = [r for r in app.contact_cache.get(app) if needle in r.address.casefold()]
    if order == "address":
        rows.sort(key=lambda r: r.address.casefold())
    elif order == "messages":
        rows.sort(key=lambda r: (-r.messages, r.address))
    elif order == "date":
        rows.sort(key=lambda r: (r.newest, r.address), reverse=True)
    else:
        rows.sort(key=lambda r: (-r.volume, r.address))
    body = (
        "<p>Adresses observées dans From, To, Cc et Bcc disponibles. "
        "Un message peut contribuer à plusieurs correspondants ; volumes non additifs. "
        "Le compte propre est exclu si connu, pas ses alias.</p>"
        f'<form class="bar" action="{esc(url("contacts"))}">'
        f'<input type="search" name="q" value="{esc(needle)}" placeholder="Adresse">'
        '<select name="sort">'
    )
    for key, label in (
        ("volume", "Volume"),
        ("messages", "Messages"),
        ("address", "Adresse"),
        ("date", "Dernier échange"),
    ):
        selected = " selected" if order == key else ""
        body += f'<option value="{key}"{selected}>{label}</option>'
    body += (
        f"</select><button>Filtrer</button></form><p>{len(rows):,} correspondants</p>"
        '<div class="contact-scroll"><table class="contact-table">'
        "<thead><tr><th>Adresse</th><th>Échanges</th>"
        "<th>De</th><th>À</th><th>Avec PJ</th><th>Volume EML</th><th>Dernier</th>"
        "</tr></thead><tbody>"
    )
    for r in rows[(page - 1) * 50 : page * 50]:
        href = esc(url("mail", q="with:" + shlex.quote(r.address)))
        body += (
            f'<tr><td><a href="{href}">{esc(r.address)}</a></td><td>{r.messages}</td>'
            f"<td>{r.as_sender}</td><td>{r.as_recipient}</td><td>{r.attachments}</td>"
            f"<td>{human_size(r.volume)}</td><td>{esc(r.newest[:10] or '?')}</td></tr>"
        )
    body += '</tbody></table></div><div class="bar">'
    if page > 1:
        href = esc(url("contacts", q=needle, sort=order, page=page - 1))
        body += f'<a href="{href}">Précédent</a>'
    if page * 50 < len(rows):
        href = esc(url("contacts", q=needle, sort=order, page=page + 1))
        body += f'<a href="{href}">Suivant</a>'
    return body + "</div>"
