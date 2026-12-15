"""Výběr skupin kořenových sestav z načteného Oracle BOM."""

from dataclasses import dataclass, replace
from itertools import chain
from typing import Sequence

from .bom_import import BomImport
from .export_naming import ExportProject
from .item_normalization import normalize_item


class BomSelectionError(ValueError):
    """Neplatné zadání nebo nejednoznačný výběr sestav."""


@dataclass(frozen=True)
class AssemblyGroup:
    """Kořenové položky z jednoho fyzického řádku zadání."""

    line_number: int
    root_items: tuple[str, ...]
    full_bom_id: str | None = None
    project: ExportProject | None = None

    def __post_init__(self) -> None:
        keys = tuple(normalize_item(item) for item in self.root_items)
        if not keys or any(not key for key in keys):
            raise BomSelectionError(f"Řádek zadání {self.line_number}: chybí Item kořene.")
        seen: set[str] = set()
        for item, key in zip(self.root_items, keys, strict=True):
            if key in seen:
                raise BomSelectionError(
                    f"Řádek zadání {self.line_number}: kořen {item!r} je zadán opakovaně."
                )
            seen.add(key)


@dataclass(frozen=True)
class SelectedAssemblyGroup:
    """Jedna výsledná skupina se zachovanou strukturou importu."""

    group: AssemblyGroup
    bom: BomImport


def parse_assembly_groups(text: str) -> tuple[AssemblyGroup, ...]:
    """Rozdělí zadání po řádcích a čárkách a normalizuje začátek Item."""
    if not text.strip():
        raise BomSelectionError("Zadání je prázdné. Zadejte alespoň jeden kořenový Item.")
    return tuple(
        AssemblyGroup(line_number, tuple(normalize_item(item) for item in line.split(",")))
        for line_number, line in enumerate(text.splitlines(), start=1)
    )


def _index_root_ranges(bom: BomImport) -> dict[str, list[range]]:
    ranges: dict[str, list[range]] = {}
    start: int | None = None
    for index, row in enumerate(bom.rows):
        if row.level > 1:
            continue
        # Level 0 i Level 1 uzavírají předchozí podstrom.
        if start is not None:
            key = normalize_item(bom.rows[start].item)
            ranges.setdefault(key, []).append(range(start, index))
        start = index if row.level == 1 else None
    if start is not None:
        key = normalize_item(bom.rows[start].item)
        ranges.setdefault(key, []).append(range(start, len(bom.rows)))
    return ranges


def select_assembly_groups(
    bom: BomImport, groups: Sequence[AssemblyGroup]
) -> tuple[SelectedAssemblyGroup, ...]:
    """Ověří všechny skupiny a vrátí jejich řádky v původním pořadí."""
    if not groups:
        raise BomSelectionError("Zadání je prázdné. Zadejte alespoň jednu skupinu.")

    root_ranges = _index_root_ranges(bom)
    validated: list[tuple[AssemblyGroup, list[range]]] = []
    errors: list[str] = []
    for group in groups:
        selected: list[range] = []
        for item in group.root_items:
            matches = root_ranges.get(normalize_item(item))
            if not matches:
                errors.append(f"Řádek zadání {group.line_number}: kořen {item!r} mezi Level=1 chybí.")
            elif len(matches) > 1:
                lines = ", ".join(str(bom.rows[match.start].line_number) for match in matches)
                errors.append(
                    f"Řádek zadání {group.line_number}: kořen {item!r} je mezi Level=1 duplicitní, shoda je nejednoznačná "
                    f"(řádky TSV {lines})."
                )
            else:
                selected.append(matches[0])
        if len(selected) == len(group.root_items):
            # Výsledek identifikuje vybrané kořeny jejich přesnými hodnotami z TSV.
            resolved_items = tuple(bom.rows[span.start].item for span in selected)
            validated.append((replace(group, root_items=resolved_items), selected))

    if errors:
        raise BomSelectionError("\n".join(errors))

    # Řádky sestav přebíráme přímo z importu podle jejich pozice v TSV.
    return tuple(
        SelectedAssemblyGroup(
            group=group,
            bom=BomImport(
                headers=bom.headers,
                duplicate_headers=bom.duplicate_headers,
                rows=tuple(
                    bom.rows[index]
                    for index in chain.from_iterable(sorted(selected, key=lambda span: span.start))
                ),
            ),
        )
        for group, selected in validated
    )
