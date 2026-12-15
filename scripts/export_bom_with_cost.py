"""Export finálních BOM Split sešitů včetně Oracle cen."""

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import Sequence
from zipfile import BadZipFile

from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException

from app.core.combined_export import export_bom_with_cost
from app.core.database import DatabaseSchemaError, ItemDatabase
from app.core.sourcing_import import import_sourcing_xlsx


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tsv", type=Path, help="Oracle TSV s kusovníkem a sloupcem Unit Cost")
    parser.add_argument("xlsx", nargs="?", type=Path, help="Sourcingová databáze XLSX")
    parser.add_argument("--sqlite", type=Path, help="Cesta k sourcingové databázi SQLite v3 pouze pro čtení")
    parser.add_argument("--groups", required=True, help="Item oddělené čárkami, jedna skupina na řádek")
    parser.add_argument("--output", default=Path("output"), type=Path, help="Složka pro finální sešity (výchozí: output)")
    parser.add_argument("--sheet", help="Název sourcingového listu, jinak se použije aktivní list")
    args = parser.parse_args(argv)
    if (args.xlsx is None) == (args.sqlite is None):
        parser.error("Zadejte právě jeden zdroj sourcingu: XLSX nebo --sqlite.")
    if args.sqlite is not None and args.sheet is not None:
        parser.error("--sheet lze použít pouze se sourcingovým XLSX.")

    try:
        if args.sqlite is not None:
            try:
                records = ItemDatabase(args.sqlite).read_sourcing_records()
            except (sqlite3.Error, DatabaseSchemaError) as error:
                raise ValueError(f"Sourcingová SQLite {str(args.sqlite)!r}: {error}") from error
        else:
            sourcing = import_sourcing_xlsx(args.xlsx, sheet_name=args.sheet)
            records = sourcing.records
            for warning in sourcing.warnings:
                print(f"Upozornění XLSX {sourcing.sheet_name!r}!{warning.cell}: {warning.message}", file=sys.stderr)

        results = export_bom_with_cost(args.tsv, args.groups, records, args.output)
    except (OSError, ValueError, ArithmeticError, BadZipFile, InvalidFileException, IllegalCharacterError,
            SyntaxError, KeyError) as error:
        message = str(error) or "Vstup obsahuje znak, který nelze zapsat do XLSX."
        print(f"Chyba exportu BOM Split + COST: {message}", file=sys.stderr)
        for note in getattr(error, "__notes__", ()):
            print(f"Upozornění: {note}", file=sys.stderr)
        return 1

    for result in results:
        print(f"Vytvořeno: {result.path}")
        for warning in result.precision_warnings:
            print(
                f"Upozornění na možnou ztrátu číselné přesnosti v {result.path.name} "
                f"({warning.sheet}!{warning.cell}, původní hodnota {warning.value}).",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
