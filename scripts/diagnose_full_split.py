"""Diagnostika celého BOM splitu a agregace pouze pro čtení."""

import argparse
import sys
from collections import Counter
from decimal import MAX_EMAX, MIN_EMIN, Decimal, localcontext
from pathlib import Path
from typing import Sequence
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from app.core.bom_aggregation import BomAggregationError, aggregate_bom
from app.core.bom_filtering import BomFilteringError, filter_documentation
from app.core.bom_import import BomImportError, import_bom
from app.core.bom_selection import BomSelectionError, SelectedAssemblyGroup, parse_assembly_groups, select_assembly_groups
from app.core.bom_split import BomSplitError, split_bom
from app.core.hsbt_filtering import filter_hsbt
from app.core.item_normalization import normalize_item
from app.core.sourcing_import import SourcingImportError, import_sourcing_xlsx
from app.core.sourcing_lookup import SourcingLookupResult, SourcingValidationError, lookup_sourcing
from scripts.diagnose_sourcing import _print_missing

_NOBLE_SOURCING = ("Noble part", "Noble parts")


class DiagnosticError(ValueError):
    """Výstup splitu nebo agregace neprošel kontrolou."""


def _exact_sum(values: tuple[Decimal, ...]) -> Decimal:
    if not values:
        return Decimal(0)
    with localcontext() as context:
        # Rezerva pokryje součet bez zaokrouhlení i u hodnot s rozdílným měřítkem.
        lowest = min(0, min(int(value.as_tuple().exponent) for value in values))
        highest = max(value.adjusted() for value in values)
        context.prec = max(1, highest - lowest + 1 + len(str(len(values))))
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
        return sum(values, Decimal(0))


def _diagnose_split(original: SelectedAssemblyGroup, sourcing: SourcingLookupResult) -> None:
    split = split_bom(original, sourcing)
    aggregation = aggregate_bom(split)
    before = tuple(entry.row for entry in sourcing.found_rows)
    after = tuple(entry.row for entry in split.kept_rows)
    removed = tuple(entry.row for entry in split.removed_rows)
    removed_lines = {row.line_number for row in removed}
    # Rozdělení musí pokrýt vstup právě jednou a zachovat pořadí obou výstupů.
    if (
        len(removed_lines) != len(removed)
        or after != tuple(row for row in before if row.line_number not in removed_lines)
        or removed != tuple(row for row in before if row.line_number in removed_lines)
    ):
        raise DiagnosticError("Hierarchický split porušil pořadí nebo pokrytí vstupních řádků.")

    expected_keys = tuple(dict.fromkeys((normalize_item(row.item), row.values[2], row.values[4]) for row in after))
    summary_keys = tuple((item.item, item.description, item.type) for item in aggregation.sourcing_items)
    categorized = tuple(item for category in aggregation.categories for item in category.items)
    if expected_keys != summary_keys or Counter(categorized) != Counter(aggregation.sourcing_items):
        raise DiagnosticError("Souhrn nebo kategorie porušily pořadí či jednoznačné zařazení položek.")

    before_total = _exact_sum(tuple(row.extended_quantity for row in before))
    after_total = _exact_sum(tuple(row.extended_quantity for row in after))
    summary_total = _exact_sum(tuple(item.total for item in aggregation.sourcing_items))
    category_total = _exact_sum(tuple(item.total for item in categorized))
    if after_total != summary_total or after_total != category_total:
        raise DiagnosticError("Součty po splitu, v agregaci a v kategoriích se neshodují.")

    print(f"  Ponecháno po hierarchickém splitu: {len(after)}")
    print(f"  Odstraněno pravidly Assemble Secheron / Noble: {len(removed)}")
    noble_before = Counter(entry.sourcing for entry in sourcing.found_rows)
    noble_after = Counter(entry.sourcing for entry in split.kept_rows)
    for label, counts in (("před hierarchickým splitem", noble_before), ("po hierarchickém splitu", noble_after)):
        details = ", ".join(f"{variant}: {counts[variant]}" for variant in _NOBLE_SOURCING)
        print(f"  Noble výskyty {label} ({details})")
    # Vyřazené výskyty spojujeme podle fyzického řádku, protože Item se může opakovat.
    removed_noble = tuple(
        entry for entry in sourcing.found_rows
        if entry.row.line_number in removed_lines and entry.sourcing in _NOBLE_SOURCING
    )
    print(f"  Noble výskyty odstraněné hierarchickým splitem: {len(removed_noble)}")
    for entry in removed_noble:
        print(f"    Item {entry.row.item!r} | řádek TSV {entry.row.line_number} | {entry.sourcing}")
    print(f"  Unikátní agregované kombinace: {len(aggregation.sourcing_items)}")
    for category in aggregation.categories:
        print(f"    {category.name}: {len(category.items)}")
    print(f"  Součet R před splitem: {before_total}")
    print(f"  Součet R po splitu: {after_total}")
    print(f"  Součet Total v agregaci: {summary_total}")
    print(f"  Součet Total ve všech kategoriích: {category_total}")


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
        imported = import_sourcing_xlsx(args.xlsx, sheet_name=args.sheet)
    except (
        OSError, BomImportError, BomSelectionError, SourcingImportError,
        BadZipFile, InvalidFileException, ParseError,
    ) as error:
        print(f"Chyba vstupu: {error}", file=sys.stderr)
        return 1

    for warning in imported.warnings:
        print(f"Upozornění XLSX {warning.cell}: {warning.message}")

    exit_code = 0
    for group in groups:
        print(f"Skupina {group.group.line_number}")
        try:
            filtered = filter_hsbt(group, filter_documentation(group))
            print(f"  Ponecháno po dokumentaci a HSBT: {len(filtered.filtered_group.bom.rows)}")
            sourcing = lookup_sourcing(filtered, imported.records)
            if not sourcing.ready_for_split_export:
                _print_missing(sourcing.missing_items)
                print("  Split přeskočen. Doplňte sourcing chybějících položek.")
                exit_code = 1
                continue
            _diagnose_split(group, sourcing)
        except SourcingValidationError as error:
            _print_missing(error.missing_items)
            for problem in error.record_errors:
                print(f"  Validační problém: {problem}")
            print("  Split přeskočen. Opravte sourcingové záznamy.")
            exit_code = 1
        except (BomFilteringError, BomSplitError, BomAggregationError, DiagnosticError) as error:
            print(f"  Chyba diagnostiky: {error}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
