from __future__ import annotations

import contextlib
import hashlib
import sqlite3
from email.message import EmailMessage
from pathlib import Path

import pytest

from gphotos_backup.explorer import mime_parts, search_sql
from gphotos_backup.explorer_attachments import FAMILIES, family_of, metadata
from gphotos_backup.explorer_audit import audit
from gphotos_backup.explorer_render import render_preference


def test_render_preferences_and_sanitized_rich_html(tmp_path: Path) -> None:
    assert render_preference(tmp_path) is True
    pref = tmp_path / "preferences.toml"
    pref.write_text("accept_html_render = false\n", encoding="utf-8")
    assert render_preference(tmp_path) is False
    pref.write_text('accept_html_render = "false"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        render_preference(tmp_path)
    msg = EmailMessage()
    msg.set_content("Texte simple <b>littéral</b>")
    msg.add_alternative(
        '<table width="100%"><tr><td colspan="2" bgcolor="#e0e0e0">'
        '<span style="color:#123456;font-size:16px;position:fixed;'
        'background-image:url(https://tracker.invalid);font-family:evil" '
        'onclick="evil()">Salut</span></td></tr></table>'
        '<script>bad()</script><a href="javascript:bad()">lien</a>'
        '<img src="https://tracker.invalid/pixel"><form action="/selection">'
        '<input name="action" value="all"></form>',
        subtype="html",
    )
    msg.add_attachment(b"code", maintype="application", subtype="octet-stream", filename="a.PY")
    raw = msg.as_bytes()
    _, text, rich, parts, _ = mime_parts(raw, accept_html_render=True)
    _, plain_text, plain, plain_parts, _ = mime_parts(raw, accept_html_render=False)
    assert text == plain_text and parts == plain_parts == [("a.PY", b"code")]
    assert 'class="mail-rich"' in rich and 'colspan="2"' in rich
    assert "color:#123456" in rich and "font-size:16px" in rich
    assert "background-color:#e0e0e0" in rich
    for forbidden in (
        "position:fixed",
        "tracker.invalid",
        "onclick",
        "<script",
        "javascript:",
        "<form",
        "<input",
        "font-family:evil",
    ):
        assert forbidden not in rich
    assert "Texte simple &lt;b&gt;littéral&lt;/b&gt;" in plain
    assert "Salut" not in plain and "<table" not in plain
    html_only = EmailMessage()
    html_only.set_content("<p>HTML <strong>seul</strong></p>", subtype="html")
    assert "HTML seul" in mime_parts(html_only.as_bytes(), accept_html_render=False)[2]


def test_source_code_extensions() -> None:
    for ext in ("c", "cpp", "h", "hpp", "py", "rs", "java", "sh", "bash", "go", "ts"):
        assert family_of(f"source.{ext.upper()}", "application/octet-stream") == "code"
        assert metadata(f"source.{ext}", "text/plain", b"data")[3] == "code"
    assert FAMILIES["code"][1] == "Code source"
    assert family_of("audio.mp3", "audio/mpeg") == "audio"
    assert family_of("archive.zip", "application/zip") == "archive"


def test_extension_inventory_readonly(tmp_path: Path) -> None:
    index = tmp_path / "index.sqlite3"
    with contextlib.closing(sqlite3.connect(index)) as db, db:
        db.executescript("""
            CREATE TABLE info(key TEXT,value TEXT);
            CREATE TABLE mail(id TEXT,latest INT,warning TEXT);
            CREATE TABLE mail_attachment(mail_id TEXT,extension TEXT,family TEXT,mime TEXT,
                                         sha TEXT,size INT);
            INSERT INTO info VALUES('indexed_at','2026-01-01');
            INSERT INTO mail VALUES('old',0,''),('a',1,''),('b',1,'warning');
            INSERT INTO mail_attachment VALUES
              ('old','py','code','text/plain','same',10),
              ('a','py','code','text/plain','same',10),
              ('b','py','code','application/octet-stream','same',10),
              ('b','','other','application/octet-stream','unknown',5);
        """)
    with contextlib.closing(sqlite3.connect(index)) as db:
        sql, args = search_sql("mail", "attachment:code", "", "", False, "date")
        rows = db.execute("SELECT t.id " + sql.split(" ORDER BY ")[0], args).fetchall()
        assert set(rows) == {("a",), ("b",)}
    before = hashlib.sha256(index.read_bytes()).digest()
    report = audit(index)
    assert report["occurrences_all"] == 4 and report["occurrences_latest"] == 3
    assert report["decoded_bytes_all"] == 35 and report["decoded_bytes_latest"] == 25
    assert report["messages_with_index_warnings"] == 1
    code = report["extensions"][0]
    assert code["extension"] == "py" and code["unique_sha256"] == 1
    assert code["latest_occurrences"] == 2 and len(code["types"]) == 2
    assert report["extensions"][1]["extension"] == ""
    assert hashlib.sha256(index.read_bytes()).digest() == before


def test_reader_switch_uses_one_mime_parse() -> None:
    from gphotos_backup.explorer_render import reader_switch

    msg = EmailMessage()
    msg.set_content("Texte original <script>non exécuté</script>")
    msg.add_alternative(
        '<p style="color:red">HTML riche</p><img src="https://tracker.invalid">'
        "<script>danger()</script>",
        subtype="html",
    )
    plain: list[str] = []
    _, _, rich, parts, _ = mime_parts(
        msg.as_bytes(),
        accept_html_render=True,
        plain_view=plain,
    )
    assert parts == [] and len(plain) == 1
    assert "HTML riche" in rich and "color:red" in rich
    assert "Texte original &lt;script&gt;" in plain[0]
    assert "HTML riche" not in plain[0]
    for prefer in (True, False):
        result = reader_switch(rich, plain[0], prefer)
        chosen = "rich" if prefer else "plain"
        assert f'id="gpb-render-{chosen}" checked' in result
        assert result.count(" checked>") == 1
        assert "tracker.invalid" not in result and "danger()" not in result
        assert "<script>" not in result
