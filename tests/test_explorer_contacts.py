from __future__ import annotations

import contextlib
import sqlite3

import pytest

from gphotos_backup.explorer import search_sql
from gphotos_backup.explorer_storage import (
    bucket_query,
    exact_address,
    register_storage_functions,
    sender_key,
)


def test_exact_correspondents_and_legacy_groups() -> None:
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        register_storage_functions(db)
        db.execute(
            "CREATE TABLE mail(id TEXT,sender TEXT,recipient TEXT,latest INT,date TEXT,size INT)"
        )
        db.executemany(
            "INSERT INTO mail VALUES(?,?,?,?,?,?)",
            [
                ("a", "Alice <a@EXAMPLE.invalid>", "me@example.invalid", 1, "2025-01-01", 100),
                (
                    "b",
                    "me@example.invalid",
                    "Other <b@example.invalid>, A <a@example.invalid>",
                    1,
                    "2024-01-01",
                    200,
                ),
                ("c", "aa@example.invalid", "a+tag@example.invalid", 1, "2025-01-01", 300),
                ("d", "A@example.invalid", "me@example.invalid", 1, "2025-01-01", 400),
                ("old", "a@example.invalid", "me@example.invalid", 0, "2023-01-01", 500),
                (
                    "multi",
                    "a@example.invalid, b@example.invalid",
                    "me@example.invalid",
                    1,
                    "2025-01-01",
                    600,
                ),
            ],
        )

        def ids(query: str) -> set[str]:
            sql, args = search_sql("mail", query, "", "", False, "date")
            return {row[0] for row in db.execute("SELECT t.id " + sql, args)}

        assert ids("from:a@example.invalid") == {"a", "multi"}
        assert ids("to:a@EXAMPLE.invalid") == {"b"}
        assert ids("with:a@example.invalid") == {"a", "b", "multi"}
        assert ids("with:a@example.invalid larger:150") == {"b", "multi"}
        assert ids("with:a@example.invalid version:all") == {"a", "b", "multi", "old"}
        key = sender_key("a@example.invalid")
        assert ids("sender:a@example.invalid") == ids("senderkey:" + key) == {"a"}
        readable = bucket_query("sender", key, "Alice <a@EXAMPLE.invalid>")
        assert readable == "sender:a@example.invalid"
        assert ids(readable) == {"a"}
        invalid = "Unparsed header"
        assert bucket_query("sender", sender_key(invalid), invalid).startswith("senderkey:")
        for query in ("with:bad", "from:a@@example.invalid", "to:a@-example.invalid"):
            with pytest.raises(ValueError):
                ids(query)
        assert exact_address("a+tag@EXAMPLE.invalid") == "a+tag@example.invalid"
