"""Snímky sešitů: známý doplněk se nepřenáší, aktivní a neznámý obsah blokuje dávku."""

from contextlib import closing
from copy import copy
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core import revision_snapshot as snapshot
from app.core.revision_export import export_bom_revision
from app.core.revision_xlsx import _sheet_members
from app.core.revision_xlsx import RevisionInputLimits, read_revision_xlsx, validated_revision_source
from cost_scope_fixtures import create_export, scope_of, transform_zip
from revision_snapshot_fixtures import add_extension, edit_part, known_extension
from test_full_bom_exclusions import extended

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
XR = "{http://schemas.microsoft.com/office/spreadsheetml/2014/revision}"
X14AC = "{http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac}"


@pytest.mark.parametrize("width", ["350", "0"])
def test_snapshot_only_removes_closed_known_extension_bundle_and_preserves_input(tmp_path, monkeypatch, width):
    known_extension(monkeypatch)
    _, previous, _ = create_export(tmp_path)
    data = edit_part(add_extension(previous.read_bytes()), snapshot._TASK_PART, lambda doc: doc[0].set("width", width))
    previous.write_bytes(data)
    before = previous.read_bytes()
    with ZipFile(previous) as original:
        # Obecná bezpečnostní brána nezačala přijímat aktivní obsah.
        with pytest.raises(snapshot.RevisionXlsxError):
            snapshot.check_relationships(original)
        with validated_revision_source(previous, RevisionInputLimits()) as stream, ZipFile(stream) as data:
            assert set(original.namelist()) - set(data.namelist()) == snapshot._PARTS
            assert set(data.namelist()) - set(original.namelist()) == set()
            for name in data.namelist():
                if name not in {"_rels/.rels", "[Content_Types].xml"}:
                    assert data.read(name) == original.read(name)
            snapshot.check_relationships(data)
    assert previous.read_bytes() == before
    with read_revision_xlsx(previous, RevisionInputLimits()) as reader:
        assert reader.cost_scope == scope_of(previous)


def test_known_extension_manual_price_and_history_survive_a00_a01_a02(tmp_path, monkeypatch):
    known_extension(monkeypatch)
    oracle, previous, db = create_export(tmp_path)
    with closing(load_workbook(previous)) as book:
        book["Sourcing"]["G3"] = 7.25
        book["Sourcing"]["G3"].number_format = "0.0000"
        book.save(previous)
    previous.write_bytes(add_extension(previous.read_bytes()))
    untouched = {p: p.read_bytes() for p in (oracle, previous, db.path)}
    first = export_bom_revision(oracle, [previous], db.path, tmp_path / "A01")
    assert not first.issues, first.issues
    event, = first.workbooks[0].events
    assert event.action == "Unit Cost change" and event.old_value == 7.25
    a01 = first.workbooks[0].path
    with closing(load_workbook(a01)) as book:
        history_before = tuple(book["Revision_A01"].values)
        history_formats = tuple(tuple((c.data_type, c.number_format) for c in row) for row in book["Revision_A01"])
    a01.write_bytes(add_extension(a01.read_bytes()))
    a01_before = a01.read_bytes()
    second = export_bom_revision(oracle, [a01], db.path, tmp_path / "A02")
    assert not second.issues, second.issues
    a02 = second.workbooks[0].path
    assert a01.read_bytes() == a01_before and scope_of(a02) == scope_of(previous)
    with closing(load_workbook(a02)) as book:
        assert tuple(book["Revision_A01"].values) == history_before
        assert tuple(tuple((c.data_type, c.number_format) for c in row) for row in book["Revision_A01"]) == history_formats
        assert "Revision_A02" in book.sheetnames
    for path in (a02,):
        with ZipFile(path) as archive:
            assert not any("webextension" in name.casefold() for name in archive.namelist())
            snapshot.check_relationships(archive)
    assert all(p.read_bytes() == before for p, before in untouched.items())


@pytest.mark.parametrize("real_change", [False, True])
def test_excel_theme_xml_reserialization_is_allowed_but_color_changes_are_not(tmp_path, real_change):
    oracle, original, db = create_export(tmp_path)
    first = export_bom_revision(oracle, [original], db.path, tmp_path / "A01")
    previous = first.workbooks[0].path
    def edit_theme(document):
        if real_change:
            color = next(el for el in document.iter() if el.tag.endswith("}srgbClr"))
            color.set("val", "123456")
        ET.indent(document)
    previous.write_bytes(edit_part(previous.read_bytes(), "xl/theme/theme1.xml", edit_theme))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "A02")
    if real_change:
        assert [issue.code for issue in result.issues] == ["unsupported_history"]
        assert not result.workbooks and not (tmp_path / "A02").exists()
    else:
        assert not result.issues, result.issues
        with closing(load_workbook(result.workbooks[0].path)) as book:
            assert "Revision_A01" in book.sheetnames and "Revision_A02" in book.sheetnames


@pytest.mark.parametrize("attack", [None, "namespace", "element", "uid", "descent", "ignorable"])
def test_passive_excel_history_attributes_are_preserved_but_extensions_remain_closed(tmp_path, attack):
    oracle, original, db = create_export(tmp_path)
    first = export_bom_revision(oracle, [original], db.path, tmp_path / "A01")
    previous = first.workbooks[0].path
    with closing(load_workbook(previous)) as book:
        values = tuple(book["Revision_A01"].values)
    with ZipFile(previous) as archive:
        member = _sheet_members(archive)["Revision_A01"]
    def edit(doc):
        doc.set(MC + "Ignorable", "x14ac xr xr2 xr3")
        doc.set(XR + "uid", "{00000000-0001-0000-0800-000000000000}")
        doc.find(MAIN + "sheetFormatPr").set(X14AC + "dyDescent", "0.3")
        doc.find(MAIN + "sheetData/" + MAIN + "row").set(X14AC + "dyDescent", "0.3")
        doc.find(MAIN + "autoFilter").set(XR + "uid", "{00000000-0009-0000-0000-000008000000}")
        if attack == "namespace": doc.set("{urn:synthetic:unknown}uid", "synthetic")
        elif attack == "element": ET.SubElement(doc, X14AC + "unknown")
        elif attack == "uid": doc.set(XR + "uid", "invalid")
        elif attack == "descent": doc.find(MAIN + "sheetFormatPr").set(X14AC + "dyDescent", "NaN")
        elif attack == "ignorable": doc.set(MC + "Ignorable", "x14ac unknown")
    previous.write_bytes(edit_part(previous.read_bytes(), member, edit))
    before = previous.read_bytes()
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "A02")
    assert previous.read_bytes() == before
    if attack is not None:
        assert [issue.code for issue in result.issues] == ["unsupported_history"]
        assert not (tmp_path / "A02").exists()
    else:
        with ZipFile(result.workbooks[0].path) as archive:
            document = ET.fromstring(archive.read(_sheet_members(archive)["Revision_A01"]))
            assert document.get(MC + "Ignorable") == "x14ac xr"
            assert document.get(XR + "uid") == "{00000000-0001-0000-0800-000000000000}"
            assert document.find(MAIN + "sheetFormatPr").get(X14AC + "dyDescent") == "0.3"
        with closing(load_workbook(result.workbooks[0].path)) as book:
            assert tuple(book["Revision_A01"].values) == values


@pytest.mark.parametrize("flag", ["applyFont", "applyFill", "applyBorder", "applyNumberFormat"])
@pytest.mark.parametrize("enabled", [True, False])
def test_excel_direct_style_flags_only_accept_preservable_application(tmp_path, flag, enabled):
    oracle, original, db = create_export(tmp_path)
    first = export_bom_revision(oracle, [original], db.path, tmp_path / "A01")
    assert not first.issues, first.issues
    previous = first.workbooks[0].path
    with closing(load_workbook(previous)) as book:
        styles = tuple(tuple((copy(c.font), copy(c.fill), copy(c.border), c.number_format)
                             for c in row) for row in book["Revision_A01"])
    def edit(doc):
        for xf in doc.findall(MAIN + "cellXfs/" + MAIN + "xf"):
            xf.set(flag, "1" if enabled else "0")
    previous.write_bytes(edit_part(previous.read_bytes(), "xl/styles.xml", edit))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "A02")
    if not enabled:
        assert [issue.code for issue in result.issues] == ["unsupported_history"]
        assert not (tmp_path / "A02").exists()
    else:
        assert not result.issues, result.issues
        with closing(load_workbook(result.workbooks[0].path)) as book:
            assert tuple(tuple((copy(c.font), copy(c.fill), copy(c.border), c.number_format)
                               for c in row) for row in book["Revision_A01"]) == styles


@pytest.mark.parametrize("change", ["default_palette", "changed_palette", "date_system"])
def test_default_palette_representation_is_compatible_but_real_palette_and_epoch_are_not(tmp_path, change):
    oracle, original, db = create_export(tmp_path)
    first = export_bom_revision(oracle, [original], db.path, tmp_path / "A01")
    previous = first.workbooks[0].path
    def edit(doc):
        if change == "date_system": doc.find(MAIN + "workbookPr").set("date1904", "1")
        elif change == "default_palette": doc.remove(doc.find(MAIN + "colors"))
        else: doc.find(MAIN + "colors/" + MAIN + "indexedColors/" + MAIN + "rgbColor").set("rgb", "FF123456")
    previous.write_bytes(edit_part(previous.read_bytes(), "xl/workbook.xml" if change == "date_system" else "xl/styles.xml", edit))
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "A02")
    if change == "default_palette":
        assert not result.issues, result.issues
    else:
        assert [issue.code for issue in result.issues] == ["unsupported_history"]
        assert not (tmp_path / "A02").exists()


def test_snapshot_revision_preserves_metadata_with_long_private_paths(tmp_path, monkeypatch):
    known_extension(monkeypatch)
    oracle, original, db = create_export(tmp_path)
    directory = extended(tmp_path / ("synthetic-" + "a" * 100) / ("private-" + "b" * 100))
    directory.mkdir(parents=True)
    previous = directory / original.name
    previous.write_bytes(add_extension(original.read_bytes()))
    before = previous.read_bytes()
    result = export_bom_revision(oracle, [previous], db.path, directory / "revision")
    assert not result.issues, result.issues
    assert len(str(previous)) > 260 and len(str(result.workbooks[0].path)) > 260
    assert previous.read_bytes() == before and scope_of(result.workbooks[0].path) == scope_of(previous)


@pytest.mark.parametrize("attack", [
    "unknown_reference", "unknown_version", "property", "binding", "alternate", "snapshot", "namespace", "uuid",
    "extra_part", "missing_part", "external", "vba", "activex", "ole", "unknown_relation", "extra_relation",
    "encoded_backlink", "wrong_target", "duplicate_content_type", "wrong_content_type", "oversized", "dtd",
    "orphan_content_type", "external_image", "undeclared_vba",
    "unexpected_attribute", "pane_child", "pane_reference", "pane_width",
])
def test_extension_or_active_content_tampering_blocks_entire_batch_before_openpyxl(tmp_path, monkeypatch, attack):
    known_extension(monkeypatch)
    oracle, good, db = create_export(tmp_path)
    bad = tmp_path / "BOM_Sourcing_Split_unsafe_rev.A00.xlsx"
    data = add_extension(good.read_bytes())
    if attack in {"unknown_reference", "unknown_version", "namespace", "uuid", "unexpected_attribute"}:
        def edit(doc):
            if attack == "unknown_reference": doc[0].set("id", "00000000-0000-0000-0000-000000000099")
            elif attack == "unknown_version": doc[0].set("version", "2.0.0.0")
            elif attack == "namespace": doc.tag = "{urn:synthetic:unknown}webextension"
            elif attack == "uuid": doc.set("id", "not-a-uuid")
            else: doc.set("unexpected", "synthetic")
        data = edit_part(data, snapshot._EXT_PART, edit)
    elif attack in {"property", "binding", "alternate", "snapshot"}:
        index = {"property": 2, "binding": 3, "alternate": 1, "snapshot": 4}[attack]
        data = edit_part(data, snapshot._EXT_PART,
                         lambda doc: ET.SubElement(doc[index], snapshot._EXT + "synthetic", {"ref": "BOMs!A1"}))
    elif attack in {"extra_part", "missing_part", "oversized", "dtd"}:
        updates = {"xl/webextensions/unknown.xml": b"<unknown/>"} if attack == "extra_part" else {
            snapshot._EXT_PART: None if attack == "missing_part" else b" " * (snapshot._PART_LIMIT + 1)
            if attack == "oversized" else b'<!DOCTYPE test><test/>'}
        data = transform_zip(data, updates)
    elif attack in {"external", "unknown_relation", "extra_relation", "encoded_backlink", "wrong_target", "external_image"}:
        def edit(doc):
            if attack == "external": doc[-1].set("TargetMode", "External")
            elif attack == "wrong_target": doc[-1].set("Target", "xl/webextensions/../webextensions/taskpanes.xml")
            else:
                ET.SubElement(doc, snapshot._PACKAGE + "Relationship", {
                    "Id": "syntheticAttack", "Type": snapshot._EXT_REL if attack == "extra_relation" else
                    "urn:unknown/active" if attack == "unknown_relation" else
                    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                    "Target": "xl/%77ebextensions/webextension1.xml" if attack == "encoded_backlink" else "unknown.xml",
                    **({"TargetMode": "External"} if attack == "external_image" else {}),
                })
        data = edit_part(data, "_rels/.rels", edit)
    elif attack in {"vba", "activex", "ole"}:
        content = {"vba": "application/vnd.ms-office.vbaProject", "activex": "application/vnd.ms-office.activeX+xml",
                   "ole": "application/vnd.openxmlformats-officedocument.oleObject"}[attack]
        data = edit_part(data, "[Content_Types].xml", lambda doc: ET.SubElement(doc, snapshot._TYPES + "Override", {
            "PartName": "/xl/synthetic.bin", "ContentType": content,
        }))
        data = transform_zip(data, {"xl/synthetic.bin": b"synthetic inactive bytes"})
    elif attack == "undeclared_vba":
        data = transform_zip(data, {"xl/vbaProject.bin": b"synthetic inactive bytes"})
    elif attack in {"duplicate_content_type", "wrong_content_type", "orphan_content_type"}:
        def edit(doc):
            entry = next(el for el in doc if el.get("PartName") == "/" + snapshot._EXT_PART)
            if attack == "duplicate_content_type": ET.SubElement(doc, entry.tag, entry.attrib)
            elif attack == "wrong_content_type": entry.set("ContentType", "application/unknown")
            else: ET.SubElement(doc, entry.tag, {**entry.attrib, "PartName": "/xl/unknown.xml"})
        data = edit_part(data, "[Content_Types].xml", edit)
    else:
        def edit(doc):
            if attack == "pane_child": ET.SubElement(doc[0], snapshot._PANES + "unknown")
            elif attack == "pane_reference": doc[0][0].set(snapshot._OFFICE + "id", "missing")
            else: doc[0].set("width", "9999")
        data = edit_part(data, snapshot._TASK_PART, edit)
    bad.write_bytes(data)
    before = bad.read_bytes()
    import app.core.revision_xlsx as reader_module
    original_load = reader_module.load_workbook
    def safe_open(stream, **kwargs):
        # I při smíšené dávce lze otevřít dobrý sešit, nikdy ne napadený balíček.
        with ZipFile(stream) as archive:
            assert not any("webextension" in name.casefold() or name == "xl/synthetic.bin" for name in archive.namelist())
        stream.seek(0)
        return original_load(stream, **kwargs)
    monkeypatch.setattr(reader_module, "load_workbook", safe_open)
    result = export_bom_revision(oracle, [good, bad], db.path, tmp_path / "blocked")
    assert not result.workbooks and not (tmp_path / "blocked").exists()
    assert [(issue.code, issue.workbook) for issue in result.issues] == [
        ("unsafe_archive" if attack == "dtd" else "unsafe_workbook", bad.name),
    ]
    assert bad.read_bytes() == before
