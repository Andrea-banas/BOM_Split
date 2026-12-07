"""Stav webového výběru a převod na existující skupiny BOM."""

import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Sequence

from ..core.bom_export import BomExportError, assembly_group_output_name
from ..core.bom_import import BomImport
from ..core.bom_selection import AssemblyGroup, BomSelectionError, _index_root_ranges, select_assembly_groups
from ..core.item_normalization import normalize_item
from .diagnostics import input_error


class GroupEditError(ValueError):
    """Neplatná operace, kterou lze vysvětlit uživateli."""


@dataclass(frozen=True)
class GroupDraft:
    version: int = 0
    groups: tuple[tuple[str, ...], ...] = ((), (), ())
    confirmed: bool = False

    @classmethod
    def read(cls, directory: Path) -> "GroupDraft":
        try:
            data = json.loads((directory / "groups.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        return cls(data["version"], tuple(tuple(group) for group in data["groups"]), data["confirmed"])

    def write(self, directory: Path) -> None:
        # Volající drží zámek uploadu. Předchozí stav zůstane čitelný i při pádu během zápisu.
        staging = directory / ".groups.tmp"
        with staging.open("w", encoding="utf-8") as stream:
            json.dump(asdict(self), stream)
        staging.replace(directory / "groups.json")

    def to_assembly_groups(self) -> tuple[AssemblyGroup, ...]:
        return tuple(AssemblyGroup(index, items) for index, items in enumerate(self.groups, start=1))


def expected_name(items: tuple[str, ...], number: int) -> str | None:
    if not items:
        return None
    try:
        return assembly_group_output_name(AssemblyGroup(number, items))
    except BomExportError:
        return None


def _group_index(value: str, groups: Sequence[tuple[str, ...]]) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > len(str(len(groups))):
        raise GroupEditError("Choose an existing group.")
    index = int(value) - 1
    if not 0 <= index < len(groups):
        raise GroupEditError("Choose an existing group.")
    return index


def _validate_selection(bom: BomImport, groups: tuple[AssemblyGroup, ...]) -> None:
    try:
        select_assembly_groups(bom, groups)
    except BomSelectionError:
        ranges = _index_root_ranges(bom)
        for group in groups:
            for key in map(normalize_item, group.root_items):
                spans = ranges.get(key, [])
                if len(spans) != 1:
                    lines = [bom.rows[span.start].line_number for span in spans]
                    found = "TSV rows " + ", ".join(map(str, lines)) if lines else "No Level 1 occurrence"
                    raise GroupEditError(input_error(
                        f"Group {group.line_number} contains a missing or ambiguous assembly.",
                        assembly=key, item=key, found=found, expected="Exactly one Level 1 occurrence",
                        remedy="Choose an unambiguous assembly or re-export the selected Item as a unique root.",
                    )) from None
        raise


def edit_groups(
    draft: GroupDraft, bom: BomImport, action: str, target: str, source: str, submitted: Sequence[str],
) -> GroupDraft:
    groups = list(draft.groups)
    items = tuple(normalize_item(item) for item in submitted)
    if action == "new":
        groups.append(())
    elif action == "delete":
        del groups[_group_index(source, groups)]
    elif action in {"assign", "move", "remove"}:
        if not items or (action in {"move", "remove"} and len(items) != 1):
            raise GroupEditError("Select the assemblies to update.")
        if action in {"move", "remove"}:
            source_index = _group_index(source, groups)
            if items[0] not in groups[source_index]:
                raise GroupEditError("This assembly is not in the source group.")
            if action == "move" and source_index == _group_index(target, groups):
                raise GroupEditError("Choose a different destination group.")
            groups[source_index] = tuple(item for item in groups[source_index] if item != items[0])
        if action in {"assign", "move"}:
            target_index = _group_index(target, groups)
            combined = groups[target_index] + items
            try:
                target_group = AssemblyGroup(target_index + 1, combined)
            except BomSelectionError:
                counts = Counter(combined)
                duplicate = next((item for item, count in counts.items() if not item or count > 1), "")
                raise GroupEditError(input_error(
                    f"Group {target_index + 1} has a missing or duplicate Item.", item=duplicate,
                    found=counts[duplicate] if duplicate else "", expected="One occurrence of each non-empty Item",
                    remedy="Select another assembly or remove the existing assignment first.",
                )) from None
            _validate_selection(bom, (target_group,))
            groups[target_index] = combined
    elif action == "confirm":
        groups = [items for items in groups if items]
        if not groups:
            raise GroupEditError("Add at least one assembly to a group before confirming.")
        _validate_selection(bom, GroupDraft(groups=tuple(groups)).to_assembly_groups())
        names = [expected_name(group, number) for number, group in enumerate(groups, start=1)]
        if None in names:
            raise GroupEditError("A group cannot be used to form a safe XLSX file name.")
        if len({name.casefold() for name in names if name is not None}) != len(names):
            raise GroupEditError("Two groups would produce the same XLSX file name.")
    else:
        raise GroupEditError("Choose a valid group action.")
    return GroupDraft(draft.version + 1, tuple(groups), action == "confirm")
