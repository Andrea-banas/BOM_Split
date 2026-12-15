"""Doplnění Oracle cen do nového sešitu BOM Split COST."""

import csv
import os
from copy import copy
from dataclasses import dataclass, field
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, Iterable, Iterator, Mapping
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter, range_boundaries
from openpyxl.worksheet.table import TableColumn
from openpyxl.worksheet.worksheet import Worksheet

from .bom_export import ExcelPrecisionWarning
from .bom_import import BomImportError, _decode, _parse_quantity, _read_record, import_bom
from .bom_selection import AssemblyGroup, select_assembly_groups
from .cost_lookup import CostRowScope, InvalidUnitCost, UnitCostConflict, UnitCostValidationError, included_cost_lines, lookup_unit_costs
from .cost_scope import read_cost_scope, validate_workbook_scope, verify_saved_cost_scope, workbook_roots
from .export_naming import ExportNameError, workbook_name
from .project_metadata import ProjectMetadataError, read_project_metadata, verify_project_metadata
from .excel_formatting import (
    DATA_BORDER, GENERAL_NUMBER_FORMAT, excel_display_value, excel_numeric_value, number_format, style_header,
)
from .excel_numeric_xml import ExcelNumericValues, XlsxCoordinatesError
from .item_normalization import normalize_item
from .xlsx_item import XlsxItemError, read_xlsx_item

_HEADERS = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")
_COST_HEADERS = ("Unit cost", "Total cost")
_METADATA_HEADERS = {
    "měna": {
        "currency", "currency code", "cost currency", "unit cost currency", "price currency",
        "cost currency code", "unit cost currency code", "price currency code",
    },
    "cenová jednotka": {
        "price unit", "price uom", "cost unit", "cost uom", "unit cost uom", "unit cost unit",
        "price unit of measure", "cost unit of measure", "unit cost unit of measure",
        "pricing unit", "pricing uom", "pricing unit of measure",
    },
}


class CostExportError(ValueError):
    """Sešit nelze bezpečně ocenit."""


class CostDataError(CostExportError):
    def __init__(
        self, message: str, *, reason: str, item: str | None, cell: str, found: object, expected: object,
        remedy: str, row: int, source: str | None = None, sheet: str | None = None, workbook: str | None = None,
    ) -> None:
        super().__init__(message)
        self.reason, self.item, self.cell = reason, item, cell
        self.found, self.expected, self.remedy = found, expected, remedy
        self.row, self.source, self.sheet = row, source, sheet
        self.workbook = workbook


class CostValidationError(CostExportError):
    def __init__(self, prices: UnitCostValidationError | None, metadata: tuple[CostDataError, ...]) -> None:
        super().__init__("Ocenění obsahuje neplatné nebo konfliktní vstupy.")
        self.prices, self.metadata = prices, metadata


@dataclass(frozen=True)
class CostExportResult:
    path: Path
    precision_warnings: tuple[ExcelPrecisionWarning, ...]
    unit_costs: Mapping[str, Decimal | None] = field(default_factory=dict, compare=False, repr=False)


def _price_metadata_errors(
    paths: tuple[Path, ...], items: set[str], source_lines: CostRowScope | None = None, *, valid_prices_only: bool = False,
) -> Iterator[CostDataError]:
    # Jednotka běžného BOM množství sama o sobě neurčuje jednotku ceny.
    seen: dict[tuple[str, str], tuple[str, str, Path]] = {}
    conflicts: set[tuple[str, str, str]] = set()
    for path in paths:
        included = included_cost_lines(path, source_lines)
        with StringIO(_decode(path.read_bytes()), newline="") as stream:
            reader = csv.reader(stream, delimiter="\t", strict=True)
            headers = [name.strip().casefold() for name in next(reader)]
            cost_column = headers.index("unit cost")
            columns = [
                (index, kind)
                for index, name in enumerate(headers)
                for kind, names in _METADATA_HEADERS.items()
                if name in names
            ]
            if not columns:
                continue
            while (record := _read_record(reader)) is not None:
                line, cells = record
                if included is not None and line not in included:
                    continue
                if len(cells) <= max(1, cost_column) or not cells[cost_column].strip():
                    continue
                item = normalize_item(cells[1])
                if item not in items:
                    continue
                if valid_prices_only:
                    try:
                        _parse_quantity(cells[cost_column], "Unit Cost", line)
                    except BomImportError:
                        continue  # Tato cena se už hlásí a její metadata nejsou podkladem pro konflikt.
                for column, kind in columns:
                    value = cells[column].strip() if column < len(cells) else ""
                    if not value:
                        continue
                    key = (item, kind)
                    previous_key, previous_value, previous_path = seen.setdefault(
                        key, (value.casefold(), value, path)
                    )
                    conflict = (*key, value.casefold())
                    if previous_key != value.casefold() and conflict not in conflicts:
                        conflicts.add(conflict)
                        field = "currency" if kind == "měna" else "price unit"
                        yield CostDataError(
                            f"Item {item!r}: konfliktní {kind} {previous_value!r} ({previous_path.name}) "
                            f"a {value!r} ({path.name}).",
                            reason=f"This Item has conflicting {field} values.", item=item,
                            cell=f"{get_column_letter(column + 1)}{line}", row=line, source=path.name,
                            found=value, expected=f"The same {field} as the other occurrences ({previous_value})",
                            remedy=f"Check the {field} in Oracle and export consistent values for this Item.",
                        )


def _validate_price_metadata(
    paths: tuple[Path, ...], prices: Mapping[str, Decimal | None], source_lines: CostRowScope | None = None,
) -> None:
    error = next(_price_metadata_errors(paths, {key for key, price in prices.items() if price is not None}, source_lines), None)
    if error is not None:
        raise error


def _extend_cost_columns(sheet: Worksheet) -> None:
    for column, title in enumerate(_COST_HEADERS, start=7):
        header = sheet.cell(1, column)
        if not header.has_style:
            header._style = copy(sheet["F1"]._style)
        header.value = title
        style_header(header)
        letter = get_column_letter(column)
        dimension = sheet.column_dimensions[letter]
        dimension.width = max(dimension.width, 20)

    if sheet.auto_filter.ref:
        left, top, right, bottom = range_boundaries(sheet.auto_filter.ref)
        if left == top == 1 and 6 <= right < 8:
            sheet.auto_filter.ref = f"A1:H{bottom}"

    for table in sheet.tables.values():
        left, top, right, bottom = range_boundaries(table.ref)
        if left != 1 or top != 1 or right < 6:
            continue
        # Zachovej rozsah řádků tabulky i případný souhrnný řádek mimo filtr.
        if right < 8:
            table.ref = f"A1:H{bottom}"
        if table.autoFilter is not None and table.autoFilter.ref:
            filter_left, filter_top, filter_right, filter_bottom = range_boundaries(table.autoFilter.ref)
            if filter_right < 8:
                table.autoFilter.ref = f"{get_column_letter(filter_left)}{filter_top}:H{filter_bottom}"
        next_id = max(column.id for column in table.tableColumns) + 1
        for index, title in enumerate(_COST_HEADERS, start=6):
            if index >= len(table.tableColumns):
                table.tableColumns.append(TableColumn(id=next_id, name=title))
                next_id += 1
            else:
                column = table.tableColumns[index]
                column.name = title
                column.calculatedColumnFormula = None


def export_cost_workbook(
    xlsx_path: str | Path, tsv_paths: str | Path | Iterable[str | Path],
    *, source_lines: CostRowScope | None = None, summarize_errors: bool = False,
    diagnostic: Callable[[InvalidUnitCost | UnitCostConflict | CostDataError], None] | None = None,
) -> CostExportResult:
    """Vytvoří nový sešit se suffixem _COST vedle původního XLSX."""
    source = Path(xlsx_path)
    name = None
    if source.suffix.lower() != ".xlsx" or not source.name.startswith("BOM_Sourcing_Split_"):
        try:
            name = workbook_name(source.name)
        except ExportNameError:
            raise CostExportError("Očekává se soubor s podporovaným názvem BOM Split.") from None
    target = source.with_name(f"{source.stem}_COST.xlsx")
    # Pracovní _COST soubor je delší než finální název, ale musí se vejít do limitu komponenty.
    if len(target.name.encode("utf-8")) > 255:
        raise CostExportError("Název oceněného sešitu je příliš dlouhý.")
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Výstupní soubor již existuje: {target}")
    paths = (Path(tsv_paths),) if isinstance(tsv_paths, (str, Path)) else tuple(map(Path, tsv_paths))
    if not paths:
        raise CostExportError("Zadejte alespoň jeden Oracle TSV se sloupcem Unit Cost.")

    warnings: list[ExcelPrecisionWarning] = []
    with source.open("rb") as stream:
        with ZipFile(stream) as archive:
            scope = read_cost_scope(archive)
            project = read_project_metadata(archive)
            if name is not None and name.requires_project and project is None:
                raise ProjectMetadataError()
        book = load_workbook(stream)
        try:
            numeric = ExcelNumericValues()
            numeric.preserve_from(stream)
            if project is not None:
                roots = tuple(normalize_item(root) for root in workbook_roots(book, numbers=numeric.numbers_for("BOMs")))
                project.validate(source.name, roots, scoped=scope is not None)
            if scope is not None:
                validate_workbook_scope(book, scope, numbers=numeric.numbers_for("BOMs"))
                # Značka platí i při samostatném přecenění přes CLI.
                expected_lines = {}
                for path in paths:
                    selected, = select_assembly_groups(import_bom(path), (AssemblyGroup(1, scope.roots),))
                    expected_lines[path] = frozenset(row.line_number for row in selected.bom.rows)
                if source_lines is not None and source_lines != expected_lines:
                    raise CostExportError("Rozsah řádků COST neodpovídá metadatům zahrnutých sestav.")
                source_lines = expected_lines
            if "Sourcing" not in {sheet.title for sheet in book.worksheets}:
                raise CostExportError("Chybí list Sourcing.")
            sheet = book["Sourcing"]
            if tuple(sheet.cell(1, col).value for col in range(1, 7)) != _HEADERS:
                raise CostExportError("List Sourcing má neplatnou hlavičku v A1:F1.")

            numbers = numeric.numbers_for("Sourcing")
            items = {
                cell.row: item
                for (cell,) in sheet.iter_rows(min_row=2, max_col=1)
                if (item := normalize_item(read_xlsx_item(cell, numbers=numbers)))
            }
            def metadata_errors(keys, *, valid_prices_only=False):
                result = []
                for issue in _price_metadata_errors(paths, keys, source_lines, valid_prices_only=valid_prices_only):
                    if diagnostic is not None:
                        diagnostic(issue)
                    result.append(issue)
                return tuple(result)

            try:
                lookup = lookup_unit_costs(paths, items.values(), source_lines=source_lines, diagnostic=diagnostic)
            except UnitCostValidationError as error:
                if not summarize_errors:
                    raise
                metadata = metadata_errors(set(items.values()), valid_prices_only=True)
                raise CostValidationError(error, metadata) from None
            priced = {item for item, price in lookup.prices.items() if price is not None}
            if priced and summarize_errors:
                metadata = metadata_errors(priced)
                if metadata:
                    raise CostValidationError(None, metadata)
            elif priced:
                _validate_price_metadata(paths, lookup.prices, source_lines)
            _extend_cost_columns(sheet)

            for row, item in items.items():
                price = lookup.prices[item]
                unit = sheet.cell(row, 7)
                total = sheet.cell(row, 8)
                unit.border = total.border = DATA_BORDER
                numeric.forget(unit)
                numeric.forget(total)
                unit.value = total.value = None
                if price is None:
                    continue
                try:
                    stored = excel_numeric_value(price)
                except OverflowError as error:
                    raise CostDataError(
                        f"Sourcing!G{row}: cena je mimo číselný rozsah XLSX.",
                        reason="Unit Cost is outside the Excel numeric range.", item=item, cell=f"G{row}",
                        row=row, sheet="Sourcing", found=price, expected="A finite price within the Excel numeric range",
                        remedy="Check the original Unit Cost in Oracle, then export again.",
                    ) from error
                if stored != price:
                    warnings.append(ExcelPrecisionWarning(sheet.title, unit.coordinate, price))
                numeric.write(unit, stored)
                total.value = f'=IF(G{row}="","",G{row}*D{row})'
                unit.number_format = number_format(stored)
                quantity = sheet.cell(row, 4).value
                # Odhad ovlivní jen formát H, vlastní hodnotu dál počítá Excel vzorcem.
                total.number_format = (
                    number_format(excel_display_value(float(stored) * quantity))
                    if type(quantity) in (int, float) else GENERAL_NUMBER_FORMAT
                )

            # Hotový soubor zveřejníme až po úspěšném zápisu bez přepsání cíle.
            with TemporaryDirectory(prefix=".bom-cost-", dir=target.parent) as staging:
                pending = Path(staging) / target.name
                numeric.save(book, pending)
                verify_saved_cost_scope(pending, scope)
                if project is not None:
                    verify_project_metadata(pending, project)
                if os.name == "nt":
                    os.rename(pending, target)
                else:
                    os.link(pending, target)
        except XlsxCoordinatesError as error:
            raise CostExportError(f"{source.name} · {error}") from error
        except XlsxItemError as error:
            raise CostDataError(
                error.describe(source.name), reason=error.user_reason, item=None, cell=error.cell,
                found=error.found, expected=error.expected, remedy=error.remedy, row=error.row,
                sheet=error.sheet, workbook=source.name,
            ) from error
        finally:
            book.close()
    return CostExportResult(target, tuple(warnings), lookup.prices)
