"""Kontrola jednotkových cen pro list Sourcing pouze pro čtení."""

import argparse
import sys
from pathlib import Path
from typing import Sequence
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.core.cost_lookup import UnitCostLookupError, lookup_unit_costs
from app.core.item_normalization import normalize_item
from app.core.revision_xlsx import read_item_numbers
from app.core.xlsx_item import XlsxItemError, read_xlsx_item

_HEADERS = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")


def _read_items(path: Path) -> tuple[str, ...]:
    with path.open("rb") as stream:
        book = load_workbook(stream, read_only=True, data_only=False, keep_links=False)
        try:
            if "Sourcing" not in {sheet.title for sheet in book.worksheets}:
                raise ValueError("Chybí list Sourcing.")
            sheet = book["Sourcing"]
            header = next(sheet.iter_rows(max_row=1, max_col=6, values_only=True), ())
            if header != _HEADERS:
                raise ValueError("List Sourcing má neplatnou hlavičku v A1:F1.")

            with ZipFile(stream) as archive:
                numbers = read_item_numbers(archive, sheet.title, 1)
            items = []
            for (cell,) in sheet.iter_rows(min_row=2, max_col=1):
                try:
                    item = read_xlsx_item(cell, numbers=numbers)
                except XlsxItemError as error:
                    raise ValueError(error.describe(path.name)) from error
                if normalize_item(item):
                    items.append(item)
            return tuple(items)
        finally:
            book.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("xlsx", type=Path, help="Výsledný BOM XLSX s listem Sourcing")
    parser.add_argument("tsv", type=Path, nargs="+", help="Jeden nebo více Oracle TSV se sloupcem Unit Cost")
    args = parser.parse_args(argv)

    try:
        items = _read_items(args.xlsx)
    except (OSError, ValueError, BadZipFile, InvalidFileException, SyntaxError, KeyError) as error:
        print(f"Chyba při čtení XLSX {str(args.xlsx)!r}: {error}", file=sys.stderr)
        return 1

    try:
        result = lookup_unit_costs(args.tsv, items)
    except (OSError, UnitCostLookupError) as error:
        print(f"Chyba při ověřování Unit Cost: {error}", file=sys.stderr)
        return 1

    missing_count = len(result.missing_items)
    zero_count = sum(price is not None and price.is_zero() for price in result.prices.values())
    print(f"Unikátní Item: {len(result.prices)}")
    print(f"Nalezené ceny: {len(result.prices) - missing_count}")
    print(f"Chybějící ceny: {missing_count}")
    print(f"Platné nulové ceny: {zero_count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
