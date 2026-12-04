"""Přesný desetinný zápis numerických buněk vytvořených openpyxl."""

import re
from decimal import Decimal
from pathlib import Path
from posixpath import normpath
from tempfile import TemporaryFile
from typing import Mapping
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import Workbook
from openpyxl.cell import Cell

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_OFFICE_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_NUMERIC_CELL = re.compile(
    rb'(<c\b(?=[^>]*\bt="n")(?=[^>]*\br="([A-Z]+[0-9]+)")[^>]*><v>)[^<]*(</v>)'
)
_NUMERIC_TOKEN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?")


class ExcelNumericValues:
    """Zaznamená přesný zápis konstant, ostatní XML zachová od openpyxl."""

    def __init__(self) -> None:
        self._sheets: dict[str, dict[str, str]] = {}

    def preserve_from(self, source: Path) -> None:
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
                document = ET.fromstring(archive.read(member))
                values = self._sheets.setdefault(sheet.attrib["name"], {})
                for cell in document.iter(f"{_MAIN}c"):
                    if cell.get("t", "n") != "n" or cell.find(f"{_MAIN}f") is not None:
                        continue
                    value = cell.findtext(f"{_MAIN}v")
                    address = cell.get("r")
                    if address and value and _NUMERIC_TOKEN.fullmatch(value.strip()):
                        values[address] = value.strip()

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
