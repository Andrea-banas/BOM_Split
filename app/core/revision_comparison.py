"""Přesné porovnání ponechaných výskytů BOM po jednotlivých sestavách."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Literal, Mapping

from openpyxl.utils import get_column_letter

from .bom_aggregation import quantity_context
from .bom_export import PreparedBomGroup
from .item_normalization import normalize_item
from .revision_input import PreviousWorkbook, RevisionIssue, _bom_columns

_ZERO = Decimal(0)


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
class RevisionEvent:
    workbook: str
    assembly: str
    item: str
    old: RevisionItemSnapshot | None
    new: RevisionItemSnapshot | None
    action: Literal["Add", "Disable", "Change"] | None
    oracle_revision_changed: bool

    @property
    def metadata(self) -> RevisionItemSnapshot:
        snapshot = self.new or self.old
        assert snapshot is not None
        return snapshot

    @property
    def old_quantity(self) -> Decimal:
        return self.old.total if self.old else _ZERO

    @property
    def new_quantity(self) -> Decimal:
        return self.new.total if self.new else _ZERO


def _snapshot(rows: list[RevisionOccurrence]) -> RevisionItemSnapshot:
    quantities = tuple(row.extended_quantity for row in rows)
    with localcontext(quantity_context(quantities)):
        return RevisionItemSnapshot(sum(quantities, _ZERO), tuple(rows))


def compare_revision(
    previous: PreviousWorkbook, prepared: PreparedBomGroup, prices: Mapping[str, Decimal | None], source_name: str,
) -> tuple[tuple[RevisionEvent, ...], tuple[RevisionIssue, ...]]:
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
    issues: list[RevisionIssue] = []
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
        if occurrences and occurrences[0].oracle_revision != revision:
            issues.append(RevisionIssue(
                "ambiguous_revision",
                f"Stejný Item má různé Oracle Revision na řádcích {occurrences[0].source_row} a {row.line_number}.",
                previous.path.name, row=row.line_number, assembly=root, item=key, source=source_name,
                cell=f"{get_column_letter(columns.revision + 1)}{row.line_number}",
                found=revision or "", expected=occurrences[0].oracle_revision or "(blank)",
            ))
        occurrences.append(RevisionOccurrence(
            root, row.item, key, tuple(parent[1] for parent in ancestors),
            row.values[2], revision, row.values[4], row.values[columns.item_seq] or None,
            row.quantity, row.extended_quantity, kept.sourcing, kept.material_type, prices[key], row.line_number,
        ))
        ancestors.append((row.level, key))
        kept = next(selected, None)
    if issues:
        return (), tuple(issues)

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
                events.append(RevisionEvent(previous.path.name, assembly, item, old, new, action, revision_changed))
    return tuple(events), ()
