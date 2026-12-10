from __future__ import annotations

import contextlib
import sqlite3

import pytest

from gphotos_backup import explorer_ux as ux


def test_selection_limits_and_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    selection = ux.MailSelection()
    selection.change("g", 0, "page", {"a": 10, "b": 20}, ["a"])
    rev, rows, stale = selection.view("g")
    assert rows == {"a": 10} and not stale
    selection.change("g", rev, "page", {"c": 30}, ["c"])
    rev, rows, _ = selection.view("g")
    assert rows == {"a": 10, "c": 30}
    with pytest.raises(ValueError):
        selection.change("g", rev - 1, "clear", {}, ())
    with pytest.raises(ValueError):
        selection.change("g", rev, "page", {"c": 30}, ["foreign"])
    assert selection.view("new")[2]
    with pytest.raises(ValueError):
        selection.change("new", rev, "all", {"z": 1}, ())
    selection.change("new", rev, "clear", {}, ())
    rev, _, stale = selection.view("new")
    assert not stale
    monkeypatch.setattr(ux, "MAX_SELECTION", 2)
    with pytest.raises(ValueError):
        selection.change("new", rev, "all", {"a": 10, "b": 20, "c": 30}, ())
    assert selection.view("new")[1] == {}
    monkeypatch.setattr(ux, "EXPORT_BATCH", 2)
    items = {"a": 40, "b": 40, "c": 20, "d": 90, "e": 20}
    batches = ux.export_batches(items, 100)
    assert [key for batch in batches for key in batch] == list(items)
    assert all(len(batch) <= 2 and sum(items[k] for k in batch) <= 100 for batch in batches)
    with pytest.raises(ValueError):
        ux.export_batches({"large": 101}, 100)


def test_label_tree_and_graphical_filters() -> None:
    tree = ux.label_tree(
        ["L1", "L2", "L3"],
        {"L1": "Achats", "L2": "Achats/Amazon", "L3": "Achats/<script>"},
        "L2",
        lambda key: "/mail?label=" + key,
    )
    assert "<details open>" in tree and 'aria-current="page"' in tree
    assert "label=L1" in tree and "label=L2" in tree and "label=L3" in tree
    assert "&lt;script&gt;" in tree and "<script>" not in tree
    query = ux.MailQuery.parse(
        {
            "q": ["facture"],
            "address": ["a@EXAMPLE.INVALID"],
            "direction": ["with"],
            "after": ["2025-01-01"],
            "larger": ["5M"],
            "attachment": ["1"],
            "label": ["L1"],
            "open": ["id"],
            "page": ["2"],
        }
    )
    assert query.query == (
        "facture with:a@example.invalid after:2025-01-01 larger:5M has:attachment"
    )
    assert query.params()["open"] == "id" and "open" not in query.params(opened=False)
    assert query.params()["page"] == 2
    sql, _ = query.sql()
    assert "contact_address" in sql and "t.attachments>0" in sql
    with pytest.raises(ValueError):
        ux.MailQuery.parse({"address": ["invalid"]})


def test_contacts_exact_union() -> None:
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE info(key TEXT,value TEXT);
            INSERT INTO info VALUES('mail_account','me@example.invalid');
            CREATE TABLE mail(sender TEXT,recipient TEXT,size INTEGER,date TEXT,
                attachments INTEGER,latest INTEGER);
        """)
        db.executemany(
            "INSERT INTO mail VALUES(?,?,?,?,?,?)",
            [
                ("a@example.invalid", "me@example.invalid, a@example.invalid", 100, "2025", 1, 1),
                ("me@example.invalid", "a@example.invalid, b@example.invalid", 200, "2026", 0, 1),
                ("a@example.invalid", "me@example.invalid", 999, "2020", 1, 0),
            ],
        )
        contacts = {item.address: item for item in ux.contacts(db)}
        assert set(contacts) == {"a@example.invalid", "b@example.invalid"}
        a = contacts["a@example.invalid"]
        assert (a.messages, a.as_sender, a.as_recipient, a.attachments, a.volume, a.newest) == (
            2,
            1,
            2,
            1,
            300,
            "2026",
        )
        assert contacts["b@example.invalid"].messages == 1


def test_edit_filters_and_remove_chips() -> None:
    import shlex
    from html.parser import HTMLParser
    from urllib.parse import parse_qs, urlencode, urlsplit

    def url(path: str, **params: object) -> str:
        return path + "?" + urlencode(params)

    view = ux.MailQuery.parse(
        {
            "q": ['"été 2025" from:amazon larger:5M larger:8M with:a@example.invalid'],
            "larger": ["2"],
            "size_unit": ["M"],
            "address": ["b@example.invalid"],
            "direction": ["to"],
            "label": ["L1"],
            "sort": ["size"],
        }
    )
    assert shlex.split(view.query) == [
        "été 2025",
        "from:amazon",
        "to:b@example.invalid",
        "larger:2M",
    ]
    assert view.label == "L1" and view.sort == "size"
    html = view.filter_tools(url)
    assert 'name="larger" type="number"' in html and 'value="2"' in html
    assert 'value="M" selected' in html and 'value="to" selected' in html

    class Chips(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.href = ""

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            fields = dict(attrs)
            if tag == "a" and fields.get("aria-label") == "Retirer larger:2M":
                self.href = fields.get("href") or ""

    chips = Chips()
    chips.feed(html)
    assert chips.href
    removed = ux.MailQuery.parse(parse_qs(urlsplit(chips.href).query))
    assert shlex.split(removed.query) == ["été 2025", "from:amazon", "to:b@example.invalid"]
    assert removed.label == "L1" and removed.sort == "size" and removed.page == 1
    assert ux.MailQuery.parse({"q": ["larger:5M"], "larger": ["2M"]}).query == "larger:2M"
    assert ux.MailQuery.parse({"q": ["larger:5M larger:2M"]}).query == "larger:5M larger:2M"
    unchecked = ux.MailQuery.parse({"q": ["has:attachment facture"], "edit_filters": ["1"]})
    assert unchecked.query == "facture"
    smaller = ux.MailQuery.parse({"q": ["larger:5M"], "larger": ["200"], "size_unit": ["K"]})
    assert smaller.query == "larger:200K"
    with pytest.raises(ValueError):
        ux.MailQuery.parse({"larger": ["2"], "size_unit": ["bad"]})


def test_size_filter_sql_replacement() -> None:
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE mail(id TEXT, size INTEGER, latest INTEGER, date TEXT)")
        db.executemany(
            "INSERT INTO mail VALUES(?,?,?,?)",
            [
                ("small", 1_000_000, 1, "2026-01-01"),
                ("medium", 3_000_000, 1, "2026-01-02"),
                ("large", 7_000_000, 1, "2026-01-03"),
                ("old", 8_000_000, 0, "2025-01-01"),
            ],
        )
        original = ux.MailQuery.parse({"q": ["larger:5M"], "sort": ["size"]})
        sql, args = original.sql()
        assert db.execute("SELECT t.id " + sql, args).fetchall() == [("large",)]
        updated = ux.MailQuery.parse(
            {
                "q": [original.query],
                "larger": ["2"],
                "size_unit": ["M"],
                "sort": ["size"],
            }
        )
        sql, args = updated.sql()
        assert args == [2_000_000]
        assert db.execute("SELECT t.id " + sql, args).fetchall() == [("large",), ("medium",)]
