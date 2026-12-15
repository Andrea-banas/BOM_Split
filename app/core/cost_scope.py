"""Verzovaná politika oceňování přenášená uvnitř XLSX, bez dalších listů."""

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl.packaging.custom import StringProperty
from openpyxl.workbook.workbook import Workbook

from .bom_import import BomImport
from .item_normalization import normalize_item
from .xlsx_item import read_xlsx_item

COST_SCOPE_PROPERTY = "BOMSplit.CostScope"
MAX_MANIFEST_BYTES = 64 * 1024
MAX_PROPERTIES_BYTES = 256 * 1024
_CUSTOM = "{http://schemas.openxmlformats.org/officeDocument/2006/custom-properties}"
_VT = "{http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CONTENT = "{http://schemas.openxmlformats.org/package/2006/content-types}"
_CUSTOM_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties"
_CUSTOM_TYPE = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
_FMTID = "{d5cdd505-2e9c-101b-9397-08002b2cf9ae}"


class CostScopeError(ValueError):
    """Neplatná metadata nikdy nesmějí zapnout historické globální oceňování."""

    def __init__(self, code: str, reason: str, user_reason: str, *, found: object = None, expected: object = None) -> None:
        super().__init__(f"{COST_SCOPE_PROPERTY}: {reason}")
        self.code = code
        self.sheet = self.row = self.cell = None
        self.found = found
        self.expected = expected or "One valid CostScope v1 manifest matching the Level 1 roots in BOMs"
        self.user_reason = user_reason
        self.remedy = "Generate a new Full BOM export from the original TSV. Do not edit the metadata."


def _invalid(reason: str, user_reason: str = "The CostScope metadata has an invalid structure.") -> CostScopeError:
    return CostScopeError("cost_scope_structure", reason, user_reason)


def _pairs_without_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _invalid("JSON obsahuje opakovaný klíč.", "The CostScope JSON contains a duplicate key.")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise _invalid("JSON nesmí obsahovat NaN ani nekonečno.")


@dataclass(frozen=True)
class CostScope:
    roots: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.roots, tuple) or not self.roots or any(type(item) is not str for item in self.roots):
            raise _invalid("Kořeny musí být neprázdný seznam textových Item.")
        roots = tuple(normalize_item(item) for item in self.roots)
        if any(not item for item in roots) or len(set(roots)) != len(roots):
            raise _invalid("Kořeny nesmějí být prázdné ani duplicitní po normalizaci Item.")
        try:
            for item in roots:
                item.encode("utf-8")
        except UnicodeError:
            raise _invalid("Item obsahuje neplatný znak Unicode.") from None
        object.__setattr__(self, "roots", roots)

    @classmethod
    def for_bom(cls, bom: BomImport) -> "CostScope":
        return cls(tuple(row.item for row in bom.rows if row.level == 1))

    @classmethod
    def from_json(cls, text: str) -> "CostScope":
        try:
            size = len(text.encode("utf-8"))
        except UnicodeError:
            raise _invalid("Manifest není platný text UTF-8.") from None
        if size > MAX_MANIFEST_BYTES:
            raise CostScopeError("cost_scope_limit", "Manifest překračuje 64 KiB.", "The CostScope manifest exceeds 64 KiB.",
                                 found=size, expected=MAX_MANIFEST_BYTES)
        try:
            value = json.loads(text, object_pairs_hook=_pairs_without_duplicates, parse_constant=_reject_constant)
        except (ValueError, RecursionError) as error:
            if isinstance(error, CostScopeError):
                raise
            raise _invalid("Manifest není platný JSON.", "The CostScope manifest is not valid JSON.") from None
        if type(value) is not dict or set(value) != {"version", "workflow", "cost_scope", "roots"}:
            raise _invalid("Manifest musí obsahovat právě version, workflow, cost_scope a roots.")
        if type(value["version"]) is not int or value["version"] != 1:
            found = value["version"] if type(value["version"]) in (str, int, float, bool) else type(value["version"]).__name__
            raise CostScopeError("cost_scope_version", "Nepodporovaná verze manifestu.", "The CostScope version is unsupported.",
                                 found=found, expected=1)
        if value["workflow"] != "full-bom" or value["cost_scope"] != "included_subtrees":
            raise _invalid("Nepodporovaný workflow nebo politika oceňování.")
        if type(value["roots"]) is not list:
            raise _invalid("roots musí být seznam.")
        return cls(tuple(value["roots"]))

    def to_json(self) -> str:
        text = json.dumps({"version": 1, "workflow": "full-bom", "cost_scope": "included_subtrees",
                           "roots": self.roots}, ensure_ascii=True, separators=(",", ":"))
        # Stejný limit platí i pro producenta, nikoli až při budoucí revizi.
        self.from_json(text)
        return text

    def validate_roots(self, roots: tuple[str, ...]) -> None:
        if self.roots != tuple(normalize_item(item) for item in roots):
            raise CostScopeError("cost_scope_roots", "Kořeny nebo jejich pořadí nesouhlasí s listem BOMs.",
                                 "The CostScope roots or their order do not match BOMs.",
                                 found=", ".join(self.roots[:8]), expected=", ".join(roots[:8]))


def _xml(archive: ZipFile, name: str, limit: int = MAX_PROPERTIES_BYTES) -> ET.Element:
    entries = [entry for entry in archive.infolist() if entry.filename.casefold() == name.casefold()]
    if len(entries) != 1 or entries[0].filename != name:
        raise _invalid("Část metadat chybí nebo je duplicitní.")
    entry = entries[0]
    if entry.file_size > limit:
        raise CostScopeError("cost_scope_limit", "Část metadat překračuje limit velikosti.",
                             "The CostScope package part exceeds its size limit.")
    with archive.open(entry) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise _invalid("Část metadat má neplatnou velikost.")
    if b"<!DOCTYPE" in data.replace(b"\x00", b""):
        raise _invalid("XML metadat nesmí obsahovat DTD.")
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise _invalid("XML metadat je poškozené.") from None


def _part_name(value: str) -> str:
    value = value.removeprefix("/")
    if not value or "\\" in value or ":" in value or any(part in {"", ".", ".."} for part in value.split("/")):
        raise _invalid("Nepovolená cesta k části metadat.")
    return value


def read_custom_property(archive: ZipFile, property_name: str) -> str | None:
    """Ověří i OPC vazby; poškozený odkaz nesmí skrýt existující značku."""
    names = archive.namelist()
    relationships = []
    if "_rels/.rels" in names:
        relationships = [entry for entry in _xml(archive, "_rels/.rels")
                         if entry.tag == f"{_REL}Relationship" and entry.get("Type") == _CUSTOM_REL]
    overrides = [entry for entry in _xml(archive, "[Content_Types].xml")
                 if entry.tag == f"{_CONTENT}Override" and entry.get("ContentType") == _CUSTOM_TYPE]
    if len(relationships) > 1 or len(overrides) > 1:
        raise _invalid("Balíček obsahuje více částí s vlastními vlastnostmi.")
    targets = [_part_name(entry.get("Target", "")) for entry in relationships]
    parts = [_part_name(entry.get("PartName", "")) for entry in overrides]
    standard = [name for name in names if name.casefold() == "docprops/custom.xml"]
    candidates = set((*targets, *parts, *standard))
    if not candidates:
        return None
    if (len(candidates) != 1 or len(targets) != 1 or parts != targets
            or relationships[0].get("TargetMode") not in (None, "Internal")):
        raise _invalid("Vazby na vlastní vlastnosti jsou neúplné, vnější nebo nejednoznačné.",
                       "The CostScope package links are missing, external or ambiguous.")
    document = _xml(archive, targets[0])
    if document.tag != f"{_CUSTOM}Properties":
        raise _invalid("Část vlastností nemá očekávaný XML formát.")
    matches = [entry for entry in document if entry.get("name", "").casefold() == property_name.casefold()]
    if not matches:
        return None
    if len(matches) != 1:
        raise _invalid("Vlastnost CostScope je opakovaná.", "The CostScope property is duplicated.")
    entry = matches[0]
    pid = entry.get("pid", "")
    if (entry.tag != f"{_CUSTOM}property" or entry.get("name") != property_name
            or set(entry.attrib) != {"fmtid", "pid", "name"}
            or entry.get("fmtid", "").casefold() != _FMTID
            or not pid.isascii() or not pid.isdecimal() or len(pid) > 10 or int(pid) < 2):
        raise _invalid("Vlastnost CostScope má neplatnou definici.")
    if sum(other.get("pid", "").lstrip("0") == pid.lstrip("0") for other in document) != 1:
        raise _invalid("Identifikátor vlastnosti CostScope je opakovaný.")
    values = list(entry)
    if len(values) != 1 or values[0].tag != f"{_VT}lpwstr" or list(values[0]) or values[0].attrib:
        raise _invalid("Vlastnost CostScope musí obsahovat jediný textový řetězec.")
    if (entry.text or "").strip() or (values[0].tail or "").strip():
        raise _invalid("Vlastnost CostScope obsahuje nejednoznačný smíšený obsah.")
    return values[0].text or ""


def read_cost_scope(archive: ZipFile) -> CostScope | None:
    value = read_custom_property(archive, COST_SCOPE_PROPERTY)
    return CostScope.from_json(value) if value is not None else None


def write_cost_scope(book: Workbook, scope: CostScope) -> None:
    if any(prop.name.casefold() == COST_SCOPE_PROPERTY.casefold() for prop in book.custom_doc_props):
        raise _invalid("Vlastnost CostScope již byla zapsána.")
    book.custom_doc_props.append(StringProperty(name=COST_SCOPE_PROPERTY, value=scope.to_json()))


def workbook_roots(book: Workbook, *, numbers: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Načte kořeny v pořadí listu BOMs pro ověření vlastností sešitu."""
    if "BOMs" not in book.sheetnames:
        raise _invalid("Označenému sešitu chybí list BOMs.")
    rows = book["BOMs"].iter_rows(max_col=2)
    header = next(rows, ())
    if tuple(str(cell.value).strip().casefold() for cell in header) != ("level", "item"):
        raise _invalid("List BOMs nemá Level a Item na původních pozicích.")
    roots = []
    for level_cell, item_cell in rows:
        if level_cell.value is None and item_cell.value is None:
            continue
        try:
            level = Decimal(str(level_cell.value).strip())
        except InvalidOperation:
            raise _invalid("List BOMs obsahuje neplatný Level.") from None
        if not level.is_finite() or level < 0 or level != level.to_integral_value():
            raise _invalid("List BOMs obsahuje neplatný Level.")
        if level == 1:
            item = read_xlsx_item(item_cell, numbers=numbers)
            if not item:
                raise _invalid("Označenému kořeni chybí Item.")
            roots.append(item)
    return tuple(roots)


def validate_workbook_scope(book: Workbook, scope: CostScope, *, numbers: Mapping[str, str] | None = None) -> None:
    """Také samostatný COST nesmí přenést značku k jinému obsahu BOMs."""
    scope.validate_roots(workbook_roots(book, numbers=numbers))


def verify_saved_cost_scope(path: Path, expected: CostScope | None) -> None:
    with ZipFile(path) as archive:
        if read_cost_scope(archive) != expected:
            raise _invalid("Při zápisu sešitu se politika oceňování změnila nebo ztratila.")
