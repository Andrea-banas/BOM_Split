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

    def __init__(self, line_number: int, message: str) -> None:
        self.line_number = line_number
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
        raise BomImportError(line_number, "Soubor obsahuje neplatný zápis UTF-8 nebo UTF-16.") from error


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
        raise BomImportError(line_number, f"Neplatný formát TSV ({error}).") from error


def _parse_level(value: str, line_number: int) -> int:
    try:
        if re.fullmatch(r"[0-9]+", value.strip()):
            return int(value)
    except ValueError as error:
        raise BomImportError(line_number, "Level (A) je příliš dlouhý.") from error
    raise BomImportError(line_number, f"Level (A) musí být nezáporné celé číslo, zadáno {value!r}.")


def _parse_quantity(value: str, column: str, line_number: int) -> Decimal:
    number = value.strip()
    if not number:
        raise BomImportError(line_number, f"Chybí {column}.")
    if _DECIMAL.fullmatch(number):
        try:
            return Decimal(number)
        except InvalidOperation as error:
            raise BomImportError(line_number, f"Neplatná hodnota pro {column}: {value!r}.") from error
    raise BomImportError(line_number, f"Neplatná hodnota pro {column}: {value!r}.")


def import_bom(path: str | Path) -> BomImport:
    """Načte TSV ze souboru a zachová původní hodnoty podle pozice."""
    content = _decode(Path(path).read_bytes())
    with StringIO(content, newline="") as stream:
        reader = csv.reader(stream, delimiter="\t", strict=True)
        header_record = _read_record(reader)
        if header_record is None:
            raise BomImportError(1, "Chybí hlavička a požadované sloupce A až R.")
        header_line, headers = header_record
        if len(headers) < _MIN_COLUMNS:
            raise BomImportError(
                header_line,
                f"Chybí požadované sloupce. Nalezeno {len(headers)}, očekává se alespoň {_MIN_COLUMNS} (A až R).",
            )
        duplicates = tuple(name for name, count in Counter(headers).items() if count > 1)

        rows: list[BomRow] = []
        while (record := _read_record(reader)) is not None:
            line_number, values = record
            if len(values) != len(headers):
                raise BomImportError(
                    line_number,
                    f"Nesprávný počet sloupců. Nalezeno {len(values)}, očekává se {len(headers)} podle hlavičky.",
                )
            rows.append(BomRow(
                line_number=line_number,
                values=values,
                level=_parse_level(values[_LEVEL], line_number),
                item=values[_ITEM],
                quantity=_parse_quantity(values[_QUANTITY], "Quantity (O)", line_number),
                extended_quantity=_parse_quantity(values[_EXTENDED_QUANTITY], "Extended Quantity (R)", line_number),
            ))
    return BomImport(headers=headers, duplicate_headers=duplicates, rows=tuple(rows))
