"""Porovnání kompletního BOM a ponechaných výskytů po jednotlivých sestavách."""

from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from typing import Callable, Literal, Mapping

from .bom_aggregation import quantity_context
from .bom_export import PreparedBomGroup
from .bom_filtering import _DOCUMENTATION_TYPE
from .excel_formatting import excel_binary64_forms
from .item_normalization import normalize_item
from .revision_input import FullBomIndex, FullBomOccurrence, PreviousWorkbook, RevisionIssue, _bom_columns

_ZERO = Decimal(0)
FullBomAction = Literal["Revision change", "Document revision change", "Document add", "Document disable"]
SplitAction = Literal[
    "Add", "Disable", "Quantity change", "Description change", "Type change", "Sourcing change",
    "Material type change", "Unit Cost change",
]
EventValue = str | Decimal | None
_PARAMETERS: tuple[tuple[str, SplitAction], ...] = (
    ("description", "Description change"), ("type", "Type change"), ("sourcing", "Sourcing change"),
    ("material_type", "Material type change"), ("unit_cost", "Unit Cost change"),
)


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
    sourcing_available: bool = True
    unit_cost_numeric: bool = False


@dataclass(frozen=True)
class RevisionItemSnapshot:
    total: Decimal
    occurrences: tuple[RevisionOccurrence, ...]

    @property
    def oracle_revision(self) -> str | None:
        return self.occurrences[0].oracle_revision


@dataclass(frozen=True)
class FullBomChange:
    old: FullBomOccurrence | None
    new: FullBomOccurrence | None


@dataclass(frozen=True)
class RevisionEvent:
    workbook: str
    assembly: str
    item: str
    old: RevisionItemSnapshot | None
    new: RevisionItemSnapshot | None
    action: SplitAction | FullBomAction
    scope: Literal["Full BOM", "BOM Split"]
    old_value: EventValue
    new_value: EventValue
    full_bom_change: FullBomChange | None = None
    oracle_revision: str | None = None

    @property
    def metadata(self) -> RevisionItemSnapshot | None:
        return self.new or self.old

    @property
    def oracle_revision_changed(self) -> bool:
        return self.action in {"Revision change", "Document revision change"}

    @property
    def old_quantity(self) -> Decimal | None:
        if self.old is not None:
            return self.old.total
        return _ZERO if self.action == "Add" or (self.action == "Document add" and self.new) else None

    @property
    def new_quantity(self) -> Decimal | None:
        if self.new is not None:
            return self.new.total
        return _ZERO if self.action == "Disable" or (self.action == "Document disable" and self.old) else None


@dataclass(frozen=True)
class SplitComparison:
    events: tuple[RevisionEvent, ...]
    snapshots: dict[tuple[str, str], tuple[RevisionItemSnapshot | None, RevisionItemSnapshot | None]]
    issues: tuple[RevisionIssue, ...]


def _snapshot(rows: list[RevisionOccurrence]) -> RevisionItemSnapshot:
    quantities = tuple(row.extended_quantity for row in rows)
    with localcontext(quantity_context(quantities)):
        return RevisionItemSnapshot(sum(quantities, _ZERO), tuple(rows))


def _same_price_values(old: RevisionItemSnapshot, new: RevisionItemSnapshot) -> bool:
    """Připustí jen konkrétní zápis uložené numerické buňky, bez tolerance cen."""
    new_values = {row.unit_cost for row in new.occurrences if row.unit_cost is not None}
    forms = {value: excel_binary64_forms(value) for value in new_values}
    known = {(row.unit_cost, row.unit_cost_numeric) for row in old.occurrences if row.unit_cost is not None}

    def matches(price: Decimal, value: Decimal, numeric: bool) -> bool:
        return price == value or (numeric and price in forms[value])

    return (all(any(matches(price, value, numeric) for value in new_values) for price, numeric in known)
            and all(any(matches(price, value, numeric) for price, numeric in known) for value in new_values))


def compare_split(
    previous: PreviousWorkbook, prepared: PreparedBomGroup, prices: Mapping[str, Decimal | None], source: str,
    *, diagnostic: Callable[[RevisionIssue], None] | None = None,
) -> SplitComparison:
    """Srovná každý kořen samostatně podle původních fyzických řádků."""
    old_rows: dict[str, dict[str, list[RevisionOccurrence]]] = defaultdict(lambda: defaultdict(list))
    for row in previous.occurrences:
        old_rows[row.assembly][row.item_key].append(RevisionOccurrence(
            row.assembly, row.item, row.item_key, row.ancestors, row.description, row.oracle_revision, row.type, row.item_seq,
            row.quantity, row.extended_quantity, row.sourcing, row.material_type, row.unit_cost, row.bom_row,
            row.sourcing_available, row.unit_cost_numeric,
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
    snapshots = {}
    issues = []
    for assembly in previous.roots:
        before, after = old_rows[assembly], current_rows[assembly]
        for item in dict.fromkeys((*after, *before)):
            old = _snapshot(before[item]) if item in before else None
            new = _snapshot(after[item]) if item in after else None
            snapshots[assembly, item] = old, new
            identity = (previous.path.name, assembly, item, old, new)
            if old is None:
                events.append(RevisionEvent(*identity, "Add", "BOM Split", "Absent", "Present"))
            elif new is None:
                events.append(RevisionEvent(*identity, "Disable", "BOM Split", "Present", "Absent"))
            else:
                if old.total != new.total:
                    events.append(RevisionEvent(*identity, "Quantity change", "BOM Split", old.total, new.total))
                for field, action in _PARAMETERS:
                    if field in {"sourcing", "material_type"} and not all(
                        row.sourcing_available for row in old.occurrences
                    ):
                        continue
                    old_values = tuple(dict.fromkeys(getattr(row, field) for row in old.occurrences))
                    new_values = tuple(dict.fromkeys(getattr(row, field) for row in new.occurrences))
                    if field == "unit_cost" and (None in old_values or None in new_values):
                        continue
                    if set(old_values) == set(new_values):
                        continue
                    if field == "unit_cost" and _same_price_values(old, new):
                        continue
                    if len(old_values) == len(new_values) == 1:
                        events.append(RevisionEvent(*identity, action, "BOM Split", old_values[0], new_values[0]))
                    else:
                        parameter = action.removesuffix(" change")
                        old_lines = tuple(row.source_row for row in old.occurrences)
                        new_lines = tuple(row.source_row for row in new.occurrences)
                        issue = RevisionIssue(
                            "ambiguous_parameter", f"Assembly {assembly}, Item {item}: nelze jednoznačně porovnat {parameter}.",
                            previous.path.name, row=new_lines[0], assembly=assembly, item=item, source=source,
                            found=f"Historical: {_describe(old_values, old_lines)}; current: {_describe(new_values, new_lines)}",
                            expected=f"One comparable {parameter} value per side, or identical sets of values.",
                            remedy=f"Review {parameter} for these occurrences and regenerate the applicable input.",
                            user_reason=f"The {parameter} values differ and cannot be paired unambiguously.",
                            parameter=parameter, old_values=old_values, new_values=new_values,
                            historical_rows=old_lines, current_rows=new_lines,
                        )
                        if diagnostic is not None:
                            diagnostic(issue)
                        issues.append(issue)
    return SplitComparison(tuple(events), snapshots, tuple(issues))


def _describe(values: tuple[EventValue, ...], rows: tuple[int, ...]) -> str:
    labels = ", ".join(str(value)[:48] if value not in (None, "") else "(blank)" for value in values[:4])
    lines = ", ".join(map(str, rows[:8]))
    return f"{labels}{' …' if len(values) > 4 else ''} (rows {lines}{' …' if len(rows) > 8 else ''})"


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
                    changes.append(("Document revision change", old_doc, new_doc))
                else:
                    changes.append(("Revision change", old_rows[0], new_rows[0]))
            if old_doc is None and new_doc is not None:
                changes.append(("Document add", None, new_doc))
            elif old_doc is not None and new_doc is None:
                changes.append(("Document disable", old_doc, None))
            for action, old, new in changes:
                values = {
                    "Document add": ("Absent", "Present"),
                    "Document disable": ("Present", "Absent"),
                }.get(action)
                if values is None:
                    assert old is not None and new is not None
                    values = old.oracle_revision, new.oracle_revision
                events.append(RevisionEvent(previous.path.name, assembly, item, None, None, action,
                                            "Full BOM", *values, FullBomChange(old, new)))
    return tuple(events)


def merge_revision_events(
    previous: PreviousWorkbook, current: FullBomIndex,
    split: SplitComparison, full: tuple[RevisionEvent, ...],
) -> tuple[RevisionEvent, ...]:
    by_item: dict[tuple[str, str], list[RevisionEvent]] = defaultdict(list)
    for event in split.events:
        by_item[event.assembly, event.item].append(event)
    for event in full:
        key = event.assembly, event.item
        old, new = split.snapshots.get(key, (None, None))
        events = by_item[key]
        if event.action == "Document add" and event.item not in previous.full_bom[event.assembly]:
            events[:] = [entry for entry in events if entry.action != "Add"]
        elif event.action == "Document disable" and event.item not in current[event.assembly]:
            events[:] = [entry for entry in events if entry.action != "Disable"]
        events.append(replace(event, old=old, new=new))
    merged = []
    for root in previous.roots:
        for item in dict.fromkeys((*current[root], *previous.full_bom[root])):
            current_rows = current[root].get(item, ())
            revision = current_rows[0].oracle_revision if current_rows else None
            merged.extend(replace(event, oracle_revision=revision) for event in by_item.get((root, item), ()))
    return tuple(merged)
