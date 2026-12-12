"""Validace manifestu a OPC/OOXML bez důvěry v data předaná openpyxl."""

import copy
import json
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

from app.core.cost_scope import (
    COST_SCOPE_PROPERTY, MAX_MANIFEST_BYTES, MAX_PROPERTIES_BYTES, CostScope, CostScopeError,
    read_cost_scope, write_cost_scope,
)
from cost_scope_fixtures import CUSTOM_PART, change_property, transform_zip


def manifest(**overrides):
    return json.dumps({"version": 1, "workflow": "full-bom", "cost_scope": "included_subtrees",
                       "roots": ["000007"], **overrides})


@pytest.fixture
def marked_bytes():
    book = Workbook()
    write_cost_scope(book, CostScope(("000007",)))
    result = BytesIO()
    book.save(result)
    book.close()
    return result.getvalue()


def read(data):
    with ZipFile(BytesIO(data)) as archive:
        return read_cost_scope(archive)


def test_manifest_keeps_text_zeroes_inner_characters_and_canonical_roots():
    scope = CostScope.from_json(manifest(roots=[" - 000007", "SYN-INNER-CODE-00001", "SYN-ŽLUŤOUČKÝ"]))
    assert scope.roots == ("000007", "SYN-INNER-CODE-00001", "SYN-ŽLUŤOUČKÝ")
    assert CostScope.from_json(scope.to_json()) == scope
    with pytest.raises(CostScopeError, match="pořadí"):
        scope.validate_roots(tuple(reversed(scope.roots)))


@pytest.mark.parametrize("text", [
    "not JSON", "[]", "null", "{}", manifest(extra="unknown"),
    manifest(version=2), manifest(version=True), manifest(version=1.0), manifest(version="1"),
    manifest(workflow="groups"), manifest(cost_scope="global"), manifest(roots=[]),
    manifest(roots="000007"), manifest(roots={"item": "000007"}), manifest(roots=[7]),
    manifest(roots=[True]), manifest(roots=[None]), manifest(roots=[""]), manifest(roots=["--- "]),
    manifest(roots=["000007", "---000007"]), manifest(roots=["\ud800"]),
    manifest().replace('"version": 1', '"version": NaN'),
    manifest().replace('"version": 1', '"version": Infinity'),
    manifest().replace('"version": 1', '"version": 1, "version": 1'),
    "[" * 1100 + "0" + "]" * 1100,
])
def test_invalid_manifest_is_rejected(text):
    with pytest.raises(CostScopeError):
        CostScope.from_json(text)


def test_size_limit_counts_utf8_bytes_and_applies_to_writer():
    with pytest.raises(CostScopeError) as error:
        CostScope.from_json(" " * (MAX_MANIFEST_BYTES + 1))
    assert error.value.code == "cost_scope_limit"
    with pytest.raises(CostScopeError):
        CostScope(("SYN-" + "é" * MAX_MANIFEST_BYTES,)).to_json()


@pytest.mark.parametrize("edit", [
    lambda document, entry: document.append(copy.deepcopy(entry)),
    lambda document, entry: entry.set("name", COST_SCOPE_PROPERTY.lower()),
    lambda document, entry: entry.set("pid", "wrong"),
    lambda document, entry: entry.set("pid", "1"),
    lambda document, entry: entry.set("fmtid", "wrong"),
    lambda document, entry: entry.set("linkTarget", "untrusted"),
    lambda document, entry: setattr(entry[0], "tag", "{http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes}i4"),
    lambda document, entry: entry.append(copy.deepcopy(entry[0])),
    lambda document, entry: entry[0].set("unexpected", "value"),
    lambda document, entry: setattr(entry, "text", "unexpected mixed content"),
    lambda document, entry: setattr(entry[0], "text", "not JSON"),
    lambda document, entry: setattr(entry[0], "text", manifest(version=99)),
])
def test_invalid_custom_property_is_rejected_before_openpyxl(marked_bytes, edit):
    with pytest.raises(CostScopeError):
        read(change_property(marked_bytes, edit))


def test_duplicate_property_identifier_is_rejected(marked_bytes):
    def edit(document, entry):
        other = copy.deepcopy(entry)
        other.set("name", "Other property")
        other.set("pid", "0" + entry.get("pid"))
        document.append(other)
    with pytest.raises(CostScopeError, match="Identifikátor"):
        read(change_property(marked_bytes, edit))


@pytest.mark.parametrize("part,value", [
    (CUSTOM_PART, b"<broken"), (CUSTOM_PART, b"x" * (MAX_PROPERTIES_BYTES + 1)),
    (CUSTOM_PART, b'<!DOCTYPE Properties [<!ENTITY x "bad">]><Properties/>'),
    (CUSTOM_PART, None), ("_rels/.rels", b"<broken"),
])
def test_malformed_missing_or_oversized_package_part_is_rejected(marked_bytes, part, value):
    with pytest.raises(CostScopeError):
        read(transform_zip(marked_bytes, {part: value}))


@pytest.mark.parametrize("change", ["missing_relationship", "duplicate_relationship", "external", "traversal", "missing_type"])
def test_invalid_opc_links_cannot_hide_the_manifest(marked_bytes, change):
    with ZipFile(BytesIO(marked_bytes)) as archive:
        rels = ET.fromstring(archive.read("_rels/.rels"))
        types = ET.fromstring(archive.read("[Content_Types].xml"))
    rel = next(entry for entry in rels if entry.get("Type", "").endswith("/custom-properties"))
    if change == "missing_relationship":
        rels.remove(rel)
    elif change == "duplicate_relationship":
        rels.append(copy.deepcopy(rel))
    elif change == "external":
        rel.set("TargetMode", "External")
    elif change == "traversal":
        rel.set("Target", "../docProps/custom.xml")
    else:
        entry = next(entry for entry in types if entry.get("PartName") == "/docProps/custom.xml")
        types.remove(entry)
    data = transform_zip(marked_bytes, {"_rels/.rels": ET.tostring(rels), "[Content_Types].xml": ET.tostring(types)})
    with pytest.raises(CostScopeError):
        read(data)


def test_unrelated_custom_property_is_legacy_and_writer_never_overwrites(marked_bytes):
    data = change_property(marked_bytes, lambda document, entry: entry.set("name", "Other property"))
    assert read(data) is None
    book = Workbook()
    try:
        write_cost_scope(book, CostScope(("000007",)))
        with pytest.raises(CostScopeError):
            write_cost_scope(book, CostScope(("OTHER",)))
    finally:
        book.close()


def test_custom_part_may_use_another_unambiguous_opc_location(marked_bytes):
    with ZipFile(BytesIO(marked_bytes)) as archive:
        rels = ET.fromstring(archive.read("_rels/.rels"))
        types = ET.fromstring(archive.read("[Content_Types].xml"))
        contents = archive.read(CUSTOM_PART)
    for entry in rels:
        if entry.get("Type", "").endswith("/custom-properties"):
            entry.set("Target", "/docProps/scoped.xml")
    for entry in types:
        if entry.get("PartName") == "/docProps/custom.xml":
            entry.set("PartName", "/docProps/scoped.xml")
    changed = transform_zip(marked_bytes, {"_rels/.rels": ET.tostring(rels),
        "[Content_Types].xml": ET.tostring(types), CUSTOM_PART: None, "docProps/scoped.xml": contents})
    assert read(changed) == CostScope(("000007",))
