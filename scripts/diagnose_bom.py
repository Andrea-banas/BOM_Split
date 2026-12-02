"""Diagnostika výběru a filtrování Oracle BOM pouze pro čtení."""

import argparse
import sys
from pathlib import Path
from typing import Iterator, Sequence

from app.core.bom_filtering import BomFilteringError, filter_documentation
from app.core.bom_import import BomImport, BomImportError, BomRow, import_bom
from app.core.bom_selection import (
    AssemblyGroup,
    BomSelectionError,
    SelectedAssemblyGroup,
    parse_assembly_groups,
    select_assembly_groups,
)
from app.core.hsbt_filtering import filter_hsbt


class DiagnosticError(ValueError):
    """Výsledek zpracování porušuje kontrolovaný invariant."""


def _warnings(bom: BomImport) -> Iterator[str]:
    if bom.duplicate_headers:
        yield f"Opakované názvy sloupců ({len(bom.duplicate_headers)}). Sloupce se čtou podle pozic."
    previous_level: int | None = None
    has_root = False
    for row in bom.rows:
        if not row.item.strip():
            yield f"Řádek TSV {row.line_number}: prázdný Item."
        if row.quantity < 0 or row.extended_quantity < 0:
            yield f"Řádek TSV {row.line_number}: záporné množství ve sloupci O nebo R."
        if row.level <= 1:
            has_root = row.level == 1
        elif not has_root and (previous_level is None or previous_level <= 1):
            yield f"Řádek TSV {row.line_number}: začátek větve bez kořene Level=1."
        elif has_root and previous_level is not None and row.level > previous_level + 1:
            yield f"Řádek TSV {row.line_number}: skok Level z {previous_level} na {row.level}."
        previous_level = row.level


def _check_selection(bom: BomImport, selected: SelectedAssemblyGroup) -> None:
    requested = set(selected.group.root_items)
    expected: list[BomRow] = []
    belongs = False
    for row in bom.rows:
        # Každý Level 0 nebo 1 ukončuje předchozí sestavu.
        if row.level <= 1:
            belongs = row.level == 1 and row.item in requested
        if belongs:
            expected.append(row)
    if tuple(expected) != selected.bom.rows:
        raise DiagnosticError("Výběr porušuje hranice sestav nebo původní pořadí řádků.")


def _match_padded_roots(bom: BomImport, groups: tuple[AssemblyGroup, ...]) -> tuple[AssemblyGroup, ...]:
    candidates: dict[str, set[str]] = {}
    for row in bom.rows:
        if row.level == 1:
            candidates.setdefault(row.item.strip(), set()).add(row.item)

    resolved: list[AssemblyGroup] = []
    for group in groups:
        items: list[str] = []
        for item in group.root_items:
            matches = candidates.get(item, set())
            if item in matches or not matches:
                items.append(item)
            elif len(matches) == 1:
                # Výběru předáme přesnou hodnotu z TSV včetně okrajových bílých znaků.
                items.append(next(iter(matches)))
                print(f"Upozornění: skupina {group.line_number}, kořen {item!r} má okrajové bílé znaky.", file=sys.stderr)
            else:
                raise DiagnosticError(f"Skupina {group.line_number}: kořen {item!r} má více variant bílých znaků.")
        resolved.append(AssemblyGroup(group.line_number, tuple(items)))
    return tuple(resolved)


def _diagnose_group(bom: BomImport, selected: SelectedAssemblyGroup) -> None:
    _check_selection(bom, selected)
    documentation = filter_documentation(selected)
    result = filter_hsbt(selected, documentation)
    doc_lines = {entry.row.line_number for entry in result.removed_documentation_rows}
    hsbt_lines = {entry.row.line_number for entry in result.removed_hsbt_rows}
    selected_lines = {row.line_number for row in selected.bom.rows}
    # Překryv evidencí je přípustný, ale každý odstraněný řádek se započítá jen jednou.
    removed = doc_lines | hsbt_lines
    kept = result.filtered_group.bom.rows
    if (
        len(doc_lines) != len(result.removed_documentation_rows)
        or len(hsbt_lines) != len(result.removed_hsbt_rows)
        or len(selected_lines) != len(selected.bom.rows)
        or not removed <= selected_lines
        or len(removed) + len(kept) != len(selected.bom.rows)
        or kept != tuple(row for row in selected.bom.rows if row.line_number not in removed)
    ):
        raise DiagnosticError("Evidence filtrů neodpovídá vybraným řádkům nebo jejich pořadí.")

    print(f"Skupina {selected.group.line_number}")
    print(f"  Původní TSV: {len(bom.rows)}, vybráno: {len(selected.bom.rows)}")
    print(f"  Dokumentace: {len(doc_lines)}, HSBT: {len(hsbt_lines)}, překryv: {len(doc_lines & hsbt_lines)}")
    print(f"  Odstraněno unikátních řádků: {len(removed)}, ponecháno: {len(kept)}")
    print("  Kontroly hranic sestav, původního pořadí a počtů prošly.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tsv", type=Path, help="Cesta k Oracle TSV")
    parser.add_argument("--groups", required=True, help="Item oddělené čárkami, jedna skupina na řádek")
    parser.add_argument(
        "--match-padded-roots", action="store_true",
        help="Při chybějící přesné shodě povolit jednoznačnou shodu po oříznutí bílých znaků",
    )
    args = parser.parse_args(argv)
    try:
        bom = import_bom(args.tsv)
        requested = parse_assembly_groups(args.groups)
        if args.match_padded_roots:
            requested = _match_padded_roots(bom, requested)
        groups = select_assembly_groups(bom, requested)
    except (OSError, BomImportError, BomSelectionError, DiagnosticError) as error:
        print(f"Chyba: {error}", file=sys.stderr)
        return 1

    warning_count = 0
    for warning_count, warning in enumerate(_warnings(bom), start=1):
        if warning_count <= 10:
            print(f"Upozornění: {warning}", file=sys.stderr)
    if warning_count > 10:
        print(f"Upozornění: dalších {warning_count - 10} nezobrazených upozornění.", file=sys.stderr)

    for group in groups:
        try:
            _diagnose_group(bom, group)
        except (BomFilteringError, DiagnosticError) as error:
            print(f"Chyba ve skupině {group.group.line_number}: {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
