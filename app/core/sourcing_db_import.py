"""Validace a transakční import sourcingového Excelu do SQLite v3."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_from_string

from .database import ItemBatchWriteError, ItemConflict, ItemData, ItemDatabase
from .item_normalization import normalize_item
from .revision_xlsx import RevisionInputLimits, _check_archive, _read_grid, _sheet_members
from .sourcing_import import SourcingImportError, SourcingImportResult, import_sourcing_xlsx, sourcing_columns
from .sourcing_lookup import ALLOWED_SOURCING, validate_sourcing_fields

SOURCING_IMPORT_LIMITS = RevisionInputLimits(
    xlsx_bytes=8 * 1024**2, unpacked_bytes=64 * 1024**2, archive_members=256, sheet_cells=200_000,
)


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


@dataclass(frozen=True)
class PreparedSourcingImport:
    loaded: int
    valid_items: tuple[ItemData, ...]
    lines: dict[str, int]
    invalid_rows: tuple[InvalidSourcingRow, ...]


def sourcing_import_sheets(content: bytes) -> dict[str, tuple[int, int]]:
    """Inspect an untrusted workbook before passing it to the common Excel parser."""
    limits = SOURCING_IMPORT_LIMITS
    if not content or len(content) > limits.xlsx_bytes:
        raise SourcingImportError("Choose a non-empty XLSX file of at most 8 MiB.")
    with ZipFile(BytesIO(content)) as archive:
        _check_archive(archive, limits)
        content_types = ElementTree.fromstring(archive.read("[Content_Types].xml"))
        spreadsheet_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
        if not any(entry.get("PartName") == "/xl/workbook.xml" and entry.get("ContentType") == spreadsheet_type
                   for entry in content_types):
            raise SourcingImportError("Choose a standard XLSX workbook without macros.")
        for name in archive.namelist():
            path = name.casefold()
            if path.startswith(("xl/externallinks/", "xl/embeddings/", "xl/activex/")) or path.endswith("vbaproject.bin"):
                raise SourcingImportError("Remove macros, linked workbooks and embedded objects before importing.")
            if path.endswith(".rels"):
                relationships = ElementTree.fromstring(archive.read(name))
                if any(entry.get("TargetMode") == "External" for entry in relationships):
                    raise SourcingImportError("Remove external links before importing this XLSX.")
        members = _sheet_members(archive)
        grids = {name: _read_grid(archive, member, limits, name) for name, member in members.items()}
        if sum(grid.rows * max(1, grid.columns) for grid in grids.values()) > limits.sheet_cells:
            raise SourcingImportError("The workbook exceeds the limit of 200,000 cells.")

    book = load_workbook(BytesIO(content), read_only=True, keep_links=False)
    relevant = {}
    errors = []
    try:
        for name, grid in grids.items():
            if not grid.rows or not grid.columns:
                continue
            header = next(book[name].iter_rows(max_row=1, max_col=grid.columns), ())
            try:
                sourcing_columns(header)
            except SourcingImportError as error:
                if len(errors) < 3:
                    errors.append(f"{name}: {error}")
            else:
                relevant[name] = (grid.rows, grid.columns)
    finally:
        book.close()
    if not relevant:
        raise SourcingImportError("No sheet has the required Item, Sourcing and Material type headers. " + " ".join(errors))
    return relevant


def prepare_sourcing_import(workbook: SourcingImportResult, *, english: bool = False) -> PreparedSourcingImport:
    records = dict(zip(workbook.row_numbers, workbook.records, strict=True))
    problems: dict[int, list[str]] = {}
    for warning in workbook.warnings:
        _, line = coordinate_from_string(warning.cell)
        problems.setdefault(line, []).append(f"{warning.cell}: {warning.message}")

    rows_by_key: dict[str, list[int]] = {}
    items: dict[int, ItemData] = {}
    for line, record in records.items():
        key = normalize_item(record.item)
        rows_by_key.setdefault(key, []).append(line)
        field_errors = validate_sourcing_fields(record.sourcing, record.material_type)
        if field_errors:
            if english:
                field_errors = tuple(message for invalid, message in (
                    (record.sourcing not in ALLOWED_SOURCING, "Choose an allowed Sourcing value."),
                    (not (record.material_type or "").strip(), "Enter a Material type."),
                ) if invalid)
            problems.setdefault(line, []).extend(field_errors)
        items[line] = ItemData(
            record.item, record.description, record.type, record.sourcing, record.material_type, record.special_alert,
        )

    for key, rows in rows_by_key.items():
        if len(rows) > 1:
            positions = ", ".join(map(str, rows[:20] if english else rows))
            if english and len(rows) > 20:
                positions += f", and {len(rows) - 20} more"
            message = (f"Duplicate Item {key!r} on rows {positions}." if english else
                       f"Duplicitní normalizovaný Item {key!r} na řádcích {positions}.")
            for line in rows:
                problems.setdefault(line, []).append(message)

    return PreparedSourcingImport(
        len(records.keys() | problems.keys()),
        tuple(item for line, item in items.items() if line not in problems),
        {key: lines[0] for key, lines in rows_by_key.items()},
        tuple(InvalidSourcingRow(line, records[line].item if line in records else None, tuple(problems[line]))
              for line in sorted(problems)),
    )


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
    workbook = import_sourcing_xlsx(source_path, sheet_name=sheet_name, collect_item_errors=True)
    prepared = prepare_sourcing_import(workbook)
    if prepared.invalid_rows:
        return SourcingDatabaseImportResult(
            prepared.loaded, invalid_rows=prepared.invalid_rows,
        )

    try:
        batch = database.import_batch(
            prepared.valid_items, actor=actor, source=f"{source_path} [{workbook.sheet_name}]",
            update_existing=update_existing,
        )
    except ItemBatchWriteError as error:
        line = prepared.lines[error.item_key]
        raise ValueError(f"Řádek Excelu {line}, Item {error.item_key!r}: zápis dávky selhal. {error}") from error
    return SourcingDatabaseImportResult(
        prepared.loaded, batch.inserted, batch.updated, batch.unchanged,
        conflicts=tuple(SourcingImportConflict(prepared.lines[entry.item_key], entry) for entry in batch.conflicts),
    )
