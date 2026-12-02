"""Export skupin Oracle BOM do Excelu bez přepisování souborů."""

import argparse
import sys
from pathlib import Path
from typing import Sequence
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException

from app.core.bom_export import export_bom_workbooks
from app.core.sourcing_import import import_sourcing_xlsx


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tsv", type=Path, help="Cesta k Oracle TSV")
    parser.add_argument("xlsx", type=Path, help="Cesta ke sourcingovému XLSX")
    parser.add_argument("--groups", required=True, help="Item oddělené čárkami, jedna skupina na řádek")
    parser.add_argument("--output", required=True, type=Path, help="Výstupní složka")
    parser.add_argument("--sheet", help="Název sourcingového listu, jinak se použije aktivní list")
    args = parser.parse_args(argv)

    try:
        sourcing = import_sourcing_xlsx(args.xlsx, sheet_name=args.sheet)
    except (OSError, ValueError, BadZipFile, InvalidFileException, ParseError, KeyError) as error:
        print(f"Chyba při čtení sourcingového XLSX {str(args.xlsx)!r}: {error}", file=sys.stderr)
        return 1

    for warning in sourcing.warnings:
        print(f"Upozornění XLSX {sourcing.sheet_name!r}!{warning.cell}: {warning.message}", file=sys.stderr)

    try:
        results = export_bom_workbooks(args.tsv, args.groups, sourcing.records, args.output, overwrite=False)
    except (OSError, ValueError, ArithmeticError, IllegalCharacterError) as error:
        message = str(error) or "Vstup obsahuje znak, který nelze zapsat do XLSX."
        print(f"Chyba exportu: {message}", file=sys.stderr)
        return 1

    for result in results:
        print(f"Vytvořeno {result.path.name}: {result.path.resolve()}")
        for warning in result.precision_warnings:
            print(
                f"Upozornění na možnou ztrátu číselné přesnosti v {result.path.name} "
                f"({warning.sheet}!{warning.cell}, původní hodnota {warning.value}).",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
