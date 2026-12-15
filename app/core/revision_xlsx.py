"""Omezené čtení historických sešitů pro validaci revizních vstupů."""

import re
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from posixpath import normpath
from typing import BinaryIO, Iterator
from xml.etree import ElementTree as ET
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple
from openpyxl.workbook.workbook import Workbook

from .cost_scope import CostScope, CostScopeError, read_cost_scope
from .excel_numeric_xml import read_numeric_values
from .project_metadata import ProjectMetadata, read_project_metadata
from .revision_snapshot import RevisionXlsxError, data_snapshot
from .xlsx_item import XlsxItemError, read_xlsx_item

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")
_ADDRESS = re.compile(r"[A-Z]{1,3}[1-9][0-9]{0,6}")
_READ_SHEETS = ("BOMs", "BOMs_Split", "Sourcing")


@dataclass(frozen=True)
class RevisionInputLimits:
    tsv_bytes: int = 25 * 1024**2
    xlsx_bytes: int = 64 * 1024**2
    unpacked_bytes: int = 256 * 1024**2
    archive_members: int = 2048
    sheet_cells: int = 2_500_000
    quantity_digits: int = 10_000

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 1 for value in (
            self.tsv_bytes, self.xlsx_bytes, self.unpacked_bytes, self.archive_members, self.sheet_cells, self.quantity_digits,
        )):
            raise ValueError("Limity vstupů musejí být kladná celá čísla.")


def _check_archive(archive: ZipFile, limits: RevisionInputLimits) -> None:
    entries = archive.infolist()
    if len(entries) > limits.archive_members or sum(entry.file_size for entry in entries) > limits.unpacked_bytes:
        raise RevisionXlsxError("xlsx_limit", "Rozbalený XLSX překračuje povolený limit velikosti nebo počtu částí.")
    names: set[str] = set()
    for entry in entries:
        name = entry.filename
        key = name.casefold()
        parts = name.rstrip("/").split("/")
        if (key in names or any(part in {"", ".", ".."} for part in parts) or "\\" in name or ":" in name
                or entry.flag_bits & 1):
            raise RevisionXlsxError("unsafe_archive", "XLSX obsahuje nebezpečnou, šifrovanou nebo duplicitní část.")
        names.add(key)
        # Zakáže DTD ještě před tím, než XML dostane openpyxl nebo ElementTree.
        with archive.open(entry) as stream:
            tail = b""
            while chunk := stream.read(64 * 1024):
                sample = tail + chunk.replace(b"\x00", b"")
                if b"<!DOCTYPE" in sample:
                    raise RevisionXlsxError("unsafe_archive", "XML sešitu nesmí obsahovat deklaraci DTD.")
                tail = sample[-8:]


def _sheet_members(archive: ZipFile) -> dict[str, str]:
    with archive.open("xl/_rels/workbook.xml.rels") as stream:
        targets = {entry.attrib["Id"]: entry.attrib["Target"] for entry in ET.parse(stream).getroot()
                   if entry.tag == f"{_PACKAGE_REL}Relationship"
                   and entry.get("Type", "").endswith("/worksheet") and entry.get("TargetMode") != "External"}
    with archive.open("xl/workbook.xml") as stream:
        sheets = ET.parse(stream).getroot().findall(f"{_MAIN}sheets/{_MAIN}sheet")
    members = {}
    seen: set[str] = set()
    for sheet in sheets:
        name = sheet.attrib["name"]
        if name.casefold() in seen:
            raise RevisionXlsxError("invalid_xlsx", "XLSX obsahuje duplicitní jméno listu.")
        seen.add(name.casefold())
        target = targets.get(sheet.get(f"{_OFFICE_REL}id"))
        if target is not None:
            member = normpath(target[1:] if target.startswith("/") else f"xl/{target}")
            if not member.startswith("xl/") or "\\" in member or ":" in member:
                raise RevisionXlsxError("unsafe_archive", "XLSX obsahuje nepovolený odkaz na část listu.")
            members[name] = member
    return members


def read_item_numbers(archive: ZipFile, sheet: str, column: int) -> dict[str, str]:
    return read_numeric_values(archive, _sheet_members(archive)[sheet], sheet=sheet, column=column)


@dataclass(frozen=True)
class _SheetGrid:
    rows: int
    columns: int
    numbers: dict[str, str]


def _read_grid(archive: ZipFile, member: str, limits: RevisionInputLimits, sheet: str,
               errors: list[RevisionXlsxError] | None = None) -> _SheetGrid:
    row_limit = col_limit = 0
    numbers: dict[str, str] = {}
    with archive.open(member) as stream:
        for _, row in ET.iterparse(stream):
            if row.tag != f"{_MAIN}row":
                continue
            row_number = int(row.attrib["r"])
            if not row_limit < row_number <= 1_048_576:
                raise RevisionXlsxError("invalid_xlsx", "XLSX obsahuje neplatné pořadí řádků.", sheet=sheet, row=row_number)
            row_limit, previous_column = row_number, 0
            for cell in row.findall(f"{_MAIN}c"):
                address = cell.get("r", "")
                if not _ADDRESS.fullmatch(address):
                    error = RevisionXlsxError("invalid_xlsx", "XLSX obsahuje neplatnou souřadnici buňky.",
                                            sheet=sheet, row=row_number, found=address, expected=f"An Excel address on row {row_number}",
                                            user_reason="A worksheet cell has an invalid address.")
                    if errors is None:
                        raise error
                    errors.append(error)
                    continue
                actual_row, column = coordinate_to_tuple(address)
                if actual_row != row_number or not previous_column < column <= 16_384:
                    error = RevisionXlsxError("invalid_xlsx", "XLSX obsahuje duplicitní nebo neplatnou souřadnici buňky.",
                                            sheet=sheet, row=row_number, cell=address,
                                            expected="One correctly ordered cell per column on this row",
                                            user_reason="The worksheet has a duplicate or misplaced cell.")
                    if errors is None:
                        raise error
                    errors.append(error)
                    continue
                previous_column = column
                col_limit = max(col_limit, column)
                if cell.get("t", "n") == "n" and cell.find(f"{_MAIN}f") is None:
                    value = cell.findtext(f"{_MAIN}v")
                    if value:
                        if not _NUMBER.fullmatch(value):
                            error = RevisionXlsxError("invalid_xlsx", "XLSX obsahuje neplatnou numerickou buňku.",
                                                    sheet=sheet, row=row_number, cell=address, found=value,
                                                    expected="A finite decimal number",
                                                    user_reason="The worksheet stores invalid numeric data in this cell.")
                            if errors is None:
                                raise error
                            errors.append(error)
                            continue
                        numbers[address] = value
            row.clear()
            if row_limit * max(1, col_limit) > limits.sheet_cells:
                raise RevisionXlsxError("xlsx_limit", "Mřížka listu překračuje povolený počet buněk.", sheet=sheet)
    return _SheetGrid(row_limit, col_limit, numbers)


@dataclass(frozen=True)
class XlsxRow:
    number: int
    values: tuple[object, ...]
    item_text: str
    formula_columns: frozenset[int]
    item_error: XlsxItemError | None = None


class RevisionXlsxReader:
    def __init__(self, workbook: Workbook, grids: dict[str, _SheetGrid], cost_scope: CostScope | None = None,
                 errors: tuple[RevisionXlsxError | CostScopeError, ...] = (),
                 project: ProjectMetadata | None = None) -> None:
        self._workbook = workbook
        self._grids = grids
        self.sheetnames = tuple(workbook.sheetnames)
        self.cost_scope = cost_scope
        self.project = project
        self.errors = errors
        self.unavailable_sheets = frozenset(error.sheet for error in errors if error.sheet)

    def rows(self, sheet_name: str, item_column: int) -> Iterator[XlsxRow]:
        if sheet_name not in self._grids:
            raise RevisionXlsxError("missing_sheet", f"Povinný list {sheet_name} musí být běžný datový list XLSX.",
                                    sheet=sheet_name)
        grid = self._grids[sheet_name]
        if not grid.rows or not grid.columns:
            return
        sheet = self._workbook[sheet_name]
        for row_number, cells in enumerate(sheet.iter_rows(max_row=grid.rows, max_col=grid.columns), start=1):
            values = tuple(
                Decimal(grid.numbers[cell.coordinate])
                if cell.data_type == "n" and cell.value is not None else cell.value
                for cell in cells
            )
            formula_columns = frozenset(index for index, cell in enumerate(cells) if cell.data_type == "f")
            item, item_error = "", None
            if row_number > 1 and item_column < len(cells) and item_column not in formula_columns:
                try:
                    item = read_xlsx_item(cells[item_column], numbers=grid.numbers)
                except XlsxItemError as error:
                    item_error = error
            yield XlsxRow(row_number, values, item, formula_columns, item_error)


@contextmanager
def validated_revision_source(path: Path, limits: RevisionInputLimits) -> Iterator[BinaryIO]:
    """Vrátí pouze bezpečný datový proud; známý doplněk odstraní výhradně v paměti."""
    with path.open("rb") as source:
        if source.seek(0, 2) > limits.xlsx_bytes:
            raise RevisionXlsxError("xlsx_limit", "XLSX překračuje povolenou velikost souboru.")
        with ZipFile(source) as archive:
            _check_archive(archive, limits)
            snapshot = data_snapshot(archive)
        if snapshot is not None:
            with snapshot:
                yield snapshot
        else:
            source.seek(0)
            yield source


@contextmanager
def read_revision_xlsx(path: Path, limits: RevisionInputLimits, *, diagnostics: bool = False,
                       errors: list[RevisionXlsxError | CostScopeError] | None = None) -> Iterator[RevisionXlsxReader]:
    with validated_revision_source(path, limits) as source:
        with ZipFile(source) as archive:
            if errors is None:
                errors = []
            try:
                cost_scope = read_cost_scope(archive)
            except CostScopeError as error:
                if not diagnostics:
                    raise
                errors.append(error)
                cost_scope = None
            try:
                project = read_project_metadata(archive)
            except CostScopeError as error:
                if not diagnostics:
                    raise
                errors.append(error)
                project = None
            members = _sheet_members(archive)
            grids = {}
            for name in _READ_SHEETS:
                if name not in members:
                    continue
                before = len(errors)
                try:
                    grid = _read_grid(archive, members[name], limits, name, errors if diagnostics else None)
                except (RevisionXlsxError, ParseError, KeyError, ValueError) as error:
                    if not diagnostics:
                        raise
                    errors.append(error if isinstance(error, RevisionXlsxError) else RevisionXlsxError(
                        "invalid_xlsx", "XML listu nelze bezpečně načíst.", sheet=name))
                else:
                    if len(errors) == before:
                        grids[name] = grid
        source.seek(0)
        workbook = load_workbook(source, read_only=True, data_only=False, keep_links=False)
        try:
            yield RevisionXlsxReader(workbook, grids, cost_scope, tuple(errors), project)
        finally:
            workbook.close()
