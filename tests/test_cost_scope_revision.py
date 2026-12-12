"""Přenos rozsahu cen přes skutečné exporty, revize a smíšené dávky."""

import json
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core import combined_export, revision_export
from app.core.bom_selection import AssemblyGroup
from app.core.combined_export import export_bom_with_cost
from app.core.cost_export import CostExportError, export_cost_workbook
from app.core.cost_scope import COST_SCOPE_PROPERTY, MAX_MANIFEST_BYTES, CostScopeError
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from app.core.revision_xlsx import read_revision_xlsx, RevisionInputLimits
from cost_scope_fixtures import (
    change_property, create_export, part, scope_of, synthetic_tsv, transform_zip, without_scope_property,
)
from test_full_bom_exclusions import extended


def prices(path):
    with closing(load_workbook(path)) as book:
        return {row[0]: row[6] for row in list(book["Sourcing"].values)[1:]}


@pytest.mark.parametrize("exclude", [True, False])
def test_all_new_full_exports_have_hidden_manifest_but_groups_do_not(tmp_path, exclude):
    rows = (part(1, "000007"), part(2, "SHARED"), part(1, "OUT"))
    roots = ("000007",) if exclude else ("OUT", "000007")
    oracle, full, db = create_export(tmp_path, rows=rows, roots=roots)
    expected = ("000007",) if exclude else ("000007", "OUT")
    assert scope_of(full).roots == expected
    grouped, = export_bom_with_cost(oracle, (AssemblyGroup(1, roots),), db.read_sourcing_records(), tmp_path / "groups")
    assert scope_of(grouped.path) is None
    with closing(load_workbook(full)) as current, closing(load_workbook(grouped.path)) as legacy:
        assert len(current.sheetnames) == 8 and current.sheetnames == legacy.sheetnames
        for sheet in current:
            assert list(sheet.values) == list(legacy[sheet.title].values)
            assert sheet.freeze_panes == legacy[sheet.title].freeze_panes
            assert sheet.auto_filter.ref == legacy[sheet.title].auto_filter.ref
            assert {name: dict(value) for name, value in sheet.column_dimensions.items()} == {
                name: dict(value) for name, value in legacy[sheet.title].column_dimensions.items()}
            for row, other in zip(sheet, legacy[sheet.title], strict=True):
                assert [(cell.data_type, cell.number_format, cell._style) for cell in row] == [
                    (cell.data_type, cell.number_format, cell._style) for cell in other]
    with ZipFile(full) as current, ZipFile(grouped.path) as legacy:
        for name in current.namelist():
            if name == "xl/styles.xml" or name.startswith("xl/worksheets/"):
                assert current.read(name) == legacy.read(name)


@pytest.mark.parametrize("included_price,expected", [("2.5", 2.5), ("", None), ("0", 0)])
def test_scoped_a00_a01_a02_ignores_outside_prices_currency_and_units(tmp_path, included_price, expected):
    rows = (part(1, "000007"), part(2, "SHARED", cost=included_price),
            part(1, "OUT"), part(2, "SHARED", cost="9", currency="EUR", unit="BOX"))
    oracle, previous, db = create_export(tmp_path, rows=rows)
    original = {path: path.read_bytes() for path in (oracle, previous, db.path)}
    assert prices(previous)["SHARED"] == expected
    for revision in ("A01", "A02"):
        result = export_bom_revision(oracle, [previous], db.path, tmp_path / revision)
        assert not result.issues, result.issues
        previous = result.workbooks[0].path
        assert scope_of(previous).roots == ("000007",)
        assert prices(previous)["SHARED"] == expected
        with closing(load_workbook(previous)) as book:
            assert len(book.sheetnames) == (9 if revision == "A01" else 10)
            assert "Revision_A01" in book.sheetnames
            assert book["BOMs"]["B2"].value == "000007" and book["BOMs"]["B2"].data_type == "s"
            shared = next(row for row in list(book["Sourcing"].values)[1:] if row[0] == "SHARED")
            assert shared[3] == 0.15 and (shared[7] is None) == (expected is None)
            if expected is not None:
                assert shared[7].startswith('=IF(G') and '*D' in shared[7]
    assert all(path.read_bytes() == data for path, data in original.items())


def test_renamed_workbook_and_reordered_current_roots_keep_explicit_policy(tmp_path):
    rows = (part(1, "000007"), part(2, "SHARED"), part(1, "SECOND"),
            part(1, "OUT"), part(2, "SHARED", cost="9"))
    oracle, original, db = create_export(tmp_path, rows=rows, roots=("000007", "SECOND"))
    renamed = tmp_path / "BOM_Sourcing_Split_renamed_without_full_suffix_rev.A00.xlsx"
    renamed.write_bytes(original.read_bytes())
    oracle.write_bytes(synthetic_tsv(rows[2], *rows[3:], *rows[:2]))
    result = export_bom_revision(oracle, [renamed], db.path, tmp_path / "revision")
    assert not result.issues, result.issues
    path = result.workbooks[0].path
    assert scope_of(path).roots == ("SECOND", "000007")
    assert prices(path)["SHARED"] == 2.5
    accepted = validate_revision_inputs(oracle, [path])
    assert accepted.is_valid, accepted.issues
    assert accepted.batch.workbooks[0].cost_scope.roots == ("SECOND", "000007")


@pytest.mark.parametrize("values,code", [(dict(cost="3.5"), "conflicting_price"),
                                       (dict(cost="invalid"), "invalid_price"),
                                       (dict(currency="EUR"), "workbook_export"),
                                       (dict(unit="BOX"), "workbook_export")])
def test_conflicts_inside_included_subtrees_still_block_whole_batch(tmp_path, values, code):
    oracle, previous, db = create_export(tmp_path)
    oracle.write_bytes(synthetic_tsv(part(1, "000007"), part(2, "SHARED"), part(3, "SHARED", **values),
                                    part(1, "OUT"), part(2, "SHARED", cost="99")))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "rejected")
    assert any(issue.code == code and issue.item == "SHARED" for issue in result.issues), result.issues
    assert not result.workbooks and not (tmp_path / "rejected").exists()


def test_mixed_batch_uses_scope_per_workbook_and_preserves_legacy_global_cost(tmp_path):
    rows = (part(1, "000007"), part(2, "SHARED"), part(1, "OLD"), part(2, "OLDPART", cost="4"),
            part(1, "OUT"), part(2, "SHARED", cost="9"), part(2, "OLDPART", cost="4"))
    oracle, scoped, db = create_export(tmp_path, rows=rows)
    legacy, = export_bom_with_cost(oracle, (AssemblyGroup(1, ("OLD",)),), db.read_sourcing_records(), tmp_path / "old")
    old_full_name = legacy.path.with_name("BOM_Sourcing_Split_legacy_FULL_rev.A00.xlsx")
    old_full_name.write_bytes(legacy.path.read_bytes())
    oracle.write_bytes(synthetic_tsv(*rows[:3], part(2, "OLDPART", cost=""), *rows[4:]))
    result = export_bom_revision(oracle, [old_full_name, scoped], db.path, tmp_path / "mixed")
    assert not result.issues, result.issues
    old, new = (entry.path for entry in result.workbooks)
    assert scope_of(old) is None and prices(old)["OLDPART"] == 4
    assert scope_of(new).roots == ("000007",) and prices(new)["SHARED"] == 2.5


@pytest.mark.parametrize("change,code", [
    (lambda value: {**value, "version": 2}, "cost_scope_version"),
    (lambda value: {**value, "roots": ["OUT"]}, "cost_scope_roots"),
    (lambda value: {**value, "roots": ["000007", "--000007"]}, "cost_scope_structure"),
    (lambda value: {**value, "roots": ["X" * MAX_MANIFEST_BYTES]}, "cost_scope_limit"),
])
def test_invalid_metadata_blocks_mixed_batch_with_concrete_diagnostic(tmp_path, change, code):
    oracle, valid, db = create_export(tmp_path)
    invalid = tmp_path / "BOM_Sourcing_Split_invalid_rev.A00.xlsx"
    def edit(document, entry):
        entry[0].text = json.dumps(change(json.loads(entry[0].text)))
    invalid.write_bytes(change_property(valid.read_bytes(), edit))
    before = invalid.read_bytes()
    result = export_bom_revision(oracle, [valid, invalid], db.path, tmp_path / "blocked")
    assert any(issue.code == code and issue.workbook == invalid.name and issue.user_reason and issue.remedy
               for issue in result.issues), result.issues
    assert not result.workbooks and not (tmp_path / "blocked").exists()
    assert invalid.read_bytes() == before


def test_all_invalid_manifests_are_reported_together(tmp_path):
    oracle, valid, db = create_export(tmp_path)
    files = []
    for index in range(2):
        path = tmp_path / f"BOM_Sourcing_Split_invalid_{index}_rev.A00.xlsx"
        path.write_bytes(change_property(valid.read_bytes(), lambda document, entry: setattr(entry[0], "text", "invalid")))
        files.append(path)
    result = validate_revision_inputs(oracle, [valid, *files])
    assert not result.is_valid
    assert {issue.workbook for issue in result.issues} == {path.name for path in files}
    assert {issue.code for issue in result.issues} == {"cost_scope_structure"}


def test_metadata_loss_during_cost_stops_revision_before_publication(tmp_path, monkeypatch):
    oracle, previous, db = create_export(tmp_path)
    original = revision_export.export_cost_workbook
    def drop_after_cost(*args, **kwargs):
        result = original(*args, **kwargs)
        result.path.write_bytes(without_scope_property(result.path.read_bytes()))
        return result
    monkeypatch.setattr(revision_export, "export_cost_workbook", drop_after_cost)
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "lost")
    assert any(issue.code == "cost_scope_structure" for issue in result.issues), result.issues
    assert not (tmp_path / "lost").exists()


def test_metadata_loss_after_initial_cost_is_not_published(tmp_path, monkeypatch):
    oracle, _, db = create_export(tmp_path)
    original = combined_export.export_cost_workbook
    def drop_after_cost(*args, **kwargs):
        result = original(*args, **kwargs)
        result.path.write_bytes(without_scope_property(result.path.read_bytes()))
        return result
    monkeypatch.setattr(combined_export, "export_cost_workbook", drop_after_cost)
    with pytest.raises(CostScopeError):
        export_bom_with_cost(oracle, (AssemblyGroup(1, ("000007",), "synthetic"),),
                             db.read_sourcing_records(), tmp_path / "lost")
    assert not list((tmp_path / "lost").glob("*.xlsx"))


def test_standalone_cost_obeys_metadata_and_rejects_an_override(tmp_path):
    oracle, previous, _ = create_export(tmp_path)
    updated = export_cost_workbook(previous, oracle)
    assert prices(updated.path)["SHARED"] == 2.5 and scope_of(updated.path) == scope_of(previous)
    other = tmp_path / "BOM_Sourcing_Split_other_rev.A00.xlsx"
    other.write_bytes(previous.read_bytes())
    with pytest.raises(CostExportError):
        export_cost_workbook(other, oracle, source_lines={oracle: frozenset({2, 3, 4, 5})})


def test_marked_revision_round_trip_with_long_input_and_output_xlsx_paths(tmp_path):
    root = "SYNTHETIC-ROOT-WITH-A-COMPLETE-LONG-IDENTIFIER-00000001"
    oracle, previous, db = create_export(tmp_path, rows=(part(1, root), part(1, "OUT")), roots=(root,))
    folder = extended(tmp_path / ("synthetic-" + "a" * 100) / ("long-path-" + "b" * 100))
    folder.mkdir(parents=True)
    historical = folder / previous.name
    historical.write_bytes(previous.read_bytes())
    current = folder / oracle.name
    current.write_bytes(oracle.read_bytes())
    result = export_bom_revision(current, [historical], db.path, folder / "revision")
    assert not result.issues, result.issues
    revised = result.workbooks[0].path
    assert len(str(historical)) > 260 and len(str(revised)) > 260
    assert scope_of(revised).roots == (root,)


def test_metadata_is_checked_before_openpyxl_gets_the_workbook(tmp_path, monkeypatch):
    _, previous, _ = create_export(tmp_path)
    previous.write_bytes(change_property(previous.read_bytes(), lambda document, entry: setattr(entry[0], "text", "invalid")))
    import app.core.revision_xlsx as module
    def unexpected_open(*args, **kwargs):
        pytest.fail("Neplatný manifest se dostal až do openpyxl.")
    monkeypatch.setattr(module, "load_workbook", unexpected_open)
    with pytest.raises(CostScopeError):
        with read_revision_xlsx(previous, RevisionInputLimits()):
            pass


def test_oversized_manifest_is_rejected_by_producer_without_final_xlsx(tmp_path):
    roots = tuple(f"SYN-{index}-" + "x" * 7000 for index in range(10))
    with pytest.raises(CostScopeError) as error:
        create_export(tmp_path, rows=tuple(part(1, item) for item in roots), roots=roots)
    assert error.value.code == "cost_scope_limit"
    assert not list(tmp_path.rglob("*.xlsx"))


def test_excel_webextensions_remain_blocked_by_existing_security_policy(tmp_path):
    oracle, previous, db = create_export(tmp_path)
    with ZipFile(previous) as archive:
        rels = ET.fromstring(archive.read("_rels/.rels"))
    ET.SubElement(rels, "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship", {
        "Id": "syntheticWebExtension", "Target": "xl/webextensions/taskpanes.xml",
        "Type": "http://schemas.microsoft.com/office/2011/relationships/webextensiontaskpanes",
    })
    previous.write_bytes(transform_zip(previous.read_bytes(), {
        "_rels/.rels": ET.tostring(rels),
        "xl/webextensions/taskpanes.xml": b'<taskpanes xmlns="http://schemas.microsoft.com/office/webextensions/taskpanes/2010/11"/>',
    }))
    assert scope_of(previous).roots == ("000007",)
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "blocked-webextension")
    assert any(issue.code == "unsafe_workbook" for issue in result.issues)
    assert not (tmp_path / "blocked-webextension").exists()
