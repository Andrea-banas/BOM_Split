"""Syntetické sešity a cílené úpravy metadat XLSX."""

from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from app.core.bom_selection import AssemblyGroup
from app.core.combined_export import export_bom_with_cost
from app.core.cost_scope import COST_SCOPE_PROPERTY, read_cost_scope
from app.core.database import ItemData, ItemDatabase
from app.core.item_normalization import normalize_item
from app.core.project_metadata import PROJECT_PROPERTY
from test_full_bom_exclusions import part, synthetic_tsv

CUSTOM_PART = "docProps/custom.xml"


def transform_zip(data, updates):
    result = BytesIO()
    with ZipFile(BytesIO(data)) as original, ZipFile(result, "w") as changed:
        for entry in original.infolist():
            value = updates.get(entry.filename, original.read(entry))
            if value is not None:
                changed.writestr(entry, value)
        for name, value in updates.items():
            if name not in original.namelist() and value is not None:
                changed.writestr(name, value)
    return result.getvalue()


def change_property(data, edit):
    with ZipFile(BytesIO(data)) as archive:
        document = ET.fromstring(archive.read(CUSTOM_PART))
    entry = next(child for child in document if child.get("name") == COST_SCOPE_PROPERTY)
    edit(document, entry)
    return transform_zip(data, {CUSTOM_PART: ET.tostring(document, encoding="utf-8", xml_declaration=True)})


def without_scope_property(data):
    return change_property(data, lambda document, entry: document.remove(entry))


def without_legacy_metadata(data):
    with ZipFile(BytesIO(data)) as archive:
        document = ET.fromstring(archive.read(CUSTOM_PART))
    for entry in tuple(document):
        if entry.get("name") in {COST_SCOPE_PROPERTY, PROJECT_PROPERTY}:
            document.remove(entry)
    return transform_zip(data, {CUSTOM_PART: ET.tostring(document, encoding="utf-8", xml_declaration=True)})


def scope_of(path):
    with ZipFile(path) as archive:
        return read_cost_scope(archive)


def create_export(tmp_path, *, rows=None, roots=("000007",), full=True):
    rows = rows or (part(1, "000007"), part(2, "SHARED"), part(1, "OUT"), part(2, "SHARED", cost="9"))
    oracle = tmp_path / "synthetic.tsv"
    oracle.write_bytes(synthetic_tsv(*rows))
    db = ItemDatabase(tmp_path / "synthetic.sqlite3")
    db.initialize()
    for item in dict.fromkeys(normalize_item(row[1]) for row in rows):
        db.insert(ItemData(item, sourcing="Buy America", material_type="Synthetic material"))
    exported, = export_bom_with_cost(
        oracle, (AssemblyGroup(1, roots, "synthetic" if full else None),),
        db.read_sourcing_records(), tmp_path / "initial",
    )
    return oracle, exported.path, db
