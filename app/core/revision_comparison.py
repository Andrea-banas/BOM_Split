"""Porovnání kompletního BOM a ponechaných výskytů po jednotlivých sestavách."""

from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from typing import Literal, Mapping

from .bom_aggregation import quantity_context
from .bom_export import PreparedBomGroup
from .bom_filtering import _DOCUMENTATION_TYPE
from .item_normalization import normalize_item
from .revision_input import FullBomIndex, FullBomOccurrence, PreviousWorkbook, _bom_columns

_ZERO = Decimal(0)
FullBomAction = Literal["Revision change", "Document revision change", "Document add", "Document disable"]


@dataclass(frozen=True)
class RevisionOccurrence:
    assembly: str
    item: str
    item_key: str
    ancestors: tuple[str, ...]
    description: str
    oracle_revision: str | None
    type: str
    item_seq: str | None
    quantity: Decimal
    extended_quantity: Decimal
    sourcing: str | None
    material_type: str | None
    unit_cost: Decimal | None
    source_row: int


@dataclass(frozen=True)
class RevisionItemSnapshot:
    total: Decimal
    occurrences: tuple[RevisionOccurrence, ...]

    @property
    def oracle_revision(self) -> str | None:
        return self.occurrences[0].oracle_revision


@dataclass(frozen=True)
class FullBomChange:
    action: FullBomAction
    old: FullBomOccurrence | None
    new: FullBomOccurrence | None


@dataclass(frozen=True)
class RevisionEvent:
    workbook: str
    assembly: str
    item: str
    old: RevisionItemSnapshot | None
    new: RevisionItemSnapshot | None
    action: Literal["Add", "Disable", "Change"] | None
    full_bom_change: FullBomChange | None = None

    @property
    def metadata(self) -> RevisionItemSnapshot | None:
        return self.new or self.old

    @property
    def oracle_revision_changed(self) -> bool:
        return self.full_bom_change is not None and self.full_bom_change.action in {
            "Revision change", "Document revision change",
        }

    @property
    def oracle_revision(self) -> str | None:
        if self.full_bom_change is not None:
            row = self.full_bom_change.new or self.full_bom_change.old
            assert row is not None
            return row.oracle_revision
        snapshot = self.metadata
        return snapshot.oracle_revision if snapshot else None

    @property
    def old_quantity(self) -> Decimal | None:
        return self.old.total if self.old else _ZERO if self.action else None

    @property
    def new_quantity(self) -> Decimal | None:
        return self.new.total if self.new else _ZERO if self.action else None

    @property
    def report_action(self) -> str | None:
        change = self.full_bom_change
        if change is None:
            return self.action
        if self.action is None or (self.action, change.action) in {
            ("Add", "Document add"), ("Disable", "Document disable"),
        }:
            return change.action
        return f"{self.action} / {change.action}"


def _snapshot(rows: list[RevisionOccurrence]) -> RevisionItemSnapshot:
    quantities = tuple(row.extended_quantity for row in rows)
    with localcontext(quantity_context(quantities)):
        return RevisionItemSnapshot(sum(quantities, _ZERO), tuple(rows))


def compare_split(
    previous: PreviousWorkbook, prepared: PreparedBomGroup, prices: Mapping[str, Decimal | None],
) -> tuple[RevisionEvent, ...]:
    """Srovná každý kořen samostatně podle původních fyzických řádků."""
    old_rows: dict[str, dict[str, list[RevisionOccurrence]]] = defaultdict(lambda: defaultdict(list))
    for row in previous.occurrences:
        old_rows[row.assembly][row.item_key].append(RevisionOccurrence(
            row.assembly, row.item, row.item_key, row.ancestors, row.description, row.oracle_revision, row.type, row.item_seq,
            row.quantity, row.extended_quantity, row.sourcing, row.material_type, row.unit_cost, row.bom_row,
        ))

    bom = prepared.group.bom
    columns = _bom_columns(bom.headers, None)
    selected = iter(prepared.split.kept_rows)
    kept = next(selected, None)
    current_rows: dict[str, dict[str, list[RevisionOccurrence]]] = defaultdict(lambda: defaultdict(list))
    ancestors: list[tuple[int, str]] = []
    # Filtry mohou vyřadit i řádek kořene. Cestu bereme z výběru před filtrováním.
    for row in bom.rows:
        while ancestors and ancestors[-1][0] >= row.level:
            ancestors.pop()
        key = normalize_item(row.item)
        if kept is None or kept.row.line_number != row.line_number:
            ancestors.append((row.level, key))
            continue
        root = ancestors[0][1] if ancestors else key
        occurrences = current_rows[root][key]
        revision = row.values[columns.revision] or None
        occurrences.append(RevisionOccurrence(
            root, row.item, key, tuple(parent[1] for parent in ancestors),
            row.values[2], revision, row.values[4], row.values[columns.item_seq] or None,
            row.quantity, row.extended_quantity, kept.sourcing, kept.material_type, prices[key], row.line_number,
        ))
        ancestors.append((row.level, key))
        kept = next(selected, None)
    events = []
    for assembly in previous.roots:
        before, after = old_rows[assembly], current_rows[assembly]
        for item in dict.fromkeys((*after, *before)):
            old = _snapshot(before[item]) if item in before else None
            new = _snapshot(after[item]) if item in after else None
            revision_changed = old is not None and new is not None and old.oracle_revision != new.oracle_revision
            action: Literal["Add", "Disable", "Change"] | None = None
            if old is None:
                action = "Add"
            elif new is None:
                action = "Disable"
            elif old.total != new.total:
                action = "Change"
            if action is not None or revision_changed:
                events.append(RevisionEvent(previous.path.name, assembly, item, old, new, action))
    return tuple(events)


def compare_full_bom(
    previous: PreviousWorkbook, current: FullBomIndex,
) -> tuple[RevisionEvent, ...]:
    events = []
    for assembly in previous.roots:
        before, after = previous.full_bom[assembly], current[assembly]
        for item in dict.fromkeys((*after, *before)):
            old_rows, new_rows = before.get(item, ()), after.get(item, ())
            old_doc = next((row for row in old_rows if row.type == _DOCUMENTATION_TYPE), None)
            new_doc = next((row for row in new_rows if row.type == _DOCUMENTATION_TYPE), None)
            changes = []
            if old_rows and new_rows and old_rows[0].oracle_revision != new_rows[0].oracle_revision:
                if old_doc is not None and new_doc is not None:
                    changes.append(FullBomChange("Document revision change", old_doc, new_doc))
                else:
                    changes.append(FullBomChange("Revision change", old_rows[0], new_rows[0]))
            if old_doc is None and new_doc is not None:
                changes.append(FullBomChange("Document add", None, new_doc))
            elif old_doc is not None and new_doc is None:
                changes.append(FullBomChange("Document disable", old_doc, None))
            for change in changes:
                events.append(RevisionEvent(previous.path.name, assembly, item, None, None, None, change))
    return tuple(events)


def merge_revision_events(
    previous: PreviousWorkbook, current: FullBomIndex,
    split: tuple[RevisionEvent, ...], full: tuple[RevisionEvent, ...],
) -> tuple[RevisionEvent, ...]:
    by_item = {(event.assembly, event.item): [event] for event in split}
    for event in full:
        events = by_item.setdefault((event.assembly, event.item), [])
        if events and events[0].full_bom_change is None:
            events[0] = replace(events[0], full_bom_change=event.full_bom_change)
        else:
            events.append(event)
    return tuple(
        event
        for root in previous.roots
        for item in dict.fromkeys((*current[root], *previous.full_bom[root]))
        for event in by_item.get((root, item), ())
    )
