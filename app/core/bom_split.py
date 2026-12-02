"""Hierarchický výběr řádků pro BOMs_Split."""

from dataclasses import dataclass

from .bom_filtering import RemovedRow
from .bom_import import BomRow
from .bom_selection import SelectedAssemblyGroup
from .sourcing_lookup import SourcedRow, SourcingLookupResult

_ASSEMBLE = "Assemble Secheron"
_NOBLE = frozenset({"Noble part", "Noble parts"})


class BomSplitError(ValueError):
    """Vstupní skupinu nelze rozdělit."""


@dataclass(frozen=True)
class BomSplitResult:
    kept_rows: tuple[SourcedRow, ...]
    removed_rows: tuple[RemovedRow, ...]


def split_bom(original_group: SelectedAssemblyGroup, sourcing: SourcingLookupResult) -> BomSplitResult:
    """Rozdělí očištěné řádky s využitím skupiny před filtrováním."""
    if not sourcing.ready_for_split_export:
        raise BomSplitError("BOM nelze rozdělit. Nejprve doplňte sourcing chybějících položek.")

    pending = {entry.row.line_number: entry for entry in sourcing.found_rows}
    if len(pending) != len(sourcing.found_rows):
        raise BomSplitError("Výsledek sourcingu obsahuje opakované číslo řádku TSV.")

    assembly: BomRow | None = None
    noble: BomRow | None = None
    kept: list[SourcedRow] = []
    removed: list[RemovedRow] = []
    for row in original_group.bom.rows:
        # I řádek odstraněný před sourcingem může ukončit původní větev.
        if assembly is not None and row.level <= assembly.level:
            assembly = None
        if noble is not None and row.level <= noble.level:
            noble = None
        entry = pending.pop(row.line_number, None)
        if entry is None:
            continue
        if entry.row != row:
            raise BomSplitError(f"Řádek TSV {row.line_number} neodpovídá původní skupině.")

        # Noble ukončuje vlastní větev. Běžné potomky sestavy dál procházíme kvůli výjimkám.
        if noble is not None:
            removed.append(RemovedRow(row, f"Potomek Noble položky na řádku TSV {noble.line_number}."))
        elif entry.sourcing in _NOBLE:
            kept.append(entry)
            noble = row
        elif assembly is not None:
            removed.append(RemovedRow(row, f"Potomek Assemble Secheron na řádku TSV {assembly.line_number}."))
        else:
            kept.append(entry)
            if entry.sourcing == _ASSEMBLE:
                assembly = row

    if pending:
        raise BomSplitError("Výsledek sourcingu obsahuje řádky mimo původní skupinu.")
    return BomSplitResult(tuple(kept), tuple(removed))
