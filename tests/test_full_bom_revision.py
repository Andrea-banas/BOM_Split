from contextlib import closing

import pytest
from openpyxl import load_workbook

from app.core.bom_selection import AssemblyGroup
from app.core.combined_export import export_bom_with_cost
from app.core.database import ItemData, ItemDatabase
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from test_revision_input import bom_row, make_tsv, make_workbook


def line(level, item, *, kind="Part", description="Synthetic", **values):
    row = list(bom_row(level, item, **values))
    row[2], row[4] = description, kind
    return tuple(row)


def document(item, *, qty="0", **values):
    return line(2, item, kind="S-Drawing-Doc", extended=qty, **values)


def catalog(tmp_path, *items):
    db = ItemDatabase(tmp_path / "synthetic.sqlite3")
    db.initialize()
    for item in items:
        db.insert(ItemData(item, sourcing="Assemble Secheron" if item == "ASSEMBLE" else "Buy America",
                           material_type="Synthetic material"))
    return db


def test_full_bom_and_split_events_merge_without_losing_revision_or_presence(tmp_path):
    root1, root2 = line(1, "00001"), line(1, "00002")
    assembly = line(2, "ASSEMBLE")
    hsbt = line(2, "HSBT456401R0001")
    before = (
        root1, line(2, "KEEP"), line(2, "SHIFT"), document("DOC-ZERO"), document("DOC-REMOVED"),
        document("DOC-POSITIVE", qty="1"), line(2, "00007", seq="0010"), line(2, "00007", seq="0020"),
        line(2, "REORDER", seq="0030"), assembly, line(3, "HIDDEN"), line(3, "HIDDEN-REMOVE"),
        line(3, "METADATA", cost="2"), hsbt, line(3, "HSBT-CHILD"),
        root2, line(2, "00007", revision="R"),
    )
    after = (
        line(1, "00002", revision="D"), line(2, "00007", revision="S"),
        root1, line(2, "REORDER", seq="0001"), line(2, "KEEP", revision="D", extended="3", cost="2.50"),
        document("DOC-ZERO", revision=""), document("DOC-ADDED"), document("DOC-POSITIVE", qty="2", revision="D"),
        line(2, "--00007", seq="0020", revision="D"), line(2, "00007", seq="0010", revision="D"),
        assembly, line(3, "HIDDEN", revision="D"), line(3, "SHIFT", revision="D"),
        line(3, "HIDDEN-ADD"), line(3, "METADATA", cost="4", description="Changed"),
        hsbt, line(3, "HSBT-CHILD", revision="D"),
        line(1, "UNRELATED"), line(2, "IGNORED"), line(2, "IGNORED", revision="X"),
    )
    db = catalog(tmp_path, "00001", "00002", "KEEP", "SHIFT", "DOC-POSITIVE", "00007", "REORDER",
                 "ASSEMBLE", "HIDDEN", "HIDDEN-REMOVE", "HIDDEN-ADD", "METADATA")
    previous, = export_bom_with_cost(
        make_tsv(tmp_path, before), (AssemblyGroup(1, ("00001", "00002"), "fixture"),),
        db.read_sourcing_records(), tmp_path / "old",
    )
    source = make_tsv(tmp_path, after)
    output = export_bom_revision(source, [previous.path], db.path, tmp_path / "revised")
    assert not output.issues, output.issues
    book, = output.workbooks
    assert book.path.name.endswith("_FULL_rev.A01.xlsx")
    by_key = {(event.assembly, event.item, event.action): event for event in book.events}
    assert len(by_key) == len(book.events) == 14
    assert tuple(dict.fromkeys(event.assembly for event in book.events)) == ("00001", "00002")
    assert {(item, action) for assembly, item, action in by_key if assembly == "00001"} == {
        ("KEEP", "Quantity change"), ("KEEP", "Revision change"), ("SHIFT", "Disable"),
        ("SHIFT", "Revision change"), ("DOC-ZERO", "Document revision change"), ("DOC-REMOVED", "Document disable"),
        ("DOC-ADDED", "Document add"), ("DOC-POSITIVE", "Quantity change"), ("DOC-POSITIVE", "Document revision change"),
        ("00007", "Revision change"), ("HIDDEN", "Revision change"), ("HSBT-CHILD", "Revision change"),
    }
    assert by_key["00002", "00002", "Revision change"].oracle_revision == "D"
    assert by_key["00002", "00007", "Revision change"].oracle_revision == "S"
    assert by_key["00001", "SHIFT", "Disable"].new_quantity == 0
    assert by_key["00001", "SHIFT", "Disable"].oracle_revision == "D"
    assert by_key["00001", "SHIFT", "Revision change"].oracle_revision == "D"
    with closing(load_workbook(book.path)) as detail, closing(load_workbook(output.report_path)) as report:
        details = list(detail["Revision_A01"].values)[1:]
        summary = list(report.active.values)[1:]
        assert [(*row[:6], *row[-4:]) for row in details] == [row[:10] for row in summary]
        multiple_changes = [row for row in summary if row[3] == "KEEP"]
        assert {row[2] for row in multiple_changes} == {"Quantity change", "Revision change"}
        assert [row[10] for row in multiple_changes] == ["Yes", "No"]
        excluded, = [row for row in details if row[3] == "DOC-ZERO"]
        assert excluded[1] is None and excluded[5] is None and excluded[7:13] == (None,) * 6
        assert excluded[-2:] == ("C", None)
        assert next(row for row in details if row[2:4] == ("Disable", "SHIFT"))[5] == "D"
        assert next(row for row in details if row[2:4] == ("Document disable", "DOC-REMOVED"))[5] is None
        assert any(cell.data_type == "f" for row in detail["Sourcing"] for cell in row)

    next_output = export_bom_revision(source, [book.path], db.path, tmp_path / "repeated")
    assert not next_output.issues and not next_output.workbooks[0].events
    with closing(load_workbook(book.path)) as first, closing(load_workbook(next_output.workbooks[0].path)) as second:
        assert list(second["Revision_A01"].values) == list(first["Revision_A01"].values)
        assert second["Revision_A02"]["A2"].value == "No changes detected"


@pytest.mark.parametrize("historical", [True, False])
def test_ambiguous_revision_in_excluded_documentation_blocks_entire_batch(tmp_path, historical):
    root, peer = line(1, "ROOT"), line(1, "PEER")
    plain = (root, document("00007", revision=""))
    ambiguous = (root, document("00007", revision=""), document("--00007", revision="D"),
                 document("00007", revision="E"))
    invalid = make_workbook(tmp_path, "problem", "A00", ambiguous if historical else plain, retained=(root,))
    good = make_workbook(tmp_path, "peer", "C00", (peer,))
    tsv = make_tsv(tmp_path, (*(plain if historical else ambiguous), peer))
    invalid_input = validate_revision_inputs(tsv, (good, invalid))
    assert invalid_input.batch is None
    issue, = invalid_input.issues
    assert (issue.code, issue.assembly, issue.item) == ("ambiguous_revision", "ROOT", "00007")
    assert issue.source_rows == (3, 4, 5) and issue.revisions == (None, "D", "E")
    assert issue.workbook == invalid.name and issue.remedy
    assert (issue.sheet, issue.source) == (("BOMs", None) if historical else (None, tsv.name))
    target = tmp_path / "no-publication"
    assert export_bom_revision(tsv, (good, invalid), catalog(tmp_path, "ROOT", "PEER").path, target).issues
    assert not target.exists()


def test_full_bom_document_events_keep_workbook_identity_in_multi_workbook_batch(tmp_path):
    root = line(1, "ROOT")
    old = (root, document("DOC"))
    previous = [make_workbook(tmp_path, name, rev, old, retained=(root,))
                for name, rev in (("First", "A00"), ("Second", "C03"))]
    new = (root, document("DOC", revision="D"))
    result = export_bom_revision(make_tsv(tmp_path, new), previous, catalog(tmp_path, "ROOT").path, tmp_path / "batch")
    assert not result.issues
    assert [entry.events[0].workbook for entry in result.workbooks] == [path.name for path in previous]
    assert all(len(entry.events) == 1 and entry.events[0].action == "Document revision change"
               for entry in result.workbooks)
    with closing(load_workbook(result.report_path)) as report:
        assert report.active.max_row == 3
