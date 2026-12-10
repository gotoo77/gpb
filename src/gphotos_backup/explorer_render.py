"""Constrained mail formatting and a private, local rendering preference."""

from __future__ import annotations

import html
import re
import tomllib
from pathlib import Path

RICH_TAGS = frozenset(
    [
        "span",
        "center",
        "thead",
        "tbody",
        "tfoot",
        "caption",
        "small",
        "sup",
        "sub",
        "del",
        "ins",
        "font",
        "dl",
        "dt",
        "dd",
    ]
)
COLORS = frozenset(
    [
        "black",
        "white",
        "gray",
        "grey",
        "silver",
        "red",
        "green",
        "blue",
        "navy",
        "teal",
        "olive",
        "purple",
        "maroon",
        "orange",
        "yellow",
        "aqua",
        "fuchsia",
        "lime",
        "transparent",
    ]
)
STYLE_ENUM = {
    "text-align": {"left", "right", "center", "justify"},
    "vertical-align": {"top", "middle", "bottom", "baseline"},
    "font-weight": {"normal", "bold", "400", "500", "600", "700", "800"},
    "font-style": {"normal", "italic", "oblique"},
    "text-decoration": {"none", "underline", "line-through"},
    "white-space": {"normal", "pre-wrap", "pre-line"},
    "font-family": {"serif", "sans-serif", "monospace", "arial", "verdana", "georgia", "tahoma"},
    "border-collapse": {"collapse", "separate"},
}


def valid_style(key: str, value: str) -> bool:
    if key in STYLE_ENUM:
        return value in STYLE_ENUM[key]
    if key in {"color", "background-color"}:
        return value in COLORS or re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", value) is not None
    if key == "font-size":
        match = re.fullmatch(r"([0-9]{1,2})(px|pt)", value)
        return bool(match and 8 <= int(match[1]) <= 36)
    if key in {"width", "max-width"}:
        match = re.fullmatch(r"([0-9]{1,3})(%|px)", value)
        return bool(match and 1 <= int(match[1]) <= (100 if match[2] == "%" else 900))
    if key in {"padding", "padding-left", "padding-right", "padding-top", "padding-bottom"}:
        match = re.fullmatch(r"([0-9]{1,2})px", value)
        return value == "0" or bool(match and int(match[1]) <= 40)
    return False


def safe_attributes(tag: str, attrs: list[tuple[str, str | None]]) -> str:
    """Never copy arbitrary CSS or attributes. Reconstruct only allowed values."""
    styles: dict[str, str] = {}
    result: dict[str, str] = {}
    for key, raw in attrs[:64]:
        if raw is None or len(raw) > 4096:
            continue
        value = raw.strip().lower()
        if key == "style":
            for declaration in value.split(";")[:64]:
                prop, sep, val = declaration.partition(":")
                prop, val = prop.strip(), val.strip()
                if sep and valid_style(prop, val):
                    styles[prop] = val
        elif key == "align" and valid_style("text-align", value):
            styles["text-align"] = value
        elif key == "valign" and valid_style("vertical-align", value):
            styles["vertical-align"] = value
        elif key in {"color", "bgcolor"}:
            prop = "color" if key == "color" else "background-color"
            if valid_style(prop, value):
                styles[prop] = value
        elif key in {"colspan", "rowspan"} and tag in {"td", "th"}:
            if re.fullmatch(r"[0-9]{1,2}", value) and 1 <= int(value) <= 32:
                result[key] = str(int(value))
        elif key == "width" and tag in {"table", "td", "th"}:
            width = value + "px" if value.isascii() and value.isdecimal() else value
            if valid_style("width", width):
                styles["width"] = width
    if styles:
        result["style"] = ";".join(f"{key}:{value}" for key, value in styles.items())
    return "".join(f' {key}="{html.escape(value, quote=True)}"' for key, value in result.items())


def render_preference(state: Path) -> bool:
    from .explorer import open_under, read_bounded

    try:
        with open_under(state, "preferences.toml") as source:
            config = tomllib.loads(read_bounded(source, 16 * 1024).decode("utf-8"))
    except FileNotFoundError:
        return True
    value = config.get("accept_html_render", True)
    if not isinstance(value, bool):
        raise ValueError("accept_html_render doit être un booléen TOML")
    return value


RENDER_CSS = """
.mail-rich{background:#fff;color:#222;color-scheme:light;isolation:isolate;
 overflow:auto;max-width:100%;padding:12px;border-radius:4px}
.mail-rich table{width:auto;max-width:100%;border-collapse:collapse}
.mail-rich td,.mail-rich th{padding:4px;border:0;vertical-align:top}
.mail-rich tr:hover{background:transparent}
.mail-rich pre{white-space:pre-wrap;overflow-wrap:anywhere}
"""


def reader_switch(rich: str, plain: str, prefer_html: bool) -> str:
    """Both arguments are already sanitized by mime_parts; never pass raw HTML."""
    rich_checked = " checked" if prefer_html else ""
    plain_checked = "" if prefer_html else " checked"
    return (
        '<fieldset class="mail-render-switch"><legend>Affichage du message</legend>'
        '<input type="radio" name="gpb-render-mode" id="gpb-render-rich"'
        f'{rich_checked}><label for="gpb-render-rich">HTML</label> '
        '<input type="radio" name="gpb-render-mode" id="gpb-render-plain"'
        f'{plain_checked}><label for="gpb-render-plain">Texte brut</label>'
        '<p class="muted">Ressources externes bloquées. Libellés locaux observés.</p>'
        f'<div class="body mail-render-html">{rich or "(aucun texte affichable)"}</div>'
        f'<div class="body mail-render-plain">{plain or "(aucun texte affichable)"}</div>'
        "</fieldset>"
    )


RENDER_CSS += """
.mail-render-switch{border:0;padding:0;margin:12px 0;min-width:0}
.mail-render-switch legend{font-weight:600;margin-bottom:6px}
.mail-render-switch label{cursor:pointer;margin-right:12px}
.mail-render-switch input[type=radio]{accent-color:var(--accent);margin-right:5px}
.mail-render-switch .body{max-width:100%}
#gpb-render-rich:checked ~ .mail-render-plain{display:none}
#gpb-render-plain:checked ~ .mail-render-html{display:none}
"""
