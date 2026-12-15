"""Společné formáty výstupů BOM Split a COST."""

from copy import copy
from decimal import ROUND_HALF_EVEN, Context, Decimal
from math import isfinite
from sys import float_info

from openpyxl.cell import Cell
from openpyxl.styles import Border, PatternFill, Side

_HEADER_FILL = PatternFill(fill_type="solid", fgColor="FF1F4E78")
_GRID_LINE = Side(style="thin", color="FFD9D9D9")
DATA_BORDER = Border(left=_GRID_LINE, right=_GRID_LINE, top=_GRID_LINE, bottom=_GRID_LINE)
GENERAL_NUMBER_FORMAT = "0.###############"
_EXCEL_MAX = Decimal("9.99999999999999E+307")
_EXCEL_MIN = Decimal(str(float_info.min))


def style_header(cell: Cell) -> None:
    font = copy(cell.font)
    font.bold = True
    font.color = "FFFFFFFF"
    cell.font = font
    cell.fill = _HEADER_FILL


def excel_display_value(number: float) -> Decimal:
    """Odhad zobrazované hodnoty v 15 platných číslicích Excelu."""
    return Decimal(format(number, ".15g"))


def excel_numeric_value(original: Decimal) -> Decimal:
    """Připraví konstantu pro Excel přímo z Decimal, bez mezikroku přes float."""
    if not original.is_finite():
        raise OverflowError("Hodnota není konečná.")
    magnitude = original.copy_abs()
    if magnitude < _EXCEL_MIN:
        return Decimal(0)
    context = Context(prec=15, rounding=ROUND_HALF_EVEN)
    value = original.normalize(context=context)
    if value.copy_abs() > _EXCEL_MAX:
        raise OverflowError("Hodnota je mimo číselný rozsah XLSX.")
    return value


def excel_binary64_forms(value: Decimal) -> frozenset[Decimal]:
    """Přesné alternativní zápisy jedné hodnoty binary64, pouze pro porovnávání."""
    binary = float(value)
    if not isfinite(binary) or (value and binary == 0):
        return frozenset({value})
    forms = {Decimal(format(binary, precision)) for precision in (".16g", ".17g")}
    # Zaokrouhlení na 15 číslic či sousední binary64 není jen změna zápisu.
    return frozenset({value} | {form for form in forms if float(form) == binary})


def number_format(display: Decimal) -> str:
    if not display.is_finite():
        return GENERAL_NUMBER_FORMAT
    decimals = max(0, -int(display.as_tuple().exponent))
    if display and (decimals > 15 or display.adjusted() >= 16):
        return "0.##############E+00"
    return "0." + "#" * decimals if decimals else "0"
