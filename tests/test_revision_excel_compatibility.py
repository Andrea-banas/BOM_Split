"""Kompatibilita ručních editací a přesných numerických zápisů Excelu."""

from contextlib import closing
from decimal import Decimal
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from openpyxl.styles import Font

from app.core.excel_formatting import excel_numeric_value
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from app.core.revision_xlsx import _sheet_members
from cost_scope_fixtures import create_export, scope_of, transform_zip
from test_revision_input import bom_row, make_tsv, make_workbook

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def numeric_cell(path, sheet, address, text):
    with ZipFile(path) as archive:
        member = _sheet_members(archive)[sheet]
        document = ET.fromstring(archive.read(member))
    cell = next(cell for cell in document.iter(MAIN + "c") if cell.get("r") == address)
    cell.set("t", "n")
    for child in list(cell):
        cell.remove(child)
    ET.SubElement(cell, MAIN + "v").text = text
    path.write_bytes(transform_zip(path.read_bytes(), {member: ET.tostring(document)}))


@pytest.mark.parametrize("value", ["0.1", "0.07", "0.15", "0.29", "1.005", "1.12345678901234567", "0", "1e-310"])
@pytest.mark.parametrize("columns", [("O",), ("R",), ("O", "R")])
def test_exact_excel_wire_forms_keep_original_decimal_and_input(tmp_path, value, columns):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", quantity=value, extended=value))
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "excel", "A00", rows)
    for column in columns:
        numeric_cell(previous, "BOMs_Split", column + "3", format(float(excel_numeric_value(Decimal(value))), ".17g"))
    before = previous.read_bytes()
    result = validate_revision_inputs(oracle, [previous])
    assert result.is_valid, result.issues
    occurrence = result.batch.workbooks[0].occurrences[1]
    assert occurrence.quantity == Decimal(value) and occurrence.extended_quantity == Decimal(value)
    assert occurrence.item_key == "00007" and occurrence.bom_row == 3
    assert previous.read_bytes() == before


@pytest.mark.parametrize("changed", ["0.100000000000001", "0.10000000000000002", "0.2"])
@pytest.mark.parametrize("column", ["O", "R"])
def test_real_quantity_change_including_adjacent_binary64_is_not_a_tolerance(tmp_path, changed, column):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", quantity="0.1", extended="0.1"))
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "changed", "A00", rows)
    numeric_cell(previous, "BOMs_Split", column + "3", changed)
    assert [issue.code for issue in validate_revision_inputs(oracle, [previous]).issues] == ["unmatched_occurrence"]


def test_text_quantity_is_not_accepted_as_numeric_excel_round_trip(tmp_path):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", extended="0.1"))
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "text", "A00", rows)
    with closing(load_workbook(previous)) as book:
        book["BOMs_Split"]["R3"] = "0.10000000000000001"
        book.save(previous)
    assert [issue.code for issue in validate_revision_inputs(oracle, [previous]).issues] == ["unmatched_occurrence"]


def test_excel_precision_collision_remains_ambiguous(tmp_path):
    child = bom_row(2, "00007", extended="0.1")
    other = bom_row(2, "00007", extended="0.100000000000000001")
    rows = (bom_row(1, "00001"), child, other)
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "collision", "A00", rows, retained=(child,))
    numeric_cell(previous, "BOMs_Split", "R2", "0.10000000000000001")
    assert [issue.code for issue in validate_revision_inputs(oracle, [previous]).issues] == ["ambiguous_occurrence"]


@pytest.mark.parametrize("sheet,column,value,action", [
    ("Sourcing", "G", 7.25, "Unit Cost change"),
    ("Sourcing", "F", "Buy Secheron USA", "Sourcing change"),
    ("Sourcing", "E", "Synthetic modified material", "Material type change"),
])
def test_manual_sourcing_changes_are_historical_values_not_database_writes(tmp_path, sheet, column, value, action):
    oracle, previous, db = create_export(tmp_path)
    database_before = db.path.read_bytes()
    with closing(load_workbook(previous)) as book:
        row = next(c.row for c in book[sheet]["A"] if c.value == "SHARED")
        book[sheet][f"{column}{row}"] = value
        book[sheet][f"{column}{row}"].font = Font(bold=True, color="FF123456")
        book.save(previous)
    before = previous.read_bytes()
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    assert not result.issues, result.issues
    event, = result.workbooks[0].events
    assert event.action == action and event.old_value == value
    assert db.path.read_bytes() == database_before and previous.read_bytes() == before
    assert scope_of(previous) == scope_of(result.workbooks[0].path)


@pytest.mark.parametrize("cost", ["9.75", 0, None])
def test_unique_split_price_edit_is_allowed_and_fallback_uses_edited_price(tmp_path, cost):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", cost="2.5"))
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "splitprice", "A00", rows)
    with closing(load_workbook(previous)) as book:
        book["BOMs_Split"]["S3"] = cost
        book["BOMs_Split"]["S3"].number_format = "0.0000"
        book.save(previous)
    result = validate_revision_inputs(oracle, [previous])
    assert result.is_valid, result.issues
    assert result.batch.workbooks[0].occurrences[1].unit_cost == (None if cost is None else Decimal(str(cost)))


def test_sourcing_price_has_priority_over_split_fallback(tmp_path):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", cost="2.5"))
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "precedence", "A00", rows, costs={"00007": "8.25"})
    with closing(load_workbook(previous)) as book:
        book["BOMs_Split"]["S3"] = 9.75
        book.save(previous)
    result = validate_revision_inputs(oracle, [previous])
    assert result.is_valid, result.issues
    assert result.batch.workbooks[0].occurrences[1].unit_cost == Decimal("8.25")


def test_split_price_does_not_disambiguate_otherwise_identical_occurrences(tmp_path):
    child = bom_row(2, "00007", cost="2.5")
    other = bom_row(2, "00007", cost="9.5")
    rows = (bom_row(1, "00001"), child, other)
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "ambiguouscost", "A00", rows, retained=(child,))
    assert [issue.code for issue in validate_revision_inputs(oracle, [previous]).issues] == ["ambiguous_occurrence"]


@pytest.mark.parametrize("edit", ["level", "item", "sequence", "reorder", "insert", "delete_anchor", "bad_cost"])
def test_structure_damage_does_not_pass_editable_price_matching(tmp_path, edit):
    child = bom_row(2, "00007")
    rows = (bom_row(1, "00001"), child, bom_row(2, "ANCHOR"), child)
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "damage", "A00", rows)
    with closing(load_workbook(previous)) as book:
        split = book["BOMs_Split"]
        if edit == "level": split["A3"] = "3"
        elif edit == "item": split["B3"] = 7
        elif edit == "sequence": split["G3"] = "9999"
        elif edit == "bad_cost": split["S3"] = "not-a-price"
        elif edit == "reorder":
            a, b = [c.value for c in split[3]], [c.value for c in split[4]]
            for c, value in enumerate(b, 1): split.cell(3, c, value)
            for c, value in enumerate(a, 1): split.cell(4, c, value)
        elif edit == "insert": split.append(bom_row(2, "UNKNOWN"))
        else:
            # Odstranění kotvy a jednoho dvojznačného výskytu nesmí vybrat kandidáta odhadem.
            split.delete_rows(4, 2)
        book.save(previous)
    result = validate_revision_inputs(oracle, [previous])
    assert not result.is_valid
    assert result.issues[0].code in {"unmatched_occurrence", "ambiguous_occurrence", "invalid_value"}
