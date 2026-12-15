"""Validovaný datový snímek XLSX bez známého nenavázaného doplňku Excelu."""

import hashlib
import json
import re
from copy import copy
from io import BytesIO
from posixpath import normpath
from typing import Iterator
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

_PACKAGE = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_OFFICE = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_TYPES = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_PANES = "{http://schemas.microsoft.com/office/webextensions/taskpanes/2010/11}"
_EXT = "{http://schemas.microsoft.com/office/webextensions/webextension/2010/11}"
_TASK_REL = "http://schemas.microsoft.com/office/2011/relationships/webextensiontaskpanes"
_EXT_REL = "http://schemas.microsoft.com/office/2011/relationships/webextension"
_TASK_PART = "xl/webextensions/taskpanes.xml"
_EXT_PART = "xl/webextensions/webextension1.xml"
_RELS_PART = "xl/webextensions/_rels/taskpanes.xml.rels"
_PARTS = frozenset({_TASK_PART, _EXT_PART, _RELS_PART})
_CONTENT = {
    "/" + _TASK_PART: "application/vnd.ms-office.webextensiontaskpanes+xml",
    "/" + _EXT_PART: "application/vnd.ms-office.webextension+xml",
}
_UUID = re.compile(r"\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}")
_PART_LIMIT = 16 * 1024
# Otisk definice doplňku z diagnostiky; neobsahuje data sešitu ani identitu uživatele.
# Jiný doplněk nebo jeho verze vyžaduje samostatné bezpečnostní posouzení.
_KNOWN_REFERENCES = frozenset({"9e16016ac4ddc5ab7f475b74205c85c4541452f4e7f0a6215f11890cc1d0e0ec"})
_ALLOWED_RELATIONSHIPS = {
    "officeDocument", "core-properties", "extended-properties", "custom-properties", "worksheet",
    "styles", "theme", "sharedStrings", "calcChain", "drawing", "image", "table", "comments", "printerSettings",
    "chart", "chartStyle", "chartColorStyle",
}


class RevisionXlsxError(ValueError):
    def __init__(self, code: str, reason: str, *, sheet: str | None = None, row: int | None = None,
                 cell: str | None = None, found: object | None = None, expected: object | None = None,
                 user_reason: str | None = None, remedy: str | None = None) -> None:
        super().__init__(reason)
        self.code = code
        self.sheet = sheet
        self.row = row
        self.cell, self.found, self.expected = cell, found, expected
        self.user_reason, self.remedy = user_reason, remedy


def _unsafe() -> RevisionXlsxError:
    return RevisionXlsxError("unsafe_workbook", "XLSX obsahuje externí odkaz nebo nepodporovaný aktivní prvek.")


def _relationships(archive: ZipFile) -> Iterator[tuple[str, ET.Element]]:
    for name in archive.namelist():
        if name.casefold().endswith(".rels"):
            document = ET.fromstring(archive.read(name))
            if document.tag != f"{_PACKAGE}Relationships":
                raise _unsafe()
            seen = set()
            for rel in document:
                if rel.tag != f"{_PACKAGE}Relationship" or rel.get("Id") in seen or not rel.get("Id"):
                    raise _unsafe()
                seen.add(rel.get("Id"))
                yield name, rel


def check_relationships(archive: ZipFile, *, removed_edges: frozenset[tuple[str, str]] = frozenset()) -> None:
    """Původní bezpečnostní brána; výjimky jsou jen konkrétní předem ověřené hrany."""
    for name, rel in _relationships(archive):
        kind = rel.get("Type", "").rsplit("/", 1)[-1]
        if rel.get("TargetMode", "Internal") != "Internal":
            raise _unsafe()
        if (name, rel.get("Id")) not in removed_edges and kind not in _ALLOWED_RELATIONSHIPS:
            raise _unsafe()
    for declaration in ET.fromstring(archive.read("[Content_Types].xml")):
        content = declaration.get("ContentType", "").casefold()
        if any(part in content for part in ("macroenabled", "vbaproject", "activex", "oleobject", "externallink")):
            raise _unsafe()
    # Aktivní části nesmějí projít ani při chybějící či podvržené deklaraci typu.
    for name in archive.namelist():
        if any(part in name.casefold() for part in ("vbaproject", "activex/", "embeddings/", "externallinks/")):
            raise _unsafe()


def _xml(archive: ZipFile, part: str) -> ET.Element:
    if archive.getinfo(part).file_size > _PART_LIMIT:
        raise _unsafe()
    return ET.fromstring(archive.read(part))


def _empty(element: ET.Element) -> bool:
    return not len(element) and not element.attrib and not (element.text or "").strip()


def _validate_extension(archive: ZipFile) -> frozenset[tuple[str, str]]:
    present = {name for name in archive.namelist() if "webextension" in name.casefold()}
    if present != _PARTS:
        raise _unsafe()
    edges = list(_relationships(archive))
    special = [(name, rel) for name, rel in edges if rel.get("Type") in {_TASK_REL, _EXT_REL}]
    if len(special) != 2:
        raise _unsafe()
    by_part = {name: rel for name, rel in special}
    if set(by_part) != {"_rels/.rels", _RELS_PART}:
        raise _unsafe()
    root_rel, extension_rel = by_part["_rels/.rels"], by_part[_RELS_PART]
    for rel, kind, target in ((root_rel, _TASK_REL, _TASK_PART), (extension_rel, _EXT_REL, "webextension1.xml")):
        if (rel.get("Type") != kind or rel.get("Target") != target
                or set(rel.attrib) - {"Id", "Type", "Target", "TargetMode"} or len(rel)):
            raise _unsafe()
    if len([1 for name, _ in edges if name == _RELS_PART]) != 1:
        raise _unsafe()
    # Žádný list, kresba či jiná část se na odstraňované části nesmí odkazovat.
    for name, rel in edges:
        target = unquote(rel.get("Target", "")).replace("\\", "/")
        parent = name.split("/_rels/", 1)[0] if "/_rels/" in name else ""
        resolved = normpath(target.lstrip("/") if target.startswith("/") else f"{parent}/{target}".lstrip("/"))
        if (name, rel) not in special and resolved.casefold().startswith("xl/webextensions/"):
            raise _unsafe()
    panes = _xml(archive, _TASK_PART)
    if panes.tag != f"{_PANES}taskpanes" or panes.attrib or len(panes) != 1:
        raise _unsafe()
    pane = panes[0]
    if (pane.tag != f"{_PANES}taskpane" or set(pane.attrib) != {"dockstate", "visibility", "width", "row"}
            or pane.get("dockstate") not in {"left", "right"} or pane.get("visibility") not in {"0", "1", "true", "false"}
            or not re.fullmatch(r"[0-9]{1,4}", pane.get("width", ""))
            or not 0 <= int(pane.get("width")) <= 4096
            or (int(pane.get("width")) == 0 and pane.get("visibility") not in {"0", "false"})
            or not re.fullmatch(r"[0-9]{1,4}", pane.get("row", "")) or len(pane) != 1):
        raise _unsafe()
    ref = pane[0]
    if (ref.tag != f"{_PANES}webextensionref" or ref.attrib != {f"{_OFFICE}id": extension_rel.get("Id")}
            or len(ref) or (ref.text or "").strip()):
        raise _unsafe()
    extension = _xml(archive, _EXT_PART)
    if (extension.tag != f"{_EXT}webextension" or set(extension.attrib) != {"id"}
            or not _UUID.fullmatch(extension.get("id", "")) or len(extension) != 5):
        raise _unsafe()
    expected = ("reference", "alternateReferences", "properties", "bindings", "snapshot")
    if tuple(child.tag for child in extension) != tuple(f"{_EXT}{tag}" for tag in expected):
        raise _unsafe()
    reference = extension[0]
    if set(reference.attrib) != {"id", "version", "store", "storeType"} or len(reference) or (reference.text or "").strip():
        raise _unsafe()
    definition = json.dumps(reference.attrib, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(definition).hexdigest() not in _KNOWN_REFERENCES:
        raise _unsafe()
    if any(not _empty(child) for child in extension[1:]):
        raise _unsafe()
    for element in (*panes.iter(), *extension.iter()):
        if (element.text or "").strip() or (element.tail or "").strip():
            raise _unsafe()
    types = ET.fromstring(archive.read("[Content_Types].xml"))
    declarations = [el for el in types if "webextension" in el.get("PartName", "").casefold()
                    or "webextension" in el.get("ContentType", "").casefold()]
    if (types.tag != f"{_TYPES}Types" or len(declarations) != 2
            or {el.get("PartName"): el.get("ContentType") for el in declarations} != _CONTENT
            or any(el.tag != f"{_TYPES}Override" or set(el.attrib) != {"PartName", "ContentType"} for el in declarations)):
        raise _unsafe()
    return frozenset((name, rel.get("Id")) for name, rel in special)


def data_snapshot(archive: ZipFile) -> BytesIO | None:
    """Odstraní jen ověřený uzavřený balíček; vstupní archiv nikdy nepřepisuje."""
    has_extension = any("webextension" in name.casefold() for name in archive.namelist())
    if not has_extension:
        check_relationships(archive)
        return None
    removed_edges = _validate_extension(archive)
    check_relationships(archive, removed_edges=removed_edges)
    roots = ET.fromstring(archive.read("_rels/.rels"))
    for rel in list(roots):
        if ("_rels/.rels", rel.get("Id")) in removed_edges:
            roots.remove(rel)
    types = ET.fromstring(archive.read("[Content_Types].xml"))
    for declaration in list(types):
        if declaration.get("PartName") in _CONTENT:
            types.remove(declaration)
    updates = {"_rels/.rels": ET.tostring(roots), "[Content_Types].xml": ET.tostring(types)}
    snapshot = BytesIO()
    with ZipFile(snapshot, "w") as target:
        for entry in archive.infolist():
            if entry.filename not in _PARTS:
                value = updates[entry.filename] if entry.filename in updates else archive.read(entry)
                target.writestr(copy(entry), value)
    snapshot.seek(0)
    with ZipFile(snapshot) as checked:
        check_relationships(checked)
    snapshot.seek(0)
    return snapshot
