"""Společné formáty výstupů BOM Split a COST."""

from copy import copy
from decimal import Decimal
from sys import float_info

from openpyxl.cell import Cell
from openpyxl.styles import Border, PatternFill, Side

_HEADER_FILL = PatternFill(fill_type="solid", fgColor="FF1F4E78")
_GRID_LINE = Side(style="thin", color="FFD9D9D9")
DATA_BORDER = Border(left=_GRID_LINE, right=_GRID_LINE, top=_GRID_LINE, bottom=_GRID_LINE)
GENERAL_NUMBER_FORMAT = "0.###############"


def style_header(cell: Cell) -> None:
    font = copy(cell.font)
    font.bold = True
    font.color = "FFFFFFFF"
    cell.font = font
    cell.fill = _HEADER_FILL


def excel_display_value(number: float) -> Decimal:
    """Odhad zobrazované hodnoty v 15 platných číslicích Excelu."""
    return Decimal(format(number, ".15g"))


def loses_excel_precision(original: Decimal, number: float, display: Decimal) -> bool:
    # Delší výpis float může obsahovat binární artefakty i u běžných cen.
    return display != original or 0 < abs(number) < float_info.min


def number_format(display: Decimal) -> str:
    if not display.is_finite():
        return GENERAL_NUMBER_FORMAT
    decimals = max(0, -int(display.as_tuple().exponent))
    if display and (decimals > 15 or display.adjusted() >= 16):
        return "0.##############E+00"
    return "0." + "#" * decimals if decimals else "0"
