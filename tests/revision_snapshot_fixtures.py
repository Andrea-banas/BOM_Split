"""Výhradně syntetický, nenavázaný doplněk pro testy datového snímku."""

import hashlib
import json
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.core import revision_snapshot as snapshot
from cost_scope_fixtures import transform_zip

REFERENCE = {"id": "00000000-0000-0000-0000-000000000001", "version": "1.0.0.0",
             "store": "synthetic", "storeType": "synthetic"}


def known_extension(monkeypatch):
    fingerprint = hashlib.sha256(json.dumps(REFERENCE, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    monkeypatch.setattr(snapshot, "_KNOWN_REFERENCES", frozenset({fingerprint}))


def add_extension(data):
    with ZipFile(BytesIO(data)) as archive:
        roots = ET.fromstring(archive.read("_rels/.rels"))
        types = ET.fromstring(archive.read("[Content_Types].xml"))
    ET.SubElement(roots, snapshot._PACKAGE + "Relationship", {
        "Id": "syntheticTaskpane", "Type": snapshot._TASK_REL, "Target": snapshot._TASK_PART,
    })
    for part, content in snapshot._CONTENT.items():
        ET.SubElement(types, snapshot._TYPES + "Override", {"PartName": part, "ContentType": content})
    panes = ET.Element(snapshot._PANES + "taskpanes")
    pane = ET.SubElement(panes, snapshot._PANES + "taskpane", {
        "dockstate": "right", "visibility": "0", "width": "350", "row": "0",
    })
    ET.SubElement(pane, snapshot._PANES + "webextensionref", {snapshot._OFFICE + "id": "syntheticExtension"})
    relationships = ET.Element(snapshot._PACKAGE + "Relationships")
    ET.SubElement(relationships, snapshot._PACKAGE + "Relationship", {
        "Id": "syntheticExtension", "Type": snapshot._EXT_REL, "Target": "webextension1.xml",
    })
    extension = ET.Element(snapshot._EXT + "webextension", {"id": "{00000000-0000-0000-0000-000000000002}"})
    ET.SubElement(extension, snapshot._EXT + "reference", REFERENCE)
    for tag in ("alternateReferences", "properties", "bindings", "snapshot"):
        ET.SubElement(extension, snapshot._EXT + tag)
    return transform_zip(data, {
        "_rels/.rels": ET.tostring(roots), "[Content_Types].xml": ET.tostring(types),
        snapshot._TASK_PART: ET.tostring(panes), snapshot._EXT_PART: ET.tostring(extension),
        snapshot._RELS_PART: ET.tostring(relationships),
    })


def edit_part(data, part, edit):
    with ZipFile(BytesIO(data)) as archive:
        document = ET.fromstring(archive.read(part))
    edit(document)
    return transform_zip(data, {part: ET.tostring(document)})
