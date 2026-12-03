"""Import sourcingových záznamů ze sloupců A–F souboru XLSX."""

import re
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.cell.read_only import EmptyCell, ReadOnlyCell
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from .item_normalization import normalize_item
from .sourcing_lookup import SourcingRecord

_HEADERS = ("Item", "Description", "Type", "Sourcing", "Material type", "Special alert")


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


def _item_text(cell: ReadOnlyCell | EmptyCell) -> str:
    value = cell.value
    if value is None or cell.data_type == "e":
        return ""
    # U číselných Item respektujeme jednoduché masky typu 000000.
    if type(value) is int and value >= 0 and re.fullmatch(r"0+", cell.number_format):
        return str(value).zfill(len(cell.number_format))
    return str(value)


def import_sourcing_xlsx(
    path: str | Path, *, sheet_name: str | None = None
) -> SourcingImportResult:
    """Načte aktivní či zadaný list s hlavičkou v prvním řádku."""
    records: list[SourcingRecord] = []
    row_numbers: list[int] = []
    warnings: list[SourcingImportWarning] = []
    with ExitStack() as stack:
        # Druhé čtení rozliší prázdnou buňku od vzorce bez uložené hodnoty.
        values_file = stack.enter_context(Path(path).open("rb"))
        values_book = load_workbook(values_file, read_only=True, data_only=True, keep_links=False)
        stack.callback(values_book.close)
        formulas_file = stack.enter_context(Path(path).open("rb"))
        formulas_book = load_workbook(formulas_file, read_only=True, data_only=False, keep_links=False)
        stack.callback(formulas_book.close)

        if sheet_name is not None and sheet_name not in values_book.sheetnames:
            raise SourcingImportError(f"List {sheet_name!r} v sešitu chybí.")
        values_sheet = values_book.active if sheet_name is None else values_book[sheet_name]
        if not isinstance(values_sheet, ReadOnlyWorksheet):
            raise SourcingImportError("Zvolený list neobsahuje tabulku se sourcingovými záznamy.")
        formulas_sheet = formulas_book[values_sheet.title]
        values_rows = values_sheet.iter_rows(max_col=len(_HEADERS))
        formula_rows = formulas_sheet.iter_rows(min_row=2, max_col=len(_HEADERS))
        header = next(values_rows, ())
        if tuple(str(cell.value).strip().casefold() for cell in header) != tuple(
            name.casefold() for name in _HEADERS
        ):
            raise SourcingImportError(f"List {values_sheet.title!r}: neplatná hlavička v A1:F1.")

        for line, (value_cells, formula_cells) in enumerate(zip(values_rows, formula_rows, strict=True), start=2):
            if all(cell.value is None for cell in formula_cells):
                continue
            values: list[str | None] = []
            for column, (value_cell, formula_cell) in enumerate(zip(value_cells, formula_cells, strict=True), start=1):
                address = f"{get_column_letter(column)}{line}"
                value = value_cell.value
                if formula_cell.data_type == "f" and value is None:
                    warnings.append(SourcingImportWarning(address, "Vzorec nemá uložený vypočtený výsledek."))
                if value_cell.data_type == "e":
                    warnings.append(SourcingImportWarning(address, f"Buňka obsahuje chybu Excelu {value}."))
                    value = None
                values.append(str(value) if value is not None else None)

            item = _item_text(value_cells[0])
            if not normalize_item(item).strip():
                warnings.append(SourcingImportWarning(f"A{line}", "Řádek bez použitelného Item byl přeskočen."))
                continue
            _, description, item_type, sourcing, material_type, alert = values
            records.append(SourcingRecord(item, description or "", item_type or "", sourcing, material_type, alert or ""))
            row_numbers.append(line)

    return SourcingImportResult(values_sheet.title, tuple(records), tuple(warnings), tuple(row_numbers))
