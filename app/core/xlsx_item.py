"""Načtení textové identity Item z buňky XLSX."""

import re
from decimal import Decimal, InvalidOperation
from typing import Mapping

from openpyxl.cell import Cell
from openpyxl.cell.read_only import EmptyCell, ReadOnlyCell


_ZERO_MASK = re.compile(r"0{2,255}")


class XlsxItemError(ValueError):
    expected = "Item stored as text or as an integer with a valid zero mask"
    remedy = "Re-enter the exact Item from the original source as text."
    local_remedy = "Zadejte přesný Item z původního zdroje znovu jako text."

    def __init__(self, cell: Cell | ReadOnlyCell, code: str, reason: str, user_reason: str) -> None:
        super().__init__(reason)
        self.code, self.user_reason = code, user_reason
        self.sheet, self.cell, self.row = cell.parent.title, cell.coordinate, cell.row
        self.found = cell.value

    def describe(self, filename: str) -> str:
        return f"{filename} · {self.sheet}!{self.cell}: {self} {self.local_remedy}"


def read_xlsx_item(
    cell: Cell | ReadOnlyCell | EmptyCell, *, numbers: Mapping[str, str] | None = None,
) -> str:
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, str) and cell.data_type in {"s", "str", "inlineStr"}:
        return value
    if cell.data_type == "n":
        if type(value) is int:
            number = Decimal(value)
        else:
            # openpyxl převádí desetinné a exponenciální zápisy na float.
            # Při ověřování identity použijeme původní numerický zápis z XML.
            token = numbers.get(cell.coordinate) if numbers is not None else None
            try:
                number = Decimal(token) if token is not None else None
            except InvalidOperation:
                number = None
        if number is not None and number.is_finite() and number >= 0:
            # U Item je významná i koncová nula, kterou mohl doplnit Excel.
            # Nuly přidané až maskou se do limitu hodnoty nepočítají.
            if number >= 10**15:
                raise XlsxItemError(cell, "item_precision", "Numerický Item překračuje 15 číslic a mohl ztratit přesnost.",
                                    "The numeric Item exceeds 15 digits and may have lost precision.")
            if number == number.to_integral_value():
                digits = str(int(number))
                mask = cell.number_format or ""
                if len(mask) >= len(digits) and _ZERO_MASK.fullmatch(mask):
                    return digits.zfill(len(mask))
                raise XlsxItemError(cell, "ambiguous_item", "Numerický Item nemá platnou nulovou masku pro tuto hodnotu.",
                                    "The numeric Item has no valid zero mask for this value.")
    raise XlsxItemError(cell, "invalid_item", "Item musí být text nebo nezáporné celé číslo s platnou nulovou maskou.",
                        "Item must be text or a non-negative integer with a valid zero mask.")
