from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

import pytest

from gphotos_backup.explorer_labels import (
    CACHE,
    label_display,
    merge_labels,
    parse_labels,
    publish_cache,
    read_cache,
)


def test_label_names_retained_and_account_bound(tmp_path: Path) -> None:
    account = "fixture@example.invalid"
    first = parse_labels({"labels": [{"id": "Label_42", "name": "Famille"}]})
    publish_cache(tmp_path, merge_labels(account, None, first))
    previous = read_cache(tmp_path, account)
    assert previous is not None
    assert (tmp_path / CACHE).stat().st_mode & 0o077 == 0
    second = parse_labels({"labels": [{"id": "Label_43", "name": "Travail/2025"}]})
    publish_cache(tmp_path, merge_labels(account, previous, second))
    with contextlib.closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE info(key TEXT,value TEXT)")
        db.execute("INSERT INTO info VALUES('mail_account',?)", (account,))
        names, status = label_display(tmp_path, db, {"INBOX": "Réception"})
        assert names == {
            "INBOX": "Réception",
            "Label_42": "Famille (dernier nom connu)",
            "Label_43": "Travail/2025",
        }
        assert "Noms observés" in status
        db.execute("UPDATE info SET value='other@example.invalid'")
        names, status = label_display(tmp_path, db, {})
        assert names == {} and "incompatible" in status
    assert read_cache(tmp_path, account) is not None
    with pytest.raises(ValueError):
        read_cache(tmp_path, "other@example.invalid")


def test_invalid_label_response_does_not_replace_cache(tmp_path: Path) -> None:
    account = "fixture@example.invalid"
    publish_cache(tmp_path, merge_labels(account, None, {"Label_42": "Famille"}))
    before = (tmp_path / CACHE).read_bytes()
    entry = {"id": "Label_42", "name": "Famille"}
    for data in (
        {},
        {"labels": None},
        {"labels": [entry, entry]},
        {"labels": [{"id": "../bad", "name": "x"}]},
        {"labels": [{"id": "Label_1", "name": "\x00"}]},
        {"labels": [{"id": "Label_1", "name": 4}]},
    ):
        with pytest.raises(ValueError):
            parse_labels(data)
        assert (tmp_path / CACHE).read_bytes() == before
