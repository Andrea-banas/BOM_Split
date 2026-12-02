"""Vytvoření nového COST sešitu z Oracle jednotkových cen."""

import argparse
import sys
from pathlib import Path
from typing import Sequence
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from app.core.cost_export import export_cost_workbook


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx", type=Path, help="Výsledný BOM_Sourcing_Split XLSX")
    parser.add_argument("tsv", type=Path, nargs="+", help="Jeden nebo více Oracle TSV se sloupcem Unit Cost")
    args = parser.parse_args(argv)

    try:
        result = export_cost_workbook(args.xlsx, args.tsv)
    except (OSError, ValueError, BadZipFile, InvalidFileException, SyntaxError, KeyError) as error:
        print(f"Chyba exportu COST: {error}", file=sys.stderr)
        return 1

    print(f"Vytvořeno: {result.path.resolve()}")
    for warning in result.precision_warnings:
        print(
            f"Upozornění na možnou ztrátu číselné přesnosti "
            f"({warning.sheet}!{warning.cell}, původní hodnota {warning.value}).",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
