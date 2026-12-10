"""Read-only aggregate inventory of attachment extensions in GPB's local index."""

from __future__ import annotations

import argparse
import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any


def audit(index: Path) -> dict[str, Any]:
    with contextlib.closing(
        sqlite3.connect(index.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_attachment'"
        ).fetchone():
            raise ValueError("Catalogue des pièces jointes absent ; actualiser Explorer")
        records = [
            dict(row)
            for row in db.execute(
                """SELECT a.extension AS extension, count(*) AS occurrences,
                    count(DISTINCT a.sha) AS unique_sha256, sum(a.size) AS decoded_bytes,
                    sum(CASE WHEN t.latest=1 THEN 1 ELSE 0 END) AS latest_occurrences,
                    count(DISTINCT CASE WHEN t.latest=1 THEN a.sha END) AS latest_unique_sha256,
                    sum(CASE WHEN t.latest=1 THEN a.size ELSE 0 END) AS latest_decoded_bytes
                    FROM mail_attachment a JOIN mail t ON t.id=a.mail_id
                    GROUP BY a.extension ORDER BY occurrences DESC,a.extension"""
            )
        ]
        details: dict[str, list[dict[str, Any]]] = {}
        for row in db.execute(
            """SELECT a.extension,a.family,a.mime,count(*) AS occurrences
               FROM mail_attachment a JOIN mail t ON t.id=a.mail_id
               GROUP BY a.extension,a.family,a.mime ORDER BY a.extension,occurrences DESC,a.mime"""
        ):
            details.setdefault(str(row[0]), []).append(
                {"family": row[1], "declared_mime": row[2], "occurrences": row[3]}
            )
        for record in records:
            record["types"] = details.get(record["extension"], [])
        warnings = int(db.execute("SELECT count(*) FROM mail WHERE warning!=''").fetchone()[0])
        indexed = db.execute("SELECT value FROM info WHERE key='indexed_at'").fetchone()
        return {
            "scope": "local indexed attachments; all archived versions and latest versions",
            "indexed_at": indexed[0] if indexed else None,
            "messages_with_index_warnings": warnings,
            "extension_groups": len(records),
            "occurrences_all": sum(r["occurrences"] for r in records),
            "occurrences_latest": sum(r["latest_occurrences"] for r in records),
            "decoded_bytes_all": sum(r["decoded_bytes"] for r in records),
            "decoded_bytes_latest": sum(r["latest_decoded_bytes"] for r in records),
            "extensions": records,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--index", type=Path, default=Path.home() / ".local/share/gpb/explorer/index.sqlite3"
    )
    parser.add_argument("--json", action="store_true", help="Rapport agrégé JSON")
    args = parser.parse_args()
    try:
        report = audit(args.index)
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"Audit impossible ({type(error).__name__})\n")
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return
    print(f"Index du {report['indexed_at'] or 'date inconnue'}")
    print("Extension           Occur.     Uniques      Mo décodés    Actuelles")
    for row in report["extensions"]:
        ext = row["extension"] or "(sans / inconnue)"
        print(
            f"{ext!s:<19} {row['occurrences']:>7} {row['unique_sha256']:>11} "
            f"{row['decoded_bytes'] / 1e6:>15.2f} {row['latest_occurrences']:>12}"
        )
    print(f"Total occurrences : {report['occurrences_all']} (toutes versions)")
    print(f"Dernières versions : {report['occurrences_latest']}")
    print(f"Messages avec avertissement : {report['messages_with_index_warnings']}")
    print("Source : index local, pas une preuve d'exhaustivité MIME ou du quota distant.")


if __name__ == "__main__":
    main()
