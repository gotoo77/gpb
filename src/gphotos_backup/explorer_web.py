"""Loopback-only GPB Explorer web interface (no external assets or requests)."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import sqlite3
import subprocess
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import IO, Any
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from . import explorer_attachments as attachment_tools
from .explorer import (
    EXPORT_LIMIT,
    INLINE_MEDIA,
    LABELS,
    PAGE,
    SIDECAR_LIMIT,
    Explorer,
    esc,
    mail_bytes,
    mime_parts,
    open_under,
    read_bounded,
    search_sql,
)
from .explorer_labels import label_display
from .explorer_render import RENDER_CSS, reader_switch
from .explorer_storage import exact_address, header_addresses, storage_page
from .explorer_ux import (
    CSS as UX_CSS,
)
from .explorer_ux import (
    EXPORT_BATCH,
    MailQuery,
    contact_page,
    export_batches,
    hidden,
    index_generation,
    label_tree,
    selection_all,
    selection_page,
)

CSS = (
    "\n:root{color-scheme:light dark;--accent:#3978d6;--border:#"
    "8885;--panel:#8881}*{box-sizing:border-box}\nbody{font:15px"
    " system-ui,sans-serif;margin:0;line-height:1.55}header{pos"
    "ition:sticky;top:0;background:Canvas;z-index:2;border-bott"
    "om:1px solid var(--border);padding:14px "
    "4vw;display:flex;gap:20px;align-items:center;flex-wrap:wra"
    "p}header strong{font-size:23px}nav{display:flex;gap:16px;f"
    "lex-wrap:wrap}a{color:inherit;text-decoration:none}a:hover"
    "{text-decoration:underline}main{max-width:1450px;margin:au"
    "to;padding:24px 4vw}h1{font-size:25px}h2{font-size:19px}sm"
    "all,.muted{opacity:.7}.warning{border-left:3px solid "
    "#d99028;padding:8px 12px;background:var(--panel)}.bar{disp"
    "lay:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:"
    "12px 0}.bar input[type=search]{flex:1;min-width:220px}inpu"
    "t,select,button{font:inherit;padding:8px 10px;border:1px "
    "solid var(--border);border-radius:7px;background:Canvas;co"
    "lor:CanvasText}button{cursor:pointer}button.primary{backgr"
    "ound:var(--accent);color:white;border-color:transparent}.l"
    "ayout{display:grid;grid-template-columns:220px "
    "1fr;gap:22px}aside{min-width:0}aside "
    "a{display:block;padding:5px 8px;overflow-wrap:anywhere}tab"
    "le{width:100%;border-collapse:collapse;table-layout:auto}t"
    "d,th{padding:9px;text-align:left;border-bottom:1px solid "
    "var(--border);overflow-wrap:anywhere}tr:hover{background:v"
    "ar(--panel)}td.subject{max-width:450px}td.meta{white-space"
    ":nowrap;font-size:13px}.gallery{display:grid;grid-template"
    "-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px}.til"
    "e,.card{border:1px solid var(--border);border-radius:10px;"
    "padding:12px;min-width:0;overflow-wrap:anywhere}.tile "
    "img{width:100%;height:145px;object-fit:contain;background:"
    "var(--panel)}.cards{display:grid;grid-template-columns:rep"
    "eat(auto-fit,minmax(230px,1fr));gap:12px}.big{font-size:24"
    "px;font-weight:600}.preview{max-width:100%;max-height:76vh"
    ";object-fit:contain}.mailtext{white-space:pre-wrap;overflo"
    "w-wrap:anywhere;font:inherit}.body{max-width:950px;padding"
    ":20px;border:1px solid var(--border);border-radius:10px;ov"
    "erflow:auto;overflow-wrap:anywhere}.pill{display:inline-bl"
    "ock;background:var(--panel);border:1px solid "
    "var(--border);border-radius:15px;padding:2px "
    "8px;margin:2px}.status{font-size:13px;opacity:.8;margin-le"
    "ft:auto}.inline{display:inline}.right{margin-left:auto}.th"
    "umb{display:block;min-height:145px;background:var(--panel)"
    "}@media(max-width:720px){.layout{grid-template-columns:1fr"
    "}td.meta{white-space:normal}main{padding:12px}aside{displa"
    "y:flex;flex-wrap:wrap}header{position:static}}\n"
)


CSS += UX_CSS + attachment_tools.ATTACHMENT_CSS + RENDER_CSS


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if value < 1000 or unit == "To":
            return f"{value:.1f} {unit}"
        value /= 1000
    return str(size)


def link(path: str, **params: object) -> str:
    return path + ("?" + urlencode(params) if params else "")


def zip_name(name: str) -> str:
    base = re.sub(r"[^\w.() -]", "_", name, flags=re.UNICODE).strip(". ")[:150]
    return base or "original"


class Handler(BaseHTTPRequestHandler):
    server: ExplorerServer
    protocol_version = "HTTP/1.0"

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, _format: str, *args: Any) -> None:
        pass

    @property
    def app(self) -> Explorer:
        return self.server.app

    @property
    def base(self) -> str:
        return "/" + self.app.token

    def url(self, path: str = "", **params: object) -> str:
        return link(self.base + "/" + path, **params)

    def route(self) -> tuple[str, dict[str, list[str]]]:
        port = self.server.server_port
        if self.headers.get("Host") != f"127.0.0.1:{port}":
            raise PermissionError("Host non autorisé")
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise PermissionError("Requête externe refusée")
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://127.0.0.1:{port}":
            raise PermissionError("Origine non autorisée")
        if self.command == "POST" and origin != f"http://127.0.0.1:{port}":
            raise PermissionError("Origine POST manquante")
        u = urlsplit(self.path)
        if not u.path.startswith(self.base + "/") or len(self.path) > 8192:
            raise PermissionError("Session invalide")
        return u.path[len(self.base) + 1 :], parse_qs(u.query, max_num_fields=100)

    def headers_for(
        self,
        status: int,
        content_type: str,
        length: int,
        *,
        name: str = "",
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            (
                f"default-src 'none'; script-src 'sha256-{attachment_tools.csp_hash()}'; "
                "style-src 'unsafe-inline'; img-src "
                "'self'; media-src 'self'; form-action 'self'; base-uri "
                "'none'; frame-ancestors 'none'"
            ),
        )
        if name:
            self.send_header(
                "Content-Disposition",
                "attachment; filename=download; filename*=UTF-8''" + quote(zip_name(name), safe=""),
            )
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def send_data(self, data: bytes, mime: str, *, name: str = "", status: int = 200) -> None:
        self.headers_for(status, mime, len(data), name=name)
        self.wfile.write(data)

    def page(self, title: str, body: str, status: int = 200) -> None:
        nav = "".join(
            f'<a href="{esc(self.url(p))}">{label}</a>'
            for p, label in (
                ("", "Accueil"),
                ("mail", "Gmail"),
                ("attachments", "Pièces jointes"),
                ("photo", "Photos"),
                ("takeout", "Takeout"),
                ("storage", "Stockage"),
            )
        )
        text = (
            '<!doctype html><html lang="fr"><meta '
            'charset="utf-8"><meta name="viewport" '
            'content="width=device-width,initial-scale=1"><title>'
            f"{esc(title)}"
            " · GPB</title><style>"
            f"{CSS}"
            "</style><header><strong>GPB</strong><nav>"
            f"{nav}"
            '</nav><span class="status">Archive locale · sans réseau '
            "Google</span></header><main><h1>"
            f"{esc(title)}"
            "</h1>"
            f"{body}"
            "</main></html>"
        )
        self.send_data(text.encode(), "text/html; charset=utf-8", status=status)

    def error_page(self, message: str, status: int = 400) -> None:
        self.page(
            "Opération impossible",
            (f'<p class="warning">{esc(message)}</p><a href="{esc(self.url())}">Retour à GPB</a>'),
            status,
        )

    def post_form(self, *, max_fields: int = 250) -> dict[str, list[str]]:
        if (
            self.headers.get("Content-Type", "").split(";")[0]
            != "application/x-www-form-urlencoded"
        ):
            raise ValueError("Formulaire invalide")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 32768:
            raise ValueError("Formulaire trop volumineux")
        return parse_qs(self.rfile.read(length).decode(), max_num_fields=max_fields)

    def redirect(self, target: str) -> None:
        self.headers_for(303, "text/plain", 0, extra={"Location": target})

    def do_GET(self) -> None:
        try:
            path, q = self.route()
            if path == "":
                self.home()
            elif path == "mail":
                if "mail" not in self.app.roots or one(q, "view") == "table":
                    self.results("mail", q)
                else:
                    self.mail_workspace(q)
            elif path == "attachments":
                attachment_tools.page(self, q)
            elif path == "attachments/preview":
                attachment_tools.preview(self, q)
            elif path == "contacts":
                if "mail" not in self.app.roots:
                    self.error_page("Archive Gmail non configurée")
                else:
                    self.page("Correspondants", contact_page(self.app, q, self.url, human_size))
            elif path == "photo":
                self.results(path, q)
            elif path in {"takeout", "storage"}:
                self.overview(path, q)
            elif path in {"mail/detail", "photo/detail"}:
                self.detail(path.split("/")[0], one(q, "id"))
            elif path in {
                "mail/raw",
                "mail/attachment",
                "photo/raw",
                "photo/preview",
                "photo/thumb",
            }:
                self.download(path, q)
            else:
                self.error_page("Page inconnue", 404)
        except PermissionError:
            self.send_data(b"Forbidden", "text/plain", status=403)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            IndexError,
            subprocess.SubprocessError,
            OverflowError,
        ):
            self.error_page(
                "Lecture impossible : vérifier la disponibilité et "
                "actualiser l'index. Filtre ou format éventuellement non "
                "pris en charge."
            )

    def do_POST(self) -> None:
        try:
            path, _ = self.route()
            q = self.post_form(max_fields=550 if path == "attachments/select" else 250)
            if path in {"refresh", "rebuild"}:
                full = path == "rebuild"
                if full and one(q, "confirm") != "1":
                    self.error_page("Confirmer la reconstruction complète")
                elif not self.app.start_index_job(full=full):
                    self.error_page("Indexation ou export en cours ; réessayer après publication")
                else:
                    self.redirect(self.url())
            elif path == "organize":
                kind, key = one(q, "kind"), one(q, "id")
                self.app.set_tag(kind, key, one(q, "tag"), one(q, "action"))
                if kind == "mail" and one(q, "return_workspace") == "1":
                    params = MailQuery.parse(q).params()
                    params["open"] = key
                    self.redirect(self.url("mail", **params) + "#reader")
                else:
                    self.redirect(self.url(kind + "/detail", id=key))
            elif path == "attachments/select":
                try:
                    attachment_tools.selection_action(self, q)
                except ValueError as error:
                    self.error_page(str(error))
            elif path == "attachments/export":
                try:
                    attachment_tools.export(self, q)
                except ValueError as error:
                    self.error_page(str(error))
            elif path == "selection":
                try:
                    self.selection_action(q)
                except ValueError as error:
                    self.error_page(str(error))
            elif path == "export":
                self.export(one(q, "kind"), q.get("ids", []))
            else:
                self.error_page("Action inconnue", 404)
        except PermissionError:
            self.send_data(b"Forbidden", "text/plain", status=403)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, sqlite3.Error, ValueError, KeyError, IndexError, OverflowError):
            self.error_page(
                "Action impossible. Vérifier la sélection, la "
                "disponibilité des originaux et l'espace local."
            )

    def home(self) -> None:
        refresh_label = (
            "Actualiser Gmail (incrémental)"
            if "mail" in self.app.roots
            else "Actualiser Photos (reconstruction)"
        )
        body = (
            '<p class="warning">'
            f"{esc(self.app.status)}"
            ". L&#39;index est un état local publié, pas une preuve de "
            'couverture distante.</p><form method="post" action="'
            f"{self.url('refresh')}"
            '"><button class="primary" name="refresh" '
            f'value="1">{refresh_label}</button> <a href="'
            f"{self.url()}"
            '">Relire l&#39;état</a></form>'
            "<details><summary>Maintenance : reconstruction complète</summary>"
            "<p>Relit tous les originaux indexables. Cette opération peut être longue.</p>"
            f'<form method="post" action="{self.url("rebuild")}">'
            '<label><input type="checkbox" name="confirm" value="1" required> '
            "Confirmer la reconstruction</label> "
            "<button>Reconstruire intégralement</button></form></details>"
        )
        if "mail" in self.app.roots and "photo" in self.app.roots:
            body += (
                "<p>Actualiser Gmail ne modifie pas les Photos. Reconstruction pour les Photos.</p>"
            )
        if self.app.index.exists():
            with self.app.connection() as db:
                infos = dict(db.execute("SELECT key,value FROM info"))
                body += (
                    "<p>Dernière génération : "
                    f"{esc(infos.get('indexed_at', 'inconnue'))}"
                    '</p><div class="cards">'
                )
                for kind, label in (("mail", "Gmail"), ("photo", "Photos Takeout")):
                    if kind not in self.app.roots:
                        body += (
                            f'<div class="card"><h2>{label}</h2>'
                            "<p>Archive non configurée.</p></div>"
                        )
                        continue
                    count, size = db.execute(
                        f"SELECT count(*),coalesce(sum(size),0) FROM {kind}"
                        + (" WHERE latest=1" if kind == "mail" else "")
                    ).fetchone()
                    body += (
                        '<a class="card" href="'
                        f"{self.url(kind)}"
                        '"><h2>'
                        f"{label}"
                        '</h2><div class="big">'
                        f"{count:,}"
                        "</div><span>"
                        f"{human_size(size)}"
                        " · ouvrir Explorer</span></a>"
                    )
                body += (
                    '</div><p class="muted">Aucune suppression Google '
                    "disponible. La copie indépendante et la couverture ne "
                    "sont pas certifiées par Explorer.</p>"
                )
        self.page("Vos archives", body)

    def correspondent_form(self, query: str, label: str, tag: str, fav: bool, sort: str) -> str:
        body = (
            f'<form class="bar" action="{esc(self.url("mail"))}">'
            '<label for="address">Correspondant</label>'
            '<input id="address" name="address" type="email" required maxlength="320" '
            'placeholder="adresse@exemple.fr">'
            '<select name="direction" aria-label="Sens des échanges">'
            '<option value="with">Tous les échanges</option>'
            '<option value="from">Expéditeur</option>'
            '<option value="to">Destinataire</option></select>'
        )
        for key, value in (
            ("q", query),
            ("label", label),
            ("tag", tag),
            ("favorite", "1" if fav else ""),
            ("sort", sort),
        ):
            body += f'<input type="hidden" name="{key}" value="{esc(value)}">'
        return body + "<button>Ajouter le filtre</button></form>"

    def correspondent_link(self, header: str) -> str:
        addresses = header_addresses(header)
        if len(addresses) == 1:
            query = "with:" + shlex.quote(addresses[0])
            href = esc(self.url("mail", q=query))
            return (
                f'<a href="{href}" title="Tous les échanges avec cette adresse">{esc(header)}</a>'
            )
        return esc(header)

    def results(self, kind: str, q: dict[str, list[str]]) -> None:
        if kind not in self.app.roots:
            self.page(
                "Archive non configurée",
                ("<p>Ajouter la racine correspondante au lancement de GPB Explorer.</p>"),
            )
            return
        query, label, tag, sort = (one(q, k) for k in ("q", "label", "tag", "sort"))
        fav = one(q, "favorite") == "1"
        if kind == "mail" and one(q, "address"):
            address = exact_address(one(q, "address"))
            direction = one(q, "direction") or "with"
            if not address or direction not in {"from", "to", "with"}:
                raise ValueError("Filtre de correspondant invalide")
            query = (query + " " + direction + ":" + shlex.quote(address)).strip()
        page = max(1, min(100000, int(one(q, "page") or 1)))
        sql, args = search_sql(kind, query, label, tag, fav, sort)
        with self.app.connection() as db:
            count = db.execute("SELECT count(*) " + sql.split(" ORDER BY ")[0], args).fetchone()[0]
            rows = db.execute(
                "SELECT t.* " + sql + " LIMIT ? OFFSET ?", [*args, PAGE, (page - 1) * PAGE]
            ).fetchall()
            labels = (
                db.execute("SELECT DISTINCT label FROM mail_label ORDER BY label").fetchall()
                if kind == "mail"
                else []
            )
            label_names, label_status = label_display(self.app.state, db, LABELS)
            tags = db.execute(
                "SELECT DISTINCT tag FROM org.tags WHERE kind=? ORDER BY tag", (kind,)
            ).fetchall()
        body = '<div class="layout"><aside><strong>Navigation</strong>'
        body += (
            '<a href="'
            f"{self.url(kind)}"
            '">Tous les éléments</a><a href="'
            f"{self.url(kind, favorite=1)}"
            '">Favoris locaux</a>'
        )
        if kind == "mail":
            body += f'<a href="{esc(self.url(kind, q="is:unread"))}">Non lus locaux</a>'
        if kind == "mail":
            body += f"<small>{esc(label_status)}</small>"
            groups: dict[str, list[str]] = {"Système": [], "Personnels": [], "Inconnus": []}
            for row in labels:
                value = str(row[0])
                group = (
                    "Système"
                    if value in LABELS
                    else "Personnels"
                    if value in label_names
                    else "Inconnus"
                )
                groups[group].append(value)
            for group, values in groups.items():
                if not values:
                    continue
                opened = " open" if group != "Inconnus" or label in values else ""
                body += f"<details{opened}><summary>{group} ({len(values)})</summary>"
                for value in sorted(values, key=lambda x: str(label_names.get(x) or x).casefold()):
                    name = label_names.get(value, value + " (nom inconnu)")
                    href = esc(self.url(kind, label=value))
                    body += f'<a href="{href}" title="{esc(value)}">{esc(name)}</a>'
                body += "</details>"
        if tags:
            body += "<p><strong>Tags / albums locaux</strong></p>"
            for (value,) in tags:
                body += f'<a href="{esc(self.url(kind, tag=value))}">{esc(value)}</a>'
        body += "</aside><section>"
        body += (
            '<form class="bar" action="'
            f"{self.url(kind)}"
            '"><input type="search" name="q" value="'
            f"{esc(query)}"
            '" placeholder="Mots-clés et filtres" autofocus>'
        )
        for k, v in (("label", label), ("tag", tag), ("favorite", "1" if fav else "")):
            body += f'<input type="hidden" name="{k}" value="{esc(v)}">'
        options = [
            ("date", "Plus récents"),
            ("old", "Plus anciens"),
            ("size", "Plus volumineux"),
            ("name", "Nom / sujet"),
        ]
        if kind == "mail":
            options.append(("sender", "Expéditeur"))
        body += (
            '<select name="sort">'
            + "".join(
                (f'<option value="{k}" {("selected" if sort == k else "")}>{v}</option>')
                for k, v in options
            )
            + ('</select><button class="primary">Rechercher</button></form>')
        )
        if kind == "mail":
            body += self.correspondent_form(query, label, tag, fav, sort)
        examples = (
            "from:amazon has:attachment larger:5M before:2025-01-01"
            if kind == "mail"
            else "vacances type:video larger:20M after:2020-01-01 format:mp4"
        )
        body += f"<small>Ex. {esc(examples)} · {count:,} résultats · page {page}</small>"
        if label or tag or fav:
            active_filter = label_names.get(label, label) or tag or "Favoris locaux"
            body += f'<p class="pill">{esc(active_filter)}</p>'
        if kind == "photo":
            body += (
                '<p class="muted">Albums Google historiques non '
                "reconstruits. Les tags sont des albums locaux. Dates "
                "inconnues laissées vides.</p>"
            )
        body += (
            '<form method="post" action="'
            f"{self.url('export')}"
            '"><input type="hidden" name="kind" value="'
            f"{kind}"
            '"><div class="bar"><button>Exporter la sélection de cette '
            "page (ZIP)</button></div>"
        )
        body += (
            (
                "<table><thead><tr><th></th><th>Expéditeur</th><th>Sujet</t"
                "h><th>Date</th><th>Taille</th></tr></thead><tbody>"
            )
            if kind == "mail"
            else '<div class="gallery">'
        )
        for row in rows:
            key = row["id"]
            detail = esc(self.url(kind + "/detail", id=key))
            checkbox = (
                f'<input type="checkbox" name="ids" value="{esc(key)}" aria-label="Sélectionner">'
            )
            if kind == "mail":
                body += (
                    "<tr><td>"
                    f"{checkbox}"
                    "</td><td>"
                    f"{self.correspondent_link(row['sender'])}"
                    '</td><td class="subject"><a href="'
                    f"{detail}"
                    '">'
                    f"{esc(row['subject'] or '(sans sujet)')}"
                    "</a>"
                    f"{(' 📎' if row['attachments'] else '')}"
                    f"{(' ⚠' if row['warning'] else '')}"
                    '</td><td class="meta">'
                    f"{esc(row['date'][:10] or 'inconnue')}"
                    '</td><td class="meta">'
                    f"{human_size(row['size'])}"
                    "</td></tr>"
                )
            else:
                thumb = esc(self.url("photo/thumb", id=key))
                body += (
                    '<div class="tile">'
                    f"{checkbox}"
                    '<a class="thumb" href="'
                    f"{detail}"
                    '"><img loading="lazy" src="'
                    f"{thumb}"
                    '" alt="Aperçu indisponible"></a><a href="'
                    f"{detail}"
                    '">'
                    f"{esc(row['name'])}"
                    "</a><br><small>"
                    f"{esc(row['date'][:10] or 'date inconnue')}"
                    " · "
                    f"{human_size(row['size'])}"
                    "</small></div>"
                )
        body += "</tbody></table>" if kind == "mail" else "</div>"
        body += '</form><div class="bar">'
        args_page = {"q": query, "label": label, "tag": tag, "sort": sort, "favorite": int(fav)}
        if page > 1:
            body += f'<a href="{esc(self.url(kind, **args_page, page=page - 1))}">← Précédent</a>'
        if page * PAGE < count:
            body += (
                '<a class="right" href="'
                f"{esc(self.url(kind, **args_page, page=page + 1))}"
                '">Suivant →</a>'
            )
        self.page("Gmail" if kind == "mail" else "Photos", body + "</div></section></div>")

    def mail_workspace(self, q: dict[str, list[str]]) -> None:
        view = MailQuery.parse(q)
        generation = index_generation(self.app.index)
        sql, args = view.sql()
        with self.app.connection() as db:
            count = int(
                db.execute("SELECT count(*) " + sql.split(" ORDER BY ")[0], args).fetchone()[0]
            )
            last_page = max(1, (count + PAGE - 1) // PAGE)
            if view.page > last_page:
                view = MailQuery.parse(
                    {
                        **{k: [str(v)] for k, v in view.params().items()},
                        "page": [str(last_page)],
                    }
                )
            rows = db.execute(
                "SELECT t.* " + sql + " LIMIT ? OFFSET ?",
                [*args, PAGE, (view.page - 1) * PAGE],
            ).fetchall()
            file_icons = attachment_tools.icons_for(db, [str(row["id"]) for row in rows])
            labels = [
                str(r[0])
                for r in db.execute("SELECT DISTINCT label FROM mail_label ORDER BY label")
            ]
            names, status = label_display(self.app.state, db, LABELS)
            tags = [
                str(r[0])
                for r in db.execute(
                    "SELECT DISTINCT tag FROM org.tags WHERE kind='mail' ORDER BY tag"
                )
            ]
        if generation != index_generation(self.app.index):
            raise ValueError("Index actualisé pendant la lecture ; réessayer")
        revision, selected, stale = self.app.mail_selection.view(generation)
        busy = self.app.refresh_lock.locked()
        readonly = stale or busy
        body = '<div class="mail-workspace"><aside class="mail-pane mail-nav">'
        body += "<h2>Messagerie</h2>"
        for label, params in (
            ("Tous les messages", {}),
            ("Réception", {"label": "INBOX"}),
            ("Envoyés", {"label": "SENT"}),
            ("Favoris locaux", {"favorite": 1}),
            ("Non lus locaux", {"q": "is:unread"}),
        ):
            body += f'<a href="{esc(self.url("mail", **params))}">{label}</a>'
        body += f'<a href="{esc(self.url("contacts"))}">Correspondants</a>'
        body += f'<a href="{esc(self.url("attachments"))}">Pièces jointes</a>'
        body += f'<a href="{esc(self.url("mail", view="table"))}">Vue tableau (ancienne)</a>'
        body += f"<p><small>{esc(status)}</small></p>"
        system = set(LABELS) | {
            "DRAFT",
            "IMPORTANT",
            "CHAT",
            "YELLOW_STAR",
            "BLUE_STAR",
            "RED_STAR",
            "ORANGE_STAR",
            "GREEN_STAR",
            "PURPLE_STAR",
            "RED_BANG",
            "ORANGE_GUILLEMET",
            "YELLOW_BANG",
            "GREEN_CHECK",
            "BLUE_INFO",
            "PURPLE_QUESTION",
            "GREEN_CIRCLE",
        }
        for title, keys in (
            ("Système", [k for k in labels if k in system]),
            ("Personnels", [k for k in labels if k not in system and k in names]),
            ("Inconnus", [k for k in labels if k not in system and k not in names]),
        ):
            if not keys:
                continue
            opened = " open" if title != "Inconnus" or view.label in keys else ""
            body += f"<details{opened}><summary>{title} ({len(keys)})</summary>"
            body += label_tree(keys, names, view.label, lambda key: self.url("mail", label=key))
            body += "</details>"
        if tags:
            body += "<h2>Tags locaux</h2>"
            for tag in tags:
                body += f'<a href="{esc(self.url("mail", tag=tag))}">{esc(tag)}</a>'
        body += '</aside><section class="mail-pane mail-list">'
        scope = {"label": view.label, "tag": view.tag, "favorite": int(view.favorite)}
        body += f'<form class="mail-search" action="{esc(self.url("mail"))}">'
        body += hidden(scope)
        body += (
            f'<input type="search" name="q" value="{esc(view.query)}" '
            'placeholder="Mots-clés et filtres" aria-label="Recherche">'
            '<select name="sort" aria-label="Tri">'
        )
        for key, name in (
            ("date", "Plus récents"),
            ("old", "Plus anciens"),
            ("size", "Plus volumineux"),
            ("name", "Sujet"),
            ("sender", "Expéditeur"),
        ):
            chosen = " selected" if view.sort == key else ""
            body += f'<option value="{key}"{chosen}>{name}</option>'
        body += '</select><button class="primary">Rechercher</button></form>'
        body += view.filter_tools(self.url)
        attachment_link = self.url(
            "attachments",
            mail_q=view.query,
            mail_label=view.label,
            mail_tag=view.tag,
            mail_favorite=int(view.favorite),
        )
        body += f'<p><a href="{esc(attachment_link)}">Pièces jointes de cette recherche</a></p>'

        if view.query or view.label or view.tag or view.favorite:
            active = (
                names.get(view.label)
                or view.label
                or view.tag
                or ("Favoris locaux" if view.favorite else "Recherche")
            )
            body += (
                f'<p><span class="pill">{esc(active)}</span> '
                f'<a href="{esc(self.url("mail", sort=view.sort))}">Tout effacer</a></p>'
            )
        body += (
            f"<p><strong>{count:,} résultats</strong> · Page {view.page}/{last_page}</p>"
            "<small>Ex. from:amazon has:attachment larger:5M before:2025-01-01</small>"
        )
        selection_fields = {**view.params(), "generation": generation, "revision": revision}
        body += '<div class="selection-box">'
        body += (
            f"<strong>Sélection enregistrée : {len(selected):,}</strong> · "
            f"{human_size(sum(selected.values()))}"
        )
        if stale:
            body += '<p class="warning">Index actualisé : vider la sélection obsolète.</p>'
        body += "<p><small>Sélection de session, effacée à la fermeture.</small></p>"
        if busy:
            body += (
                '<p class="warning">Opération en cours : lecture disponible, sélection gelée.</p>'
            )
        if selected and not busy:
            body += (
                f'<form class="bar" method="post" action="{esc(self.url("selection"))}">'
                + hidden(selection_fields)
                + '<button name="action" value="clear">Vider la sélection</button>'
            )
            if not stale:
                batches = export_batches(selected, EXPORT_LIMIT)
                body += '<label>Lot ZIP <select name="batch">'
                for n, keys in enumerate(batches, 1):
                    size = human_size(sum(selected[key] for key in keys))
                    text = f"{n}/{len(batches)} · {len(keys)} · {size}"
                    body += f'<option value="{n}">{text}</option>'
                body += (
                    '</select></label><button name="action" value="export">'
                    "Exporter le lot enregistré</button>"
                )
            body += "</form>"
        body += "</div>"
        body += f'<form method="post" action="{esc(self.url("selection"))}">' + hidden(
            selection_fields
        )
        if not readonly:
            body += (
                '<div class="bar"><button name="action" value="save">'
                'Enregistrer la page</button><button name="action" value="page">'
                'Sélectionner la page</button><button name="action" value="all">'
                f"Remplacer par les {count:,} résultats</button></div>"
                "<small>Ouvrir un message ou changer de page enregistre les cases cochées. "
                "Enregistrez avant de changer de filtre ou de section.</small>"
            )
        for row in rows:
            key = str(row["id"])
            active = ' aria-current="true"' if view.opened == key else ""
            checked = " checked" if key in selected and not stale else ""
            disabled = " disabled" if readonly else ""
            body += hidden({"page_id": key})
            body += (
                f'<div class="mail-row"{active}><input type="checkbox" name="ids" '
                f'value="{esc(key)}" aria-label="Sélectionner"{checked}{disabled}>'
                f'<div class="mail-row-main">{self.correspondent_link(row["sender"])}'
            )
            subject = esc(row["subject"] or "(sans sujet)")
            if readonly:
                detail = self.url("mail", **view.params(opened=False), open=key)
                body += f'<a class="subject-button" href="{esc(detail)}">{subject}</a>'
            else:
                body += (
                    f'<button class="subject-button" name="open_id" value="{esc(key)}">'
                    f"{subject}</button>"
                )
            flags = " · " + file_icons.get(key, "📎") if row["attachments"] else ""
            flags += " · À vérifier" if row["warning"] else ""
            body += (
                f'<small class="mail-row-meta"><span>{esc(row["date"][:10] or "?")}</span>'
                f"<span>{human_size(row['size'])}{flags}</span></small></div></div>"
            )
        body += '<div class="bar">'
        if view.page > 1:
            if readonly:
                previous = {**view.params(), "page": view.page - 1}
                body += f'<a href="{esc(self.url("mail", **previous))}">Précédent</a>'
            else:
                body += '<button name="action" value="prev">Précédent</button>'
        if view.page < last_page:
            if readonly:
                following = {**view.params(), "page": view.page + 1}
                body += f'<a href="{esc(self.url("mail", **following))}">Suivant</a>'
            else:
                body += '<button name="action" value="next">Suivant</button>'
        body += '</div></form></section><section class="mail-pane mail-reader" id="reader">'
        if view.opened:
            try:
                title, content = self.detail_body("mail", view.opened, view.params())
                body += f"<h2>{esc(title)}</h2>{content}"
            except (OSError, sqlite3.Error, ValueError, KeyError, IndexError, OverflowError):
                body += '<p class="warning">Message indisponible ; vérifier les originaux.</p>'
        else:
            body += "<h2>Lecture</h2><p>Choisissez un message dans la liste.</p>"
        self.page("Gmail", body + "</section></div>")

    def selection_action(self, q: dict[str, list[str]]) -> None:
        view = MailQuery.parse(q)
        generation = index_generation(self.app.index)
        revision = int(one(q, "revision"))
        action = one(q, "action")
        opened = one(q, "open_id")
        if action != "clear" and generation != one(q, "generation"):
            raise ValueError("Index actualisé ; recharger la page")
        if not self.app.refresh_lock.acquire(blocking=False):
            raise ValueError("Indexation en cours ; réessayer après publication")
        try:
            if generation != index_generation(self.app.index):
                raise ValueError("Index actualisé ; recharger la page")
            if action == "export":
                actual, selected, stale = self.app.mail_selection.view(generation)
                if revision != actual or stale:
                    raise ValueError("Sélection obsolète ; actualiser la page")
                batches = export_batches(selected, EXPORT_LIMIT)
                index = int(one(q, "batch")) - 1
                if not 0 <= index < len(batches):
                    raise ValueError("Lot inconnu")
                name = f"gpb-mails-selection-{revision:04d}-lot-{index + 1:03d}.zip"
                self.export("mail", batches[index], limit=EXPORT_BATCH, filename=name)
                return
            if action == "clear":
                self.app.mail_selection.change(generation, revision, "clear", {}, ())
            else:
                if action not in {"save", "page", "all", "prev", "next", ""}:
                    raise ValueError("Action de sélection inconnue")
                with self.app.connection() as db:
                    page = selection_page(db, view, PAGE)
                    if list(page) != q.get("page_id", []):
                        raise ValueError("Résultats modifiés ; actualiser la page")
                    if opened and opened not in page:
                        raise ValueError("Message hors page")
                    if not action and not opened:
                        raise ValueError("Action manquante")
                    if action == "all":
                        page = selection_all(db, view)
                checked = list(page) if action == "page" else q.get("ids", [])
                mode = "all" if action == "all" else "page"
                self.app.mail_selection.change(generation, revision, mode, page, checked)
        finally:
            self.app.refresh_lock.release()
        params = view.params()
        if opened:
            params["open"] = opened
        if action in {"prev", "next"}:
            params["page"] = max(1, view.page + (-1 if action == "prev" else 1))
        self.redirect(self.url("mail", **params) + ("#reader" if opened else ""))

    def detail_url(self, key: str, context: dict[str, object] | None) -> str:
        if context is None:
            return self.url("mail/detail", id=key)
        return self.url("mail", **{**context, "open": key}) + "#reader"

    def detail(self, kind: str, key: str) -> None:
        title, body = self.detail_body(kind, key)
        self.page(title, body)

    def detail_body(
        self, kind: str, key: str, context: dict[str, object] | None = None
    ) -> tuple[str, str]:
        back = dict(context or {})
        back.pop("open", None)
        row = self.app.row(kind, key)
        identity = row["message_id"] if kind == "mail" else key
        with self.app.connection() as db:
            label_names, _ = label_display(self.app.state, db, LABELS)
            tags = db.execute(
                "SELECT tag FROM org.tags WHERE kind=? AND id=? ORDER BY tag", (kind, identity)
            ).fetchall()
            flags = db.execute(
                "SELECT favorite,unread FROM org.flags WHERE kind=? AND id=?", (kind, identity)
            ).fetchone()
        body = (
            '<a href="'
            f"{self.url(kind, **back)}"
            '">← Retour</a><p>'
            f"{esc(row['date'] or 'Date inconnue')}"
            " · "
            f"{human_size(row['size'])}"
            ' · <a href="'
            f"{esc(self.url(kind + '/raw', id=key))}"
            '">Télécharger original</a></p>'
        )
        form = (
            '<form class="bar" method="post" action="'
            f"{self.url('organize')}"
            '"><input type="hidden" name="kind" value="'
            f"{kind}"
            '"><input type="hidden" name="id" value="'
            f"{esc(key)}"
            '">'
        )
        if context is not None:
            form += hidden({**context, "return_workspace": 1})
        body += form + (
            '<button name="action" value="favorite">'
            f"{('Retirer favori' if flags and flags[0] else 'Ajouter favori')}"
            "</button>"
        )
        if kind == "mail":
            body += (
                '<button name="action" value="unread">'
                f"{('Marquer lu' if flags and flags[1] else 'Marquer non lu')}"
                " (local)</button>"
            )
        body += (
            '<input name="tag" maxlength="80" placeholder="Tag / album '
            'local"><button name="action" value="add">Ajouter</button><'
            'button name="action" value="remove">Retirer</button></form'
            ">"
        )
        body += "".join(f'<span class="pill">{esc(t[0])}</span>' for t in tags)
        if row["warning"]:
            body += f'<p class="warning">{esc(row["warning"])}</p>'
        if kind == "mail":
            plain_view: list[str] = []
            details: list[tuple[str, str, str, str, int, str]] = []
            _, _, safe, parts, warning = mime_parts(
                mail_bytes(self.app.roots[kind], row["path"], row["sha"], row["size"]),
                details=details,
                accept_html_render=True,
                plain_view=plain_view,
            )
            body += (
                "<p><strong>De :</strong> "
                f"{self.correspondent_link(row['sender'])}"
                "<br><strong>À :</strong> "
                f"{self.correspondent_link(row['recipient'])}"
                "</p>"
            )
            body += "".join(
                f'<span class="pill">{esc(label_names.get(x, x))}</span>'
                for x in json.loads(row["labels"])
            )
            body += reader_switch(safe, plain_view[0], self.app.accept_html_render)
            if warning:
                body += f'<p class="warning">{esc(warning)}</p>'
            body += "<h2>Pièces jointes</h2>"
            for n, (name, data) in enumerate(parts):
                mime = details[n][1]
                body += attachment_tools.card(
                    name,
                    mime,
                    len(data),
                    self.url("mail/attachment", id=key, part=n),
                    human_size,
                    preview_url=self.url("attachments/preview", id=key, part=n),
                )
            with self.app.connection() as db:
                related = db.execute(
                    (
                        "SELECT id,subject,date FROM mail WHERE latest=1 AND "
                        "thread=? AND id!=? AND thread!='' ORDER BY date LIMIT 100"
                    ),
                    (row["thread"], key),
                ).fetchall()
                versions = db.execute(
                    (
                        "SELECT id,observed FROM mail WHERE message_id=? AND id!=? "
                        "ORDER BY observed DESC"
                    ),
                    (identity, key),
                ).fetchall()
            body += "<h2>Conversation archivée</h2>" + "".join(
                (
                    '<p><a href="'
                    f"{esc(self.detail_url(str(r[0]), context))}"
                    '">'
                    f"{esc(r[1])}"
                    " · "
                    f"{esc(r[2][:10])}"
                    "</a></p>"
                )
                for r in related
            )
            body += "<h2>Autres versions</h2>" + "".join(
                (f'<p><a href="{esc(self.detail_url(str(r[0]), context))}">{esc(r[1])}</a></p>')
                for r in versions
            )
            body = (
                '<div class="mail-detail-workspace">'
                + body
                + attachment_tools.preview_dialog()
                + "</div><script>"
                + attachment_tools.ATTACHMENT_SCRIPT
                + "</script>"
            )
            return str(row["subject"] or "Message"), body
        else:
            mime = row["mime"]
            url = esc(self.url("photo/preview", id=key))
            if mime in INLINE_MEDIA and mime.startswith("image/"):
                body += f'<a href="{url}"><img class="preview" src="{url}" alt="Original"></a>'
            elif mime in INLINE_MEDIA and mime.startswith("video/"):
                body += f'<video class="preview" src="{url}" controls preload="metadata"></video>'
            elif mime in INLINE_MEDIA and mime.startswith("audio/"):
                body += f'<audio src="{url}" controls></audio>'
            else:
                body += "<p>Aperçu non pris en charge : original exportable.</p>"
            body += (
                "<p>"
                f"{esc(row['description'])}"
                "</p><p>"
                f"{esc(mime)}"
                " · "
                f"{esc(row['width'] or '?')}"
                " &times; "
                f"{esc(row['height'] or '?')}"
                " · SHA-256 : "
                f"{esc(row['sha'])}"
                '</p><p class="muted">Métadonnées historiques et relations '
                "Google selon le catalogue disponible.</p>"
            )
            return str(row["name"]), body

    def overview(self, path: str, q: dict[str, list[str]]) -> None:
        with self.app.connection() as db:
            if path == "takeout":
                rows = db.execute(
                    "SELECT * FROM operation ORDER BY started DESC LIMIT 200"
                ).fetchall()
                body = (
                    "<p>Historique local des opérations Photos. Ce registre "
                    "ancien ne prouve pas l&#39;exhaustivité des lots "
                    "Takeout.</p><table><tr><th>Opération</th><th>Début</th><th"
                    ">Fin</th><th>État</th></tr>"
                )
                body += "".join(
                    (
                        "<tr><td>"
                        f"{esc(r['command'])}"
                        "</td><td>"
                        f"{esc(r['started'])}"
                        "</td><td>"
                        f"{esc(r['finished'] or '-')}"
                        "</td><td>"
                        f"{esc(r['result'])}"
                        "</td></tr>"
                    )
                    for r in rows
                )
                self.page("Takeout", body + "</table>")
                return
            group = one(q, "by") or "sender"
            self.page("Stockage", storage_page(db, set(self.app.roots), self.url, group))

    def stream(self, source: IO[bytes], size: int, mime: str, name: str = "") -> None:
        start, end = 0, size - 1
        status = 200
        extra = {"Accept-Ranges": "none" if name else "bytes"}
        if self.headers.get("Range") and not name:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers["Range"])
            if not match or not any(match.groups()):
                self.headers_for(416, "text/plain", 0, extra={"Content-Range": f"bytes */{size}"})
                return
            if match[1]:
                start = int(match[1])
                end = min(end, int(match[2])) if match[2] else end
            else:
                start = max(0, size - int(match[2]))
            if start > end or start >= size:
                self.headers_for(416, "text/plain", 0, extra={"Content-Range": f"bytes */{size}"})
                return
            status = 206
            extra["Content-Range"] = f"bytes {start}-{end}/{size}"
        remaining = end - start + 1
        source.seek(start)
        self.headers_for(status, mime, remaining, name=name, extra=extra)
        while remaining:
            data = source.read(min(remaining, 1024**2))
            if not data:
                break
            self.wfile.write(data)
            remaining -= len(data)

    def download(self, path: str, q: dict[str, list[str]]) -> None:
        kind, action = path.split("/")
        row = self.app.row(kind, one(q, "id"))
        if kind == "mail":
            raw = mail_bytes(self.app.roots[kind], row["path"], row["sha"], row["size"])
            if action == "raw":
                self.send_data(raw, "application/octet-stream", name=row["id"] + ".eml")
            else:
                _, _, _, parts, _ = mime_parts(raw)
                i = int(one(q, "part"))
                if i < 0 or i >= len(parts):
                    raise ValueError("Pièce jointe inconnue")
                name, data = parts[i]
                self.send_data(data, "application/octet-stream", name=name)
        elif action == "thumb":
            try:
                self.send_data(self.app.thumbnail(row), "image/jpeg")
            except (OSError, ValueError, subprocess.SubprocessError):
                self.send_data(b"", "text/plain", status=404)
        else:
            with self.app.media(row) as source:
                if action == "preview" and row["mime"] in INLINE_MEDIA:
                    self.stream(source, row["size"], row["mime"])
                else:
                    sha = hashlib.sha256()
                    while block := source.read(1024**2):
                        sha.update(block)
                    if sha.hexdigest() != row["sha"]:
                        raise ValueError("Empreinte média incorrecte")
                    source.seek(0)
                    self.stream(source, row["size"], "application/octet-stream", row["name"])

    def export(
        self,
        kind: str,
        keys: list[str],
        *,
        limit: int = PAGE,
        filename: str = "gpb-selection.zip",
    ) -> None:
        keys = list(dict.fromkeys(keys))
        if not 0 < len(keys) <= limit:
            raise ValueError("Sélection vide ou trop grande")
        rows = [self.app.row(kind, key) for key in keys]
        if sum(r["size"] for r in rows) > EXPORT_LIMIT:
            raise ValueError("Exporter individuellement au-delà de 512 Mio")
        manifest = []
        with tempfile.TemporaryFile(dir=self.app.state) as out:
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as z:
                for n, row in enumerate(rows, 1):
                    prefix = f"{n:03d}/"
                    sidecar_entry = {}
                    if kind == "mail":
                        name = prefix + "message.eml"
                        z.writestr(
                            name,
                            mail_bytes(self.app.roots[kind], row["path"], row["sha"], row["size"]),
                        )
                    else:
                        name = prefix + "original-" + zip_name(row["name"])
                        digest = hashlib.sha256()
                        with (
                            self.app.media(row) as source,
                            z.open(name, "w", force_zip64=True) as dest,
                        ):
                            while block := source.read(1024**2):
                                digest.update(block)
                                dest.write(block)
                        if digest.hexdigest() != row["sha"]:
                            raise ValueError("Empreinte média incorrecte")
                        if row["sidecar"] and row["sidecar"].startswith("metadata/"):
                            with open_under(self.app.roots[kind], row["sidecar"]) as s:
                                metadata = read_bounded(s, SIDECAR_LIMIT)
                            z.writestr(prefix + "metadata.json", metadata)
                            sidecar_entry = {
                                "sidecar": prefix + "metadata.json",
                                "sidecar_sha256": hashlib.sha256(metadata).hexdigest(),
                            }
                    manifest.append(
                        {
                            "file": name,
                            "sha256": row["sha"],
                            "id": row["id"],
                            "size": row["size"],
                            **sidecar_entry,
                        }
                    )
                z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            size = out.tell()
            out.seek(0)
            self.stream(out, size, "application/zip", filename)


def one(q: dict[str, list[str]], key: str) -> str:
    return q.get(key, [""])[0]


class ExplorerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: Explorer, port: int) -> None:
        self.app = app
        self.slots = threading.BoundedSemaphore(8)
        super().__init__(("127.0.0.1", port), Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()
