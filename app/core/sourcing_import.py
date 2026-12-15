"""Import sourcingových záznamů z pojmenovaných sloupců souboru XLSX."""

from contextlib import ExitStack
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.cell.read_only import EmptyCell, ReadOnlyCell
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from .excel_numeric_xml import XlsxCoordinatesError
from .item_normalization import normalize_item
from .revision_xlsx import read_item_numbers
from .sourcing_lookup import SourcingRecord
from .xlsx_item import XlsxItemError, read_xlsx_item

_HEADERS = ("Item", "Description", "Type", "Sourcing", "Material type", "Special alert")
_REQUIRED = frozenset({"Item", "Sourcing", "Material type"})


class SourcingImportError(ValueError):
    """Sešit neodpovídá očekávanému formátu sourcingu."""


@dataclass(frozen=True)
class SourcingImportWarning:
    cell: str
    message: str


@dataclass(frozen=True)
class SourcingImportResult:
    sheet_name: str
    records: tuple[SourcingRecord, ...]
    warnings: tuple[SourcingImportWarning, ...]
    row_numbers: tuple[int, ...] = ()


def sourcing_columns(header: tuple[ReadOnlyCell | EmptyCell, ...]) -> dict[str, int]:
    known = {name.casefold(): name for name in _HEADERS}
    columns = {}
    for index, cell in enumerate(header):
        name = known.get(str(cell.value).strip().casefold())
        if name is not None:
            if name in columns:
                raise SourcingImportError(f"Duplicate column: {name}.")
            columns[name] = index
    missing = _REQUIRED - columns.keys()
    if missing:
        raise SourcingImportError("Missing columns: " + ", ".join(sorted(missing)) + ".")
    return columns


def import_sourcing_xlsx(
    path: str | Path | bytes, *, sheet_name: str | None = None,
    bounds: tuple[int, int] | None = None, literal_only: bool = False,
    filename: str | None = None, collect_item_errors: bool = False,
) -> SourcingImportResult:
    """Načte aktivní či zadaný list s hlavičkou v prvním řádku."""
    records: list[SourcingRecord] = []
    row_numbers: list[int] = []
    warnings: list[SourcingImportWarning] = []
    characters = 0
    filename = filename or ("XLSX" if isinstance(path, bytes) else Path(path).name)
    with ExitStack() as stack:
        # Druhé čtení rozliší prázdnou buňku od vzorce bez uložené hodnoty.
        values_file = stack.enter_context(BytesIO(path) if isinstance(path, bytes) else Path(path).open("rb"))
        values_book = load_workbook(values_file, read_only=True, data_only=True, keep_links=False)
        stack.callback(values_book.close)
        formulas_file = stack.enter_context(BytesIO(path) if isinstance(path, bytes) else Path(path).open("rb"))
        formulas_book = load_workbook(formulas_file, read_only=True, data_only=False, keep_links=False)
        stack.callback(formulas_book.close)

        if sheet_name is not None and sheet_name not in values_book.sheetnames:
            raise SourcingImportError(f"List {sheet_name!r} v sešitu chybí.")
        values_sheet = values_book.active if sheet_name is None else values_book[sheet_name]
        if not isinstance(values_sheet, ReadOnlyWorksheet):
            raise SourcingImportError("Zvolený list neobsahuje tabulku se sourcingovými záznamy.")
        formulas_sheet = formulas_book[values_sheet.title]
        max_row, max_col = bounds or (None, None)
        header = next(formulas_sheet.iter_rows(max_row=1, max_col=max_col), ())
        try:
            columns = sourcing_columns(header)
        except SourcingImportError as error:
            if literal_only:
                raise
            raise SourcingImportError(f"List {values_sheet.title!r}: neplatná hlavička v A1:F1. {error}") from error
        try:
            with ZipFile(formulas_file) as archive:
                item_numbers = read_item_numbers(archive, values_sheet.title, columns["Item"] + 1)
        except XlsxCoordinatesError as error:
            raise SourcingImportError(f"{filename} · {error}") from error
        end = max(columns.values()) + 1
        values_rows = values_sheet.iter_rows(min_row=2, max_row=max_row, max_col=end)
        formula_rows = formulas_sheet.iter_rows(min_row=2, max_row=max_row, max_col=end)

        for line, (value_cells, formula_cells) in enumerate(zip(values_rows, formula_rows, strict=True), start=2):
            if all(formula_cells[index].value is None for index in columns.values()):
                continue
            values: dict[str, str | None] = {}
            for name, index in columns.items():
                value_cell, formula_cell = value_cells[index], formula_cells[index]
                address = f"{get_column_letter(index + 1)}{line}"
                value = value_cell.value
                if name == "Item":
                    try:
                        text = read_xlsx_item(formula_cell, numbers=item_numbers)
                    except XlsxItemError as error:
                        if not (literal_only or collect_item_errors):
                            raise SourcingImportError(error.describe(filename)) from error
                        reason = f"{error.user_reason} {error.remedy}" if literal_only else f"{error} {error.local_remedy}"
                        warnings.append(SourcingImportWarning(address, f"{filename} · {error.sheet}. {reason}"))
                        text = None
                else:
                    if formula_cell.data_type == "f":
                        if literal_only:
                            warnings.append(SourcingImportWarning(address, "Replace this formula with its literal value."))
                        elif value is None:
                            warnings.append(SourcingImportWarning(address, "Vzorec nemá uložený vypočtený výsledek."))
                    if value_cell.data_type == "e":
                        message = f"Excel cell error: {value}." if literal_only else f"Buňka obsahuje chybu Excelu {value}."
                        warnings.append(SourcingImportWarning(address, message))
                        value = None
                    text = str(value) if value is not None else None
                if literal_only and text is not None:
                    if len(text) > 32767:
                        warnings.append(SourcingImportWarning(address, "This cell exceeds the Excel text limit."))
                        text = None
                    else:
                        characters += len(text)
                        if characters > 16 * 1024**2:
                            raise SourcingImportError("The worksheet contains too much text to import.")
                values[name] = text

            item = values["Item"]
            if item is None:
                continue
            if not normalize_item(item).strip():
                message = "Enter an Item." if literal_only else "Řádek bez použitelného Item byl přeskočen."
                warnings.append(SourcingImportWarning(f"{get_column_letter(columns['Item'] + 1)}{line}", message))
                continue
            description, item_type, sourcing, material_type, alert = (values.get(name) for name in _HEADERS[1:])
            records.append(SourcingRecord(item, description or "", item_type or "", sourcing, material_type, alert or ""))
            row_numbers.append(line)

    return SourcingImportResult(values_sheet.title, tuple(records), tuple(warnings), tuple(row_numbers))
