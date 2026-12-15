"""Doplnění sourcingu a materiálového typu z předaných záznamů."""

from dataclasses import dataclass
from typing import Callable, Iterable

from .bom_import import BomRow
from .hsbt_filtering import HsbtFilteringResult
from .item_normalization import normalize_item

ALLOWED_SOURCING = frozenset(
    {
        "Buy America",
        "Assemble America",
        "Noble part",
        "Noble parts",
        "Buy Secheron USA",
        "Buy Secheron",
        "Assemble Secheron",
    }
)


@dataclass(frozen=True)
class SourcingRecord:
    item: str
    description: str = ""
    type: str = ""
    sourcing: str | None = None
    material_type: str | None = None
    special_alert: str = ""


@dataclass(frozen=True)
class SourcedRow:
    row: BomRow
    sourcing: str
    material_type: str


@dataclass(frozen=True)
class MissingSourcingItem:
    """Jedna položka k doplnění se všemi původními výskyty."""

    normalized_item: str
    occurrences: tuple[BomRow, ...]

    # Pro zobrazení nabízíme hodnoty prvního výskytu, ostatní zůstávají v occurrences.
    @property
    def item(self) -> str:
        return self.occurrences[0].item

    @property
    def description(self) -> str:
        return self.occurrences[0].values[2]

    @property
    def type(self) -> str:
        return self.occurrences[0].values[4]

    @property
    def line_numbers(self) -> tuple[int, ...]:
        return tuple(row.line_number for row in self.occurrences)

    @property
    def occurrence_count(self) -> int:
        return len(self.occurrences)


@dataclass(frozen=True)
class SourcingLookupResult:
    found_rows: tuple[SourcedRow, ...]
    missing_items: tuple[MissingSourcingItem, ...]

    @property
    def ready_for_split_export(self) -> bool:
        return not self.missing_items


@dataclass(frozen=True)
class SourcingIssueReason:
    code: str
    message: str
    record_positions: tuple[int, ...] = ()


@dataclass(frozen=True)
class InvalidSourcingItem:
    normalized_item: str
    occurrences: tuple[BomRow, ...]
    reasons: tuple[SourcingIssueReason, ...]


class SourcingValidationError(ValueError):
    """Souhrn chyb sourcingu s přehledem všech chybějících položek BOM."""

    def __init__(
        self, record_errors: tuple[str, ...], missing_items: tuple[MissingSourcingItem, ...],
        invalid_items: tuple[InvalidSourcingItem, ...] = (),
    ) -> None:
        self.record_errors = record_errors
        self.missing_items = missing_items
        self.invalid_items = invalid_items
        missing_messages = (
            f"Chybí sourcingový záznam pro Item {entry.item!r} "
            f"(řádky TSV {', '.join(map(str, entry.line_numbers))})."
            for entry in missing_items
        )
        super().__init__("\n".join((*record_errors, *missing_messages)))


def _sourcing_field_issues(sourcing: str | None, material_type: str | None) -> tuple[SourcingIssueReason, ...]:
    errors: list[SourcingIssueReason] = []
    if sourcing is not None and not isinstance(sourcing, str):
        errors.append(SourcingIssueReason("invalid_sourcing_type", "Sourcing musí být text."))
    elif sourcing is None or not sourcing.strip():
        errors.append(SourcingIssueReason("missing_sourcing", "chybí Sourcing."))
    elif sourcing not in ALLOWED_SOURCING:
        errors.append(SourcingIssueReason("unsupported_sourcing", f"nepovolený Sourcing {sourcing!r}."))
    if material_type is not None and not isinstance(material_type, str):
        errors.append(SourcingIssueReason("invalid_material_type", "Material type musí být text."))
    elif material_type is None or not material_type.strip():
        errors.append(SourcingIssueReason("missing_material_type", "chybí Material type."))
    return tuple(errors)


def validate_sourcing_fields(sourcing: str | None, material_type: str | None) -> tuple[str, ...]:
    return tuple(issue.message for issue in _sourcing_field_issues(sourcing, material_type))


def lookup_sourcing(
    filtered: HsbtFilteringResult, records: Iterable[SourcingRecord], *,
    diagnostic: Callable[[BomRow, SourcingIssueReason], None] | None = None,
) -> SourcingLookupResult:
    """Ověří sourcing pro očištěný BOM a vrátí řádky i položky k doplnění."""
    bom_rows = filtered.filtered_group.bom.rows
    used_keys = {normalize_item(row.item) for row in bom_rows}
    record_positions: dict[str, list[int]] = {}
    valid_values: dict[str, tuple[str, str]] = {}
    errors: list[tuple[str, SourcingIssueReason]] = []
    for position, record in enumerate(records, start=1):
        # Stejný klíč na obou stranách odhalí i duplicity vzniklé oříznutím.
        key = normalize_item(record.item)
        if key not in used_keys:
            continue
        record_positions.setdefault(key, []).append(position)
        label = f"Sourcingový záznam {position}, Item {record.item!r}"
        sourcing = record.sourcing
        material_type = record.material_type
        field_errors = _sourcing_field_issues(sourcing, material_type)
        if not key:
            field_errors = (SourcingIssueReason("missing_item", "chybí Item."), *field_errors)
        errors.extend(
            (key, SourcingIssueReason(issue.code, f"{label}: {issue.message}", (position,)))
            for issue in field_errors
        )
        if not field_errors and sourcing is not None and material_type is not None:
            valid_values.setdefault(key, (sourcing, material_type))

    for key, positions in record_positions.items():
        if len(positions) > 1:
            message = f"Duplicitní Item {key!r} v sourcingu (záznamy {', '.join(map(str, positions))})."
            errors.append((key, SourcingIssueReason("duplicate_record", message, tuple(positions))))

    invalid_reasons: dict[str, list[SourcingIssueReason]] = {}
    for key, issue in errors:
        invalid_reasons.setdefault(key, []).append(issue)
    invalid_rows: dict[str, list[BomRow]] = {}
    missing: dict[str, list[BomRow]] = {}
    found: list[SourcedRow] = []
    for row in bom_rows:
        key = normalize_item(row.item)
        values = valid_values.get(key)
        if key in invalid_reasons:
            if diagnostic is not None:
                for reason in invalid_reasons[key]:
                    diagnostic(row, reason)
            invalid_rows.setdefault(key, []).append(row)
        elif values is not None:
            found.append(SourcedRow(row, *values))
        elif key not in record_positions:
            # Neúplný záznam zůstává validační chybou i při shodě s BOM.
            if diagnostic is not None:
                diagnostic(row, SourcingIssueReason("missing_record", "Chybí sourcingový záznam."))
            missing.setdefault(key, []).append(row)

    missing_items = tuple(MissingSourcingItem(key, tuple(rows)) for key, rows in missing.items())
    if errors:
        invalid_items = tuple(
            InvalidSourcingItem(key, tuple(rows), tuple(invalid_reasons[key]))
            for key, rows in invalid_rows.items()
        )
        raise SourcingValidationError(tuple(issue.message for _, issue in errors), missing_items, invalid_items)
    return SourcingLookupResult(tuple(found), missing_items)
