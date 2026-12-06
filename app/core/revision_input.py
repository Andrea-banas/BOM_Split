"""Načtení a celodávková validace vstupů BOM Revision."""

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable, Iterator
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zlib import error as ZlibError

from openpyxl.utils.exceptions import InvalidFileException

from .bom_export import _split_headers
from .bom_import import BomImport, BomImportError, _parse_level, _parse_quantity, import_bom
from .bom_selection import _index_root_ranges
from .cost_lookup import UnitCostLookupError, find_unit_cost_column
from .excel_formatting import excel_numeric_value
from .item_normalization import normalize_item
from .revision_xlsx import RevisionInputLimits, RevisionXlsxError, XlsxRow, read_revision_xlsx

_BASE_SHEETS = frozenset({
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA", "Assemble + Buy Secheron",
    "Sourcing", "BOMs", "BOMs_Split",
})
_NAME = re.compile(r"(BOM_Sourcing_Split_.+_rev\.)([A-Z])([0-9]{2})(?: \([1-9][0-9]*\))?(\.xlsx)", re.IGNORECASE | re.ASCII)
_REVISION_SHEET = re.compile(r"Revision_[A-Z][0-9]{2}", re.IGNORECASE | re.ASCII)
_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_REPORT_NAME = "Revision_Report.xlsx"


@dataclass(frozen=True)
class RevisionIssue:
    code: str
    reason: str
    workbook: str | None = None
    sheet: str | None = None
    row: int | None = None
    assembly: str | None = None
    item: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class HistoricalOccurrence:
    assembly: str
    item: str
    item_key: str
    description: str
    oracle_revision: str | None
    type: str
    item_seq: str | None
    quantity: Decimal
    extended_quantity: Decimal
    sourcing: str | None
    material_type: str | None
    unit_cost: Decimal | None
    bom_row: int
    split_row: int
    ancestors: tuple[str, ...]


@dataclass(frozen=True)
class PreviousWorkbook:
    path: Path
    revision: str
    next_revision: str
    roots: tuple[str, ...]
    output_name: str
    history_sheets: tuple[str, ...]
    occurrences: tuple[HistoricalOccurrence, ...]

    @property
    def next_sheet(self) -> str:
        return f"Revision_{self.next_revision.upper()}"


@dataclass(frozen=True)
class RevisionBatchInput:
    oracle_path: Path
    oracle: BomImport
    workbooks: tuple[PreviousWorkbook, ...]


@dataclass(frozen=True)
class RevisionInputResult:
    batch: RevisionBatchInput | None
    issues: tuple[RevisionIssue, ...]

    @property
    def is_valid(self) -> bool:
        return self.batch is not None


class _InvalidInput(ValueError):
    def __init__(self, code: str, reason: str, *, sheet: str | None = None, row: int | None = None,
                 assembly: str | None = None, item: str | None = None) -> None:
        super().__init__(reason)
        self.issue = RevisionIssue(code, reason, sheet=sheet, row=row, assembly=assembly, item=item)


@dataclass(frozen=True)
class _Columns:
    revision: int
    item_seq: int
    unit_cost: int | None


@dataclass(frozen=True)
class _HistoryRow:
    row: XlsxRow
    level: int
    item_key: str
    quantity: Decimal
    extended_quantity: Decimal
    signature: tuple[object, ...]


@dataclass(frozen=True)
class _Sourcing:
    sourcing: str | None
    material_type: str | None
    unit_cost: Decimal | None


def _named_column(headers: tuple[str, ...], title: str, sheet: str | None, *, optional: bool = False) -> int | None:
    matches = [index for index, name in enumerate(headers) if name.strip().casefold() == title.casefold()]
    if len(matches) == 1:
        return matches[0]
    if not matches and optional:
        return None
    raise _InvalidInput("invalid_column", f"Očekává se právě jeden sloupec {title}.", sheet=sheet, row=1)


def _bom_columns(headers: tuple[str, ...], sheet: str | None) -> _Columns:
    normalized = tuple(name.strip().casefold() for name in headers)
    required = {0: "level", 1: "item", 2: "description", 4: "type", 14: "quantity", 17: "extended quantity"}
    if any(len(headers) <= column or normalized[column] != title for column, title in required.items()):
        raise _InvalidInput("invalid_column", "List nebo TSV nemá očekávané sloupce A, B, C, E, O a R.",
                            sheet=sheet, row=1)
    revision = _named_column(headers, "Revision", sheet)
    item_seq = _named_column(headers, "Item Seq", sheet)
    assert revision is not None and item_seq is not None
    return _Columns(revision, item_seq, _named_column(headers, "Unit Cost", sheet, optional=True))


def _text(value: object) -> str:
    return "" if value is None else str(value)


def _number(value: object, title: str, sheet: str, row: int, item: str, *, optional: bool = False) -> Decimal | None:
    text = _text(value)
    if optional and not text.strip():
        return None
    try:
        return _parse_quantity(text, title, row)
    except BomImportError:
        raise _InvalidInput("invalid_value", f"Neplatná nebo chybějící hodnota {title}.", sheet=sheet, row=row,
                            item=item) from None


def _header(rows: Iterator[XlsxRow], sheet: str) -> tuple[str, ...]:
    first = next(rows, None)
    if first is None or first.formula_columns or not any(first.values):
        raise _InvalidInput("invalid_header", "List nemá platné textové záhlaví.", sheet=sheet, row=1)
    if any(value is not None and not isinstance(value, str) for value in first.values):
        raise _InvalidInput("invalid_header", "List nemá platné textové záhlaví.", sheet=sheet, row=1)
    return tuple(map(_text, first.values))


def _historical_rows(rows: Iterator[XlsxRow], width: int, sheet: str) -> tuple[_HistoryRow, ...]:
    result = []
    for row in rows:
        if all(value in ("", None) for value in row.values):
            continue
        key = normalize_item(row.item_text)
        if row.formula_columns:
            raise _InvalidInput("formula_in_data", "Revizní vstupní data musí obsahovat konstanty.",
                                sheet=sheet, row=row.number, item=key or None)
        values = row.values + (None,) * (width - len(row.values))
        try:
            raw_level = values[0]
            level_text = _text(raw_level)
            if isinstance(raw_level, Decimal) and 0 <= raw_level < 1_048_576 and raw_level == raw_level.to_integral_value():
                level_text = str(int(raw_level))
            level = _parse_level(level_text, row.number)
        except BomImportError:
            raise _InvalidInput("invalid_level", "Historická hodnota Level není nezáporné celé číslo.",
                                sheet=sheet, row=row.number, item=key or None) from None
        if not key.strip() or not isinstance(values[1], (str, Decimal)):
            raise _InvalidInput("invalid_item", "Chybí platný Item.", sheet=sheet, row=row.number)
        quantity = _number(values[14], "Quantity", sheet, row.number, key)
        extended = _number(values[17], "Extended Quantity", sheet, row.number, key)
        assert quantity is not None and extended is not None
        signature: list[object] = list(map(_text, values))
        signature[0], signature[1], signature[14], signature[17] = level, key, quantity, extended
        result.append(_HistoryRow(XlsxRow(row.number, values, row.item_text, row.formula_columns),
                                  level, key, quantity, extended, tuple(signature)))
    return tuple(result)


def _root_membership(rows: tuple[_HistoryRow, ...]) -> tuple[tuple[str, ...], dict[int, tuple[str, ...]]]:
    roots: dict[str, int] = {}
    membership: dict[int, tuple[str, ...]] = {}
    parents: list[_HistoryRow] = []
    for row in rows:
        while parents and parents[-1].level >= row.level:
            parents.pop()
        if row.level == 0:
            continue
        if row.level == 1:
            if row.item_key in roots:
                raise _InvalidInput("duplicate_historical_root", "Kořen je v původním sešitu uveden opakovaně.",
                                    sheet="BOMs", row=row.row.number, assembly=row.item_key, item=row.item_key)
            roots[row.item_key] = row.row.number
        elif not parents:
            raise _InvalidInput("missing_historical_root", "Historický řádek nemá předcházející kořen Level 1.",
                                sheet="BOMs", row=row.row.number, item=row.item_key)
        membership[row.row.number] = tuple(parent.item_key for parent in parents)
        parents.append(row)
    if not roots:
        raise _InvalidInput("missing_historical_root", "V původním sešitu chybí kořen Level 1.", sheet="BOMs")
    return tuple(roots), membership


def _match_rows(
    original: tuple[_HistoryRow, ...], retained: tuple[_HistoryRow, ...], parents: dict[int, tuple[str, ...]],
) -> tuple[int, ...]:
    positions: dict[tuple[object, ...], list[int]] = defaultdict(list)
    for index, row in enumerate(original):
        positions[row.signature].append(index)
        # Starší list může mít přesný zápis. Dnešní export může O a R uložit v přesnosti Excelu.
        excel_signature = list(row.signature)
        try:
            excel_signature[14] = excel_numeric_value(row.quantity)
            excel_signature[17] = excel_numeric_value(row.extended_quantity)
        except ArithmeticError:
            raise _InvalidInput("invalid_value", "Historické množství je mimo rozsah XLSX.",
                                sheet="BOMs", row=row.row.number, item=row.item_key) from None
        projected = tuple(excel_signature)
        if projected != row.signature:
            positions[projected].append(index)
    # Nejlevější a nejpravější úplná podposloupnost ohraničí všechna přípustná přiřazení.
    earliest = []
    cursor = -1
    for row in retained:
        candidates = positions[row.signature]
        location = bisect_right(candidates, cursor)
        if location == len(candidates):
            raise _InvalidInput("unmatched_occurrence", "Ponechaný řádek nelze v původním pořadí přiřadit k BOMs.",
                                sheet="BOMs_Split", row=row.row.number, item=row.item_key)
        cursor = candidates[location]
        earliest.append(cursor)
    cursor = len(original)
    latest = []
    for row in reversed(retained):
        candidates = positions[row.signature]
        cursor = candidates[bisect_left(candidates, cursor) - 1]
        latest.append(cursor)
    for row, left, right in zip(retained, earliest, reversed(latest), strict=True):
        if left != right:
            left_row, right_row = original[left], original[right]
            left_root = _assembly(left_row, parents)
            right_root = _assembly(right_row, parents)
            raise _InvalidInput("ambiguous_occurrence",
                                f"Ponechaný výskyt má více přiřazení k BOMs (např. řádky {left_row.row.number} "
                                f"a {right_row.row.number}).", sheet="BOMs_Split", row=row.row.number,
                                assembly=left_root if left_root == right_root else None, item=row.item_key)
    return tuple(earliest)


def _assembly(row: _HistoryRow, parents: dict[int, tuple[str, ...]]) -> str | None:
    ancestors = parents.get(row.row.number)
    if ancestors is None:
        return None
    return ancestors[0] if ancestors else row.item_key


def _read_sourcing(rows: Iterator[XlsxRow]) -> dict[tuple[str, str, str], _Sourcing]:
    sheet = "Sourcing"
    headers = tuple(value.strip().casefold() for value in _header(rows, sheet))
    fixed = ("item", "description", "type", "total", "material type", "sourcing")
    if headers[:6] != fixed or headers[6:] not in ((), ("unit cost", "total cost")):
        raise _InvalidInput("invalid_header", "List Sourcing musí mít podporované záhlaví A–F nebo A–H.",
                            sheet=sheet, row=1)
    by_item = {}
    for row in rows:
        if all(value in (None, "") for value in row.values):
            continue
        item = normalize_item(row.item_text)
        if not item.strip() or not isinstance(row.values[0], (str, Decimal)) or row.formula_columns - {7}:
            raise _InvalidInput("invalid_value", "Historický sourcing vyžaduje Item a konstanty ve sloupcích A–G.",
                                sheet=sheet, row=row.number, item=item or None)
        key = item, _text(row.values[1]), _text(row.values[2])
        if key in by_item:
            raise _InvalidInput("ambiguous_sourcing", "Historický list Sourcing opakuje kombinaci Item, Description a Type.",
                                sheet=sheet, row=row.number, item=item)
        cost = _number(row.values[6], "Unit Cost", sheet, row.number, item, optional=True) if len(headers) == 8 else None
        by_item[key] = _Sourcing(_text(row.values[5]) or None, _text(row.values[4]) or None, cost)
    return by_item


def _read_previous(path: Path, limits: RevisionInputLimits) -> PreviousWorkbook:
    match = _NAME.fullmatch(path.name)
    if match is None or _UNSAFE_NAME.search(path.name) or len(path.name.encode("utf-8")) > 240:
        raise _InvalidInput("invalid_filename", "Očekává se bezpečný název BOM_Sourcing_Split_<základ>_rev.A00.xlsx.")
    base, letter, digits, extension = match.groups()
    if digits == "99":
        raise _InvalidInput("revision_limit", "Vstup s revizí 99 nelze zvýšit.")
    revision = f"{letter}{digits}"
    next_revision = f"{letter}{int(digits) + 1:02d}"
    output_name = f"{base}{next_revision}{extension}"
    with read_revision_xlsx(path, limits) as reader:
        missing = sorted(_BASE_SHEETS.difference(reader.sheetnames))
        if missing:
            raise _InvalidInput("missing_sheet", f"Chybí povinný list {missing[0]}.", sheet=missing[0])
        history = tuple(name for name in reader.sheetnames if _REVISION_SHEET.fullmatch(name))
        next_sheet = f"Revision_{next_revision.upper()}"
        if any(name.casefold() == next_sheet.casefold() for name in reader.sheetnames):
            raise _InvalidInput("sheet_collision", "List pro novou revizi v sešitu již existuje.", sheet=next_sheet)
        raw_rows = reader.rows("BOMs", 1)
        split_rows = reader.rows("BOMs_Split", 1)
        original_headers, split_headers = _header(raw_rows, "BOMs"), _header(split_rows, "BOMs_Split")
        # Při uložení sešitu může Excel vypustit prázdné koncové buňky původního záhlaví.
        width = max(len(original_headers), len(split_headers))
        original_headers += ("",) * (width - len(original_headers))
        split_headers += ("",) * (width - len(split_headers))
        columns = _bom_columns(original_headers, "BOMs")
        if split_headers not in (original_headers, _split_headers(original_headers)):
            raise _InvalidInput("invalid_header", "Záhlaví BOMs_Split neodpovídá původním sloupcům BOMs.",
                                sheet="BOMs_Split", row=1)
        original = _historical_rows(raw_rows, width, "BOMs")
        retained = _historical_rows(split_rows, width, "BOMs_Split")
        roots, parents = _root_membership(original)
        indexes = _match_rows(original, retained, parents)
        sourcing = _read_sourcing(reader.rows("Sourcing", 0))

    revision_by_item: dict[tuple[str, str], str | None] = {}
    occurrences = []
    for kept, index in zip(retained, indexes, strict=True):
        old = original[index]
        assembly = _assembly(old, parents)
        if assembly is None:
            raise _InvalidInput("unmatched_occurrence", "Ponechaný historický řádek leží mimo kořenovou sestavu.",
                                sheet="BOMs_Split", row=kept.row.number, item=old.item_key)
        values = old.row.values
        description, item_type = _text(values[2]), _text(values[4])
        oracle_revision = _text(values[columns.revision]) or None
        key = assembly, old.item_key
        if revision_by_item.setdefault(key, oracle_revision) != oracle_revision:
            raise _InvalidInput("ambiguous_revision", "Stejný Item má v jedné Assembly různé historické Oracle Revision.",
                                sheet="BOMs_Split", row=kept.row.number, assembly=assembly, item=old.item_key)
        metadata = sourcing.get((old.item_key, description, item_type), _Sourcing(None, None, None))
        unit_cost = metadata.unit_cost
        if unit_cost is None and columns.unit_cost is not None:
            unit_cost = _number(values[columns.unit_cost], "Unit Cost", "BOMs", old.row.number, old.item_key, optional=True)
        occurrences.append(HistoricalOccurrence(
            assembly, old.row.item_text, old.item_key, description, oracle_revision, item_type,
            _text(values[columns.item_seq]) or None, old.quantity, old.extended_quantity,
            metadata.sourcing, metadata.material_type,
            unit_cost, old.row.number, kept.row.number, parents[old.row.number],
        ))
    return PreviousWorkbook(path, revision, next_revision, roots, output_name, history, tuple(occurrences))


def _read_oracle(path: Path, limits: RevisionInputLimits) -> BomImport:
    if path.suffix.casefold() != ".tsv" or _UNSAFE_NAME.search(path.name):
        raise _InvalidInput("invalid_tsv_name", "Očekává se soubor Oracle s bezpečným názvem a příponou TSV.")
    if path.stat().st_size > limits.tsv_bytes:
        raise _InvalidInput("tsv_limit", "Oracle TSV překračuje povolenou velikost souboru.")
    bom = import_bom(path)
    _bom_columns(bom.headers, None)
    find_unit_cost_column(bom.headers)
    if not bom.rows:
        raise _InvalidInput("empty_tsv", "Oracle TSV neobsahuje datové řádky.")
    return bom


def validate_revision_inputs(
    oracle_tsv: str | Path, previous_workbooks: Iterable[str | Path], *,
    limits: RevisionInputLimits | None = None, existing_output_names: Iterable[str] = (),
) -> RevisionInputResult:
    """Vrátí kompletní vstupní snímek nebo diagnostiku neplatné dávky. Na disk nic nezapisuje."""
    limits = limits or RevisionInputLimits()
    oracle_path = Path(oracle_tsv)
    inputs = tuple(map(Path, previous_workbooks))
    issues: list[RevisionIssue] = []
    workbooks: list[PreviousWorkbook] = []
    oracle: BomImport | None = None
    if not inputs:
        issues.append(RevisionIssue("missing_workbooks", "Vyberte alespoň jeden předchozí BOM_Sourcing_Split."))
    try:
        oracle = _read_oracle(oracle_path, limits)
    except _InvalidInput as error:
        issues.append(RevisionIssue(error.issue.code, str(error), row=error.issue.row, source=oracle_path.name))
    except BomImportError as error:
        issues.append(RevisionIssue("invalid_tsv", str(error), row=error.line_number, source=oracle_path.name))
    except (OSError, UnitCostLookupError):
        issues.append(RevisionIssue("invalid_tsv", "Oracle TSV nelze načíst nebo nemá jednoznačný sloupec Unit Cost.",
                                    source=oracle_path.name))

    for path in inputs:
        try:
            workbooks.append(_read_previous(path, limits))
        except _InvalidInput as error:
            issue = error.issue
            issues.append(RevisionIssue(issue.code, issue.reason, path.name, issue.sheet, issue.row,
                                        issue.assembly, issue.item))
        except RevisionXlsxError as error:
            issues.append(RevisionIssue(error.code, str(error), path.name, error.sheet, error.row))
        except (OSError, BadZipFile, InvalidFileException, ParseError, ZlibError, KeyError, ValueError,
                TypeError, IndexError, ArithmeticError, RuntimeError):
            issues.append(RevisionIssue("invalid_xlsx", "XLSX je poškozený, nečitelný nebo má nepodporovanou strukturu.",
                                        path.name))

    used = {name.casefold() for name in existing_output_names}
    if _REPORT_NAME.casefold() in used:
        issues.append(RevisionIssue("output_collision", f"Cílový soubor {_REPORT_NAME} již existuje."))
    ranges = _index_root_ranges(oracle) if oracle is not None else None
    for workbook in workbooks:
        key = workbook.output_name.casefold()
        if key in used:
            issues.append(RevisionIssue("output_collision", f"Kolize názvu výstupu {workbook.output_name}.",
                                        workbook.path.name))
        used.add(key)
        if ranges is not None:
            for root in workbook.roots:
                matches = ranges.get(root, ())
                if len(matches) != 1:
                    code = "missing_current_root" if not matches else "duplicate_current_root"
                    reason = "Kořen v novém TSV chybí." if not matches else "Kořen je v novém TSV uveden opakovaně."
                    assert oracle is not None
                    first_row = oracle.rows[matches[0].start].line_number if matches else None
                    issues.append(RevisionIssue(code, reason, workbook.path.name, row=first_row,
                                                assembly=root, item=root, source=oracle_path.name))
    if issues:
        return RevisionInputResult(None, tuple(issues))
    assert oracle is not None
    return RevisionInputResult(RevisionBatchInput(oracle_path, oracle, tuple(workbooks)), ())
