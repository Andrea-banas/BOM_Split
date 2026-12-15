"""Přesný desetinný zápis numerických buněk vytvořených openpyxl."""

import re
from decimal import Decimal
from pathlib import Path
from posixpath import normpath
from tempfile import TemporaryFile
from typing import BinaryIO, Mapping
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.utils.cell import coordinate_to_tuple, get_column_letter

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NUMERIC_CELL = re.compile(
    rb'(<c\b(?=[^>]*\bt="n")(?=[^>]*\br="([A-Z]+[0-9]+)")[^>]*><v>)[^<]*(</v>)'
)
_NUMERIC_TOKEN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


class XlsxCoordinatesError(ValueError):
    def __init__(self, location: str, reason: str) -> None:
        super().__init__(f"{location}: {reason}. Use an intact copy of this worksheet.")


def read_numeric_values(archive: ZipFile, member: str, *, sheet: str, column: int | None = None) -> dict[str, str]:
    values = {}
    previous_row = 0
    with archive.open(member) as stream:
        for _, row in ET.iterparse(stream):
            if row.tag != f"{_MAIN}row":
                continue
            row_reference = row.get("r")
            try:
                row_number = int(row_reference) if row_reference is not None else previous_row + 1
            except ValueError:
                raise XlsxCoordinatesError(f"{sheet}, row {row_reference!r}", "Invalid row number") from None
            if not 1 <= row_number <= 1_048_576:
                raise XlsxCoordinatesError(f"{sheet}, row {row_number}", "Invalid row number")
            if row_number <= previous_row:
                raise XlsxCoordinatesError(f"{sheet}, row {row_number}", "Duplicate or out-of-order row")
            previous_row = row_number
            column_number = 0
            seen_columns = set()
            for cell in row.findall(f"{_MAIN}c"):
                reference = cell.get("r")
                if reference:
                    try:
                        cell_row, column_number = coordinate_to_tuple(reference)
                    except ValueError:
                        raise XlsxCoordinatesError(f"{sheet}!{reference}", "Invalid cell address") from None
                    if cell_row != row_number:
                        raise XlsxCoordinatesError(f"{sheet}!{reference}", "Cell address points to a different row")
                else:
                    column_number += 1
                if not 1 <= column_number <= 16_384:
                    raise XlsxCoordinatesError(f"{sheet}, row {row_number}", "Invalid cell column")
                if column_number in seen_columns:
                    address = f"{get_column_letter(column_number)}{row_number}"
                    raise XlsxCoordinatesError(f"{sheet}!{address}", "Duplicate cell address")
                seen_columns.add(column_number)
                if column is not None and column_number != column:
                    continue
                if cell.get("t", "n") != "n" or cell.find(f"{_MAIN}f") is not None:
                    continue
                value = cell.findtext(f"{_MAIN}v", "").strip()
                if _NUMERIC_TOKEN.fullmatch(value):
                    address = f"{get_column_letter(column_number)}{row_number}"
                    values[address] = value
            row.clear()
    return values


class ExcelNumericValues:
    """Zaznamená přesný zápis konstant, ostatní XML zachová od openpyxl."""

    def __init__(self) -> None:
        self._sheets: dict[str, dict[str, str]] = {}

    def preserve_from(self, source: Path | BinaryIO) -> None:
        """Převezme zápis numerických konstant ze zdrojového sešitu."""
        with ZipFile(source) as archive:
            workbook = ET.fromstring(archive.read("xl/workbook.xml"))
            relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
            worksheets = {
                rel.attrib["Id"]: rel.attrib["Target"]
                for rel in relationships.findall(f"{_PACKAGE_REL}Relationship")
                if rel.attrib["Type"].endswith("/worksheet")
            }
            for sheet in workbook.findall(f"{_MAIN}sheets/{_MAIN}sheet"):
                target = worksheets.get(sheet.attrib[f"{_OFFICE_REL}id"])
                if target is None:
                    continue
                member = target[1:] if target.startswith("/") else normpath(f"xl/{target}")
                title = sheet.attrib["name"]
                values = self._sheets.setdefault(title, {})
                values.update(read_numeric_values(archive, member, sheet=title))

    def numbers_for(self, sheet: str) -> Mapping[str, str]:
        return self._sheets.get(sheet, {})

    def forget(self, cell: Cell) -> None:
        self._sheets.get(cell.parent.title, {}).pop(cell.coordinate, None)

    def write(self, cell: Cell, value: Decimal) -> None:
        cell.value = value
        self._sheets.setdefault(cell.parent.title, {})[cell.coordinate] = str(value)

    def save(self, book: Workbook, path: Path, *, sheet_payloads: Mapping[str, bytes] | None = None) -> None:
        with TemporaryFile() as staging:
            book.save(staging)
            members = {
                sheet.path.lstrip("/"): self._sheets[sheet.title]
                for sheet in book.worksheets
                if self._sheets.get(sheet.title)
            }
            archived = {sheet.path.lstrip("/"): sheet_payloads[sheet.title] for sheet in book.worksheets
                        if sheet_payloads and sheet.title in sheet_payloads}
            with ZipFile(staging) as source, ZipFile(path, "w") as target:
                for entry in source.infolist():
                    payload = archived[entry.filename] if entry.filename in archived else source.read(entry)
                    if entry.filename in members:
                        payload = _replace_numeric_values(payload, members[entry.filename])
                    target.writestr(entry, payload)


def _replace_numeric_values(payload: bytes, values: dict[str, str]) -> bytes:
    pending = dict(values)

    def replace(match: re.Match[bytes]) -> bytes:
        value = pending.pop(match[2].decode("ascii"), None)
        if value is None:
            return match[0]
        # Mění se pouze obsah <v> u numerické konstanty, typ buňky i styly zůstávají.
        return match[1] + value.encode("ascii") + match[3]

    result = _NUMERIC_CELL.sub(replace, payload)
    if pending:
        raise ValueError(f"V XML se nepodařilo uložit numerické buňky: {', '.join(pending)}.")
    return result
