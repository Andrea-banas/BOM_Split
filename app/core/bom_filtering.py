"""Filtrování dokumentačních řádků ve vybrané skupině sestav."""

from dataclasses import dataclass, replace

from .bom_import import BomRow
from .bom_selection import SelectedAssemblyGroup

_TYPE_INDEX = 4
_DOCUMENTATION_TYPE = "S-Drawing-Doc"
_REMOVAL_REASON = "Type (E) je S-Drawing-Doc a Extended Quantity (R) je 0."


class BomFilteringError(ValueError):
    """Vybraná skupina postrádá hodnotu potřebnou k filtrování."""


@dataclass(frozen=True)
class RemovedRow:
    row: BomRow
    reason: str


@dataclass(frozen=True)
class BomFilteringResult:
    filtered_group: SelectedAssemblyGroup
    removed_rows: tuple[RemovedRow, ...]


def filter_documentation(group: SelectedAssemblyGroup) -> BomFilteringResult:
    """Vrátí očištěnou skupinu a původní odstraněné řádky s důvodem."""
    for row in group.bom.rows:
        if len(row.values) <= _TYPE_INDEX:
            raise BomFilteringError(f"Řádek TSV {row.line_number}: chybí fyzický sloupec E (Type).")

    kept_rows: list[BomRow] = []
    removed_rows: list[RemovedRow] = []
    for row in group.bom.rows:
        # R už importér převedl na Decimal. Každý řádek posuzujeme samostatně.
        if row.values[_TYPE_INDEX] == _DOCUMENTATION_TYPE and row.extended_quantity.is_zero():
            removed_rows.append(RemovedRow(row, _REMOVAL_REASON))
        else:
            kept_rows.append(row)

    filtered_bom = replace(group.bom, rows=tuple(kept_rows))
    return BomFilteringResult(replace(group, bom=filtered_bom), tuple(removed_rows))
