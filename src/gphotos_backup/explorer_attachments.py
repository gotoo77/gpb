"""Derived attachment metadata, exact file filters and bounded local exports."""

from __future__ import annotations

import hashlib
import html
import io
import json
import re
import shlex
import sqlite3
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from .explorer_storage import exact_address
from .explorer_ux import index_generation

if TYPE_CHECKING:
    from .explorer_web import Handler

SCHEMA = """
CREATE TABLE mail_attachment(
 mail_id TEXT NOT NULL, part INTEGER NOT NULL, name TEXT NOT NULL,
 mime TEXT NOT NULL, extension TEXT NOT NULL, family TEXT NOT NULL,
 size INTEGER NOT NULL, sha TEXT NOT NULL, PRIMARY KEY(mail_id,part));
CREATE INDEX attachment_family ON mail_attachment(family,mail_id);
CREATE INDEX attachment_extension ON mail_attachment(extension,mail_id);
CREATE INDEX attachment_sha ON mail_attachment(sha);
"""

FAMILIES = {
    "audio": ("🎵", "Audio"),
    "image": ("🖼️", "Images"),
    "video": ("🎬", "Vidéos"),
    "document": ("📄", "Documents"),
    "spreadsheet": ("📊", "Tableurs"),
    "presentation": ("📽️", "Présentations"),
    "archive": ("📦", "Archives"),
    "code": ("💻", "Code source"),
    "other": ("📎", "Autres"),
    "calendar": ("📅", "Calendriers"),
    "contact": ("👤", "Contacts"),
    "font": ("🔤", "Polices"),
    "game": ("🎮", "Jeux et replays"),
    "package": ("📦", "Paquets logiciels"),
    "signature": ("🔏", "Signatures"),
    "structured": ("📋", "Données structurées"),
}
EXTENSIONS = {
    "audio": "mp3 wav wave flac ogg oga opus m4a aac wma aif aiff mid midi amr mka ds2 dss",
    "image": "jpg jpeg png gif webp heic heif avif bmp tif tiff svg ico psd xcf eps",
    "video": "mp4 mkv avi mov webm mpeg mpg m4v 3gp wmv mpe",
    "document": "pdf doc docx odt rtf txt md epub html htm pages",
    "spreadsheet": "xls xlsx ods csv tsv xlsm xltx xltm xlsb",
    "presentation": "ppt pptx odp pps ppsx ppsm pptm pot potx potm",
    "archive": "zip rar 7z tar gz bz2 xz tgz",
    "code": (
        "c cc cpp cxx h hh hpp hxx inl py pyw pyi rs java kt kts sh bash zsh fish go "
        "js jsx ts tsx cs fs fsx rb php pl pm lua swift sql asm s pas f f90 r jl "
        "scala clj cljs groovy gradle vb v vhdl sv zig nim dart ex exs ps1 bat cmd "
        "css"
    ),
    "calendar": "ics vcs",
    "contact": "vcf vcard",
    "font": "ttf otf woff woff2",
    "game": "sc2replay sc2map",
    "package": "whl",
    "signature": "p7s",
    "structured": "xml json yaml yml toml smil",
}
EXTENSION_FAMILY = {
    ext: family for family, extensions in EXTENSIONS.items() for ext in extensions.split()
}
MIME_FAMILY = {
    "application/pdf": "document",
    "application/msword": "document",
    "application/rtf": "document",
    "application/zip": "archive",
    "application/gzip": "archive",
    "application/x-7z-compressed": "archive",
    "application/x-rar-compressed": "archive",
    "application/vnd.rar": "archive",
    "application/vnd.ms-powerpoint": "presentation",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "presentation",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": "presentation",
    "application/vnd.oasis.opendocument.presentation": "presentation",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "document",
    "application/vnd.oasis.opendocument.text": "document",
    "application/vnd.ms-excel": "spreadsheet",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "spreadsheet",
    "application/vnd.oasis.opendocument.spreadsheet": "spreadsheet",
    "text/calendar": "calendar",
    "application/ics": "calendar",
    "text/vcard": "contact",
    "text/x-vcard": "contact",
    "application/vcard": "contact",
    "application/pkcs7-signature": "signature",
    "application/x-pkcs7-signature": "signature",
    "application/pgp-signature": "signature",
    "application/font-sfnt": "font",
    "application/font-woff": "font",
    "application/json": "structured",
    "application/xml": "structured",
    "text/xml": "structured",
    "application/smil+xml": "structured",
    "text/x-python": "code",
    "text/x-c": "code",
    "text/x-shellscript": "code",
    "text/css": "code",
    "text/javascript": "code",
    "application/javascript": "code",
    "image/vnd.adobe.photoshop": "image",
}
PREVIEW_MIME = frozenset(
    {
        "audio/mpeg",
        "audio/wav",
        "audio/x-wav",
        "audio/ogg",
        "audio/flac",
        "audio/mp4",
        "audio/webm",
        "audio/aac",
        "video/mp4",
        "video/webm",
        "video/ogg",
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "image/bmp",
        "image/avif",
    }
)
MAX_FILES = 100_000
PAGE_SIZE = 50
BATCH_FILES = 500
BATCH_BYTES = 512 * 1024**2


def extension(name: str) -> str:
    suffix = PurePosixPath(name.replace("\\", "/")).suffix.lower().lstrip(".")
    return suffix if re.fullmatch(r"[a-z0-9]{1,16}", suffix) else ""


def family_from_metadata(ext: str, mime: str) -> str:
    """Classify stored metadata; never inspect or execute the payload."""
    mime = mime.partition(";")[0].strip().lower()
    prefix = mime.split("/", 1)[0]
    if prefix in {"audio", "image", "video", "font"}:
        return prefix
    return EXTENSION_FAMILY.get(ext.lower(), MIME_FAMILY.get(mime, "other"))


def family_of(name: str, mime: str) -> str:
    return family_from_metadata(extension(name), mime)


def metadata(name: str, mime: str, data: bytes) -> tuple[str, str, str, str, int, str]:
    return (
        name,
        mime,
        extension(name),
        family_of(name, mime),
        len(data),
        hashlib.sha256(data).hexdigest(),
    )


def available(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_attachment'"
        ).fetchone()
        is not None
    )


def glyph(family: str) -> str:
    return FAMILIES.get(family, FAMILIES["other"])[0]


def icons_for(db: sqlite3.Connection, keys: list[str]) -> dict[str, str]:
    if not keys or not available(db):
        return {}
    marks = ",".join("?" for _ in keys)
    found: dict[str, list[str]] = {}
    for key, family in db.execute(
        f"SELECT DISTINCT mail_id,family FROM mail_attachment WHERE mail_id IN ({marks}) "
        "ORDER BY family",
        keys,
    ):
        found.setdefault(key, []).append(glyph(family))
    return {key: " ".join(icons) for key, icons in found.items()}


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def first(q: dict[str, list[str]], key: str) -> str:
    return q.get(key, [""])[0]


def filters(q: dict[str, list[str]]) -> dict[str, str]:
    values = {
        k: first(q, k).strip()
        for k in (
            "family",
            "ext",
            "mime",
            "name",
            "address",
            "after",
            "before",
            "minimum",
            "unique",
            "mail_q",
            "mail_label",
            "mail_tag",
            "mail_favorite",
        )
    }
    if values["family"] not in {"", *FAMILIES}:
        raise ValueError("Famille inconnue")
    values["ext"] = values["ext"].lower().lstrip(".")
    if values["ext"] and not re.fullmatch(r"[a-z0-9]{1,16}", values["ext"]):
        raise ValueError("Extension invalide")
    values["mime"] = values["mime"].lower()
    if values["mime"] and not re.fullmatch(r"[a-z0-9.+-]+/[a-z0-9.+-]+", values["mime"]):
        raise ValueError("Type MIME invalide")
    if len(values["name"]) > 256 or len(values["mime"]) > 128:
        raise ValueError("Filtre trop long")
    if values["address"]:
        address = exact_address(values["address"])
        if not address:
            raise ValueError("Adresse invalide")
        values["address"] = address
    for k in ("after", "before"):
        if values[k]:
            values[k] = date.fromisoformat(values[k]).isoformat()
    if values["minimum"] and not re.fullmatch(r"[0-9]{1,6}", values["minimum"]):
        raise ValueError("Taille minimale entière en Ko attendue")
    values["unique"] = "1" if values["unique"] == "1" else ""
    values["mail_favorite"] = "1" if values["mail_favorite"] == "1" else ""
    if len(values["mail_q"]) > 1024 or any(
        len(values[k]) > 1024 for k in ("mail_label", "mail_tag")
    ):
        raise ValueError("Contexte Gmail trop long")
    return values


def file_rows(db: sqlite3.Connection, values: dict[str, str]) -> list[sqlite3.Row]:
    from .explorer import search_sql
    from .explorer_storage import address_filter

    conditions = ["t.latest=1"]
    args: list[object] = []
    for k, column in (("family", "family"), ("ext", "extension"), ("mime", "mime")):
        if values[k]:
            conditions.append(f"a.{column}=?")
            args.append(values[k])
    if values["name"]:
        conditions.append("instr(lower(a.name),lower(?))>0")
        args.append(values["name"])
    if values["address"]:
        clause, arg = address_filter("with", values["address"])
        conditions.append(clause)
        args.append(arg)
    for key, op in (("after", ">="), ("before", "<")):
        if values[key]:
            conditions.append(f"t.date!='' AND t.date {op} ?")
            args.append(values[key])
    if values["minimum"]:
        conditions.append("a.size>=?")
        args.append(int(values["minimum"]) * 1000)
    if any(values[k] for k in ("mail_q", "mail_label", "mail_tag", "mail_favorite")):
        scope, scope_args = search_sql(
            "mail",
            values["mail_q"],
            values["mail_label"],
            values["mail_tag"],
            values["mail_favorite"] == "1",
            "date",
        )
        conditions.append("t.id IN(SELECT t.id " + scope.split(" ORDER BY ")[0] + ")")
        args.extend(scope_args)
        # A mail match is not a file match: retain the attachment predicates on this file.
        for term in shlex.split(values["mail_q"]):
            field, _, value = term.partition(":")
            if field == "attachment":
                conditions.append("a.family=?")
                args.append(value)
            elif field == "filename":
                conditions.append("a.extension=?")
                args.append(value.lower().lstrip("."))
    rows = db.execute(
        "SELECT a.*,t.date,t.subject,t.sender,t.path,t.sha AS eml_sha,t.size AS eml_size "
        "FROM mail_attachment a JOIN mail t ON t.id=a.mail_id WHERE "
        + " AND ".join(conditions)
        + " ORDER BY t.date DESC,a.mail_id,a.part LIMIT ?",
        [*args, MAX_FILES + 1],
    ).fetchall()
    if len(rows) > MAX_FILES:
        raise ValueError("Trop de fichiers ; affiner les filtres")
    return rows


def group_files(rows: list[sqlite3.Row], unique: bool) -> list[list[sqlite3.Row]]:
    groups: dict[str, list[sqlite3.Row]] = {}
    if unique:
        for row in rows:
            groups.setdefault(str(row["sha"]), []).append(row)
        return list(groups.values())
    return [[row] for row in rows]


def batches(groups: list[list[sqlite3.Row]]) -> list[list[list[sqlite3.Row]]]:
    output: list[list[list[sqlite3.Row]]] = []
    current: list[list[sqlite3.Row]] = []
    total = 0
    for group in groups:
        size = int(group[0]["size"])
        if not 0 <= size <= BATCH_BYTES:
            raise ValueError("Fichier hors limite d'export")
        if current and (len(current) >= BATCH_FILES or total + size > BATCH_BYTES):
            output.append(current)
            current, total = [], 0
        current.append(group)
        total += size
    if current:
        output.append(current)
    return output


def signature(rows: list[sqlite3.Row], values: dict[str, str]) -> str:
    digest = hashlib.sha256(json.dumps(values, sort_keys=True).encode())
    for row in rows:
        digest.update(json.dumps([row["mail_id"], row["part"], row["sha"]]).encode())
    return digest.hexdigest()


def fetch(handler: Handler, row: sqlite3.Row) -> bytes:
    from .explorer import mail_bytes, mime_parts

    raw = mail_bytes(handler.app.roots["mail"], row["path"], row["eml_sha"], row["eml_size"])
    _, _, _, parts, _ = mime_parts(raw)
    part = int(row["part"])
    if not 0 <= part < len(parts):
        raise ValueError("Partie MIME introuvable")
    name, data = parts[part]
    if name != row["name"] or metadata(name, row["mime"], data)[4:] != (row["size"], row["sha"]):
        raise ValueError("Intégrité pièce jointe non confirmée")
    return data


def select_html(name: str, selected: str, choices: list[tuple[str, str]]) -> str:
    result = f'<select name="{e(name)}">'
    for key, title in choices:
        mark = " selected" if selected == key else ""
        result += f'<option value="{e(key)}"{mark}>{e(title)}</option>'
    return result + "</select>"


def card(
    name: str,
    mime: str,
    size: int,
    link: str,
    human_size: Callable[[int], str],
    *,
    preview_url: str = "",
) -> str:
    family = family_of(name, mime)
    fmt = extension(name).upper() or mime
    return (
        '<div class="card mail-attachment-card">'
        f"<strong>{glyph(family)} {e(fmt)}</strong> · {e(human_size(size))}<br>"
        f'<span>{e(name)}</span><div class="attachment-actions">'
        f'<a href="{e(link)}" download title="Télécharger" aria-label="Télécharger">'
        f"{icon('download')} Télécharger</a>"
        + preview_link(name, mime, preview_url)
        + "</div></div>"
    )


def preview_link(name: str, mime: str, url: str) -> str:
    if not url or mime not in PREVIEW_MIME:
        return ""
    kind = mime.split("/", 1)[0]
    symbol = icon("image" if kind == "image" else "play")
    return (
        f'<a href="{e(url)}" data-preview="{e(kind)}" data-name="{e(name)}" '
        f'title="Aperçu" aria-label="Aperçu">{symbol}</a>'
    )


def preview_dialog() -> str:
    return (
        '<dialog class="attachment-dialog" id="attachment-preview">'
        '<div class="attachment-tools"><h2>Aperçu</h2>'
        '<form method="dialog"><button aria-label="Fermer">✕ Fermer</button></form></div>'
        '<div class="preview-content"></div></dialog>'
    )


PAGE_SIZES = (50, 100, 250, 500)
SORTS = {
    "date": "Plus récents",
    "old": "Plus anciens",
    "size": "Plus volumineux",
    "small": "Plus petits",
    "name": "Nom",
    "type": "Type / format",
}

ATTACHMENT_CSS = """
main:has(.attachment-workspace){max-width:none;padding:12px 24px}
.attachment-workspace .filter-grid{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}
.attachment-workspace .filter-grid input,.attachment-workspace .filter-grid select{width:100%}
.attachment-tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:12px 0}
.attachment-tools select{width:auto;min-width:80px}
.attachment-tools button{white-space:nowrap}
.attachment-scroll{overflow:auto;max-height:65vh;min-height:100px}
.attachment-table{min-width:620px;table-layout:fixed;width:100%;
 border-collapse:separate;border-spacing:0}
.attachment-table thead th{position:sticky;top:0;z-index:1;
 background:Canvas;color:CanvasText;white-space:nowrap;overflow-wrap:normal;
 border-bottom:1px solid var(--border)}
.attachment-table th,.attachment-table td{padding:9px;overflow-wrap:anywhere}
.attachment-table .check-cell{width:46px;padding:6px;text-align:center;
 white-space:nowrap;overflow-wrap:normal}
.attachment-table .file-cell{width:38%}.attachment-table .size-cell{width:116px}
.attachment-sort{font:inherit;font-weight:600;white-space:nowrap;
 padding:4px 6px;border:1px solid var(--border);border-radius:5px;
 background:Canvas;color:CanvasText}
.attachment-sort:hover{border-color:var(--accent)}
.attachment-table .action-cell{width:120px}.attachment-table .size-cell{white-space:nowrap}
.attachment-actions{display:flex;gap:10px;align-items:center;white-space:nowrap}
.attachment-actions a{display:inline-flex;align-items:center;justify-content:center;
 min-width:32px;min-height:32px;border:1px solid var(--border);border-radius:6px}
.attachment-actions svg{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.7}
.attachment-dialog{width:min(760px,92vw);max-height:85vh;overflow:auto;
 color:CanvasText;background:Canvas;border:1px solid var(--border);border-radius:12px}
.attachment-dialog::backdrop{background:rgba(0,0,0,.90)}
.attachment-dialog h2{margin:0;overflow-wrap:anywhere}
.attachment-dialog .preview-content{padding:12px 0;text-align:center}
.attachment-dialog audio{width:100%}.attachment-dialog video,.attachment-dialog img{
 max-width:100%;max-height:60vh}
.attachment-dialog .export-option{border:1px solid var(--border);padding:10px;margin:10px 0;
 border-radius:8px}
.attachment-dialog .bar{flex-wrap:wrap}
.attachment-workspace .count{font-variant-numeric:tabular-nums}
@media(max-width:700px){main:has(.attachment-workspace){padding:10px}.attachment-scroll{
 max-height:60vh}.attachment-table .action-cell{width:100px}}
"""

# Fixed script, authorized by its exact CSP hash. No network request except media
# elements pointing to the existing, server-validated local preview endpoint.
ATTACHMENT_SCRIPT = """(()=>{
const root=document.querySelector('.attachment-workspace,.mail-detail-workspace');
if(!root)return;
const rich=document.getElementById('gpb-render-rich');
const plain=document.getElementById('gpb-render-plain');
if(rich&&plain){
 // Session state is local to this tab and server session. No message content is stored.
 const key='gpb-render-mode:'+location.pathname.split('/')[1];
 try{
  const saved=sessionStorage.getItem(key);
  if(saved==='html')rich.checked=true;
  if(saved==='plain')plain.checked=true;
 }catch(_err){/* CSS radios still work without storage. */}
 const remember=()=>{
  try{sessionStorage.setItem(key,plain.checked?'plain':'html');}catch(_err){}
 };
 rich.addEventListener('change',remember);plain.addEventListener('change',remember);
}
const preview=document.getElementById('attachment-preview');
if(!preview)return;
const content=preview.querySelector('.preview-content');
const caption=preview.querySelector('h2');
const closeMedia=()=>{
 for(const el of content.querySelectorAll('audio,video')){
  el.pause();el.removeAttribute('src');el.load();
 }
 content.replaceChildren();
};
preview.addEventListener('close',closeMedia);
root.addEventListener('click',ev=>{
 const link=ev.target.closest('a[data-preview]');
 if(!link||!preview.showModal)return;
 const kind=link.dataset.preview;
 if(!['audio','video','image'].includes(kind))return;
 const url=new URL(link.href,location.href);
 if(url.origin!==location.origin)return;
 ev.preventDefault();closeMedia();
 caption.textContent=link.dataset.name;
 const media=document.createElement(kind==='image'?'img':kind);
 if(kind!=='image'){media.controls=true;media.preload='metadata';}
 else media.alt=link.dataset.name;
 media.src=url.href;content.append(media);preview.showModal();
});
const plan=document.getElementById('attachment-export');
if(plan&&plan.showModal){plan.removeAttribute('open');plan.showModal();}
const form=document.getElementById('attachment-select');
if(!form)return;
const boxes=[...form.querySelectorAll('input[name=checked]:not(:disabled)')];
const toggle=document.getElementById('attachment-toggle');
const count=document.getElementById('attachment-live-count');
const update=()=>{
 const checked=boxes.filter(box=>box.checked);
 const n=Number(form.dataset.otherCount)+checked.length;
 const size=Number(form.dataset.otherBytes)+checked.reduce((s,b)=>s+Number(b.dataset.size),0);
 count.textContent=n.toLocaleString('fr-FR')+' fichiers · '+(size/1000000).toFixed(2)+' Mo';
 toggle.checked=checked.length===boxes.length&&boxes.length>0;
 toggle.indeterminate=checked.length>0&&checked.length<boxes.length;
};
form.addEventListener('change',update);
toggle.addEventListener('change',()=>{for(const box of boxes)box.checked=toggle.checked;update();});
update();
})();"""


def csp_hash() -> str:
    import base64

    return base64.b64encode(hashlib.sha256(ATTACHMENT_SCRIPT.encode()).digest()).decode()


def icon(name: str) -> str:
    paths = {
        "download": '<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',
        "play": '<circle cx="12" cy="12" r="9"/><path d="m10 8 6 4-6 4z"/>',
        "image": '<rect x="3" y="3" width="18" height="18" rx="2"/>'
        '<circle cx="9" cy="9" r="2"/><path d="m3 17 5-5 4 4 4-5 5 6"/>',
    }
    return '<svg viewBox="0 0 24 24" aria-hidden="true">' + paths[name] + "</svg>"


def group_key(group: list[sqlite3.Row], unique: bool) -> str:
    row = group[0]
    return str(row["sha"]) if unique else f"{row['mail_id']}:{row['part']}"


def group_size(group: list[sqlite3.Row]) -> int:
    return int(group[0]["size"])


def view_options(q: dict[str, list[str]]) -> tuple[str, int, int]:
    sort = first(q, "sort") or "date"
    per_page = int(first(q, "per_page") or PAGE_SIZE)
    if sort not in SORTS or per_page not in PAGE_SIZES:
        raise ValueError("Affichage inconnu")
    return sort, per_page, max(1, int(first(q, "page") or 1))


def ordered_groups(rows: list[sqlite3.Row], unique: bool, sort: str) -> list[list[sqlite3.Row]]:
    groups = group_files(rows, unique)
    if sort == "old":
        groups.sort(key=lambda g: str(g[0]["date"]))
    elif sort in {"size", "small"}:
        groups.sort(key=group_size, reverse=sort == "size")
    elif sort == "name":
        groups.sort(key=lambda g: str(g[0]["name"]).casefold())
    elif sort == "type":
        groups.sort(key=lambda g: (str(g[0]["family"]), str(g[0]["extension"])))
    return groups


def page_groups(
    groups: list[list[sqlite3.Row]], per_page: int, number: int
) -> tuple[list[list[sqlite3.Row]], int, int]:
    last = max(1, (len(groups) + per_page - 1) // per_page)
    number = min(number, last)
    return groups[(number - 1) * per_page : number * per_page], number, last


def form_fields(values: Mapping[str, object]) -> str:
    return "".join(f'<input type="hidden" name="{e(k)}" value="{e(v)}">' for k, v in values.items())


def display_values(sort: str, per_page: int, number: int) -> dict[str, object]:
    return {"sort": sort, "per_page": per_page, "page": number}


def selection_scope(generation: str, sig: str) -> str:
    return generation + ":" + sig


def group_map(groups: list[list[sqlite3.Row]], unique: bool) -> dict[str, int]:
    return {group_key(g, unique): group_size(g) for g in groups}


def selected_groups(
    groups: list[list[sqlite3.Row]], unique: bool, selected: dict[str, int]
) -> list[list[sqlite3.Row]]:
    result = [g for g in groups if group_key(g, unique) in selected]
    if group_map(result, unique) != selected:
        raise ValueError("Sélection différente de la recherche ; actualiser")
    return result


def export_dialog(
    handler: Handler,
    fields: dict[str, object],
    scopes: list[tuple[str, str, list[list[sqlite3.Row]]]],
    human_size: Callable[[int], str],
) -> str:
    body = (
        '<dialog class="attachment-dialog" id="attachment-export" open>'
        '<div class="attachment-tools"><h2>Exporter les pièces jointes</h2>'
        '<form method="dialog"><button aria-label="Fermer">✕ Fermer</button></form></div>'
        "<p>Les ZIP contiennent les fichiers décodés et leur manifeste SHA-256. "
        "Les gros exports sont découpés automatiquement.</p>"
    )
    for scope, title, groups in scopes:
        lots = batches(groups)
        size = human_size(sum(group_size(g) for g in groups))
        body += (
            f'<div class="export-option"><strong>{e(title)}</strong> · '
            f"{len(groups):,} fichiers · {e(size)}"
        )
        if lots:
            body += (
                f'<form class="bar" method="post" action="{e(handler.url("attachments/export"))}">'
            )
            body += form_fields({**fields, "scope": scope})
            if len(lots) > 1:
                choices = [
                    (
                        str(i),
                        f"{i}/{len(lots)} · {len(lot)} fichiers · "
                        + human_size(sum(group_size(g) for g in lot)),
                    )
                    for i, lot in enumerate(lots, 1)
                ]
                body += "<label>Lot ZIP " + select_html("batch", "1", choices) + "</label>"
            else:
                body += form_fields({"batch": 1})
            body += '<button class="primary">Télécharger le ZIP</button></form>'
            if len(lots) > 1:
                body += f"<small>{len(lots)} lots à télécharger séparément.</small>"
        else:
            body += "<p><small>Aucun fichier.</small></p>"
        body += "</div>"
    return body + "</dialog>"


def pagination(number: int, last: int, per_page: int, count: int) -> str:
    start = (number - 1) * per_page + 1 if count else 0
    end = min(number * per_page, count)
    body = '<div class="attachment-tools" aria-label="Pagination">'
    for target, label, title, disabled in (
        (1, "«", "Première page", number == 1),
        (number - 1, "←", "Page précédente", number == 1),
    ):
        mark = " disabled" if disabled else ""
        body += (
            f'<button name="action" value="nav:{target}" title="{title}" '
            f'aria-label="{title}"{mark}>{label}</button>'
        )
    body += f"<strong>Page {number}/{last}</strong> · {start:,} à {end:,} sur {count:,}"
    for target, label, title, disabled in (
        (number + 1, "→", "Page suivante", number == last),
        (last, "»", "Dernière page", number == last),
    ):
        mark = " disabled" if disabled else ""
        body += (
            f'<button name="action" value="nav:{target}" title="{title}" '
            f'aria-label="{title}"{mark}>{label}</button>'
        )
    return body + "</div>"


def page(handler: Handler, q: dict[str, list[str]]) -> None:
    from .explorer_web import human_size

    if "mail" not in handler.app.roots:
        handler.page("Pièces jointes", "<p>Archive Gmail non configurée.</p>")
        return
    values = filters(q)
    generation = index_generation(handler.app.index)
    with handler.app.connection() as db:
        if not available(db):
            handler.page("Pièces jointes", "<p>Actualisez les index depuis l'accueil.</p>")
            return
        rows = file_rows(db, values)
        totals = db.execute(
            "SELECT family,count(*),sum(a.size) FROM mail_attachment a "
            "JOIN mail t ON t.id=a.mail_id WHERE t.latest=1 GROUP BY family ORDER BY family"
        ).fetchall()
        uncertain = db.execute(
            "SELECT count(*) FROM mail WHERE latest=1 AND warning!=''"
        ).fetchone()[0]
    if generation != index_generation(handler.app.index):
        raise ValueError("Index actualisé ; relancer la recherche")
    unique = values["unique"] == "1"
    sig = signature(rows, values)
    scope = selection_scope(generation, sig)
    revision, selected, stale = handler.app.attachment_selection.view(scope)
    sort, per_page, number = view_options(q)
    groups = ordered_groups(rows, unique, sort)
    visible, number, last = page_groups(groups, per_page, number)
    current = group_map(visible, unique)
    display = display_values(sort, per_page, number)
    fields: dict[str, object] = {
        **values,
        **display,
        "generation": generation,
        "signature": sig,
        "revision": revision,
    }
    body = '<div class="attachment-workspace"><div class="bar" style="flex-wrap:wrap">'
    for family, count, size in totals:
        href = handler.url("attachments", family=family, per_page=per_page, sort=sort)
        body += (
            f'<a class="pill" href="{e(href)}">{glyph(family)} '
            f"{e(FAMILIES[family][1])} · {count} · {e(human_size(size))}</a>"
        )
    body += "</div><p>Volumes décodés, pas le quota Gmail. Dernières versions uniquement.</p>"
    body += f'<form class="filter-grid" action="{e(handler.url("attachments"))}">'
    body += form_fields({"sort": sort, "per_page": per_page})
    mail_scope = {k: values[k] for k in ("mail_q", "mail_label", "mail_tag", "mail_favorite")}
    if any(mail_scope.values()):
        body += (
            "<p>Contexte Gmail actif : "
            f"{e(values['mail_q'] or 'libellé / organisation locale')} · "
            f'<a href="{e(handler.url("attachments"))}">Retirer le contexte</a></p>'
        )
        body += form_fields(mail_scope)
    body += (
        "<label>Famille"
        + select_html(
            "family",
            values["family"],
            [
                ("", "Tous"),
                *((k, f"{ic} {title}") for k, (ic, title) in FAMILIES.items()),
            ],
        )
        + "</label>"
    )
    for key, title, placeholder in (
        ("ext", "Extension", "mp3"),
        ("mime", "MIME déclaré", "audio/mpeg"),
        ("name", "Nom contient", "démo"),
        ("address", "Correspondant", "adresse@exemple.fr"),
        ("after", "Depuis (inclus)", ""),
        ("before", "Avant (exclu)", ""),
        ("minimum", "Taille minimale (Ko)", "1000"),
    ):
        kind = "date" if key in {"after", "before"} else "text"
        body += (
            f'<label>{title}<input type="{kind}" name="{key}" '
            f'value="{e(values[key])}" placeholder="{placeholder}"></label>'
        )
    checked = " checked" if unique else ""
    body += (
        f'<label>Fichiers uniques (SHA-256)<input type="checkbox" name="unique" '
        f'value="1"{checked}></label><button class="primary">Rechercher</button></form>'
    )
    body += (
        f"<p><strong>{len(groups):,} fichiers</strong> · {len(rows):,} occurrences · "
        f"{e(human_size(sum(group_size(g) for g in groups)))}</p>"
    )
    body += (
        f"<small>{uncertain} messages ont un avertissement d&#39;indexation ou de métadonnées. "
        "Les parties MIME imbriquées non extraites et fichiers inconnus peuvent manquer.</small>"
    )
    if stale:
        body += (
            '<p class="warning">Une sélection appartient à une autre recherche ou '
            "génération. Videz-la pour sélectionner ici ; export page et tous possibles.</p>"
        )
    other = {key: size for key, size in selected.items() if key not in current} if not stale else {}
    count = 0 if stale else len(selected)
    size = 0 if stale else sum(selected.values())
    action = e(handler.url("attachments/select"))
    body += (
        f'<form id="attachment-select" method="post" action="{action}" '
        f'data-other-count="{len(other)}" data-other-bytes="{sum(other.values())}">'
    )
    body += form_fields(fields)
    blocked = " disabled" if stale else ""
    body += (
        '<div class="attachment-tools"><label><input id="attachment-toggle" '
        f'type="checkbox" aria-label="Sélectionner la page"{blocked}> '
        "Sélectionner la page</label> "
        f'<strong id="attachment-live-count" class="count">{count:,} fichiers · '
        f"{e(human_size(size))}</strong>"
    )
    if not stale:
        body += '<button name="action" value="save">Enregistrer</button>'
    if selected:
        body += '<button name="action" value="clear">Vider la sélection</button>'
    if groups:
        body += (
            '<button class="primary" name="action" value="prepare">'
            "Exporter / Tout télécharger (ZIP)</button>"
        )
    body += "</div><small>La navigation et Exporter enregistrent les cases de la page. "
    body += "Enregistrez avant de modifier la recherche.</small>"
    body += '<div class="attachment-tools"><label>Tri '
    body += select_html("new_sort", sort, list(SORTS.items())) + "</label><label>Par page "
    body += select_html("new_size", str(per_page), [(str(n), str(n)) for n in PAGE_SIZES])
    body += '</label><button name="action" value="resize">Appliquer</button></div>'
    nav = pagination(number, last, per_page, len(groups))
    body += nav
    next_size_sort = "small" if sort == "size" else "size"
    size_direction = {"size": "descending", "small": "ascending"}.get(sort, "none")
    size_arrow = {"size": "&#8595;", "small": "&#8593;"}.get(sort, "&#8597;")
    size_title = (
        "Trier par taille croissante" if sort == "size" else "Trier par taille décroissante"
    )
    body += (
        '<div class="attachment-scroll"><table class="attachment-table"><thead><tr>'
        '<th class="check-cell" scope="col" aria-label="Sélection"></th>'
        '<th class="file-cell" scope="col">Fichier</th>'
        f'<th class="size-cell" scope="col" aria-sort="{size_direction}">'
        f'<button class="attachment-sort" name="action" value="sort:{next_size_sort}" '
        f'title="{size_title}">Taille {size_arrow}</button></th>'
        '<th scope="col">Mail</th><th class="action-cell" scope="col">Actions</th>'
        "</tr></thead><tbody>"
    )
    for i, group in enumerate(visible):
        r = group[0]
        key, part = r["mail_id"], r["part"]
        href = handler.url("mail/attachment", id=key, part=part)
        original = handler.url("mail/detail", id=key)
        mark = " checked" if not stale and group_key(group, unique) in selected else ""
        disabled = " disabled" if stale else ""
        body += (
            f'<tr><td class="check-cell"><input type="checkbox" name="checked" '
            f'value="{i}" data-size="{group_size(group)}"{mark}{disabled} '
            f'aria-label="Sélectionner {e(r["name"])}"></td>'
        )
        body += (
            f"<td>{glyph(r['family'])} <strong>{e(r['name'])}</strong><br>"
            f"<small>{e(r['extension'].upper() or r['mime'])} · "
            f"{len(group)} occurrence(s)</small></td>"
            f'<td class="size-cell">{e(human_size(r["size"]))}</td>'
            f'<td><a href="{e(original)}">{e(r["subject"] or "(sans sujet)")}</a>'
            f"<br><small>{e(r['date'][:10])}</small></td>"
            f'<td><div class="attachment-actions"><a href="{e(href)}" download '
            f'title="Télécharger" aria-label="Télécharger">{icon("download")}</a>'
        )
        body += preview_link(
            str(r["name"]),
            str(r["mime"]),
            handler.url("attachments/preview", id=key, part=part),
        )
        body += "</div></td></tr>"
    body += "</tbody></table></div>" + nav + "</form>"
    body += preview_dialog()
    if first(q, "show_export") == "1":
        scopes = [
            (
                "selected",
                "Sélection enregistrée",
                [] if stale else selected_groups(groups, unique, selected),
            ),
            ("page", "Page courante", visible),
            ("all", "Tous les résultats", groups),
        ]
        body += export_dialog(handler, fields, scopes, human_size)
    body += "</div><script>" + ATTACHMENT_SCRIPT + "</script>"
    handler.page("Pièces jointes", body)


def selection_action(handler: Handler, q: dict[str, list[str]]) -> None:
    values = filters(q)
    generation = first(q, "generation")
    sig = first(q, "signature")
    scope = selection_scope(generation, sig)
    action = first(q, "action")
    sort, per_page, number = view_options(q)
    revision = int(first(q, "revision"))
    if not handler.app.refresh_lock.acquire(blocking=False):
        raise ValueError("Indexation en cours")
    try:
        if generation != index_generation(handler.app.index):
            raise ValueError("Index actualisé ; relancer la recherche")
        with handler.app.connection() as db:
            rows = file_rows(db, values)
        if signature(rows, values) != sig:
            raise ValueError("Résultats différents ; relancer la recherche")
        unique = values["unique"] == "1"
        groups = ordered_groups(rows, unique, sort)
        visible, number, last = page_groups(groups, per_page, number)
        basket = handler.app.attachment_selection
        current_revision, _, stale = basket.view(scope)
        if revision != current_revision:
            raise ValueError("Sélection modifiée dans un autre onglet ; actualiser")
        if action == "clear":
            basket.change(scope, revision, "clear", {}, [])
        elif action in {"save", "prepare", "resize"} or action.startswith(("nav:", "sort:")):
            next_sort, next_size, next_number = sort, per_page, number
            if action == "resize":
                next_sort = first(q, "new_sort")
                next_size = int(first(q, "new_size"))
                if next_sort not in SORTS or next_size not in PAGE_SIZES:
                    raise ValueError("Affichage inconnu")
                next_number = 1
            elif action.startswith("sort:"):
                next_sort = action.split(":", 1)[1]
                if next_sort not in {"size", "small"}:
                    raise ValueError("Tri inconnu")
                next_number = 1
            elif action.startswith("nav:"):
                next_number = max(1, min(last, int(action.split(":", 1)[1])))
            if stale and action == "save":
                raise ValueError("Vider la sélection précédente")
            if not stale:
                indices = [int(value) for value in q.get("checked", [])]
                if len(indices) != len(set(indices)) or any(
                    not 0 <= i < len(visible) for i in indices
                ):
                    raise ValueError("Sélection hors page")
                basket.change(
                    scope,
                    revision,
                    "page",
                    group_map(visible, unique),
                    [group_key(visible[i], unique) for i in indices],
                )
            sort, per_page, number = next_sort, next_size, next_number
        else:
            raise ValueError("Action inconnue")
        params = {**values, **display_values(sort, per_page, number)}
        if action == "prepare":
            params["show_export"] = 1
        handler.redirect(handler.url("attachments", **params))
    finally:
        handler.app.refresh_lock.release()


def export(handler: Handler, q: dict[str, list[str]]) -> None:
    from .explorer_web import zip_name

    values = filters(q)
    generation = first(q, "generation")
    if not handler.app.refresh_lock.acquire(blocking=False):
        raise ValueError("Indexation en cours")
    try:
        if generation != index_generation(handler.app.index):
            raise ValueError("Index actualisé ; relancer la recherche")
        with handler.app.connection() as db:
            rows = file_rows(db, values)
        if signature(rows, values) != first(q, "signature"):
            raise ValueError("Résultats différents ; relancer la recherche")
        unique = values["unique"] == "1"
        sort, per_page, number = view_options(q)
        groups = ordered_groups(rows, unique, sort)
        export_scope = first(q, "scope") or "all"
        if export_scope == "selected":
            scope = selection_scope(generation, first(q, "signature"))
            revision, selected, stale = handler.app.attachment_selection.view(scope)
            if stale or revision != int(first(q, "revision")):
                raise ValueError("Sélection modifiée ; préparer de nouveau l'export")
            groups = selected_groups(groups, unique, selected)
        elif export_scope == "page":
            groups, _, _ = page_groups(groups, per_page, number)
        elif export_scope != "all":
            raise ValueError("Périmètre d'export inconnu")
        lots = batches(groups)
        n = int(first(q, "batch"))
        if not 1 <= n <= len(lots):
            raise ValueError("Lot inconnu")
        manifest = []
        with tempfile.TemporaryFile(dir=handler.app.state) as out:
            with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as z:
                for i, group in enumerate(lots[n - 1], 1):
                    row = group[0]
                    safe_name = zip_name(row["name"])
                    ext = row["extension"]
                    if ext and not safe_name.lower().endswith("." + ext):
                        safe_name = safe_name[: 150 - len(ext) - 1] + "." + ext
                    name = f"{i:04d}-{safe_name}"
                    data = fetch(handler, row)
                    z.writestr(name, data)
                    manifest.append(
                        {
                            "file": name,
                            "sha256": row["sha"],
                            "size": row["size"],
                            "origins": [
                                {
                                    "mail_id": r["mail_id"],
                                    "part": r["part"],
                                    "name": r["name"],
                                    "mime": r["mime"],
                                    "eml_sha256": r["eml_sha"],
                                }
                                for r in group
                            ],
                        }
                    )
                z.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "batch": n,
                            "batches": len(lots),
                            "filters": values,
                            "files": manifest,
                            "scope": export_scope,
                            "dedup_provenance": (
                                "indexed origins; representative verified at export"
                            ),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                )
            size = out.tell()
            out.seek(0)
            handler.stream(out, size, "application/zip", f"gpb-pieces-jointes-{n:03d}.zip")
    finally:
        handler.app.refresh_lock.release()


def preview(handler: Handler, q: dict[str, list[str]]) -> None:
    key, part = first(q, "id"), int(first(q, "part"))
    with handler.app.connection() as db:
        row = db.execute(
            "SELECT a.*,t.path,t.sha AS eml_sha,t.size AS eml_size FROM mail_attachment a "
            "JOIN mail t ON t.id=a.mail_id WHERE a.mail_id=? AND a.part=?",
            (key, part),
        ).fetchone()
    if row is None or row["mime"] not in PREVIEW_MIME:
        raise ValueError("Aperçu indisponible")
    data = fetch(handler, row)
    handler.stream(io.BytesIO(data), len(data), row["mime"])


ATTACHMENT_CSS += """
.mail-attachment-card{padding:10px;margin:6px 0;overflow-wrap:anywhere}
.mail-attachment-card .attachment-actions{margin-top:7px;flex-wrap:wrap}
.mail-attachment-card .attachment-actions a{padding:3px 8px;gap:6px}
"""
