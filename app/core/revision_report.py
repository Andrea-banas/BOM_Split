"""Zápis obou revizních reportů ze stejné sady událostí."""

from copy import copy
from typing import Iterable, TypeVar

from openpyxl.worksheet.worksheet import Worksheet

from .bom_export import ExcelPrecisionWarning, _append_row, _finish_sheet
from .excel_numeric_xml import ExcelNumericValues
from .revision_comparison import RevisionEvent

_SUMMARY_HEADERS = (
    "Assembly", "Sourcing", "Action", "Item", "Description", "New Revision", "Old Qty", "New Qty",
    "Old value", "New value",
)
_FIRST_ITEM_RECORD_HEADER = "First Item Record"
_DETAIL_HEADERS = (
    *_SUMMARY_HEADERS[:6], "Type", "Item Seq", "Quantity", "Extended Quantity", "Unit Cost", *_SUMMARY_HEADERS[6:],
)
_ACTION_COLORS = {
    "Add": "FF008000", "Document add": "FF008000",
    "Disable": "FFC00000", "Document disable": "FFC00000",
    "Quantity change": "FFC65911",
}
_T = TypeVar("_T")


def write_revision_report(
    sheet: Worksheet, events: Iterable[RevisionEvent], numeric: ExcelNumericValues, *, detail: bool = False,
) -> tuple[ExcelPrecisionWarning, ...]:
    warnings: list[ExcelPrecisionWarning] = []
    headers = _DETAIL_HEADERS if detail else (*_SUMMARY_HEADERS, _FIRST_ITEM_RECORD_HEADER)
    _append_row(sheet, 1, headers, warnings, numeric)
    ordered = sorted(events, key=lambda event: (event.assembly, event.action == "Unit Cost change"))
    seen_items: set[str] = set()
    for row, event in enumerate(ordered, 2):
        metadata = event.metadata
        occurrences = metadata.occurrences if metadata else ()
        full = event.full_bom_change
        raw = (full.new or full.old) if full else None
        values = (
            event.assembly, _common(entry.sourcing for entry in occurrences), event.action, event.item,
            _common(entry.description for entry in occurrences) if metadata else raw.description if raw else None,
            event.oracle_revision,
        )
        if detail:
            values += (
                _common(entry.type for entry in occurrences) if metadata else raw.type if raw else None,
                _common(entry.item_seq for entry in occurrences),
                _common(entry.quantity for entry in occurrences), metadata.total if metadata else None,
                _common(entry.unit_cost for entry in occurrences),
            )
        values += (event.old_quantity, event.new_quantity, event.old_value, event.new_value)
        if not detail:
            values += ("No" if event.item in seen_items else "Yes",)
            seen_items.add(event.item)
        _append_row(sheet, row, values, warnings, numeric)
        if event.action in _ACTION_COLORS:
            font = copy(sheet.cell(row, 3).font)
            font.color = _ACTION_COLORS[event.action]
            sheet.cell(row, 3).font = font
        if event.oracle_revision_changed:
            font = copy(sheet.cell(row, 6).font)
            font.color, font.bold = "FFFF0000", True
            sheet.cell(row, 6).font = font

    _finish_sheet(sheet)
    sheet.column_dimensions["F"].width = max(sheet.column_dimensions["F"].width, 17)
    if detail and sheet.max_row == 1:
        sheet["A2"] = "No changes detected"
    return tuple(warnings)


def _common(values: Iterable[_T]) -> _T | None:
    distinct = set(values)
    return distinct.pop() if len(distinct) == 1 else None
