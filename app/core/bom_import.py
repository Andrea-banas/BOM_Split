"""Načtení a validace exportu kusovníku Oracle TSV."""

import csv
import re
from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path
from typing import Protocol

_LEVEL, _ITEM, _QUANTITY, _EXTENDED_QUANTITY = 0, 1, 14, 17
_MIN_COLUMNS = _EXTENDED_QUANTITY + 1
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class BomImportError(ValueError):
    """Chyba obsahu exportu s fyzickým číslem řádku."""

    def __init__(
        self, line_number: int, message: str, *, reason: str = "The TSV row cannot be parsed.",
        cell: str | None = None, found: str | int | None = None, expected: str | int | None = None,
    ) -> None:
        self.line_number = line_number
        self.reason, self.cell = reason, cell
        self.found, self.expected = found, expected
        self.assembly: str | None = None
        self.item: str | None = None
        super().__init__(f"Řádek {line_number}: {message}")


@dataclass(frozen=True)
class BomRow:
    line_number: int
    values: tuple[str, ...]
    level: int
    item: str
    quantity: Decimal
    extended_quantity: Decimal


@dataclass(frozen=True)
class BomImport:
    headers: tuple[str, ...]
    duplicate_headers: tuple[str, ...]
    rows: tuple[BomRow, ...]


def _decode(data: bytes) -> str:
    if data.startswith((BOM_UTF16_LE, BOM_UTF16_BE)):
        encoding = "utf-16"
    # U UTF-16 bez BOM prozradí pořadí bajtů znaky ASCII, například TAB.
    elif data[1::2].count(0) > data[::2].count(0):
        encoding = "utf-16-le"
    elif data[::2].count(0) > data[1::2].count(0):
        encoding = "utf-16-be"
    else:
        encoding = "utf-8-sig"
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as error:
        prefix = data[:error.start].decode(encoding, errors="ignore")
        line_number = len(re.findall(r"\r\n|\r|\n", prefix)) + 1
        raise BomImportError(line_number, "Soubor obsahuje neplatný zápis UTF-8 nebo UTF-16.",
                             reason="The file contains invalid characters for its encoding.", expected="UTF-8 or UTF-16") from error


class _RecordReader(Protocol):
    @property
    def line_num(self) -> int: ...

    def __next__(self) -> list[str]: ...


def _read_record(reader: _RecordReader) -> tuple[int, tuple[str, ...]] | None:
    # Po zpracování víceřádkového pole CSV počítá všechny fyzické řádky.
    line_number = reader.line_num + 1
    try:
        return line_number, tuple(next(reader))
    except StopIteration:
        return None
    except csv.Error as error:
        raise BomImportError(line_number, f"Neplatný formát TSV ({error}).",
                             reason="The TSV field syntax is invalid.", found=str(error),
                             expected="Tab-separated fields with balanced quotes") from error


def _parse_level(value: str, line_number: int) -> int:
    try:
        if re.fullmatch(r"[0-9]+", value.strip()):
            return int(value)
    except ValueError as error:
        raise BomImportError(line_number, "Level (A) je příliš dlouhý.", reason="Level has too many digits.",
                             cell=f"A{line_number}", found=value, expected="A non-negative integer") from error
    raise BomImportError(line_number, f"Level (A) musí být nezáporné celé číslo, zadáno {value!r}.",
                         reason="Level is invalid.", cell=f"A{line_number}", found=value, expected="A non-negative integer")


def _parse_quantity(value: str, column: str, line_number: int) -> Decimal:
    number = value.strip()
    if _DECIMAL.fullmatch(number):
        try:
            return Decimal(number)
        except InvalidOperation:
            pass
    cell_column = {"Quantity (O)": "O", "Extended Quantity (R)": "R"}.get(column)
    message = f"Neplatná hodnota pro {column}: {value!r}." if number else f"Chybí {column}."
    raise BomImportError(
        line_number, message, reason=f"{column} is missing or is not a finite decimal.", found=value,
        expected="A finite decimal number", cell=f"{cell_column}{line_number}" if cell_column else None,
    )


def import_bom(path: str | Path, *, errors: list[BomImportError] | None = None) -> BomImport:
    """Načte TSV ze souboru a zachová původní hodnoty podle pozice."""
    content = _decode(Path(path).read_bytes())
    with StringIO(content, newline="") as stream:
        reader = csv.reader(stream, delimiter="\t", strict=True)
        header_record = _read_record(reader)
        if header_record is None:
            raise BomImportError(1, "Chybí hlavička a požadované sloupce A až R.",
                                 reason="The TSV header is missing.", found=0, expected="At least 18 columns (A–R)")
        header_line, headers = header_record
        if len(headers) < _MIN_COLUMNS:
            error = BomImportError(
                header_line,
                f"Chybí požadované sloupce. Nalezeno {len(headers)}, očekává se alespoň {_MIN_COLUMNS} (A až R).",
                reason="The header is missing required columns.", found=len(headers), expected="At least 18 columns (A–R)",
            )
            if errors is None:
                raise error
            errors.append(error)
            return BomImport(headers, (), ())
        duplicates = tuple(name for name, count in Counter(headers).items() if count > 1)
        fields = ((_LEVEL, "Level"), (_QUANTITY, "Quantity (O)"), (_EXTENDED_QUANTITY, "Extended Quantity (R)"))
        if errors is not None:
            fields = tuple((index, title) for index, title in fields
                           if headers[index].strip().casefold() == title.split(" (")[0].casefold())

        rows: list[BomRow] = []
        assembly = None
        while True:
            try:
                record = _read_record(reader)
            except BomImportError as error:
                if errors is None:
                    raise
                errors.append(error)
                break  # Po rozbité syntaxi CSV už nejsou hranice dalších záznamů důvěryhodné.
            if record is None:
                break
            line_number, values = record
            if len(values) != len(headers):
                error = BomImportError(
                    line_number,
                    f"Nesprávný počet sloupců. Nalezeno {len(values)}, očekává se {len(headers)} podle hlavičky.",
                    reason="The row has a different number of fields than the header.", found=len(values), expected=len(headers),
                )
                if errors is None:
                    raise error
                errors.append(error)
                assembly = None
                continue
            if errors is not None:
                parsed = {}
                row_errors = []
                for column, title in fields:
                    try:
                        if column == _LEVEL:
                            parsed[column] = _parse_level(values[column], line_number)
                        else:
                            parsed[column] = _parse_quantity(values[column], title, line_number)
                    except BomImportError as error:
                        row_errors.append(error)
                level = parsed.get(_LEVEL)
                item = values[_ITEM] if headers[_ITEM].strip().casefold() == "item" else ""
                if level is None or level <= 1:
                    assembly = (item or None) if level == 1 else None
                for error in row_errors:
                    error.item = item or None
                    error.assembly = assembly
                errors.extend(row_errors)
                if level is None or len(parsed) != 3:
                    continue
                rows.append(BomRow(line_number, values, level, values[_ITEM], parsed[_QUANTITY], parsed[_EXTENDED_QUANTITY]))
                continue
            try:
                level = _parse_level(values[_LEVEL], line_number)
                if level <= 1:
                    assembly = values[_ITEM] if level == 1 else None
                quantity = _parse_quantity(values[_QUANTITY], "Quantity (O)", line_number)
                extended = _parse_quantity(values[_EXTENDED_QUANTITY], "Extended Quantity (R)", line_number)
            except BomImportError as error:
                error.item = values[_ITEM] or None
                error.assembly = assembly
                raise
            rows.append(BomRow(line_number, values, level, values[_ITEM], quantity, extended))
    return BomImport(headers=headers, duplicate_headers=duplicates, rows=tuple(rows))
