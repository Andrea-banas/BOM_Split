import re
from contextlib import closing
from copy import copy
from decimal import Decimal
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from app.core import revision_export
from app.core.combined_export import export_bom_with_cost
from app.core.database import ItemData, ItemDatabase
from app.core.excel_numeric_xml import ExcelNumericValues
from app.core.item_normalization import normalize_item
from app.core.revision_comparison import RevisionEvent
from app.core.revision_export import export_bom_revision
from app.core.revision_report import write_revision_report
from app.core.revision_xlsx import RevisionInputLimits, _sheet_members
from test_revision_input import CATEGORIES, bom_row, make_tsv, make_workbook

SUMMARY = ("Assembly", "Sourcing", "Action", "Item", "Description", "New Revision", "Old Qty", "New Qty",
           "Old value", "New value")
DETAIL = (*SUMMARY[:6], "Type", "Item Seq", "Quantity", "Extended Quantity", "Unit Cost", *SUMMARY[6:])
BASE = (*CATEGORIES, "Sourcing", "BOMs", "BOMs_Split")


def _database(tmp_path, rows):
    database = ItemDatabase(tmp_path / "synthetic.sqlite")
    database.initialize()
    for item in dict.fromkeys(normalize_item(row[1]) for row in rows):
        database.insert(ItemData(item, sourcing="Buy America", material_type="Synthetic material"),
                        actor="test", source="fixture")
    return database


def _values(sheet, row=1):
    return tuple(cell.value for cell in sheet[row])


def _xml(path, sheet):
    with ZipFile(path) as archive:
        return archive.read(_sheet_members(archive)[sheet])


def _rewrite_archive(path, callback):
    pending = path.with_suffix(".temporary")
    with ZipFile(path) as source, ZipFile(pending, "w") as target:
        for entry in source.infolist():
            target.writestr(entry, callback(entry.filename, source.read(entry)))
    pending.replace(path)


def test_first_item_record_uses_final_sort_and_keeps_each_change_row():
    workbook = Workbook()
    sheet = workbook.active
    events = (
        RevisionEvent("synthetic.xlsx", "00002", "00042", None, None, "Unit Cost change", "BOM Split", "1", "2"),
        RevisionEvent("synthetic.xlsx", "00001", "00042", None, None, "Revision change", "Full BOM", "A", "B"),
        RevisionEvent("synthetic.xlsx", "00001", "00042", None, None, "Quantity change", "BOM Split",
                      Decimal("1"), Decimal("2")),
        RevisionEvent("synthetic.xlsx", "00002", "00042", None, None, "Description change", "BOM Split", "old", "new"),
    )

    write_revision_report(sheet, events, ExcelNumericValues())

    rows = list(sheet.iter_rows(min_row=2, values_only=True))
    assert _values(sheet) == (*SUMMARY, "First Item Record")
    assert [(row[0], row[2], row[3], row[10]) for row in rows] == [
        ("00001", "Revision change", "00042", "Yes"),
        ("00001", "Quantity change", "00042", "No"),
        ("00002", "Description change", "00042", "No"),
        ("00002", "Unit Cost change", "00042", "No"),
    ]
    assert sheet.auto_filter.ref == "A1:K5"
    assert sheet.freeze_panes == "A2"


def test_detailed_and_shared_revision_follow_per_root_decimal_events_and_base_export(tmp_path):
    root, other = bom_row(1, "00001"), bom_row(1, "00002")
    exact = "1.12345678901234567"
    old_multi = list(bom_row(2, "00011", extended="0.1", seq="0004"))
    old_multi[2], old_multi[4] = "New description", "Another Type"
    old = (
        root, bom_row(2, "00010", extended="0"), bom_row(2, "00011", extended=exact, seq="0003"),
        tuple(old_multi), bom_row(2, "00012", revision=""),
        bom_row(2, "00013", revision="C"), bom_row(2, "00014", cost="12"),
        bom_row(2, "00015", seq="0005"), bom_row(2, "00016", revision="C"),
        other, bom_row(2, "00017", extended="0"),
    )
    multi = list(bom_row(2, "00011", extended="0.1", seq="0009", quantity="2", cost="0"))
    multi[2], multi[4] = "New description", "Another Type"
    new = (
        other, bom_row(2, "00010", extended="0"),
        root, bom_row(2, " --00011", extended="1.12345678901234568", seq="0003", cost="0"), tuple(multi),
        bom_row(2, "00012", revision="D"), bom_row(2, "00013", revision=""),
        bom_row(2, "00014", cost="0"), bom_row(3, "00015", seq="0025"),
        bom_row(2, "00016", revision="D", extended="3.2", cost="76.84941"),
    )
    previous = make_workbook(tmp_path, "Phase", "C03", old, costs={"00010": "0"})
    oracle = make_tsv(tmp_path, new)
    db = _database(tmp_path, new)
    data = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (oracle, previous, db.path)}
    result = export_bom_revision(oracle, (previous,), db.path, tmp_path / "released")
    assert result.issues == ()
    [entry] = result.workbooks
    assert entry.path.name == "BOM_Sourcing_Split_Phase_rev.C04.xlsx"
    assert result.report_path.name == "Revision_Report.xlsx"
    by_key = {(event.assembly, event.item, event.action): event for event in entry.events}
    assert set(by_key) == {
        ("00001", "00010", "Disable"), ("00002", "00010", "Add"), ("00001", "00011", "Quantity change"),
        ("00001", "00012", "Revision change"), ("00001", "00013", "Revision change"),
        ("00001", "00016", "Quantity change"), ("00001", "00016", "Revision change"),
        ("00001", "00014", "Unit Cost change"), ("00002", "00017", "Disable"),
    }
    precise = by_key["00001", "00011", "Quantity change"]
    assert precise.old_quantity == Decimal("1.22345678901234567")
    assert precise.new_quantity == Decimal("1.22345678901234568")
    assert any(w.value == precise.new_quantity for w in entry.precision_warnings)
    assert len(precise.new.occurrences) == 2
    assert precise.new.occurrences[0].ancestors == ("00001",)
    assert precise.new.occurrences[0].item_key == "00011"

    [standard] = export_bom_with_cost(oracle, "00001,00002", db.read_sourcing_records(), tmp_path / "standard")
    with closing(load_workbook(entry.path)) as revised, closing(load_workbook(standard.path)) as normal, \
            closing(load_workbook(result.report_path)) as report:
        assert revised.sheetnames == [*BASE, "Revision_C04"]
        assert report.sheetnames == ["Revision Report"]
        for name in BASE:
            actual, expected = revised[name], normal[name]
            assert actual.dimensions == expected.dimensions
            assert actual.auto_filter == expected.auto_filter
            assert actual.freeze_panes == expected.freeze_panes
            assert {key: dict(value) for key, value in actual.column_dimensions.items()} == {
                key: dict(value) for key, value in expected.column_dimensions.items()
            }
            for actual_row, expected_row in zip(actual.rows, expected.rows, strict=True):
                for actual_cell, expected_cell in zip(actual_row, expected_row, strict=True):
                    assert (actual_cell.value, actual_cell.data_type, actual_cell.number_format, actual_cell._style) == (
                        expected_cell.value, expected_cell.data_type, expected_cell.number_format, expected_cell._style,
                    )
        summary, detail = report.active, revised["Revision_C04"]
        assert (_values(summary), _values(detail)) == ((*SUMMARY, "First Item Record"), DETAIL)
        summary_rows = tuple(summary.values)[1:]
        assert tuple(row[:10] for row in summary_rows) == tuple(
            (*row[:6], *row[-4:]) for row in tuple(detail.values)[1:]
        )
        assert summary.auto_filter.ref == "A1:K10" and detail.auto_filter.ref == "A1:O10"
        assert summary.freeze_panes == detail.freeze_panes == "A2"
        repeated_item = [row for row in summary_rows if row[3] == "00010"]
        assert [(row[0], row[2], row[10]) for row in repeated_item] == [
            ("00001", "Disable", "Yes"), ("00002", "Add", "No"),
        ]
        multiple_changes = [row for row in summary_rows if row[3] == "00016"]
        assert {row[2] for row in multiple_changes} == {"Quantity change", "Revision change"}
        assert [row[10] for row in multiple_changes] == ["Yes", "No"]
        rows = {(row[0].value, row[3].value, row[2].value): row for row in tuple(detail.rows)[1:]}
        change = rows["00001", "00011", "Quantity change"]
        assert all(cell.value is None for cell in (change[4], change[6], change[7], change[8]))
        assert change[9].value is not None and change[10].value == 0
        assert change[0].data_type == change[3].data_type == "s"
        assert all(change[col].data_type == "n" for col in (9, 10, 11, 12))
        assert all(change[col].data_type == "n" for col in (13, 14))
        assert change[2].font.color.rgb == "FFC65911" and change[2].fill == copy(change[0].fill)
        assert rows["00002", "00010", "Add"][2].font.color.rgb == "FF008000"
        assert rows["00001", "00010", "Disable"][2].font.color.rgb == "FFC00000"
        assert rows["00001", "00010", "Disable"][5].value is None
        assert rows["00001", "00010", "Disable"][10].value == 0 and rows["00002", "00017", "Disable"][10].value is None
        for item, rev in (("00012", "D"), ("00013", None), ("00016", "D")):
            cell = rows["00001", item, "Revision change"][5]
            assert cell.value == rev and cell.font.bold and cell.font.color.rgb == "FFFF0000"
        assert any(cell.data_type == "f" for (cell,) in revised["Sourcing"].iter_rows(min_row=2, min_col=8))
    assert re.search(rb'<c r="G[0-9]+"[^>]*><v>76\.84941</v>', _xml(entry.path, "Sourcing"))
    assert data == {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in data}
    assert set(result.report_path.parent.iterdir()) == {entry.path, result.report_path}


def test_three_books_two_assemblies_each_and_report_keeps_equal_events_separate(tmp_path):
    rows = (bom_row(1, "00002"), bom_row(2, "SYNTH"), bom_row(1, "00001"), bom_row(2, "SYNTH"))
    new = tuple(row if row[1] != "SYNTH" else bom_row(2, "SYNTH", extended="4") for row in rows)
    files = [make_workbook(tmp_path, f"Synthetic{index}", revision, rows)
             for index, revision in enumerate(("A00", "C00", "C09"))]
    result = export_bom_revision(make_tsv(tmp_path, new), files, _database(tmp_path, new).path, tmp_path / "batch")
    assert result.issues == ()
    assert [entry.path.stem[-3:] for entry in result.workbooks] == ["A01", "C01", "C10"]
    assert [len(entry.events) for entry in result.workbooks] == [2, 2, 2]
    with closing(load_workbook(result.report_path)) as workbook:
        assert [row[0] for row in tuple(workbook.active.values)[1:]] == ["00001"] * 3 + ["00002"] * 3


def test_history_xml_keeps_layout_styles_merges_exact_numerics_formulas_and_caches(tmp_path):
    rows = (bom_row(1, "00001"),)
    previous = make_workbook(tmp_path, "history", "A03", rows)
    with closing(load_workbook(previous)) as book:
        old = book.create_sheet("Revision_A01")
        old.append(("History", "Quantity"))
        old["A2"] = "=SUM(B2:B3)"
        old["B2"].font = Font(color="FFFF5500", bold=True)
        old["B2"].fill = PatternFill(patternType="solid", fgColor="FFFFFF00")
        old["B2"].number_format = "0.########"
        old.row_dimensions[2].height = 25
        old.row_dimensions[2].font = Font(bold=True)
        old.column_dimensions["B"].width = 28
        old.column_dimensions["B"].font = Font(italic=True)
        old.freeze_panes = "B2"
        old.auto_filter.ref = "A1:B3"
        old.merge_cells("C2:D2")
        book.create_sheet("Revision_A02")["A1"] = "='Revision_A01'!$B$2"
        numeric = ExcelNumericValues()
        numeric.write(old["B2"], Decimal("9.1234567890123456789"))
        numeric.save(book, previous)

    _rewrite_archive(previous, lambda name, data: re.sub(
        rb"(<f>SUM\(B2:B3\)</f>)(?:<v></v>|<v\s*/>)?",
        rb"\1<v>9.1234567890123456789</v>", data
    ) if name == "xl/worksheets/sheet9.xml" else data)
    oracle = make_tsv(tmp_path, rows)
    database = _database(tmp_path, rows)
    result = export_bom_revision(oracle, [previous], database.path, tmp_path / "batch")
    assert result.issues == ()
    [entry] = result.workbooks
    assert entry.events == ()
    with closing(load_workbook(entry.path)) as book, closing(load_workbook(previous)) as historical:
        assert book.sheetnames == [*BASE, "Revision_A01", "Revision_A02", "Revision_A04"]
        original, copied = historical["Revision_A01"], book["Revision_A01"]
        assert copied["A2"].value == original["A2"].value
        assert copied["B2"].font == copy(original["B2"].font)
        assert copied["B2"].fill == copy(original["B2"].fill)
        assert copied["B2"].number_format == original["B2"].number_format
        assert copied.row_dimensions[2].height == original.row_dimensions[2].height
        assert copied.row_dimensions[2].font.bold
        assert copied.column_dimensions["B"].width == original.column_dimensions["B"].width
        assert copied.column_dimensions["B"].font.italic
        assert copied.freeze_panes == original.freeze_panes
        assert copied.auto_filter == original.auto_filter
        assert str(copied.merged_cells) == "C2:D2"
        assert book["Revision_A02"]["A1"].value == "='Revision_A01'!$B$2"
        assert book["Revision_A04"]["A2"].value == "No changes detected"
        assert book["Revision_A04"].auto_filter.ref == "A1:O1"
    assert _xml(entry.path, "Revision_A01").count(b"9.1234567890123456789") == 2
    with closing(load_workbook(result.report_path)) as report:
        assert tuple(report.active.values) == ((*SUMMARY, "First Item Record"),)
        assert report.active.auto_filter.ref == "A1:K1"
    # Také nově vytvořený sešit musí být použitelný jako následná historická revize.
    assert not export_bom_revision(oracle, [entry.path], database.path, tmp_path / "again").issues


@pytest.mark.parametrize("kind", ["formula", "drawing", "oversize", "external"])
def test_one_unsafe_historical_sheet_blocks_entire_batch(tmp_path, kind):
    rows = (bom_row(1, "00001"),)
    first = make_workbook(tmp_path, "first", "A00", rows)
    late = make_workbook(tmp_path, "late", "A02", rows, history=("Revision_A01",))
    with closing(load_workbook(late)) as book:
        sheet = book["Revision_A01"]
        if kind == "formula":
            sheet["B1"] = "=Sourcing!D2"
        elif kind == "drawing":
            from openpyxl.chart import BarChart
            sheet["B1"] = 1
            sheet.add_chart(BarChart(), "C1")
        elif kind == "oversize":
            sheet["B1"] = 1
            sheet["A10000"] = "Synthetic"
        elif kind == "external":
            sheet["B1"] = 1
            sheet["A1"].hyperlink = "https://example.invalid/"
        book.save(late)
    result = export_bom_revision(
        make_tsv(tmp_path, rows), [first, late], _database(tmp_path, rows).path,
        tmp_path / "not-released", limits=RevisionInputLimits(sheet_cells=1000),
    )
    [issue] = result.issues
    assert issue.workbook == late.name
    assert issue.code == {"formula": "unsupported_history", "drawing": "unsupported_history",
                          "oversize": "xlsx_limit", "external": "unsafe_workbook"}[kind]
    assert not result.workbooks and result.report_path is None
    assert not (tmp_path / "not-released").exists()
    assert not list(tmp_path.glob(".bom-revision-*"))


@pytest.mark.parametrize("problem", ["ambiguous_revision", "conflicting_price", "invalid_price", "missing_record"])
def test_invalid_current_data_never_produces_a_partial_batch(tmp_path, problem):
    root = bom_row(1, "00001")
    other = bom_row(1, "00002")
    first = make_workbook(tmp_path, "first", "A00", (root,))
    late = make_workbook(tmp_path, "late", "A00", (other,))
    altered = {
        "ambiguous_revision": (bom_row(2, "PART", revision=""), bom_row(2, "PART", revision="D")),
        "conflicting_price": (bom_row(2, "PART", cost="1"), bom_row(2, "PART", cost="2")),
        "invalid_price": (bom_row(2, "PART", cost="NaN"),),
        "missing_record": (bom_row(2, "PART"),),
    }[problem]
    new = (root, other, *altered)
    db = _database(tmp_path, new if problem != "missing_record" else (root, other))
    result = export_bom_revision(make_tsv(tmp_path, new), [first, late], db.path, tmp_path / "rejected")
    assert {issue.code for issue in result.issues} == {problem}
    assert all(issue.workbook == late.name and issue.item == "PART" for issue in result.issues)
    assert not (tmp_path / "rejected").exists()


@pytest.mark.parametrize("changed", ["oracle", "workbook"])
def test_source_change_after_validation_blocks_publication(tmp_path, monkeypatch, changed):
    rows = (bom_row(1, "00001"),)
    previous = make_workbook(tmp_path, "original", "A00", rows)
    oracle = make_tsv(tmp_path, rows)
    database = _database(tmp_path, rows)
    real_validate = revision_export.validate_revision_inputs

    def mutate(*args, **kwargs):
        result = real_validate(*args, **kwargs)
        source = oracle if changed == "oracle" else previous
        with source.open("ab") as stream:
            stream.write(b"synthetic mutation")
        return result

    monkeypatch.setattr(revision_export, "validate_revision_inputs", mutate)
    result = export_bom_revision(oracle, [previous], database.path, tmp_path / "rejected")
    assert [issue.code for issue in result.issues] == ["input_changed"]
    assert not (tmp_path / "rejected").exists()


def test_publication_is_no_replace_and_failed_move_leaves_no_partial_files(tmp_path, monkeypatch):
    rows = (bom_row(1, "00001"),)
    oracle = make_tsv(tmp_path, rows)
    book = make_workbook(tmp_path, "synthetic", "A00", rows)
    db = _database(tmp_path, rows)
    output = tmp_path / "protected"
    published = export_bom_revision(oracle, [book], db.path, output)
    assert published.issues == ()
    prior = {path.name: path.read_bytes() for path in output.iterdir()}
    rerun = export_bom_revision(oracle, [book], db.path, output)
    assert [issue.code for issue in rerun.issues] == ["output_collision"]
    assert prior == {path.name: path.read_bytes() for path in output.iterdir()}
    real_move = revision_export._publish_directory

    def race(staged, destination):
        destination.mkdir()
        (destination / "owned.txt").write_text("other user", encoding="utf-8")
        real_move(staged, destination)

    monkeypatch.setattr(revision_export, "_publish_directory", race)
    raced = export_bom_revision(oracle, [book], db.path, tmp_path / "race")
    assert [issue.code for issue in raced.issues] == ["output_collision"]
    assert [path.name for path in (tmp_path / "race").iterdir()] == ["owned.txt"]

    def fail(staged, destination):
        raise PermissionError("Synthetic failure")

    monkeypatch.setattr(revision_export, "_publish_directory", fail)
    failed = export_bom_revision(oracle, [book], db.path, tmp_path / "fail")
    assert [issue.code for issue in failed.issues] == ["publication_failed"]
    assert not (tmp_path / "fail").exists()
    assert not list(tmp_path.glob(".bom-revision-*"))




def test_revision_uses_one_read_only_snapshot_and_ignores_quantity_outside_split(tmp_path, monkeypatch):
    root, other = bom_row(1, "00001"), bom_row(1, "00002")
    nob = bom_row(3, "NOBLE", extended="3")
    opaque = bom_row(2, "OPAQUE")
    excluded = bom_row(3, "HIDDEN", revision="old")
    documentation = list(bom_row(2, "DOC", extended="0"))
    documentation[4] = "S-Drawing-Doc"
    hsbt = bom_row(2, " --HSBT456401R0001")
    rows = (root, opaque, excluded, nob, tuple(documentation), hsbt, bom_row(3, "HSBT-CHILD"))
    first = make_workbook(tmp_path, "first", "A00", rows, retained=(root, opaque, nob))
    with closing(load_workbook(first)) as historical:
        for row in historical["Sourcing"].iter_rows(min_row=2):
            if row[0].value in {"OPAQUE", "NOBLE"}:
                row[5].value = {"OPAQUE": "Assemble Secheron", "NOBLE": "Noble parts"}[row[0].value]
        historical.save(first)
    second = make_workbook(tmp_path, "second", "A01", (other,))
    new = (
        root, opaque, bom_row(3, "HIDDEN", revision="new", extended="10"), nob, tuple(documentation), hsbt,
        bom_row(3, "HSBT-CHILD", extended="100"), other,
    )
    db = _database(tmp_path, (root, other))
    for item, sourcing in (("OPAQUE", "Assemble Secheron"), ("HIDDEN", "Buy America"), ("NOBLE", "Noble parts")):
        db.insert(ItemData(item, sourcing=sourcing, material_type="Synthetic material"), actor="test", source="fixture")
    read = ItemDatabase.read_sourcing_records
    calls = []

    def spy(instance):
        calls.append(instance.path)
        return read(instance)

    monkeypatch.setattr(ItemDatabase, "read_sourcing_records", spy)
    result = export_bom_revision(make_tsv(tmp_path, new), [first, second], db.path, tmp_path / "output")
    assert result.issues == ()
    assert calls == [db.path]
    hidden, = result.workbooks[0].events
    assert hidden.item == "HIDDEN" and hidden.action == "Revision change"
    assert (hidden.old_quantity, hidden.new_quantity) == (None, None)
    assert not result.workbooks[1].events


def test_extreme_quantity_exponent_is_rejected_without_rounding_or_allocation(tmp_path):
    rows = (bom_row(1, "00001"),)
    previous = make_workbook(tmp_path, "prior", "A00", rows)
    new = (*rows, bom_row(2, "00002", extended="1e-1000000000"))
    result = export_bom_revision(make_tsv(tmp_path, new), [previous], _database(tmp_path, new).path, tmp_path / "blocked")
    assert [issue.code for issue in result.issues] == ["quantity_limit"]
    assert not (tmp_path / "blocked").exists()


def test_sparse_range_without_physical_cells_cannot_evade_history_limits(tmp_path):
    rows = (bom_row(1, "00001"),)
    previous = make_workbook(tmp_path, "prior", "A02", rows, history=("Revision_A01",))
    with closing(load_workbook(previous)) as book:
        book["Revision_A01"]["B1"] = 1
        book.save(previous)
    _rewrite_archive(previous, lambda name, data: data.replace(
        b'<pageMargins', b'<mergeCells count="1"><mergeCell ref="A2:XFD1048576"/></mergeCells><pageMargins'
    ) if name == "xl/worksheets/sheet9.xml" else data)
    result = export_bom_revision(make_tsv(tmp_path, rows), [previous], _database(tmp_path, rows).path, tmp_path / "blocked")
    assert [(issue.code, issue.sheet) for issue in result.issues] == [("xlsx_limit", "Revision_A01")]
    assert not (tmp_path / "blocked").exists()

def test_history_rejects_style_flags_that_would_be_lost_during_round_trip(tmp_path):
    rows = (bom_row(1, "00001"),)
    previous = make_workbook(tmp_path, "prior", "A02", rows, history=("Revision_A01",))
    with closing(load_workbook(previous)) as book:
        book["Revision_A01"]["B1"] = "Text"
        book.save(previous)
    _rewrite_archive(previous, lambda name, data: re.sub(
        rb'(<cellXfs[^>]*><xf) ', rb'\1 applyFont="0" ', data, count=1,
    ) if name == "xl/styles.xml" else data)
    result = export_bom_revision(make_tsv(tmp_path, rows), [previous], _database(tmp_path, rows).path, tmp_path / "blocked")
    assert [issue.code for issue in result.issues] == ["unsupported_history"]
    assert not (tmp_path / "blocked").exists()


def test_successive_downloaded_revisions_keep_full_history_and_update_cost(tmp_path):
    original_rows = (bom_row(1, "00001", extended="1"), bom_row(2, "00002", extended="2", cost="1.25"))
    original = make_workbook(tmp_path, "Series", "A00", original_rows)
    independent = make_workbook(tmp_path, "Independent", "C14", original_rows)
    database = _database(tmp_path, original_rows)
    with closing(load_workbook(original)) as book:
        history = book.create_sheet("Revision_A00")
        history.append(("Item", "Quantity"))
        history.append(("00002", 2))
        history["B3"] = "=SUM(B2:B2)"
        history["B2"].number_format = "0.00"
        history["B2"].font = Font(bold=True, color="FF008000")
        history.auto_filter.ref = "A1:B2"
        history.freeze_panes = "A2"
        book.save(original)

    current = (original, independent)
    previous_snapshot = {}
    for step, (quantity, price, changes) in enumerate((("3", "2.5", 2), ("3", "7.125", 1), ("4", "0", 2)), 1):
        staged_inputs = []
        for book in current:
            downloaded = tmp_path / f"{book.stem} ({step}).xlsx"
            downloaded.write_bytes(book.read_bytes())
            staged_inputs.append(downloaded)
        rows = (original_rows[0], bom_row(2, "00002", extended=quantity, cost=price))
        oracle = make_tsv(tmp_path, rows)
        result = export_bom_revision(oracle, staged_inputs, database.path, tmp_path / f"result-{step}")
        assert result.issues == ()
        series, other = result.workbooks
        assert series.path.name == f"BOM_Sourcing_Split_Series_rev.A{step:02d}.xlsx"
        assert other.path.name == f"BOM_Sourcing_Split_Independent_rev.C{14 + step}.xlsx"
        assert len(series.events) == len(other.events) == changes
        with closing(load_workbook(series.path)) as book:
            assert book.sheetnames == [*BASE, *(f"Revision_A{i:02d}" for i in range(step + 1))]
            assert book["Sourcing"]["G3"].value == float(price)
            assert book["Sourcing"]["H3"].value == '=IF(G3="","",G3*D3)'
            if step == 2:
                assert book["Revision_A02"]["C2"].value == "Unit Cost change"
        snapshots = {}
        for workbook in result.workbooks:
            with closing(load_workbook(workbook.path)) as book:
                for sheet in book.worksheets[8:]:
                    key = workbook.path.stem.rsplit("_rev.", 1)[0], sheet.title
                    snapshot = (
                        tuple(tuple((c.value, c.data_type, c.number_format, copy(c.font), copy(c.fill))
                                    for c in row) for row in sheet.rows),
                        sheet.freeze_panes, sheet.auto_filter.ref,
                    )
                    if key in previous_snapshot:
                        assert snapshot == previous_snapshot[key]
                    snapshots[key] = snapshot
        assert previous_snapshot.keys() <= snapshots.keys()
        previous_snapshot = snapshots
        current = (series.path, other.path)
