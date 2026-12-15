"""Stav webového výběru a převod na existující skupiny BOM."""

import json
from collections import Counter
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Sequence

from ..core.bom_export import BomExportError, assembly_group_output_name
from ..core.bom_import import BomImport
from ..core.bom_selection import AssemblyGroup, BomSelectionError, _index_root_ranges, select_assembly_groups
from ..core.export_naming import ExportProject
from ..core.item_normalization import normalize_item
from .diagnostics import input_error


class GroupEditError(ValueError):
    """Neplatná operace, kterou lze vysvětlit uživateli."""


@dataclass(frozen=True)
class GroupDraft:
    version: int = 0
    groups: tuple[tuple[str, ...], ...] = ((), (), ())
    confirmed: bool = False
    full_bom: AssemblyGroup | None = None
    project: ExportProject | None = None

    @classmethod
    def read(cls, directory: Path) -> "GroupDraft":
        try:
            data = json.loads((directory / "groups.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        full = data.get("full_bom")
        project = ExportProject(**data["project"]) if data.get("project") else None
        return cls(
            data["version"], tuple(tuple(group) for group in data["groups"]), data["confirmed"],
            AssemblyGroup(full["line_number"], tuple(full["root_items"]), full["full_bom_id"], project) if full else None,
            project,
        )

    def write(self, directory: Path) -> None:
        # Volající drží zámek uploadu. Předchozí stav zůstane čitelný i při pádu během zápisu.
        staging = directory / ".groups.tmp"
        with staging.open("w", encoding="utf-8") as stream:
            json.dump(asdict(self), stream)
        staging.replace(directory / "groups.json")

    def to_assembly_groups(self) -> tuple[AssemblyGroup, ...]:
        if self.full_bom is not None:
            return (self.full_bom,)
        return tuple(AssemblyGroup(index, items, project=self.project) for index, items in enumerate(self.groups, start=1))

    @property
    def ready(self) -> bool:
        return self.confirmed and (self.full_bom is not None or (bool(self.groups) and all(self.groups)))


def confirm_full_bom(
    draft: GroupDraft, bom: BomImport, project: ExportProject, submitted: Sequence[str],
) -> GroupDraft:
    ranges = _index_root_ranges(bom)
    if not ranges:
        raise GroupEditError("Full BOM Split requires at least one Level 1 assembly.")
    # Výběr je povinný i bez JavaScriptu. Neznámé, prázdné a duplicitní klíče
    # ověříme před převodem na množinu, aby se chyba neskrývala deduplikací.
    items = tuple(normalize_item(item) for item in submitted)
    try:
        requested = AssemblyGroup(1, items)
    except BomSelectionError:
        raise GroupEditError("Include at least one assembly and select each Item exactly once.") from None
    _validate_selection(bom, (requested,))
    # Pořadí přijatého formuláře nesmí změnit původní pořadí kořenů.
    included = set(items)
    group = AssemblyGroup(1, tuple(item for item in ranges if item in included), project.project_id, project)
    if expected_name(group.root_items, 1, project, group.full_bom_id) is None:
        raise GroupEditError("The Full BOM filename exceeds the limit of 240 UTF-8 bytes.")
    next_index = 0
    for span in sorted((span for spans in ranges.values() for span in spans), key=lambda span: span.start):
        if span.start != next_index:
            break
        next_index = span.stop
    if next_index != len(bom.rows):
        raise GroupEditError(input_error(
            "Full BOM Split found a row outside a Level 1 assembly.",
            row=bom.rows[next_index].line_number,
            remedy="Re-export the TSV with every row under a Level 1 assembly, or use Split by groups.",
        ))
    return replace(draft, version=draft.version + 1, confirmed=True, full_bom=group, project=project)


def expected_name(items: tuple[str, ...], number: int, project: ExportProject | None,
                  full_bom_id: str | None = None) -> str | None:
    if not items:
        return None
    try:
        return assembly_group_output_name(AssemblyGroup(number, items, full_bom_id, project))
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
    *, project: ExportProject | None = None,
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
        if project is None:
            raise GroupEditError("Enter Project ID and Oracle revision before confirming.")
        names = [expected_name(group, number, project) for number, group in enumerate(groups, start=1)]
        if None in names:
            raise GroupEditError("A group cannot form a safe XLSX filename within 240 UTF-8 bytes.")
        if len({name.casefold() for name in names if name is not None}) != len(names):
            raise GroupEditError("Two groups would produce the same XLSX file name.")
    else:
        raise GroupEditError("Choose a valid group action.")
    return GroupDraft(draft.version + 1, tuple(groups), action == "confirm", project=project or draft.project)
