"""Odstranění HSBT podstromů podle původní hierarchie Oracle BOM."""

from dataclasses import dataclass, replace

from .bom_filtering import BomFilteringResult, RemovedRow
from .bom_import import BomRow
from .bom_selection import SelectedAssemblyGroup
from .item_normalization import normalize_item

_HSBT_ITEM = "HSBT456401R0001"


@dataclass(frozen=True)
class HsbtFilteringResult:
    filtered_group: SelectedAssemblyGroup
    removed_documentation_rows: tuple[RemovedRow, ...]
    removed_hsbt_rows: tuple[RemovedRow, ...]


def filter_hsbt(
    original_group: SelectedAssemblyGroup, documentation: BomFilteringResult
) -> HsbtFilteringResult:
    """Použije původní skupinu a výsledek jejího dokumentačního filtru.

    Řádek splňující obě pravidla je uveden v obou evidencích.
    """
    active_roots: list[BomRow] = []
    removed_rows: list[RemovedRow] = []
    for row in original_group.bom.rows:
        # Hranice kořenové sestavy i odfiltrované řádky stále určují hierarchii.
        if row.level <= 1:
            active_roots.clear()
        while active_roots and row.level <= active_roots[-1].level:
            active_roots.pop()
        if normalize_item(row.item) == _HSBT_ITEM:
            active_roots.append(row)
        if active_roots:
            root = active_roots[-1]
            removed_rows.append(
                RemovedRow(row, f"Podstrom položky {_HSBT_ITEM} na řádku TSV {root.line_number}.")
            )

    filtered_group = documentation.filtered_group
    if removed_rows:
        removed_lines = {entry.row.line_number for entry in removed_rows}
        kept_rows = tuple(row for row in filtered_group.bom.rows if row.line_number not in removed_lines)
        filtered_group = replace(filtered_group, bom=replace(filtered_group.bom, rows=kept_rows))
    return HsbtFilteringResult(filtered_group, documentation.removed_rows, tuple(removed_rows))
