"""Validace a transakční import sourcingového Excelu do SQLite v2."""

from dataclasses import dataclass
from pathlib import Path

from openpyxl.utils.cell import coordinate_from_string

from .database import ItemBatchWriteError, ItemConflict, ItemData, ItemDatabase
from .item_normalization import normalize_item
from .sourcing_import import import_sourcing_xlsx
from .sourcing_lookup import validate_sourcing_fields


@dataclass(frozen=True)
class InvalidSourcingRow:
    row_number: int
    item: str | None
    problems: tuple[str, ...]


@dataclass(frozen=True)
class SourcingImportConflict:
    row_number: int
    conflict: ItemConflict


@dataclass(frozen=True)
class SourcingDatabaseImportResult:
    loaded: int
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    conflicts: tuple[SourcingImportConflict, ...] = ()
    invalid_rows: tuple[InvalidSourcingRow, ...] = ()

    @property
    def conflict_count(self) -> int:
        return len(self.conflicts)

    @property
    def invalid_count(self) -> int:
        return len(self.invalid_rows)


def import_sourcing_to_database(
    xlsx_path: str | Path, database: ItemDatabase, *, actor: str, sheet_name: str | None = None,
    update_existing: bool = False,
) -> SourcingDatabaseImportResult:
    """Načte a ověří všechny neprázdné řádky před zahájením databázového zápisu."""
    if not actor.strip():
        raise ValueError("Zadejte autora importu.")
    source_path = Path(xlsx_path).resolve()
    if source_path == database.path:
        raise ValueError("Vstupní XLSX a databáze musí mít různé cesty.")
    workbook = import_sourcing_xlsx(source_path, sheet_name=sheet_name)
    records = dict(zip(workbook.row_numbers, workbook.records, strict=True))
    problems: dict[int, list[str]] = {}
    for warning in workbook.warnings:
        _, line = coordinate_from_string(warning.cell)
        problems.setdefault(line, []).append(f"{warning.cell}: {warning.message}")

    rows_by_key: dict[str, list[int]] = {}
    items: list[ItemData] = []
    for line, record in records.items():
        key = normalize_item(record.item)
        rows_by_key.setdefault(key, []).append(line)
        field_errors = validate_sourcing_fields(record.sourcing, record.material_type)
        if field_errors:
            problems.setdefault(line, []).extend(field_errors)
        items.append(ItemData(
            record.item, record.description, record.type, record.sourcing, record.material_type, record.special_alert,
        ))

    for key, rows in rows_by_key.items():
        if len(rows) > 1:
            message = f"Duplicitní normalizovaný Item {key!r} na řádcích {', '.join(map(str, rows))}."
            for line in rows:
                problems.setdefault(line, []).append(message)

    loaded = len(records.keys() | problems.keys())
    if problems:
        return SourcingDatabaseImportResult(
            loaded, invalid_rows=tuple(
                InvalidSourcingRow(line, records[line].item if line in records else None, tuple(problems[line]))
                for line in sorted(problems)
            ),
        )

    try:
        batch = database.import_batch(
            items, actor=actor, source=f"{source_path} [{workbook.sheet_name}]", update_existing=update_existing,
        )
    except ItemBatchWriteError as error:
        line = rows_by_key[error.item_key][0]
        raise ValueError(f"Řádek Excelu {line}, Item {error.item_key!r}: zápis dávky selhal. {error}") from error
    return SourcingDatabaseImportResult(
        loaded, batch.inserted, batch.updated, batch.unchanged,
        conflicts=tuple(SourcingImportConflict(rows_by_key[entry.item_key][0], entry) for entry in batch.conflicts),
    )
