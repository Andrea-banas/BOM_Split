"""Syntetické ověření identity Item v revizi, sourcingu a COST."""

from contextlib import closing
from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from app.core.cost_export import CostDataError, CostExportError, export_cost_workbook
from app.core.database import ItemDatabase
from app.core.excel_numeric_xml import ExcelNumericValues
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from app.core.sourcing_import import SourcingImportError, import_sourcing_xlsx
from app.core.xlsx_item import XlsxItemError, read_xlsx_item
from scripts.diagnose_cost import main as diagnose_cost_main
from scripts.import_sourcing_db import main as import_sourcing_main
from cost_scope_fixtures import create_export, part, scope_of, transform_zip
from test_cost_export import HEADERS as COST_HEADERS, write_costs
from test_revision_export import _database
from test_revision_input import bom_row, make_tsv, make_workbook
from test_web_sourcing_import import preview, row, submit, workbook, workflow


ITEM = "9150006125"
PADDED = "09150006125"
MASK = "0" * len(PADDED)
MAX_EXCEL_ITEM = 999999999999999
WIDE_ITEM = 1000000000000000


@pytest.mark.parametrize("value, mask, code", [
    (int(ITEM), "General", "ambiguous_item"),
    (int(ITEM), "0", "ambiguous_item"),
    (int(ITEM), "00000", "ambiguous_item"),
    (int(ITEM), "00000000000.00", "ambiguous_item"),
    (WIDE_ITEM, "0" * 16, "item_precision"),
    (-7, "0000", "invalid_item"),
])
def test_numeric_item_requires_a_safe_value_and_mask(value, mask, code):
    with closing(Workbook()) as book:
        cell = book.active["B2"]
        cell.value, cell.number_format = value, mask
        with pytest.raises(XlsxItemError) as rejected:
            read_xlsx_item(cell)
    assert rejected.value.code == code


def test_sourcing_reader_uses_exact_xml_for_integral_numeric_items(tmp_path):
    path = tmp_path / "exact.xlsx"
    with closing(load_workbook(BytesIO(workbook(row(ITEM), row(PADDED), row(str(WIDE_ITEM)))))) as book:
        sheet = book.active
        sheet["C3"].number_format = MASK
        sheet["C5"].number_format = "0" * 16
        numeric = ExcelNumericValues()
        numeric.write(sheet["C3"], Decimal(f"{ITEM}.0"))
        numeric.write(sheet["C5"], Decimal(f"{MAX_EXCEL_ITEM}.0"))
        sheet["A5"], sheet["D5"] = "Metal", "Buy America"
        numeric.save(book, path)
        assert [record.item for record in import_sourcing_xlsx(path).records] == [
            ITEM, PADDED, str(WIDE_ITEM), f"0{MAX_EXCEL_ITEM}",
        ]
        # Desetinná část se po načtení do float ztratí.
        numeric.write(sheet["C5"], Decimal(f"{MAX_EXCEL_ITEM}.001"))
        numeric.save(book, path)
    with pytest.raises(SourcingImportError) as rejected:
        import_sourcing_xlsx(path)
    assert "exact.xlsx · Materials!C5" in str(rejected.value)
    assert "nezáporné celé číslo" in str(rejected.value)


def test_revision_keeps_both_items_and_prices_distinct(tmp_path):
    rows = (bom_row(1, "ROOT"), bom_row(2, ITEM, cost="2"), bom_row(2, PADDED, cost="9"))
    prices = {ITEM: "2", PADDED: "9"}
    previous = make_workbook(tmp_path, "synthetic", "A00", rows, costs=prices)
    with closing(load_workbook(previous)) as book:
        for sheet, address in (("BOMs", "B4"), ("BOMs_Split", "B4"), ("Sourcing", "A4")):
            cell = book[sheet][address]
            cell.value, cell.number_format = int(ITEM), MASK
        book.save(previous)
    oracle = make_tsv(tmp_path, rows)
    validated = validate_revision_inputs(oracle, (previous,))
    assert validated.batch is not None, validated.issues
    occurrences = validated.batch.workbooks[0].occurrences[1:]
    assert [(entry.item_key, entry.unit_cost) for entry in occurrences] == [(ITEM, Decimal(2)), (PADDED, Decimal(9))]

    result = export_bom_revision(oracle, (previous,), _database(tmp_path, rows).path, tmp_path / "revision")
    assert result.issues == ()
    assert result.workbooks[0].events == ()


@pytest.mark.parametrize("value, mask, code", [
    (int(ITEM), "General", "ambiguous_item"),
    (WIDE_ITEM, "0" * 16, "item_precision"),
])
def test_revision_blocks_ambiguous_item_before_export_even_with_exact_current_match(tmp_path, value, mask, code):
    root = bom_row(1, "ROOT")
    historical = (root, bom_row(2, PADDED))
    current = (root, bom_row(2, str(value)))
    previous = make_workbook(tmp_path, "synthetic", "A00", historical)
    locations = {("BOMs", "B3"), ("BOMs_Split", "B3"), ("Sourcing", "A3")}
    with closing(load_workbook(previous)) as book:
        for sheet, address in locations:
            cell = book[sheet][address]
            cell.value, cell.number_format = value, mask
        book.save(previous)
    oracle = make_tsv(tmp_path, current)
    destination = tmp_path / "revision"
    result = export_bom_revision(oracle, (previous,), _database(tmp_path, current).path, destination)
    assert result.workbooks == () and result.report_path is None and not destination.exists()
    assert {(issue.sheet, issue.cell) for issue in result.issues} == locations
    for issue in result.issues:
        assert issue.code == code and issue.workbook == previous.name
        assert issue.user_reason and issue.remedy == "Re-enter the exact Item from the original source as text."


def test_sourcing_preview_shows_item_identity_errors_and_blocks_writes(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    with closing(load_workbook(BytesIO(workbook(row(ITEM), row(int(ITEM)), row(WIDE_ITEM))))) as book:
        book.active["C4"].number_format = "0" * 16
        payload = BytesIO()
        book.save(payload)
    before = db.path.read_bytes()
    location, html, token = preview(client, payload.getvalue())
    assert "synthetic catalog.xlsx" in html and "Materials" in html
    assert "C3:" in html and "no valid zero mask" in html
    assert "C4:" in html and "exceeds 15 digits" in html
    assert "Re-enter the exact Item from the original source as text." in html
    assert token == "" and submit(client, location, "import", preview_id="forged").status_code == 409
    assert db.path.read_bytes() == before and not db.read_sourcing_items()


def test_cli_sourcing_import_rejects_entire_batch_with_file_sheet_and_cell(tmp_path, capsys):
    source = tmp_path / "synthetic catalog.xlsx"
    source.write_bytes(workbook(row(ITEM), row(int(ITEM))))
    database = tmp_path / "synthetic.sqlite3"
    assert import_sourcing_main([str(source), str(database), "--author", "tester"]) == 1
    error = capsys.readouterr().err
    assert "C3:" in error and "synthetic catalog.xlsx · Materials" in error
    assert "nemá platnou nulovou masku" in error and "z původního zdroje znovu jako text" in error
    assert not database.exists()


@pytest.mark.parametrize("value, mask, reason", [
    (int(ITEM), "General", "no valid zero mask"),
    (WIDE_ITEM, "0" * 16, "exceeds 15 digits"),
])
def test_cost_prices_text_and_masked_items_separately_and_rejects_unsafe_numbers(tmp_path, value, mask, reason):
    rows = (bom_row(1, "ROOT"), bom_row(2, ITEM), bom_row(2, PADDED))
    source = make_workbook(tmp_path, "synthetic", "A00", rows)
    oracle = write_costs(tmp_path / "synthetic.tsv", ("Unit Cost", "Item"), ("2", ITEM), ("9", PADDED))
    with closing(load_workbook(source)) as book:
        cell = book["Sourcing"]["A4"]
        cell.value, cell.number_format = value, mask
        book.save(source)
        before = source.read_bytes()
        with pytest.raises(CostDataError) as rejected:
            export_cost_workbook(source, oracle)
        error = rejected.value
        assert (error.workbook, error.sheet, error.cell) == (source.name, "Sourcing", "A4")
        assert reason in error.reason and "source as text" in error.remedy
        assert list(tmp_path.glob("*.xlsx")) == [source] and source.read_bytes() == before

        cell.value, cell.number_format = int(ITEM), MASK
        book.save(source)
    result = export_cost_workbook(source, oracle)
    with closing(load_workbook(result.path)) as output:
        assert [output["Sourcing"][cell].value for cell in ("G3", "G4")] == [2, 9]


def test_scoped_cost_reads_a_masked_root_and_preserves_scope(tmp_path):
    rows = (part(1, PADDED), part(2, "SHARED", cost="2"), part(1, ITEM), part(2, "SHARED", cost="9"))
    oracle, source, _ = create_export(tmp_path, rows=rows, roots=(PADDED,))
    with closing(load_workbook(source)) as book:
        root = book["BOMs"]["B2"]
        root.value, root.number_format = int(ITEM), MASK
        book.save(source)
    cost = export_cost_workbook(source, oracle)
    assert cost.unit_costs["SHARED"] == Decimal(2)
    assert scope_of(cost.path).roots == (PADDED,)


def test_cost_diagnostics_rejects_general_item_before_lookup(tmp_path, capsys):
    source = make_workbook(tmp_path, "synthetic", "A00", (bom_row(1, ITEM),))
    with closing(load_workbook(source)) as book:
        book["Sourcing"]["A2"] = int(ITEM)
        book.save(source)
    assert diagnose_cost_main([str(source), str(tmp_path / "unused.tsv")]) == 1
    error = capsys.readouterr().err
    assert source.name in error and "Sourcing!A2" in error and "nemá platnou nulovou masku" in error


def _item_coordinates_workbook(tmp_path, layout):
    path = tmp_path / "BOM_Sourcing_Split_coordinates_rev.A00.xlsx"
    output = BytesIO()
    with closing(Workbook()) as book:
        sheet = book.active
        sheet.title = "Sourcing"
        sheet.append(COST_HEADERS)
        sheet.append((int(ITEM), "Synthetic", "Part", 1, "Metal", "Buy America"))
        sheet.append((ITEM, "Synthetic", "Part", 1, "Metal", "Buy America"))
        sheet["A2"].number_format = "0" * 16 if layout == "duplicate_row" else MASK
        book.save(output)

    member = "xl/worksheets/sheet1.xml"
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(output) as archive:
        document = ET.fromstring(archive.read(member))
    grid = document.find(f"{ns}sheetData")
    row_two = grid.find(f"{ns}row[@r='2']")
    cell = row_two.find(f"{ns}c[@r='A2']")
    value = cell.find(f"{ns}v")
    value.text = f"{ITEM}.0"
    if layout == "duplicate_row":
        value.text = "1.000000000000001e15"
        duplicate = deepcopy(row_two)
        duplicate.find(f"{ns}c[@r='A2']/{ns}v").text = "8.0"
        grid.append(duplicate)
    elif layout == "duplicate_text_cell":
        text_row = grid.find(f"{ns}row[@r='3']")
        text_row.append(deepcopy(text_row.find(f"{ns}c[@r='A3']")))
        value.text = ITEM
    elif layout == "misplaced_cell":
        cell.set("r", "A10")
    elif layout == "implicit_coordinates":
        del row_two.attrib["r"]
        del cell.attrib["r"]
    path.write_bytes(transform_zip(output.getvalue(), {member: ET.tostring(document, encoding="utf-8")}))
    return path


@pytest.mark.parametrize("layout, location, reason", [
    ("duplicate_row", "Sourcing, row 2", "Duplicate or out-of-order row"),
    ("duplicate_text_cell", "Sourcing!A3", "Duplicate cell address"),
    ("misplaced_cell", "Sourcing!A10", "Cell address points to a different row"),
])
def test_cli_sourcing_and_cost_reject_ambiguous_xlsx_coordinates(tmp_path, capsys, monkeypatch, layout, location, reason):
    source = _item_coordinates_workbook(tmp_path, layout)
    database = tmp_path / "synthetic.sqlite3"
    assert import_sourcing_main([str(source), str(database), "--author", "tester"]) == 1
    imported = capsys.readouterr()
    assert source.name in imported.err and location in imported.err and reason in imported.err
    assert not database.exists()

    def unexpected_lookup(*args, **kwargs):
        pytest.fail("COST nesmí hledat ceny pro sešit s nejednoznačnými souřadnicemi.")

    monkeypatch.setattr("scripts.diagnose_cost.lookup_unit_costs", unexpected_lookup)
    assert diagnose_cost_main([str(source), str(tmp_path / "unused.tsv")]) == 1
    diagnosed = capsys.readouterr()
    assert source.name in diagnosed.err and location in diagnosed.err and reason in diagnosed.err
    assert diagnosed.out == ""

    monkeypatch.setattr("app.core.cost_export.lookup_unit_costs", unexpected_lookup)
    with pytest.raises(CostExportError) as rejected:
        export_cost_workbook(source, tmp_path / "unused.tsv")
    assert source.name in str(rejected.value) and location in str(rejected.value) and reason in str(rejected.value)
    assert list(tmp_path.glob("*.xlsx")) == [source]


def test_cli_sourcing_and_cost_preserve_item_identity_with_implicit_coordinates(tmp_path, capsys):
    source = _item_coordinates_workbook(tmp_path, "implicit_coordinates")
    database = ItemDatabase(tmp_path / "synthetic.sqlite3")
    assert import_sourcing_main([str(source), str(database.path), "--author", "tester"]) == 0
    assert {record.data.item for record in database.read_sourcing_items()} == {ITEM, PADDED}
    capsys.readouterr()

    oracle = write_costs(tmp_path / "synthetic.tsv", ("Unit Cost", "Item"), ("0", ITEM), ("9", PADDED))
    assert diagnose_cost_main([str(source), str(oracle)]) == 0
    diagnosed = capsys.readouterr()
    assert "Unikátní Item: 2" in diagnosed.out and "Nalezené ceny: 2" in diagnosed.out
    assert "Platné nulové ceny: 1" in diagnosed.out and diagnosed.err == ""
    assert export_cost_workbook(source, oracle).unit_costs == {ITEM: Decimal(0), PADDED: Decimal(9)}
