from contextlib import closing
from copy import copy
from decimal import Decimal

import pytest
from openpyxl import load_workbook

from app.core.combined_export import export_bom_with_cost
from app.core.database import ItemData, ItemDatabase
from app.core.revision_export import export_bom_revision
from app.core.sourcing_lookup import SourcingRecord
from portal_simulation import EDITOR, create_portal
from revision_web_fixtures import RevisionFixture
from test_full_bom_revision import document, line
from test_revision_input import make_tsv, make_workbook
from test_revision_web import _post, _upload, user

OLD_SOURCING = "Buy America"
NEW_SOURCING = "Buy Secheron USA"
OLD_MATERIAL = "Metal"
NEW_MATERIAL = "Plastic"


def records(items, settings=None):
    settings = settings or {}
    return tuple(SourcingRecord(item, "Catalog label", "Catalog type",
                                *settings.get(item, (OLD_SOURCING, OLD_MATERIAL))) for item in items)


def database(folder, rows):
    db = ItemDatabase(folder / "synthetic.sqlite3")
    db.initialize()
    db.import_batch(tuple(ItemData(row.item, row.description, row.type, row.sourcing, row.material_type)
                          for row in rows), actor="fixture", source="synthetic catalog")
    return db


def prepare_history(folder, rows, store):
    book, = export_bom_with_cost(make_tsv(folder, rows), "00001", store, folder / "history")
    return book.path


@pytest.mark.parametrize(("action", "row_edit", "settings", "values"), [
    ("Description change", {"description": "Reworded Oracle description"}, {},
     ("Synthetic", "Reworded Oracle description")),
    ("Type change", {"kind": "S-SA"}, {}, ("Part", "S-SA")),
    ("Sourcing change", {}, {"00007": (NEW_SOURCING, OLD_MATERIAL)}, (OLD_SOURCING, NEW_SOURCING)),
    ("Material type change", {}, {"00007": (OLD_SOURCING, NEW_MATERIAL)}, (OLD_MATERIAL, NEW_MATERIAL)),
    ("Unit Cost change", {"cost": "1.25"}, {}, (Decimal(0), Decimal("1.25"))),
    ("Quantity change", {"extended": "2.75"}, {}, (Decimal(0), Decimal("2.75"))),
])
def test_each_split_parameter_is_one_event(tmp_path, action, row_edit, settings, values):
    root = line(1, "00001")
    baseline = {"extended": "0", "cost": "2.50" if action == "Quantity change" else "0"}
    original_rows = (root, line(2, "00007", **baseline))
    current_rows = (root, line(2, "00007", **(baseline | row_edit)))
    original = prepare_history(tmp_path, original_rows, records(("00001", "00007")))
    db = database(tmp_path, records(("00001", "00007"), settings))
    source = make_tsv(tmp_path, current_rows)
    result = export_bom_revision(source, [original], db.path, tmp_path / "output")
    assert not result.issues, result.issues
    event, = result.workbooks[0].events
    assert (event.assembly, event.item, event.action, event.scope) == ("00001", "00007", action, "BOM Split")
    assert (event.old_value, event.new_value) == values
    assert event.old_quantity == 0 and event.new_quantity == Decimal(row_edit.get("extended", "0"))


def all_actions_fixture(folder):
    root = line(1, "00001")
    old = (
        root, line(2, "ALL", extended="0", cost="0"), line(2, "REMOVED"),
        document("DOC-REV"), document("DOC-REMOVED", qty="1"),
    )
    new = (
        root, line(2, "ALL", extended="3", cost="1.25", kind="S-SA", description="Updated", revision="D"),
        line(2, "ADDED"), document("DOC-REV", revision=""),
        document("DOC-ADDED", qty="1"),
    )
    previous = prepare_history(folder, old, records(("00001", "ALL", "REMOVED", "DOC-REMOVED")))
    db = database(folder, records(("00001", "ALL", "ADDED", "DOC-ADDED"),
                                  {"ALL": (NEW_SOURCING, NEW_MATERIAL)}))
    return make_tsv(folder, new), previous, db


ALL_ACTIONS = {
    "Add", "Disable", "Quantity change", "Description change", "Type change", "Sourcing change",
    "Material type change", "Unit Cost change", "Revision change", "Document revision change",
    "Document add", "Document disable",
}


def test_all_actions_have_separate_rows_and_history_is_reusable(tmp_path):
    source, previous, db = all_actions_fixture(tmp_path)
    result = export_bom_revision(source, [previous], db.path, tmp_path / "output")
    assert not result.issues, result.issues
    book, = result.workbooks
    assert {event.action for event in book.events} == ALL_ACTIONS and len(book.events) == len(ALL_ACTIONS)
    assert len([event for event in book.events if event.item == "ALL"]) == 7
    assert {event.scope for event in book.events if event.item == "ALL"} == {"Full BOM", "BOM Split"}
    assert {e.item for e in book.events if e.action in {"Add", "Disable"}} == {"ADDED", "REMOVED"}
    later = export_bom_revision(source, [book.path], db.path, tmp_path / "repeated")
    assert not later.issues and not later.workbooks[0].events
    with closing(load_workbook(book.path)) as detail, closing(load_workbook(result.report_path)) as report, \
            closing(load_workbook(later.workbooks[0].path)) as repeated:
        detail_rows = list(detail["Revision_A01"].values)
        assert [(*row[:6], *row[-4:]) for row in detail_rows] == [
            row[:10] for row in report.active.values
        ]
        assert detail_rows == list(repeated["Revision_A01"].values)
        revisions = [row for row in detail_rows[1:] if row[2] == "Document revision change"]
        assert len(revisions) == 1 and revisions[0][-2:] == ("C", None)
        assert repeated["Revision_A02"].auto_filter.ref == "A1:O1"
        for sheet, filter_range in ((detail["Revision_A01"], "A1:O13"), (report.active, "A1:K13")):
            assert sheet.auto_filter.ref == filter_range and sheet.freeze_panes == "A2"
            assert sheet.column_dimensions["F"].width >= 17
            rows = {row[2].value: row for row in list(sheet.rows)[1:]}
            assert set(rows) == ALL_ACTIONS
            assert list(rows)[-1] == "Unit Cost change"
            value_start = next(index for index, cell in enumerate(sheet[1]) if cell.value == "Old value")
            for action, color in (("Add", "FF008000"), ("Document add", "FF008000"),
                                  ("Disable", "FFC00000"), ("Document disable", "FFC00000"),
                                  ("Quantity change", "FFC65911")):
                row = rows[action]
                assert row[2].font.color.rgb == color and row[2].fill == copy(row[0].fill)
            for action in ("Revision change", "Document revision change"):
                row = rows[action]
                assert row[5].font.color.rgb == "FFFF0000" and row[5].font.bold
            assert tuple(cell.value for cell in rows["Revision change"][value_start:value_start + 2]) == ("C", "D")
            assert tuple(cell.value for cell in rows["Unit Cost change"][value_start:value_start + 2]) == (0, 1.25)
            assert all(cell.data_type == "n"
                       for cell in rows["Unit Cost change"][value_start:value_start + 2])


def test_legacy_missing_sourcing_and_cost_are_distinct_from_known_blank_and_zero(tmp_path):
    root = line(1, "00001")
    old = (root, line(2, "UNKNOWN"), line(2, "EMPTY"), line(2, "ZERO", cost="0"),
           line(2, "NO-CURRENT", cost="12"))
    previous = make_workbook(tmp_path, "legacy", "A00", old)
    with closing(load_workbook(previous)) as book:
        sheet = book["Sourcing"]
        sheet.delete_rows(3)
        sheet["E3"] = None
        sheet["F3"] = None
        book.save(previous)
    db = database(tmp_path, records(("00001", "UNKNOWN", "EMPTY", "ZERO", "NO-CURRENT"),
                                    {"00001": (OLD_SOURCING, "Synthetic material"),
                                     "ZERO": (OLD_SOURCING, "Synthetic material"),
                                     "NO-CURRENT": (OLD_SOURCING, "Synthetic material")}))
    source = make_tsv(tmp_path, (root, line(2, "UNKNOWN", cost="42"), line(2, "EMPTY"),
                                 line(2, "ZERO", cost="2.50"), line(2, "NO-CURRENT")))
    result = export_bom_revision(source, [previous], db.path, tmp_path / "legacy-result")
    assert not result.issues
    assert {(event.item, event.action, event.old_value, event.new_value) for event in result.workbooks[0].events} == {
        ("EMPTY", "Sourcing change", None, OLD_SOURCING), ("EMPTY", "Material type change", None, OLD_MATERIAL),
        ("ZERO", "Unit Cost change", Decimal("0"), Decimal("2.50")),
    }


def test_unchanged_unordered_values_and_then_ambiguous_values_across_assemblies(tmp_path):
    root, other = line(1, "00001"), line(1, "00002")
    a = line(2, "00007", seq="0001", description="Alpha")
    b = line(2, "00007", seq="0002", description="Beta")
    old = make_workbook(tmp_path, "source", "A00", (root, a, b, other, a))
    peer = make_workbook(tmp_path, "peer", "C00", (other, a))
    db = database(tmp_path, records(("00001", "00002", "00007"),
                                    {item: (OLD_SOURCING, "Synthetic material") for item in ("00001", "00002", "00007")}))
    only_other_changes = (root, b, a, other, line(2, "00007", description="Gamma"))
    result = export_bom_revision(make_tsv(tmp_path, only_other_changes), [old, peer], db.path, tmp_path / "valid")
    assert not result.issues
    assert all([(item.assembly, item.action) for item in book.events] == [("00002", "Description change")]
               for book in result.workbooks)
    changed = (root, a, line(2, "00007", description="Gamma", seq="0002"), other, a)
    destination = tmp_path / "blocked"
    failed = export_bom_revision(make_tsv(tmp_path, changed), [peer, old], db.path, destination)
    issue, = failed.issues
    assert (issue.code, issue.workbook, issue.assembly, issue.item, issue.parameter) == (
        "ambiguous_parameter", old.name, "00001", "00007", "Description",
    )
    assert issue.old_values == ("Alpha", "Beta") and issue.new_values == ("Alpha", "Gamma")
    assert issue.historical_rows == issue.current_rows == (3, 4)
    assert issue.remedy and not destination.exists()


def test_exact_cost_and_only_extended_quantity_are_compared(tmp_path):
    root = line(1, "00001")
    old_cost, new_cost = "1.12345678901234567", "1.12345678901234568"
    old = make_workbook(tmp_path, "precise", "A00", (root, line(2, "00007")), costs={"00007": old_cost})
    db = database(tmp_path, records(("00001", "00007"),
                                    {item: (OLD_SOURCING, "Synthetic material") for item in ("00001", "00007")}))
    now = (root, line(2, "00007", cost=new_cost, quantity="99.25", seq="0099"))
    result = export_bom_revision(make_tsv(tmp_path, now), [old], db.path, tmp_path / "precise")
    assert not result.issues
    event, = result.workbooks[0].events
    assert event.action == "Unit Cost change"
    assert (event.old_value, event.new_value) == (Decimal(old_cost), Decimal(new_cost))


def test_web_reports_both_sources_for_an_ambiguous_parameter(tmp_path):
    root = line(1, "00001")
    first = line(2, "00007", description="Alpha", seq="0010")
    old = make_workbook(tmp_path, "web", "A00", (root, first, line(2, "00007", description="Beta", seq="0020")))
    oracle = make_tsv(tmp_path, (root, first, line(2, "00007", description="Gamma", seq="0020")))
    db = database(tmp_path, records(("00001", "00007"),
                                    {item: (OLD_SOURCING, "Synthetic material") for item in ("00001", "00007")}))
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    editor = user(create_portal(db.path, uploads), EDITOR)
    validation, token, _ = _upload(editor, RevisionFixture(oracle, (old,), db, uploads))
    result = _post(editor, validation, token)
    assert result.status_code == 422
    assert "Historical BOMs: Alpha, Beta" in result.text
    assert "Current Oracle TSV: Alpha, Gamma" in result.text and result.text.count("Rows 3, 4") == 2
