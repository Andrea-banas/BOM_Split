"""Import sourcingového Excelu do explicitně zadané SQLite databáze."""

import argparse
import sqlite3
import sys
from dataclasses import fields
from pathlib import Path
from typing import Sequence
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from app.core.database import ItemData, ItemDatabase
from app.core.sourcing_db_import import import_sourcing_to_database


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx", type=Path, help="Sourcingový XLSX")
    parser.add_argument("database", type=Path, help="Cesta k SQLite databázi v3")
    parser.add_argument("--author", required=True, help="Autor změn pro audit")
    parser.add_argument("--sheet", help="Název listu, jinak se použije aktivní list")
    parser.add_argument("--update-existing", action="store_true", help="Výslovně povolí aktualizaci odlišných položek")
    args = parser.parse_args(argv)
    try:
        result = import_sourcing_to_database(
            args.xlsx, ItemDatabase(args.database), actor=args.author, sheet_name=args.sheet,
            update_existing=args.update_existing,
        )
    except (OSError, sqlite3.Error, ValueError, BadZipFile, InvalidFileException, SyntaxError, KeyError) as error:
        print(f"Chyba importu: {error}", file=sys.stderr)
        return 1

    print(f"Načtené řádky: {result.loaded}")
    print(f"Vloženo: {result.inserted}")
    print(f"Aktualizováno: {result.updated}")
    print(f"Beze změny: {result.unchanged}")
    print(f"Konflikty: {result.conflict_count}")
    print(f"Neplatné řádky: {result.invalid_count}")
    for invalid in result.invalid_rows:
        item = f", Item {invalid.item!r}" if invalid.item is not None else ""
        print(f"Řádek Excelu {invalid.row_number}{item}: {' '.join(invalid.problems)}", file=sys.stderr)
    for entry in result.conflicts:
        conflict = entry.conflict
        if conflict.deleted:
            print(f"Řádek Excelu {entry.row_number}, Item {conflict.item_key!r}: položka je odstraněná; nejprve ji výslovně reaktivujte.", file=sys.stderr)
            continue
        different = ", ".join(
            field.name for field in fields(ItemData)
            if getattr(conflict.existing, field.name) != getattr(conflict.incoming, field.name)
        )
        print(f"Řádek Excelu {entry.row_number}, Item {conflict.item_key!r}: konflikt v polích {different}.", file=sys.stderr)
    if result.invalid_rows or result.conflicts:
        print("Dávka nebyla zapsána.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
