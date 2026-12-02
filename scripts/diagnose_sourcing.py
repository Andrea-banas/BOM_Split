"""Kontrola pokrytí Oracle BOM sourcingovou databází pouze pro čtení."""

import argparse
import sys
from pathlib import Path
from typing import Sequence
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from app.core.bom_filtering import BomFilteringError, filter_documentation
from app.core.bom_import import BomImportError, import_bom
from app.core.bom_selection import BomSelectionError, parse_assembly_groups, select_assembly_groups
from app.core.hsbt_filtering import filter_hsbt
from app.core.sourcing_import import SourcingImportError, import_sourcing_xlsx
from app.core.sourcing_lookup import MissingSourcingItem, SourcingValidationError, lookup_sourcing


def _print_missing(items: tuple[MissingSourcingItem, ...]) -> None:
    print(f"  Unikátní chybějící Item: {len(items)}")
    for item in items:
        lines = ", ".join(map(str, item.line_numbers))
        print(
            f"    Item {item.item!r} | Description {item.description!r} | Type {item.type!r} | "
            f"výskyty: {item.occurrence_count} (řádky TSV {lines})"
        )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tsv", type=Path, help="Cesta k Oracle TSV")
    parser.add_argument("xlsx", type=Path, help="Cesta ke sourcingovému XLSX")
    parser.add_argument("--groups", required=True, help="Item oddělené čárkami, jedna skupina na řádek")
    parser.add_argument("--sheet", help="Název sourcingového listu, jinak se použije aktivní list")
    args = parser.parse_args(argv)

    try:
        bom = import_bom(args.tsv)
        groups = select_assembly_groups(bom, parse_assembly_groups(args.groups))
        filtered_groups = tuple(filter_hsbt(group, filter_documentation(group)) for group in groups)
        sourcing = import_sourcing_xlsx(args.xlsx, sheet_name=args.sheet)
    except (
        OSError, BomImportError, BomSelectionError, BomFilteringError, SourcingImportError,
        BadZipFile, InvalidFileException, ParseError,
    ) as error:
        print(f"Chyba vstupu: {error}", file=sys.stderr)
        return 1

    # Upozornění z Excelu patří k sešitu a vypisují se jen jednou.
    print(f"Upozornění při čtení XLSX (list {sourcing.sheet_name!r}): {len(sourcing.warnings)}")
    for warning in sourcing.warnings:
        print(f"  {warning.cell}: {warning.message}")

    exit_code = 0
    for filtered in filtered_groups:
        group = filtered.filtered_group
        kept_count = len(group.bom.rows)
        print(f"Skupina {group.group.line_number}")
        print(f"  Ponecháno řádků BOM: {kept_count}")
        try:
            result = lookup_sourcing(filtered, sourcing.records)
        except SourcingValidationError as error:
            print("  Přiřazené výskyty: nezjištěno kvůli validačním problémům")
            _print_missing(error.missing_items)
            print("  Validační problémy použitých sourcingových záznamů:")
            for problem in error.record_errors:
                print(f"    Upozornění: {problem}")
            exit_code = 1
            continue

        found_count = len(result.found_rows)
        missing_count = sum(item.occurrence_count for item in result.missing_items)
        print(f"  Přiřazené výskyty: {found_count}")
        _print_missing(result.missing_items)
        if found_count + missing_count == kept_count:
            print(f"  Kontrola počtu výskytů: {found_count} + {missing_count} = {kept_count}")
        else:
            print(f"  Chyba počtu výskytů: {found_count} + {missing_count} != {kept_count}")
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
