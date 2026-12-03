import csv
from copy import copy
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.table import Table, TableStyleInfo

from app.core.cost_export import CostExportError, export_cost_workbook
from app.core.cost_lookup import UnitCostValidationError

SHEETS = (
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
    "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
)
HEADERS = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")


def write_costs(path: Path, header: tuple[str, ...], *rows: tuple[str, ...]) -> Path:
    with path.open("w", encoding="utf-16", newline="") as stream:
        csv.writer(stream, delimiter="\t").writerows((header, *rows))
    return path


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "BOM_Sourcing_Split_SYNTHETIC_rev.A00.xlsx"
    book = Workbook()
    book.remove(book.active)
    for name in SHEETS:
        sheet = book.create_sheet(name)
        if name != "Sourcing":
            sheet["A1"] = "Unchanged"
            sheet["B2"] = "=1+2"
            sheet["B2"].font = Font(bold=True, italic=True)
            sheet["B2"].fill = PatternFill("solid", fgColor="F0C000")
            sheet["B2"].number_format = "0.00"
            sheet.column_dimensions["B"].width = 28
            sheet.freeze_panes = "B2"
    sheet = book["Sourcing"]
    sheet.append(HEADERS)
    sheet["F1"].font = Font(bold=True)
    sheet.append((" --0007", "Synthetic", "Part", 2.5, "Metal", "Buy America"))
    sheet.append(("ZERO", "Synthetic", "Part", 4, "Metal", "Buy America"))
    sheet.append(("MISSING", "Synthetic", "Part", 1, "Metal", "Buy America", 99, "=99*D4"))
    sheet.append(("0007", "Other synthetic", "Part", 7, "Metal", "Buy America"))
    sheet["D2"].number_format = "0.0000"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = "A1:F5"
    table = Table(displayName="SourcingTable", ref="A1:F5")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    sheet.add_table(table)
    book.save(path)
    book.close()
    return path


def test_cost_export_preserves_originals_and_updates_only_expected_columns(source: Path, tmp_path: Path) -> None:
    first = write_costs(tmp_path / "one.tsv", ("Unit Cost", "Item"), ("2.25", "0007"))
    second = write_costs(tmp_path / "two.tsv", ("Level", "Item", "Unit Cost"), ("1", "ZERO", "0"))
    inputs = (source, first, second)
    before = tuple(path.read_bytes() for path in inputs)

    result = export_cost_workbook(source, (first, second))

    assert result.path == source.with_name(f"{source.stem}_COST.xlsx")
    assert result.precision_warnings == ()
    assert tuple(path.read_bytes() for path in inputs) == before
    book = load_workbook(result.path)
    original = load_workbook(source)
    try:
        assert tuple(book.sheetnames) == SHEETS
        for name in (name for name in SHEETS if name != "Sourcing"):
            sheet, initial = book[name], original[name]
            assert tuple(sheet.values) == tuple(initial.values)
            assert copy(sheet["B2"].font) == copy(initial["B2"].font)
            assert copy(sheet["B2"].fill) == copy(initial["B2"].fill)
            assert sheet["B2"].number_format == initial["B2"].number_format
            assert sheet.column_dimensions["B"].width == initial.column_dimensions["B"].width
            assert sheet.freeze_panes == initial.freeze_panes
        sheet = book["Sourcing"]
        assert tuple(sheet.iter_rows(max_col=6, values_only=True)) == tuple(
            original["Sourcing"].iter_rows(max_col=6, values_only=True)
        )
        assert sheet["A2"].data_type == "s"
        assert sheet["D2"].number_format == "0.0000"
        assert sheet.freeze_panes == "A2"
        assert (sheet["G1"].value, sheet["H1"].value) == ("Unit cost", "Total cost")
        for row, price in ((2, 2.25), (3, 0), (5, 2.25)):
            assert sheet[f"G{row}"].value == price
            assert sheet[f"G{row}"].data_type == "n"
            assert sheet[f"H{row}"].value == f'=IF(G{row}="","",G{row}*D{row})'
            assert sheet[f"H{row}"].data_type == "f"
        assert sheet["G4"].value is None and sheet["H4"].value is None
        assert sheet.auto_filter.ref == "A1:H5"
        table = sheet.tables["SourcingTable"]
        assert table.ref == table.autoFilter.ref == "A1:H5"
        assert table.column_names == [*HEADERS, "Unit cost", "Total cost"]
        assert table.tableStyleInfo.showRowStripes
    finally:
        original.close()
        book.close()


@pytest.mark.parametrize("price", ["N/A", "2"])
def test_conflicting_or_invalid_prices_leave_no_output(source: Path, tmp_path: Path, price: str) -> None:
    costs = write_costs(tmp_path / "prices.tsv", ("Level", "Item", "Unit Cost"),
                        ("1", "0007", "1"), ("1", "0007", price))
    before = source.read_bytes()
    with pytest.raises(UnitCostValidationError):
        export_cost_workbook(source, costs)
    assert not source.with_name(f"{source.stem}_COST.xlsx").exists()
    assert not tuple(tmp_path.glob(".bom-cost-*"))
    assert source.read_bytes() == before


@pytest.mark.parametrize(("column", "first", "second"), [
    ("Unit Cost Currency", "USD", "EUR"), ("Price UOM", "EA", "BOX"),
])
def test_equal_prices_with_conflicting_metadata_block_export(
    source: Path, tmp_path: Path, column: str, first: str, second: str
) -> None:
    header = ("Level", "Item", "Unit Cost", column)
    a = write_costs(tmp_path / "a.tsv", header, ("1", "0007", "5.0", first))
    b = write_costs(tmp_path / "b.tsv", header, ("1", "-0007", "5", second))
    with pytest.raises(CostExportError, match=r"0007.*konfliktní.*a.tsv.*b.tsv"):
        export_cost_workbook(source, (a, b))
    assert not source.with_name(f"{source.stem}_COST.xlsx").exists()


def test_existing_output_is_not_overwritten(source: Path, tmp_path: Path) -> None:
    costs = write_costs(tmp_path / "prices.tsv", ("Level", "Item", "Unit Cost"), ("1", "0007", "1"))
    target = source.with_name(f"{source.stem}_COST.xlsx")
    target.write_bytes(b"existing file")
    with pytest.raises(FileExistsError):
        export_cost_workbook(source, costs)
    assert target.read_bytes() == b"existing file"


def test_large_prices_are_numeric_and_report_precision_loss(source: Path, tmp_path: Path) -> None:
    price = "123456789012345678901.123456789"
    costs = write_costs(tmp_path / "prices.tsv", ("Level", "Item", "Unit Cost"), ("1", "0007", price))
    result = export_cost_workbook(source, costs)
    assert {(warning.sheet, warning.cell, warning.value) for warning in result.precision_warnings} == {
        ("Sourcing", "G2", Decimal(price)), ("Sourcing", "G5", Decimal(price)),
    }
    book = load_workbook(result.path)
    try:
        assert book["Sourcing"]["G2"].data_type == "n"
    finally:
        book.close()


def test_cost_format_suppresses_binary_artifacts_without_changing_formula(source: Path, tmp_path: Path) -> None:
    costs = write_costs(tmp_path / "prices.tsv", ("Level", "Item", "Unit Cost"), ("1", "0007", "0.500002"))
    result = export_cost_workbook(source, costs)
    assert result.precision_warnings == ()
    book = load_workbook(result.path)
    try:
        sheet = book["Sourcing"]
        assert sheet["G1"].fill.fgColor.rgb == sheet["H1"].fill.fgColor.rgb == "FF1F4E78"
        assert sheet["G1"].font.bold and sheet["G1"].font.color.rgb == "FFFFFFFF"
        assert sheet["G2"].value == pytest.approx(0.500002)
        assert sheet["G2"].number_format == sheet["H2"].number_format == "0.######"
        assert sheet["H2"].value == '=IF(G2="","",G2*D2)'
        assert sheet["D2"].value == 2.5
        assert sheet["G4"].value is None and sheet["G4"].border.bottom.color.rgb == "FFD9D9D9"
    finally:
        book.close()
