"""Bezeztrátový přenos podporovaných historických listů na úrovni XLSX."""

import re
from copy import copy
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.formula.tokenizer import Tokenizer, TokenizerError
from openpyxl.styles.cell_style import CellStyle, StyleArray
from openpyxl.utils.cell import column_index_from_string, coordinate_to_tuple, range_boundaries
from openpyxl.workbook.workbook import Workbook
from openpyxl.writer.theme import theme_xml

from .revision_xlsx import (
    _MAIN, RevisionInputLimits, RevisionXlsxError, _read_grid, _sheet_members, validated_revision_source,
)
from .revision_snapshot import _ALLOWED_RELATIONSHIPS, check_relationships

if TYPE_CHECKING:
    from .revision_input import PreviousWorkbook

_SHEET_ELEMENTS = {
    "sheetPr", "dimension", "sheetViews", "sheetFormatPr", "cols", "sheetData", "autoFilter", "mergeCells",
    "pageMargins", "pageSetup", "printOptions", "rowBreaks", "colBreaks",
}
_HISTORY_ELEMENTS = _SHEET_ELEMENTS | {
    "worksheet", "sheetViews", "sheetView", "pane", "selection", "tabColor", "outlinePr", "pageSetUpPr",
    "col", "row", "c", "v", "f", "is", "t", "r", "rPr", "rFont", "charset", "family", "b", "i",
    "strike", "outline", "shadow", "condense", "extend", "color", "sz", "u", "vertAlign", "scheme", "brk",
    "mergeCell", "filterColumn", "filters", "filter", "dateGroupItem", "customFilters", "customFilter",
    "dynamicFilter", "top10", "sortState", "sortCondition",
}
_RANGE_ELEMENTS = {"dimension", "mergeCell", "autoFilter", "sortState", "sortCondition"}
_TOP_LEVEL = {f"{_MAIN}{tag}" for tag in _SHEET_ELEMENTS}
_OPENXML_NAMESPACE = "{http://www.w3.org/XML/1998/namespace}"
_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_X14AC = "{http://schemas.microsoft.com/office/spreadsheetml/2009/9/ac}"
_XR = "{http://schemas.microsoft.com/office/spreadsheetml/2014/revision}"
_PASSIVE_PREFIXES = {
    "x14ac": _X14AC[1:-1], "xr": _XR[1:-1],
    "xr2": "http://schemas.microsoft.com/office/spreadsheetml/2015/revision2",
    "xr3": "http://schemas.microsoft.com/office/spreadsheetml/2016/revision3",
}
_UID = re.compile(r"\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}")
_STYLE_COLLECTIONS = (
    ("fontId", "_fonts"), ("fillId", "_fills"), ("borderId", "_borders"),
    ("alignmentId", "_alignments"), ("protectionId", "_protections"),
)
_REFERENCE = re.compile(r"(?:([A-Za-z0-9_]+|'[A-Za-z0-9_]+')!)?(\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6})(?::(\$?[A-Za-z]{1,3}\$?[1-9][0-9]{0,6}))?", re.ASCII)
_FUNCTIONS = {"ABS", "AND", "AVERAGE", "COUNT", "COUNTA", "IF", "MAX", "MIN", "NOT", "OR", "ROUND", "SUM"}


def _safe_formula(value: str, historical_names: set[str]) -> bool:
    try:
        tokens = Tokenizer(f"={value}").items
    except (TokenizerError, IndexError):
        return False
    if not tokens:
        return False
    for token in tokens:
        if token.type == "FUNC" and token.subtype == "OPEN":
            if token.value[:-1].upper() not in _FUNCTIONS:
                return False
        elif token.type == "OPERAND" and token.subtype == "RANGE":
            match = _REFERENCE.fullmatch(token.value)
            if match is None:
                return False
            sheet, start, end = match.groups()
            if sheet and sheet.strip("'").casefold() not in historical_names:
                return False
            for address in (start, end):
                if address is not None:
                    column, row = re.findall(r"[A-Za-z]+|[0-9]+", address)
                    if column_index_from_string(column) > 16_384 or int(row) > 1_048_576:
                        return False
        elif token.type == "OPERAND" and token.subtype not in {"NUMBER", "TEXT", "LOGICAL", "ERROR"}:
            return False
        elif token.type == "ARRAY":
            return False
    return True


def _check_relationships(archive: ZipFile) -> None:
    check_relationships(archive)


def _same_theme(original: bytes | None, target: bytes | None) -> bool:
    """Excel mění serializaci tématu, nikoli nutně jeho barvy a písma."""
    if original == target:
        return True
    if original is None or target is None:
        return False

    def content(element: ET.Element) -> tuple:
        return (element.tag, tuple(sorted(element.attrib.items())), (element.text or "").strip(),
                (element.tail or "").strip(), tuple(content(child) for child in element))

    # Povolená je jen změna prefixů, pořadí atributů a nevýznamných mezer XML.
    return content(ET.fromstring(original)) == content(ET.fromstring(target))


def _mapped_style(index: str, source: Workbook, target: Workbook, raw_styles: list[ET.Element]) -> str:
    number = int(index)
    if number < 0:
        raise ValueError("Historický list používá neplatný odkaz na styl.")
    original = source._cell_styles[number]
    if raw_styles:
        raw = raw_styles[number]
        direct = {"applyFont", "applyFill", "applyBorder", "applyNumberFormat"}
        flags = set(raw.attrib).difference(CellStyle.__attrs__, direct)
        # Excel výslovně zapisuje zapnuté přímé formáty. openpyxl je aplikuje i bez příznaku.
        # Vypnuté aplikování by změnilo význam stylu, proto zůstává odmítnuté.
        if (flags or any(raw.get(flag, "1") not in {"1", "true"} for flag in direct)
                or any(child.tag not in {f"{_MAIN}alignment", f"{_MAIN}protection"} for child in raw)):
            raise ValueError("Historický styl používá příznak nebo rozšíření, které nelze bezpečně přenést.")
        # openpyxl příznaky applyAlignment a applyProtection odvozuje ze samotného formátování.
        for flag, kind in (("applyAlignment", "alignment"), ("applyProtection", "protection")):
            value = raw.get(flag, "1" if raw.find(f"{_MAIN}{kind}") is not None else "0")
            if (value in {"1", "true"}) != (raw.find(f"{_MAIN}{kind}") is not None):
                raise ValueError("Historický styl používá nepřenosné nastavení aplikace formátování.")
    if original.xfId != 0:
        raise ValueError("Historický list používá nepodporovaný pojmenovaný styl.")
    style = StyleArray(original)
    for attribute, collection in _STYLE_COLLECTIONS:
        value = getattr(source, collection)[getattr(original, attribute)]
        setattr(style, attribute, getattr(target, collection).add(copy(value)))
    if original.numFmtId >= 164:
        style.numFmtId = 164 + target._number_formats.add(source._number_formats[original.numFmtId - 164])
    return str(target._cell_styles.add(style))


def _history_xml(
    document: ET.Element, sheet: str, source: Workbook, target: Workbook, names: set[str],
    shared: tuple[ET.Element, ...], styles: dict[str, str], raw_styles: list[ET.Element], limits: RevisionInputLimits,
    errors: list[RevisionXlsxError] | None = None,
) -> bytes:
    def unsupported(reason: str) -> RevisionXlsxError:
        return RevisionXlsxError("unsupported_history", reason, sheet=sheet)

    if document.tag != f"{_MAIN}worksheet" or any(element.tag not in _TOP_LEVEL for element in document):
        raise unsupported("Historický list obsahuje objekt, který nelze bezpečně přenést.")
    max_row = max_col = 0
    passive_used: set[str] = set()
    coordinates = {formula: cell.get("r") for cell in document.iter(f"{_MAIN}c")
                   for formula in cell.findall(f"{_MAIN}f")}
    for element in document.iter():
        # xml:space je součástí přesného textového obsahu.
        if not element.tag.startswith(_MAIN):
            raise unsupported("Historický list obsahuje nepodporované rozšíření nebo odkaz.")
        kind = element.tag.removeprefix(_MAIN)
        for attribute, value in element.attrib.items():
            if "}" not in attribute or attribute == f"{_OPENXML_NAMESPACE}space":
                continue
            if attribute == f"{_MC}Ignorable" and element is document:
                if not value.split() or not set(value.split()) <= _PASSIVE_PREFIXES.keys():
                    raise unsupported("Historický list deklaruje neznámé rozšíření.")
            elif attribute == f"{_XR}uid" and kind in {"worksheet", "autoFilter"} and _UID.fullmatch(value):
                passive_used.add("xr")
            elif (attribute == f"{_X14AC}dyDescent" and kind in {"sheetFormatPr", "row"}
                  and re.fullmatch(r"(?:0(?:\.[0-9]{1,6})?|1(?:\.0{1,6})?)", value)):
                passive_used.add("x14ac")
            else:
                raise unsupported("Historický list obsahuje nepodporované rozšíření nebo odkaz.")
        if kind not in _HISTORY_ELEMENTS or (kind == "c" and {"cm", "vm"}.intersection(element.attrib)):
            raise unsupported("Historický list obsahuje nepřenosný prvek buňky nebo rozvržení.")
        if kind == "sheetView" and element.get("workbookViewId", "0") != "0":
            raise unsupported("Historický list odkazuje na nepřenesené okno sešitu.")
        if kind in _RANGE_ELEMENTS and (reference := element.get("ref")):
            try:
                left, top, right, bottom = range_boundaries(reference)
                if (left is None or top is None or right is None or bottom is None
                        or left > right or top > bottom or right > 16_384 or bottom > 1_048_576):
                    raise ValueError
            except ValueError as error:
                raise unsupported("Historický list používá neplatný rozsah.") from error
            max_col, max_row = max(max_col, right), max(max_row, bottom)
            if max_col * max_row > limits.sheet_cells:
                raise RevisionXlsxError("xlsx_limit", "Rozsahy historického listu překračují limit buněk.", sheet=sheet)
        if kind == "f":
            if element not in coordinates or element.attrib or not _safe_formula(element.text or "", names):
                coordinate = coordinates.get(element)
                error = RevisionXlsxError(
                    "unsupported_history", f"Nelze bezpečně zachovat význam historického vzorce {coordinate or 'v listu'}.",
                    sheet=sheet, row=coordinate_to_tuple(coordinate)[0] if coordinate else None,
                    cell=coordinate, found=f"={element.text or ''}",
                    expected="A static A1 formula using only preserved historical sheets",
                    user_reason="This historical formula cannot be safely preserved.",
                    remedy="Use an original export with a self-contained formula or fixed historical values.",
                )
                if errors is None:
                    raise error
                errors.append(error)
                continue
        if kind == "sortCondition" and "dxfId" in element.attrib:
            raise unsupported("Historický filtr nebo řazení odkazuje na nepřenesený podmíněný styl.")
        attribute = {"c": "s", "row": "s", "col": "style"}.get(kind)
        if attribute and attribute in element.attrib:
            index = element.attrib[attribute]
            if index not in styles:
                try:
                    styles[index] = _mapped_style(index, source, target, raw_styles)
                except (IndexError, ValueError) as error:
                    raise unsupported(str(error)) from error
            element.attrib[attribute] = styles[index]
        if kind == "c" and element.get("t") == "s":
            token = element.find(f"{_MAIN}v")
            if token is None or token.text is None or not token.text.isdecimal() or int(token.text) >= len(shared):
                raise unsupported("Historický list obsahuje neplatný odkaz na sdílený text.")
            inline = copy(shared[int(token.text)])
            inline.tag = f"{_MAIN}is"
            element.remove(token)
            element.append(inline)
            element.set("t", "inlineStr")
    # Zachovej známé pasivní atributy včetně jejich významu a platných namespace deklarací.
    # Nepoužité prefixy v mc:Ignorable nemají obsah a ElementTree je jinak nedeklaruje.
    if f"{_MC}Ignorable" in document.attrib:
        if passive_used:
            document.set(f"{_MC}Ignorable", " ".join(sorted(passive_used)))
        else:
            del document.attrib[f"{_MC}Ignorable"]
    ET.register_namespace("mc", _MC[1:-1])
    for prefix in passive_used:
        ET.register_namespace(prefix, _PASSIVE_PREFIXES[prefix])
    return ET.tostring(document, encoding="utf-8")


def transfer_history(
    previous: "PreviousWorkbook", target: Workbook, limits: RevisionInputLimits,
) -> dict[str, bytes]:
    """Připraví bezpečné historické listy s jejich přesným obsahem a novými indexy stylů."""
    return _process_history(previous.path, previous.history_sheets, target, limits)


def inspect_history(path: Path, sheets: tuple[str, ...], limits: RevisionInputLimits, *,
                    errors: list[RevisionXlsxError] | None = None) -> tuple[RevisionXlsxError, ...]:
    if errors is None:
        errors = []
    target = Workbook()
    target.loaded_theme = theme_xml.encode("utf-8")  # Stejné téma jako v nově uloženém XLSX.
    try:
        _process_history(path, sheets, target, limits, errors)
    finally:
        target.close()
    return tuple(errors)


def _process_history(
    path: Path, sheets: tuple[str, ...], target: Workbook, limits: RevisionInputLimits,
    errors: list[RevisionXlsxError] | None = None,
) -> dict[str, bytes]:
    if not sheets:
        return {}
    with validated_revision_source(path, limits) as stream, ZipFile(stream) as archive:
        _check_relationships(archive)
        members = _sheet_members(archive)
        workbook_xml = ET.fromstring(archive.read("xl/workbook.xml"))
        sheet_order = workbook_xml.findall(f"{_MAIN}sheets/{_MAIN}sheet")
        history_ids = {str(index) for index, sheet in enumerate(sheet_order)
                       if sheet.get("name") in sheets}
        for defined in workbook_xml.findall(f"{_MAIN}definedNames/{_MAIN}definedName"):
            if defined.get("localSheetId") in history_ids and defined.get("name") != "_xlnm._FilterDatabase":
                raise RevisionXlsxError("unsupported_history", "Historický list používá nepřenesený definovaný název.")
        shared = ()
        if "xl/sharedStrings.xml" in archive.namelist():
            table = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            if table.tag != f"{_MAIN}sst" or any(entry.tag != f"{_MAIN}si" for entry in table):
                raise RevisionXlsxError("unsupported_history", "Nepodporovaný formát sdílených textů.")
            shared = tuple(table)
        # Ověření mřížky proběhne před načtením stylů a přenosem XML.
        valid_grids = []
        for name in sheets:
            before = len(errors) if errors is not None else 0
            try:
                if name not in members:
                    raise RevisionXlsxError("unsupported_history", "Historická část není běžný datový list.", sheet=name)
                _read_grid(archive, members[name], limits, name, errors)
            except (RevisionXlsxError, ET.ParseError, KeyError, ValueError) as error:
                if errors is None:
                    raise
                errors.append(error if isinstance(error, RevisionXlsxError) else RevisionXlsxError(
                    "invalid_xlsx", "Historický list nelze bezpečně načíst.", sheet=name))
            else:
                if errors is None or len(errors) == before:
                    valid_grids.append(name)
        raw_styles = []
        if "xl/styles.xml" in archive.namelist():
            style_xml = ET.fromstring(archive.read("xl/styles.xml"))
            raw_styles = style_xml.findall(f"{_MAIN}cellXfs/{_MAIN}xf")
        stream.seek(0)
        with BytesIO(stream.read()) as styles_stream:
            source = load_workbook(styles_stream, read_only=True, keep_links=False)
            try:
                if (source.epoch != target.epoch or not _same_theme(source.loaded_theme, target.loaded_theme)
                        or tuple(source._colors) != tuple(target._colors)):
                    raise RevisionXlsxError("unsupported_history", "Historický sešit používá jiné téma, paletu nebo datumový systém.")
                if source.calculation and (
                    source.calculation.iterate or source.calculation.fullPrecision is False
                    or source.calculation.refMode == "R1C1"
                ):
                    raise RevisionXlsxError("unsupported_history", "Historický sešit používá nepodporovaný režim výpočtu.")
                names = {name.casefold() for name in sheets}
                try:
                    normal = _mapped_style("0", source, target, raw_styles)
                except (IndexError, ValueError) as error:
                    raise RevisionXlsxError("unsupported_history", str(error)) from error
                styles: dict[str, str] = {"0": normal}
                normal_style = source._named_styles[0]
                default_style = target._named_styles[0]
                if normal != "0" or any(getattr(normal_style, prop) != getattr(default_style, prop) for prop in (
                    "font", "fill", "border", "alignment", "number_format", "protection",
                )):
                    raise RevisionXlsxError("unsupported_history", "Historický sešit používá odlišný výchozí styl.")
                payloads = {}
                for name in valid_grids:
                    document = ET.fromstring(archive.read(members[name]))
                    try:
                        payload = _history_xml(document, name, source, target, names, shared, styles, raw_styles, limits, errors)
                    except RevisionXlsxError as error:
                        if errors is None:
                            raise
                        errors.append(error)
                        continue
                    if errors is not None:
                        continue  # Diagnostika žádný historický list nepřenáší do výsledku.
                    payloads[name] = payload
                    sheet = target.create_sheet(name)
                    sheet.sheet_state = source[name].sheet_state
                    auto_filter = document.find(f"{_MAIN}autoFilter")
                    if auto_filter is not None:
                        # Udržuje i vestavěný název _FilterDatabase se správným indexem listu.
                        sheet.auto_filter.ref = auto_filter.get("ref")
                return payloads
            finally:
                source.close()
