from __future__ import annotations

import contextlib
import sqlite3

import pytest

from gphotos_backup.explorer import search_sql
from gphotos_backup.explorer_storage import (
    GROUPS,
    bucket_query,
    mail_category,
    register_storage_functions,
    sender_key,
    storage_page,
    storage_rows,
)


def test_sender_identity() -> None:
    assert sender_key("Alice <same@EXAMPLE.INVALID>") == sender_key("ALICE <same@example.invalid>")
    assert sender_key("same@example.invalid") != sender_key("same+tag@example.invalid")
    assert sender_key("same@example.invalid") != sender_key("Same@example.invalid")
    assert sender_key("a@example.invalid, b@example.invalid") != sender_key("a@example.invalid")
    assert mail_category('["CATEGORY_PERSONAL", "CATEGORY_PROMOTIONS"]') == "multiple"
    assert mail_category("[]") == "unknown"
    assert mail_category("invalid") == "unknown"


def test_storage_partition_and_drilldown() -> None:
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        register_storage_functions(db)
        db.executescript("""
            CREATE TABLE mail(id TEXT,sender TEXT,date TEXT,labels TEXT,attachments INTEGER,
                size INTEGER,latest INTEGER,sha TEXT);
            CREATE TABLE photo(id TEXT,date TEXT,size INTEGER,sha TEXT);
        """)
        rows = [
            (
                "a",
                "Alice <same@example.invalid>",
                "2025-01-01",
                '["CATEGORY_PERSONAL"]',
                1,
                100,
                1,
                "a",
            ),
            (
                "b",
                "ALICE <same@EXAMPLE.INVALID>",
                "2024-01-01",
                '["CATEGORY_PROMOTIONS"]',
                0,
                200,
                1,
                "b",
            ),
            ("c", "Other <other@example.invalid>", "", "[]", 0, 40, 1, "c"),
            ("old", "Alice <same@example.invalid>", "2023-01-01", "[]", 0, 500, 0, "old"),
        ]
        db.executemany("INSERT INTO mail VALUES(?,?,?,?,?,?,?,?)", rows)
        grouped = storage_rows(db, "sender")
        assert len(grouped) == 2
        assert grouped[0]["n"] == 2 and grouped[0]["volume"] == 300
        for group in GROUPS:
            partitions = storage_rows(db, group)
            assert sum(r["n"] for r in partitions) == 3
            assert sum(r["volume"] for r in partitions) == 340
            for row in partitions:
                sql, args = search_sql(
                    "mail", bucket_query(group, row["bucket"]), "", "", False, "size"
                )
                matches = db.execute("SELECT t.* " + sql, args).fetchall()
                assert len(matches) == row["n"]
                assert sum(r["size"] for r in matches) == row["volume"]
        for query in ("senderkey:bad", "year:20", "storagecategory:foo", "attachmentstate:no"):
            with pytest.raises(ValueError):
                search_sql("mail", query, "", "", False, "size")
        body = storage_page(db, {"mail"}, lambda path, **params: path + str(params), "sender")
        assert "same@example.invalid" in body
        assert "Archive non configurée" in body
        assert "<meter" in body
        assert "sender:same@example.invalid" in body
        assert "3 messages (dernière version)" in body
        db.execute("INSERT INTO photo VALUES('p','',123,'p')")
        body = storage_page(
            db, {"mail", "photo"}, lambda path, **params: path + str(params), "year"
        )
        assert "Photos par année" in body and "year:unknown" in body
        sql, args = search_sql("photo", "year:unknown", "", "", False, "size")
        assert len(db.execute("SELECT t.* " + sql, args).fetchall()) == 1
