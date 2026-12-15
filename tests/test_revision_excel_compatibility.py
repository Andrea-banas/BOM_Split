"""Kompatibilita ručních editací a přesných numerických zápisů Excelu."""

from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook
from openpyxl.styles import Font

from app.core.excel_formatting import excel_numeric_value
from app.core import revision_input
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from app.core.revision_xlsx import XlsxRow, _sheet_members
from cost_scope_fixtures import create_export, part, scope_of, synthetic_tsv, transform_zip
from test_revision_export import _database
from test_revision_input import HEADERS, bom_row, make_tsv, make_workbook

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
    if edit == "item":
        issue, = result.issues
        assert (issue.code, issue.workbook, issue.sheet, issue.cell) == (
            "ambiguous_item", previous.name, "BOMs_Split", "B3",
        )
    else:
        assert result.issues[0].code in {"unmatched_occurrence", "ambiguous_occurrence", "invalid_value"}


@pytest.mark.parametrize("remove_one", [False, True])
def test_repeated_occurrences_share_candidate_storage_and_remain_unambiguous(monkeypatch, remove_one):
    root_values = bom_row(1, "00001")
    child_values = bom_row(2, "00007", quantity="0.1", extended="0.1")
    root, child = revision_input._historical_rows(iter((
        XlsxRow(2, root_values, "00001", frozenset()), XlsxRow(3, child_values, "00007", frozenset()),
    )), len(HEADERS), "BOMs")
    count = 3000
    original = (root, *(replace(child, row=replace(child.row, number=i + 3)) for i in range(count)))
    numeric = list(child.row.values)
    numeric[14] = numeric[17] = Decimal("0.10000000000000001")
    kept_child = replace(child, quantity=numeric[14], extended_quantity=numeric[17],
                         signature=(*child.signature[:14], numeric[14], *child.signature[15:17], numeric[17],
                                    *child.signature[18:]), row=replace(child.row, values=tuple(numeric)))
    retained = (root, *(replace(kept_child, row=replace(kept_child.row, number=i + 3))
                        for i in range(count - int(remove_one))))
    _, parents = revision_input._root_membership(original)
    original_bisect = revision_input.bisect_right
    candidate_lists = {}
    def observe(choices, cursor):
        candidate_lists[id(choices)] = len(choices)
        return original_bisect(choices, cursor)
    monkeypatch.setattr(revision_input, "bisect_right", observe)
    if remove_one:
        with pytest.raises(revision_input._InvalidInput) as error:
            revision_input._match_rows(original, retained, parents)
        assert error.value.issue.code == "ambiguous_occurrence"
    else:
        assert revision_input._match_rows(original, retained, parents) == tuple(range(count + 1))
    # Měříme skutečně držené indexy, nikoli dobu závislou na vytížení stroje.
    # Původní řešení drželo count samostatných seznamů délky count.
    assert len(candidate_lists) <= 8
    assert sum(candidate_lists.values()) <= 8 * len(original)


def test_candidate_cache_does_not_confuse_text_with_numeric_wire_form(tmp_path):
    child = bom_row(2, "00007", extended="0.1")
    rows = (bom_row(1, "00001"), child, child)
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "typedcache", "A00", rows)
    with closing(load_workbook(previous)) as book:
        book["BOMs_Split"]["R4"] = "0.10000000000000001"
        book.save(previous)
    numeric_cell(previous, "BOMs_Split", "R3", "0.10000000000000001")
    assert [issue.code for issue in validate_revision_inputs(oracle, [previous]).issues] == ["unmatched_occurrence"]


@pytest.mark.parametrize("price", ["2.507", "0.1", "76.84941", "0", "1e-200"])
@pytest.mark.parametrize("precision", [".16g", ".17g"])
def test_numeric_price_save_forms_do_not_create_change_or_modify_decimal(tmp_path, price, precision):
    oracle, previous, db = create_export(tmp_path, rows=(part(1, "000007", cost=price),))
    wire = format(float(Decimal(price)), precision)
    numeric_cell(previous, "Sourcing", "G2", wire)
    before = {p: p.read_bytes() for p in (oracle, previous, db.path)}
    loaded = validate_revision_inputs(oracle, [previous]).batch.workbooks[0].occurrences[0]
    assert loaded.unit_cost == Decimal(wire) and loaded.unit_cost_numeric
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    assert not result.issues and not result.workbooks[0].events, result.issues
    assert all(p.read_bytes() == value for p, value in before.items())
    assert scope_of(previous) == scope_of(result.workbooks[0].path)


@pytest.mark.parametrize("changed", ["2.5071", "2.507000000000001", "2.5070000000000006"])
def test_real_current_price_change_including_adjacent_binary64_is_preserved(tmp_path, changed):
    oracle, previous, db = create_export(tmp_path, rows=(part(1, "000007", cost="2.507"),))
    old = Decimal(format(float(Decimal("2.507")), ".17g"))
    numeric_cell(previous, "Sourcing", "G2", str(old))
    oracle.write_bytes(synthetic_tsv(part(1, "000007", cost=changed)))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    assert not result.issues, result.issues
    event, = result.workbooks[0].events
    assert (event.action, event.old_value, event.new_value) == ("Unit Cost change", old, Decimal(changed))
    assert event.new.occurrences[0].unit_cost == Decimal(changed)


@pytest.mark.parametrize("as_text", [False, True])
def test_manual_price_changes_remain_distinguishable_from_save_forms(tmp_path, as_text):
    oracle, previous, db = create_export(tmp_path, rows=(part(1, "000007", cost="2.507"),))
    changed = "2.5070000000000001" if as_text else "2.5070000000000006"
    if as_text:
        with closing(load_workbook(previous)) as book:
            book["Sourcing"]["G2"] = changed
            book.save(previous)
    else:
        numeric_cell(previous, "Sourcing", "G2", changed)
    loaded = validate_revision_inputs(oracle, [previous]).batch.workbooks[0].occurrences[0]
    assert loaded.unit_cost_numeric is not as_text
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    assert not result.issues, result.issues
    event, = result.workbooks[0].events
    assert (event.action, event.old_value, event.new_value) == ("Unit Cost change", Decimal(changed), Decimal("2.507"))


def test_price_comparison_does_not_round_to_fifteen_digits(tmp_path):
    oracle, previous, db = create_export(tmp_path, rows=(part(1, "000007", cost="1.12345678901235"),))
    changed = Decimal("1.12345678901234567")
    oracle.write_bytes(synthetic_tsv(part(1, "000007", cost=str(changed))))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    assert not result.issues, result.issues
    event, = result.workbooks[0].events
    assert event.action == "Unit Cost change" and event.new_value == changed


@pytest.mark.parametrize("conflict", [False, True])
def test_mixed_price_save_forms_and_exact_fallback_preserve_conflict_checks(tmp_path, conflict):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", cost="2.507", seq="0010"),
            bom_row(2, "00007", cost="2.507", seq="0020"))
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "fallback", "A00", rows)
    wire = format(float(Decimal("2.508" if conflict else "2.507")), ".17g")
    numeric_cell(previous, "BOMs_Split", "S3", wire)
    result = export_bom_revision(oracle, [previous], _database(tmp_path, rows).path, tmp_path / "revision")
    if conflict:
        assert [issue.code for issue in result.issues] == ["ambiguous_parameter"]
        assert result.issues[0].parameter == "Unit Cost" and not (tmp_path / "revision").exists()
    else:
        assert not result.issues and not result.workbooks[0].events, result.issues


def test_numeric_price_underflow_is_not_compatible_with_zero(tmp_path):
    oracle, previous, db = create_export(tmp_path, rows=(part(1, "000007", cost="0"),))
    oracle.write_bytes(synthetic_tsv(part(1, "000007", cost="1e-310")))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    assert not result.issues, result.issues
    event, = result.workbooks[0].events
    assert event.action == "Unit Cost change" and event.old_value == 0 and event.new_value == Decimal("1e-310")
