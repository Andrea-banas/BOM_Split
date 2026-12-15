"""Načtení a celodávková validace vstupů BOM Revision."""

import json
import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from itertools import product
from pathlib import Path
from typing import Iterable, Iterator
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zlib import error as ZlibError

from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from .bom_export import _split_headers
from .bom_import import BomImport, BomImportError, _parse_level, _parse_quantity, import_bom
from .bom_selection import _index_root_ranges
from .cost_lookup import UnitCostLookupError, find_unit_cost_column
from .cost_scope import CostScope, CostScopeError
from .diagnostic_limit import DiagnosticLimitReached, DiagnosticList, MAX_REVISION_DIAGNOSTICS
from .excel_formatting import excel_numeric_value
from .export_naming import ExportNameError, ExportProject, oracle_filename_fields, workbook_name
from .item_normalization import normalize_item
from .project_metadata import ProjectMetadata, ProjectMetadataError
from .revision_history import inspect_history
from .revision_xlsx import RevisionInputLimits, RevisionXlsxError, XlsxRow, read_revision_xlsx
from .xlsx_item import XlsxItemError

_BASE_SHEETS = frozenset({
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA", "Assemble + Buy Secheron",
    "Sourcing", "BOMs", "BOMs_Split",
})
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
    cell: str | None = None
    found: object | None = None
    expected: object | None = None
    remedy: str | None = None
    user_reason: str | None = None
    source_rows: tuple[int, ...] = ()
    revisions: tuple[str | None, ...] = ()
    parameter: str | None = None
    old_values: tuple[str | Decimal | None, ...] = ()
    new_values: tuple[str | Decimal | None, ...] = ()
    historical_rows: tuple[int, ...] = ()
    current_rows: tuple[int, ...] = ()


@dataclass(frozen=True)
class FullBomOccurrence:
    source_row: int
    oracle_revision: str | None
    description: str
    type: str


FullBomIndex = dict[str, dict[str, list[FullBomOccurrence]]]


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
    sourcing_available: bool
    unit_cost_numeric: bool = False


@dataclass(frozen=True)
class PreviousWorkbook:
    path: Path
    revision: str
    next_revision: str
    roots: tuple[str, ...]
    output_name: str
    history_sheets: tuple[str, ...]
    occurrences: tuple[HistoricalOccurrence, ...]
    full_bom: FullBomIndex
    revision_column: int
    cost_scope: CostScope | None = None
    project: ProjectMetadata | None = None

    @property
    def next_sheet(self) -> str:
        return f"Revision_{self.next_revision.upper()}"


@dataclass(frozen=True)
class RevisionBatchInput:
    oracle_path: Path
    oracle: BomImport
    workbooks: tuple[PreviousWorkbook, ...]
    current_full_bom: FullBomIndex
    project: ExportProject | None = None


@dataclass(frozen=True)
class RevisionInputResult:
    batch: RevisionBatchInput | None
    issues: tuple[RevisionIssue, ...]
    skipped: tuple[RevisionIssue, ...] = ()

    @property
    def is_valid(self) -> bool:
        return self.batch is not None


class _InvalidInput(ValueError):
    def __init__(self, code: str, reason: str, *, sheet: str | None = None, row: int | None = None,
                 assembly: str | None = None, item: str | None = None, cell: str | None = None,
                 found: object | None = None, expected: object | None = None,
                 remedy: str | None = None, user_reason: str | None = None) -> None:
        super().__init__(reason)
        self.issue = RevisionIssue(
            code, reason, sheet=sheet, row=row, assembly=assembly, item=item, cell=cell,
            found=found, expected=expected, remedy=remedy, user_reason=user_reason,
        )
        self.issues = (self.issue,)


def _raise_issues(issues: list[RevisionIssue]) -> None:
    if issues:
        error = _InvalidInput(issues[0].code, issues[0].reason)
        error.issue, error.issues = issues[0], tuple(issues)
        raise error


def unique_revision_issues(issues: Iterable[RevisionIssue]) -> tuple[RevisionIssue, ...]:
    """Stejnou chybu sdíleného TSV nehlásí znovu pro každý navazující sešit."""
    result, seen = [], set()
    for issue in issues:
        fields = asdict(issue)
        if issue.source and issue.code != "ambiguous_parameter":
            fields["workbook"] = None
        key = json.dumps(fields, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return tuple(result)


class _Diagnostics:
    def __init__(self) -> None:
        self.issues = DiagnosticList[RevisionIssue](lambda: MAX_REVISION_DIAGNOSTICS - len(self.skipped))
        self.skipped = DiagnosticList[RevisionIssue](lambda: MAX_REVISION_DIAGNOSTICS - len(self.issues))

    def skip(self, check: str, reason: str, *, workbook: str | None = None,
             source: str | None = None, sheet: str | None = None) -> None:
        self.skipped.append(RevisionIssue("check_skipped", reason, workbook, sheet, source=source,
                                          parameter=check, user_reason=reason,
                                          remedy="Correct the blocking errors, then validate the batch again."))

    def capture(self, operation, *, workbook: str | None = None, source: str | None = None,
                sheet: str | None = None):
        try:
            return operation()
        except _InvalidInput as error:
            self.issues.extend(replace(issue, workbook=workbook, source=source) for issue in error.issues)
        except (RevisionXlsxError, CostScopeError) as error:
            self.xlsx_error(error, workbook, source)
        except (ParseError, KeyError, ValueError, TypeError, IndexError, ArithmeticError, RuntimeError):
            if sheet is None:
                raise
            self.issues.append(RevisionIssue("invalid_xlsx", "Hodnoty listu nelze bezpečně načíst.", workbook, sheet,
                user_reason="This worksheet contains unreadable data.",
                remedy="Use an intact copy of this worksheet from the original export."))
        return None

    def collect(self, operation, *, workbook: str, sheet: str | None = None):
        errors = DiagnosticList[RevisionIssue](self.issues.limit - len(self.issues))
        try:
            return self.capture(lambda: operation(errors), workbook=workbook, sheet=sheet)
        except DiagnosticLimitReached:
            self.issues.extend(replace(issue, workbook=workbook) for issue in errors)
            raise

    @contextmanager
    def read_xlsx(self, path: Path, limits: RevisionInputLimits):
        errors = DiagnosticList(self.issues.limit - len(self.issues))
        with ExitStack() as stack:
            try:
                reader = stack.enter_context(read_revision_xlsx(path, limits, diagnostics=True, errors=errors))
            except DiagnosticLimitReached:
                for error in errors:
                    self.xlsx_error(error, path.name)
                raise
            yield reader

    def xlsx_error(self, error: RevisionXlsxError | CostScopeError, workbook: str | None,
                   source: str | None = None) -> None:
        self.issues.append(RevisionIssue(error.code, str(error), workbook, error.sheet, error.row, source=source,
            cell=error.cell, found=error.found, expected=error.expected,
            user_reason=error.user_reason, remedy=error.remedy))


@dataclass
class _WorkbookInspection:
    path: Path
    output_name: str | None = None
    roots: tuple[str, ...] = ()
    full_bom: FullBomIndex | None = None
    revision_column: int | None = None
    previous: PreviousWorkbook | None = None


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
    unit_cost_numeric: bool = False


def _named_column(headers: tuple[str, ...], title: str, sheet: str | None, *, optional: bool = False) -> int | None:
    matches = [index for index, name in enumerate(headers) if name.strip().casefold() == title.casefold()]
    if len(matches) == 1:
        return matches[0]
    if not matches and optional:
        return None
    cells = ", ".join(f"{get_column_letter(index + 1)}1" if index < 16384 else f"column {index + 1}" for index in matches)
    raise _InvalidInput(
        "invalid_column", f"Očekává se právě jeden sloupec {title}.", sheet=sheet, row=1, cell=cells or None,
        found=cells or "(missing)", expected=f"Exactly one {title} heading",
        user_reason=f"The {title} heading is {'duplicated' if matches else 'missing'}.",
        remedy=f"Re-export the source with exactly one {title} column.",
    )


def _bom_columns(headers: tuple[str, ...], sheet: str | None) -> _Columns:
    errors = []
    normalized = tuple(name.strip().casefold() for name in headers)
    required = {0: "Level", 1: "Item", 2: "Description", 4: "Type", 14: "Quantity", 17: "Extended Quantity"}
    for column, title in required.items():
        if len(headers) <= column or normalized[column] != title.casefold():
            errors.append(_InvalidInput(
                "invalid_column", f"Chybí sloupec {title} na požadované pozici.", sheet=sheet, row=1,
                cell=f"{get_column_letter(column + 1)}1", found=headers[column] if column < len(headers) else "",
                expected=title, user_reason=f"The {title} heading is missing or in the wrong column.",
                remedy="Use the original export with its columns in their original positions.",
            ).issue)
    indexes = []
    for title, optional in (("Revision", False), ("Item Seq", False), ("Unit Cost", True)):
        try:
            indexes.append(_named_column(headers, title, sheet, optional=optional))
        except _InvalidInput as error:
            errors.extend(error.issues)
            indexes.append(None)
    _raise_issues(errors)
    revision, item_seq, cost = indexes
    assert revision is not None and item_seq is not None
    return _Columns(revision, item_seq, cost)


def _text(value: object) -> str:
    return "" if value is None else str(value)


def _check_split_headers(original: tuple[str, ...], split: tuple[str, ...], errors: list[RevisionIssue]) -> None:
    generated = _split_headers(original)
    profiles = [original, generated]
    # Historický alias platí pouze pro fyzický sloupec AV s prázdným zdrojovým záhlavím.
    if len(original) >= 48 and not original[47].strip() and generated[47] == "Blank_48" and not any(
        name.casefold() == "unnamed_48" for name in (*generated[:47], *generated[48:])
    ):
        profiles += [(*profile[:47], "Unnamed_48", *profile[48:]) for profile in (original, generated)]
    if split in profiles:
        return
    closest = min(profiles, key=lambda profile: sum(a != b for a, b in zip(split, profile, strict=True)))
    for column, (actual, expected) in enumerate(zip(split, closest, strict=True)):
        if actual != expected:
            alternatives = tuple(dict.fromkeys(profile[column] for profile in profiles
                                if profile[:column] == closest[:column] and profile[column + 1:] == closest[column + 1:]))
            errors.append(_InvalidInput(
                "invalid_header", "Záhlaví BOMs_Split neodpovídá původním sloupcům BOMs.", sheet="BOMs_Split", row=1,
                cell=f"{get_column_letter(column + 1)}1", found=actual,
                expected=" or ".join(value or "(blank)" for value in alternatives),
                user_reason="The heading in BOMs_Split does not match the corresponding column in BOMs.",
                remedy="Upload the original BOM Split workbook. Keep the two sheets and their column order intact.",
            ).issue)
    _raise_issues(errors)


def _number(value: object, title: str, sheet: str, row: int, item: str, *, column: int, optional: bool = False) -> Decimal | None:
    text = _text(value)
    if optional and not text.strip():
        return None
    try:
        return _parse_quantity(text, title, row)
    except BomImportError:
        raise _InvalidInput("invalid_value", f"Neplatná nebo chybějící hodnota {title}.", sheet=sheet, row=row,
                            item=item, cell=f"{get_column_letter(column)}{row}", found=text,
                            expected="A finite decimal number", user_reason=f"{title} is missing or invalid.",
                            remedy=f"Use a workbook with a valid {title} value in this cell.") from None


def _header(rows: Iterator[XlsxRow], sheet: str, errors: list[RevisionIssue]) -> tuple[str, ...]:
    first = next(rows, None)
    if first is None or not any(first.values):
        raise _InvalidInput("invalid_header", "List nemá platné textové záhlaví.", sheet=sheet, row=1,
                            found="", expected="A text header row", remedy="Use the original exported sheet with its header.")
    for column, value in enumerate(first.values):
        if column in first.formula_columns or (value is not None and not isinstance(value, str)):
            errors.append(_InvalidInput("invalid_header", "List nemá platné textové záhlaví.", sheet=sheet, row=1,
                                cell=f"{get_column_letter(column + 1)}1", found=value, expected="A text heading",
                                remedy="Use the original exported heading instead of a formula or a number.").issue)
    _raise_issues(errors)
    return tuple(map(_text, first.values))


def _item_issue(error: XlsxItemError) -> RevisionIssue:
    return RevisionIssue(error.code, str(error), sheet=error.sheet, row=error.row, cell=error.cell,
                         found=error.found, expected=error.expected,
                         user_reason=error.user_reason, remedy=error.remedy)


def _historical_rows(rows: Iterator[XlsxRow], width: int, sheet: str,
                     unit_cost_column: int | None = None,
                     usable: frozenset[int] = frozenset({0, 1, 14, 17}), *,
                     errors: list[RevisionIssue] | None = None) -> tuple[_HistoryRow, ...]:
    if errors is None:
        errors = []
    result = []
    for row in rows:
        if all(value in ("", None) for value in row.values):
            continue
        key = normalize_item(row.item_text) if 1 in usable and 1 not in row.formula_columns else ""
        start = len(errors)
        for column in sorted(row.formula_columns):
            errors.append(_InvalidInput("formula_in_data", "Revizní vstupní data musí obsahovat konstanty.",
                                sheet=sheet, row=row.number, item=key or None,
                                cell=f"{get_column_letter(column + 1)}{row.number}", found=row.values[column],
                                expected="A fixed value", remedy="Use the original exported values in the BOM data sheets.").issue)
        values = row.values + (None,) * (width - len(row.values))
        level = None
        raw_level = values[0]
        try:
            level_text = _text(raw_level)
            if isinstance(raw_level, Decimal) and 0 <= raw_level < 1_048_576 and raw_level == raw_level.to_integral_value():
                level_text = str(int(raw_level))
            if 0 in usable and 0 not in row.formula_columns:
                level = _parse_level(level_text, row.number)
        except BomImportError:
            errors.append(_InvalidInput("invalid_level", "Historická hodnota Level není nezáporné celé číslo.",
                                sheet=sheet, row=row.number, item=key or None, cell=f"A{row.number}", found=raw_level,
                                expected="A non-negative integer", remedy="Use the original Oracle Level from the exported BOM.").issue)
        if 1 in usable and 1 not in row.formula_columns:
            if row.item_error is not None:
                errors.append(_item_issue(row.item_error))
            elif not key.strip() or not isinstance(values[1], (str, Decimal)):
                errors.append(_InvalidInput("invalid_item", "Chybí platný Item.", sheet=sheet, row=row.number, cell=f"B{row.number}",
                                    found=row.item_text, expected="A valid Item", remedy="Restore the original Item from the prior export.").issue)
        numbers = {}
        fields = [(14, "Quantity", False), (17, "Extended Quantity", False)]
        if unit_cost_column is not None:
            fields.append((unit_cost_column, "Unit Cost", True))
        for column, title, optional in fields:
            if column in row.formula_columns or (not optional and column not in usable):
                continue
            try:
                numbers[column] = _number(values[column], title, sheet, row.number, key,
                                           column=column + 1, optional=optional)
            except _InvalidInput as error:
                errors.extend(error.issues)
        if len(errors) != start or level is None or not key or 14 not in numbers or 17 not in numbers:
            continue
        quantity, extended = numbers[14], numbers[17]
        assert level is not None
        assert quantity is not None and extended is not None
        signature: list[object] = list(map(_text, values))
        signature[0], signature[1], signature[14], signature[17] = level, key, quantity, extended
        result.append(_HistoryRow(XlsxRow(row.number, values, row.item_text, row.formula_columns),
                                  level, key, quantity, extended, tuple(signature)))
    _raise_issues(errors)
    return tuple(result)


def _root_membership(
    rows: tuple[_HistoryRow, ...], errors: list[RevisionIssue] | None = None,
) -> tuple[tuple[str, ...], dict[int, tuple[str, ...]]]:
    if errors is None:
        errors = []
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
                errors.append(_InvalidInput("duplicate_historical_root", "Kořen je v původním sešitu uveden opakovaně.",
                                    sheet="BOMs", row=row.row.number, assembly=row.item_key, item=row.item_key,
                                    cell=f"B{row.row.number}", remedy="Restore the original unique root assemblies.").issue)
            roots[row.item_key] = row.row.number
        elif not parents:
            errors.append(_InvalidInput("missing_historical_root", "Historický řádek nemá předcházející kořen Level 1.",
                                sheet="BOMs", row=row.row.number, item=row.item_key, cell=f"A{row.row.number}",
                                remedy="Restore the original root and Level order.").issue)
        membership[row.row.number] = tuple(parent.item_key for parent in parents)
        parents.append(row)
    if not roots and not errors:
        raise _InvalidInput("missing_historical_root", "V původním sešitu chybí kořen Level 1.", sheet="BOMs")
    _raise_issues(errors)
    return tuple(roots), membership


def _match_rows(
    original: tuple[_HistoryRow, ...], retained: tuple[_HistoryRow, ...], parents: dict[int, tuple[str, ...]],
    unit_cost_column: int | None = None, *, errors: list[RevisionIssue] | None = None,
) -> tuple[int, ...]:
    positions: dict[tuple[object, ...], list[int]] = defaultdict(list)
    if errors is None:
        errors = []

    def identity(row: _HistoryRow) -> tuple[object, ...]:
        # Cena není identita výskytu. Její vynechání nesmí obejít kontrolu jednoznačnosti.
        return tuple(value for column, value in enumerate(row.signature)
                     if column not in (14, 17, unit_cost_column))

    def quantity_forms(value: Decimal) -> set[tuple[Decimal, bool]]:
        projected = excel_numeric_value(value)
        # Přesný zápis binary64 používaný Excelem, nikoli interval/tolerance.
        binary = float(projected)
        wires = {Decimal(format(binary, precision)) for precision in (".16g", ".17g")}
        return {(value, False), (projected, False)} | {(wire, True) for wire in wires if float(wire) == binary}

    for index, row in enumerate(original):
        try:
            forms = product(quantity_forms(row.quantity), quantity_forms(row.extended_quantity))
        except ArithmeticError:
            errors.append(_InvalidInput("invalid_value", "Historické množství je mimo rozsah XLSX.",
                                sheet="BOMs", row=row.row.number, item=row.item_key).issue)
            continue
        base = identity(row)
        for (quantity, numeric_o), (extended, numeric_r) in forms:
            positions[(base, quantity, extended, numeric_o, numeric_r)].append(index)
    _raise_issues(errors)

    candidate_cache: dict[tuple[object, ...], tuple[list[int], ...]] = {}

    def candidates(row: _HistoryRow) -> tuple[list[int], ...]:
        base = identity(row)
        # Textová přesná čísla se nikdy nepovažují za výsledek uložení numerické buňky.
        numeric_o = isinstance(row.row.values[14], Decimal)
        numeric_r = isinstance(row.row.values[17], Decimal)
        key = base, row.quantity, row.extended_quantity, numeric_o, numeric_r
        if key not in candidate_cache:
            # Sdílíme už seřazené indexové seznamy. Neslučujeme je do nové kopie
            # pro každý výskyt; při opakovaných řádcích by to spotřebovalo O(n²).
            candidate_cache[key] = tuple(
                choices for o, r in product((False, True) if numeric_o else (False,),
                                            (False, True) if numeric_r else (False,))
                if (choices := positions.get((base, row.quantity, row.extended_quantity, o, r)))
            )
        return candidate_cache[key]

    matches = tuple(candidates(row) for row in retained)
    for row, groups in zip(retained, matches, strict=True):
        if not groups:
            errors.append(_InvalidInput("unmatched_occurrence", "Ponechaný řádek nemá protějšek v BOMs.",
                sheet="BOMs_Split", row=row.row.number, item=row.item_key, cell=f"B{row.row.number}",
                remedy="Restore this original occurrence and its quantities from the prior export.").issue)
    _raise_issues(errors)
    # Nejlevější a nejpravější úplná podposloupnost ohraničí všechna přípustná přiřazení.
    earliest = []
    cursor = -1
    for row, groups in zip(retained, matches, strict=True):
        following = len(original)
        for choices in groups:
            location = bisect_right(choices, cursor)
            if location < len(choices):
                following = min(following, choices[location])
        if following == len(original):
            raise _InvalidInput("unmatched_occurrence", "Ponechaný řádek nelze v původním pořadí přiřadit k BOMs.",
                                sheet="BOMs_Split", row=row.row.number, item=row.item_key)
        cursor = following
        earliest.append(cursor)
    cursor = len(original)
    latest = []
    for groups in reversed(matches):
        preceding = -1
        for choices in groups:
            location = bisect_left(choices, cursor) - 1
            if location >= 0:
                preceding = max(preceding, choices[location])
        cursor = preceding
        latest.append(cursor)
    for row, left, right in zip(retained, earliest, reversed(latest), strict=True):
        if left != right:
            left_row, right_row = original[left], original[right]
            left_root = _assembly(left_row, parents)
            right_root = _assembly(right_row, parents)
            errors.append(_InvalidInput("ambiguous_occurrence",
                                f"Ponechaný výskyt má více přiřazení k BOMs (např. řádky {left_row.row.number} "
                                f"a {right_row.row.number}).", sheet="BOMs_Split", row=row.row.number,
                                assembly=left_root if left_root == right_root else None, item=row.item_key,
                                found=f"BOMs rows {left_row.row.number} and {right_row.row.number}",
                                expected="One matching occurrence in BOMs").issue)
    _raise_issues(errors)
    return tuple(earliest)


def _assembly(row: _HistoryRow, parents: dict[int, tuple[str, ...]]) -> str | None:
    ancestors = parents.get(row.row.number)
    if ancestors is None:
        return None
    return ancestors[0] if ancestors else row.item_key


def _read_sourcing(rows: Iterator[XlsxRow], errors: list[RevisionIssue]) -> dict[tuple[str, str, str], _Sourcing]:
    sheet = "Sourcing"
    raw_headers = _header(rows, sheet, errors)
    headers = tuple(value.strip().casefold() for value in raw_headers)
    fixed = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")
    columns = fixed if len(headers) == 6 else (*fixed, "Unit Cost", "Total Cost")
    for index in range(max(len(headers), len(columns))):
        expected = columns[index] if index < len(columns) else ""
        actual = raw_headers[index] if index < len(headers) else ""
        if actual.strip().casefold() != expected.casefold() or index >= len(columns):
            errors.append(_InvalidInput(
                "invalid_header", "List Sourcing musí mít podporované záhlaví A–F nebo A–H.",
                sheet=sheet, row=1, cell=f"{get_column_letter(index + 1)}1", found=actual, expected=expected or "(no extra column)",
                user_reason="The Sourcing column does not match the previous export format.",
                remedy="Use the original Sourcing sheet with columns A–F, or A–H including both cost columns.",
            ).issue)
    item_column_valid = bool(headers) and headers[0] == "item"
    key_columns_valid = headers[:3] == ("item", "description", "type")
    cost_column_valid = len(headers) > 6 and headers[6] == "unit cost"
    by_item, seen = {}, set()
    for row in rows:
        if all(value in (None, "") for value in row.values):
            continue
        item = normalize_item(row.item_text) if item_column_valid and 0 not in row.formula_columns else ""
        start = len(errors)
        if item_column_valid and 0 not in row.formula_columns:
            if row.item_error is not None:
                errors.append(_item_issue(row.item_error))
            elif not item.strip() or not isinstance(row.values[0], (str, Decimal)):
                errors.append(_InvalidInput("invalid_value", "Historický sourcing vyžaduje Item.",
                                    sheet=sheet, row=row.number, item=item or None, cell=f"A{row.number}",
                                    expected="A valid Item", remedy="Restore the original Item in this sourcing row.").issue)
        for column in sorted(row.formula_columns - {7}):
            errors.append(_InvalidInput("invalid_value", "Historický sourcing vyžaduje konstanty ve sloupcích A–G.",
                                sheet=sheet, row=row.number, item=item or None,
                                cell=f"{get_column_letter(column + 1)}{row.number}",
                                expected="A fixed value", remedy="Replace the formula with the intended value.").issue)
        values = row.values + (None,) * (8 - len(row.values))
        key = item, _text(values[1]), _text(values[2])
        key_valid = (key_columns_valid and bool(item.strip()) and isinstance(values[0], (str, Decimal))
                     and not row.formula_columns & {0, 1, 2})
        if key_valid and key in seen:
            errors.append(_InvalidInput("ambiguous_sourcing", "Historický list Sourcing opakuje kombinaci Item, Description a Type.",
                                sheet=sheet, row=row.number, item=item, cell=f"A{row.number}",
                                remedy="Keep one sourcing row for each Item, Description and Type combination.").issue)
        if key_valid:
            seen.add(key)
        cost = None
        if cost_column_valid and 6 not in row.formula_columns:
            try:
                cost = _number(values[6], "Unit Cost", sheet, row.number, item, column=7, optional=True)
            except _InvalidInput as error:
                errors.extend(error.issues)
        if len(errors) != start:
            continue
        by_item[key] = _Sourcing(_text(values[5]) or None, _text(values[4]) or None, cost,
                                cost_column_valid and isinstance(values[6], Decimal))
    _raise_issues(errors)
    return by_item


def _inspect_previous(path: Path, limits: RevisionInputLimits, diagnostics: _Diagnostics) -> _WorkbookInspection:
    inspection = _WorkbookInspection(path)
    start = len(diagnostics.issues)
    capture = lambda operation: diagnostics.capture(operation, workbook=path.name)
    revision = next_revision = output_name = None
    name = None
    try:
        name = workbook_name(path.name)
    except ExportNameError as error:
        diagnostics.issues.append(RevisionIssue("invalid_filename",
            str(error), path.name, found=path.name,
            expected="A BOM Split workbook ending in _rev.C00.xlsx or an equivalent revision"))
    else:
        revision = name.revision
        try:
            next_revision, output_name = name.next()
        except ExportNameError as error:
            diagnostics.issues.append(RevisionIssue("revision_limit", str(error), path.name, found=revision))
        inspection.output_name = output_name
    with diagnostics.read_xlsx(path, limits) as reader:
        for error in reader.errors:
            diagnostics.xlsx_error(error, path.name)
        project = reader.project
        if (name is not None and name.requires_project and project is None
                and not any(error.code == "project_metadata" for error in reader.errors)):
            diagnostics.xlsx_error(ProjectMetadataError(), path.name)
        for name in sorted(_BASE_SHEETS.difference(reader.sheetnames)):
            diagnostics.issues.append(RevisionIssue("missing_sheet", f"Chybí povinný list {name}.", path.name, name))
        history = tuple(name for name in reader.sheetnames if _REVISION_SHEET.fullmatch(name))
        if next_revision and any(name.casefold() == f"Revision_{next_revision}".casefold() for name in reader.sheetnames):
            diagnostics.issues.append(RevisionIssue("sheet_collision", "List pro novou revizi již existuje.",
                                                   path.name, f"Revision_{next_revision}"))
        headers, streams, columns_by_sheet, data = {}, {}, {}, {}
        for name in ("BOMs", "BOMs_Split", "Sourcing"):
            if name not in reader.sheetnames or name in reader.unavailable_sheets:
                diagnostics.skip("Worksheet values", "The sheet is missing or its grid cannot be safely read.",
                                 workbook=path.name, sheet=name)
                continue
            streams[name] = reader.rows(name, 0 if name == "Sourcing" else 1)
            if name == "Sourcing":
                data[name] = diagnostics.collect(lambda errors: _read_sourcing(streams[name], errors), workbook=path.name, sheet=name)
                if data[name] is None:
                    diagnostics.skip("Historical sourcing lookup", "The Sourcing sheet has invalid headings or values.",
                                     workbook=path.name, sheet=name)
            else:
                headers[name] = diagnostics.collect(lambda errors: _header(streams[name], name, errors), workbook=path.name, sheet=name)
        width = max((len(header) for header in headers.values() if header is not None), default=0)
        for name, header in headers.items():
            if header is not None:
                headers[name] = header + ("",) * (width - len(header))
        header_match = False
        if headers.get("BOMs") is not None and headers.get("BOMs_Split") is not None:
            before = len(diagnostics.issues)
            diagnostics.collect(lambda errors: _check_split_headers(headers["BOMs"], headers["BOMs_Split"], errors),
                                workbook=path.name)
            header_match = len(diagnostics.issues) == before
            split_mismatches = {issue.cell for issue in diagnostics.issues[before:]}
        else:
            split_mismatches = set()
        for name, header in headers.items():
            if header is None:
                continue
            try:
                columns_by_sheet[name] = _bom_columns(header, name)
            except _InvalidInput as error:
                # Pokud původní záhlaví dává jednoznačnou opravu, nehlásíme tutéž odchylku druhým pravidlem.
                replaced_names = {title.strip().casefold() for index, title in enumerate(headers.get("BOMs") or (), 1)
                                  if f"{get_column_letter(index)}1" in split_mismatches}
                diagnostics.issues.extend(replace(issue, workbook=path.name) for issue in error.issues
                    if name != "BOMs_Split" or (issue.cell not in split_mismatches
                        and not (issue.found == "(missing)" and any(
                            issue.expected == f"Exactly one {title} heading" for title in ("Revision", "Item Seq", "Unit Cost")
                            if title.casefold() in replaced_names))))
        for name in ("BOMs", "BOMs_Split"):
            if headers.get(name) is None:
                diagnostics.skip("BOM row values", "Required headings are unavailable or invalid.", workbook=path.name, sheet=name)
                continue
            columns = columns_by_sheet.get(name)
            cost = None
            if name == "BOMs_Split":
                cost_columns = [index for index, title in enumerate(headers[name]) if title.strip().casefold() == "unit cost"]
                if len(cost_columns) == 1:
                    cost = cost_columns[0]
            # Číselná pole se kontrolují i při nezávislé chybě názvu Revision nebo Item Seq.
            expected = {0: "Level", 1: "Item", 14: "Quantity", 17: "Extended Quantity"}
            usable = frozenset(index for index, title in expected.items() if index < len(headers[name])
                               and headers[name][index].strip().casefold() == title.casefold())
            data[name] = diagnostics.collect(lambda errors: _historical_rows(streams[name], width, name, cost, usable, errors=errors),
                                             workbook=path.name, sheet=name)
            if columns is None:
                data[name] = None
        original, retained, sourcing = (data.get(name) for name in ("BOMs", "BOMs_Split", "Sourcing"))
        membership = diagnostics.collect(lambda errors: _root_membership(original, errors), workbook=path.name) if original is not None else None
        cost_scope = reader.cost_scope
        indexes = None
        if membership is not None:
            roots, parents = membership
            columns = columns_by_sheet["BOMs"]
            inspection.roots, inspection.revision_column = roots, columns.revision
            full_bom = inspection.full_bom = {root: {} for root in roots}
            for row in original:
                assembly = _assembly(row, parents)
                if assembly is not None:
                    values = row.row.values
                    full_bom[assembly].setdefault(row.item_key, []).append(FullBomOccurrence(
                        row.row.number, _text(values[columns.revision]) or None, _text(values[2]), _text(values[4]),
                    ))
            if cost_scope is not None:
                capture(lambda: cost_scope.validate_roots(roots))
            if project is not None and name is not None:
                capture(lambda: project.validate(path.name, roots, scoped=cost_scope is not None))
            if header_match and retained is not None:
                indexes = diagnostics.collect(lambda errors: _match_rows(original, retained, parents, columns.unit_cost, errors=errors),
                                              workbook=path.name)
        else:
            diagnostics.skip("Historical hierarchy and CostScope roots", "BOMs values or root hierarchy are invalid.",
                             workbook=path.name, sheet="BOMs")
        if indexes is None:
            diagnostics.skip("Comparison of retained occurrences", "Complete BOM rows, compatible headers and unique matching are required.",
                             workbook=path.name, sheet="BOMs_Split")
        else:
            for kept, index in zip(retained, indexes, strict=True):
                if _assembly(original[index], parents) is None:
                    diagnostics.issues.append(RevisionIssue("unmatched_occurrence",
                        "Ponechaný historický řádek leží mimo kořenovou sestavu.", path.name, "BOMs_Split",
                        kept.row.number, item=kept.item_key, cell=f"B{kept.row.number}"))
    if history:
        history_errors = DiagnosticList(diagnostics.issues.limit - len(diagnostics.issues))
        try:
            capture(lambda: inspect_history(path, history, limits, errors=history_errors))
        finally:
            for error in history_errors:
                diagnostics.xlsx_error(error, path.name)
    if len(diagnostics.issues) != start:
        diagnostics.skip("Workbook export", "Correct the workbook errors before generating a revision.", workbook=path.name)
        return inspection
    assert membership is not None and indexes is not None and sourcing is not None
    assert revision is not None and next_revision is not None and output_name is not None
    occurrences = []
    for kept, index in zip(retained, indexes, strict=True):
        old = original[index]
        assembly = _assembly(old, parents)
        assert assembly is not None
        values = old.row.values
        description, item_type = _text(values[2]), _text(values[4])
        oracle_revision = _text(values[columns.revision]) or None
        historical_metadata = sourcing.get((old.item_key, description, item_type))
        metadata = historical_metadata or _Sourcing(None, None, None)
        unit_cost = metadata.unit_cost
        unit_cost_numeric = metadata.unit_cost_numeric
        if columns.unit_cost is not None:
            split_cost = _number(kept.row.values[columns.unit_cost], "Unit Cost", "BOMs_Split", kept.row.number,
                                 old.item_key, column=columns.unit_cost + 1, optional=True)
            if unit_cost is None:
                unit_cost = split_cost
                unit_cost_numeric = isinstance(kept.row.values[columns.unit_cost], Decimal)
        occurrences.append(HistoricalOccurrence(
            assembly, old.row.item_text, old.item_key, description, oracle_revision, item_type,
            _text(values[columns.item_seq]) or None, old.quantity, old.extended_quantity,
            metadata.sourcing, metadata.material_type,
            unit_cost, old.row.number, kept.row.number, parents[old.row.number], historical_metadata is not None,
            unit_cost_numeric,
        ))
    inspection.previous = PreviousWorkbook(path, revision, next_revision, roots, output_name, history, tuple(occurrences),
                            full_bom, columns.revision, cost_scope, project)
    return inspection


def _read_oracle(path: Path, limits: RevisionInputLimits, diagnostics: _Diagnostics) -> BomImport | None:
    if path.suffix.casefold() != ".tsv" or _UNSAFE_NAME.search(path.name):
        raise _InvalidInput("invalid_tsv_name", "Očekává se soubor Oracle s bezpečným názvem a příponou TSV.")
    if path.stat().st_size > limits.tsv_bytes:
        raise _InvalidInput("tsv_limit", "Oracle TSV překračuje povolenou velikost souboru.")
    start = len(diagnostics.issues)
    errors = DiagnosticList(diagnostics.issues.limit - len(diagnostics.issues))
    try:
        bom = import_bom(path, errors=errors)
    finally:
        diagnostics.issues.extend(_tsv_issue(error, path.name) for error in errors)
    if len(bom.headers) < 18:
        diagnostics.skip("TSV columns and values", "The header does not define the required A–R structure.", source=path.name)
        return None
    diagnostic_start = len(diagnostics.issues)
    diagnostics.capture(lambda: _bom_columns(bom.headers, None), source=path.name)
    try:
        find_unit_cost_column(bom.headers)
    except UnitCostLookupError:
        cells = ", ".join((f"{get_column_letter(index + 1)}1" if index < 16384 else f"column {index + 1}")
                          for index, name in enumerate(bom.headers) if name.strip() == "Unit Cost")
        error = _InvalidInput(
            "invalid_tsv", "Oracle TSV nemá jednoznačný sloupec Unit Cost.", row=1, cell=cells or None,
            found=cells or "(missing)", expected="Exactly one Unit Cost heading outside B1",
            user_reason="The Unit Cost heading is missing, duplicated or occupies the Item column.",
            remedy="Include Unit Cost exactly once in the Oracle export.",
        )
        if not any(issue.expected == "Exactly one Unit Cost heading" for issue in diagnostics.issues[diagnostic_start:]):
            diagnostics.issues.append(replace(error.issue, source=path.name))
    if not bom.rows and not errors:
        raise _InvalidInput("empty_tsv", "Oracle TSV neobsahuje datové řádky.")
    if len(diagnostics.issues) != start:
        diagnostics.skip("Current TSV hierarchy", "The TSV has invalid rows or headings; no partial hierarchy is used.", source=path.name)
        return None
    return bom


def _tsv_issue(error: BomImportError, name: str) -> RevisionIssue:
    return RevisionIssue("invalid_tsv", str(error), row=error.line_number, source=name, cell=error.cell,
        found=error.found, expected=error.expected, assembly=error.assembly, item=error.item,
        user_reason=error.reason, remedy="Check the indicated row in Oracle and export the TSV again.")


def _revision_conflicts(
    assembly: str, items: dict[str, list[FullBomOccurrence]], column: int, *,
    workbook: str, source: str | None = None, sheet: str | None = None,
) -> Iterator[RevisionIssue]:
    for key, occurrences in items.items():
        by_revision: dict[str | None, list[int]] = {}
        for occurrence in occurrences:
            by_revision.setdefault(occurrence.oracle_revision, []).append(occurrence.source_row)
        if len(by_revision) > 1:
            row = next(entry.source_row for entry in occurrences
                       if entry.oracle_revision != occurrences[0].oracle_revision)
            cell = f"{get_column_letter(column + 1)}{row}" if column < 16384 else None
            found = "; ".join(
                f"{revision if revision is not None else '(blank)'}: rows {', '.join(map(str, rows[:8]))}"
                + (" …" if len(rows) > 8 else "")
                for revision, rows in list(by_revision.items())[:8]
            )
            yield RevisionIssue(
                "ambiguous_revision", f"Assembly {assembly}, Item {key}: různé Oracle Revision ({found}).",
                workbook, sheet, row, assembly, key, source, cell,
                found=found, expected="One Oracle Revision per Item in this assembly",
                remedy="Correct the Oracle Revision for all occurrences listed, then export this source again.",
                source_rows=tuple(occurrence.source_row for occurrence in occurrences),
                revisions=tuple(occurrence.oracle_revision for occurrence in occurrences),
            )


def validate_revision_inputs(
    oracle_tsv: str | Path | None, previous_workbooks: Iterable[str | Path], *,
    limits: RevisionInputLimits | None = None, existing_output_names: Iterable[str] = (),
    initial_issues: Iterable[RevisionIssue] = (), project_override: ExportProject | None = None,
) -> RevisionInputResult:
    """Vrátí kompletní vstupní snímek nebo diagnostiku neplatné dávky. Na disk nic nezapisuje."""
    diagnostics = _Diagnostics()
    try:
        return _validate_revision_inputs(
            oracle_tsv, previous_workbooks, limits or RevisionInputLimits(),
            existing_output_names, initial_issues, project_override, diagnostics,
        )
    except DiagnosticLimitReached:
        issues = limited_revision_issues(diagnostics.issues)
        return RevisionInputResult(None, issues, tuple(diagnostics.skipped[:MAX_REVISION_DIAGNOSTICS - len(issues)]))


def limited_revision_issues(issues: list[RevisionIssue]) -> tuple[RevisionIssue, ...]:
    return (*unique_revision_issues(issues[:MAX_REVISION_DIAGNOSTICS - 1]), RevisionIssue(
        "diagnostic_limit", "Diagnostika byla zastavena po dosažení limitu.",
        user_reason="Diagnostics are incomplete. Validation stopped at the limit of 1,000 records.",
        remedy="Correct the reported errors and validate the batch again. No output was published.",
    ))


def _validate_revision_inputs(
    oracle_tsv: str | Path | None, previous_workbooks: Iterable[str | Path], limits: RevisionInputLimits,
    existing_output_names: Iterable[str], initial_issues: Iterable[RevisionIssue],
    project_override: ExportProject | None, diagnostics: _Diagnostics,
) -> RevisionInputResult:
    oracle_path = Path(oracle_tsv) if oracle_tsv is not None else None
    inputs = tuple(map(Path, previous_workbooks))
    issues = diagnostics.issues
    issues.extend(initial_issues)
    for issue in issues:
        if issue.code in {"input_read", "input_changed", "tsv_limit", "xlsx_limit"}:
            diagnostics.skip("File contents", "The input is unavailable or exceeds a safety limit.",
                             workbook=issue.workbook, source=issue.source)
    workbooks: list[_WorkbookInspection] = []
    oracle: BomImport | None = None
    if not inputs and not any(issue.workbook for issue in issues):
        issues.append(RevisionIssue("missing_workbooks", "Vyberte alespoň jeden předchozí BOM_Sourcing_Split."))
    if oracle_path is None and not any(issue.source for issue in issues):
        issues.append(RevisionIssue("invalid_tsv", "Chybí aktuální Oracle TSV."))
    try:
        oracle = _read_oracle(oracle_path, limits, diagnostics) if oracle_path is not None else None
    except _InvalidInput as error:
        issues.extend(replace(issue, source=oracle_path.name) for issue in error.issues)
    except BomImportError as error:
        issues.append(_tsv_issue(error, oracle_path.name))
    except OSError:
        issues.append(RevisionIssue("invalid_tsv", "Oracle TSV nelze načíst nebo nemá jednoznačný sloupec Unit Cost.",
                                    source=oracle_path.name))

    for path in inputs:
        try:
            workbooks.append(_inspect_previous(path, limits, diagnostics))
        except _InvalidInput as error:
            issues.extend(replace(issue, workbook=path.name) for issue in error.issues)
            diagnostics.skip("Workbook validation", "Required workbook data could not be validated.", workbook=path.name)
        except (RevisionXlsxError, CostScopeError) as error:
            diagnostics.xlsx_error(error, path.name)
            diagnostics.skip("Workbook contents", "The archive or workbook structure cannot be safely read.", workbook=path.name)
        except (OSError, BadZipFile, InvalidFileException, ParseError, ZlibError, KeyError, ValueError,
                TypeError, IndexError, ArithmeticError, RuntimeError):
            issues.append(RevisionIssue("invalid_xlsx", "XLSX je poškozený, nečitelný nebo má nepodporovanou strukturu.",
                                        path.name))
            diagnostics.skip("Workbook contents", "The workbook cannot be safely read.", workbook=path.name)

    used = {name.casefold() for name in existing_output_names}
    if _REPORT_NAME.casefold() in used:
        issues.append(RevisionIssue("output_collision", f"Cílový soubor {_REPORT_NAME} již existuje."))
    ranges = _index_root_ranges(oracle) if oracle is not None else None
    project = project_override
    if oracle is not None and project is None:
        project_id, revision = oracle_filename_fields(oracle_path.name)
        if project_id and revision:
            project = ExportProject(project_id, revision)
    current_full_bom: FullBomIndex = {}
    current_column = _bom_columns(oracle.headers, None).revision if oracle is not None else 0
    checked_current_roots = set()
    for workbook in workbooks:
        previous = workbook.previous
        if previous is not None and previous.project is not None and oracle is not None:
            if project is None or project.project_id.casefold() != previous.project.project_id.casefold():
                issues.append(RevisionIssue(
                    "oracle_project", "The Oracle filename does not identify the workbook project and revision.",
                    workbook.path.name, source=oracle_path.name, found=oracle_path.name,
                    expected=f"{previous.project.project_id}_C00_fullBOM.tsv (with the actual Oracle revision)",
                    remedy="Enter the matching Project ID and actual Oracle revision, or upload a TSV with both values in its filename.",
                ))
        key = workbook.output_name.casefold() if workbook.output_name else None
        if key is not None and key in used:
            issues.append(RevisionIssue("output_collision", f"Kolize názvu výstupu {workbook.output_name}.",
                                        workbook.path.name, found=workbook.output_name, expected="A unique output filename"))
        if key is not None:
            used.add(key)
        for root, items in (workbook.full_bom or {}).items():
            issues.extend(_revision_conflicts(root, items, workbook.revision_column,
                                             workbook=workbook.path.name, sheet="BOMs"))
        if ranges is None or workbook.full_bom is None:
            diagnostics.skip("Current root and revision comparison", "Valid Oracle rows and historical root assemblies are required.", workbook=workbook.path.name)
        else:
            for root in workbook.roots:
                if root in checked_current_roots:
                    continue
                checked_current_roots.add(root)
                matches = ranges.get(root, ())
                if len(matches) != 1:
                    code = "missing_current_root" if not matches else "duplicate_current_root"
                    reason = "Kořen v novém TSV chybí." if not matches else "Kořen je v novém TSV uveden opakovaně."
                    assert oracle is not None
                    first_row = oracle.rows[matches[0].start].line_number if matches else None
                    issues.append(RevisionIssue(code, reason, workbook.path.name, row=first_row,
                                                assembly=root, item=root, source=oracle_path.name,
                                                cell=f"B{first_row}" if first_row is not None else None,
                                                found=len(matches), expected="Exactly one Level 1 occurrence",
                                                remedy="Export this root exactly once in the current Oracle TSV."))
                    diagnostics.skip("Current revision values", f"The root {root} does not have a unique occurrence in the TSV.",
                                     workbook=workbook.path.name)
                    continue
                assert oracle is not None
                if root not in current_full_bom:
                    items = current_full_bom[root] = {}
                    for index in matches[0]:
                        row = oracle.rows[index]
                        items.setdefault(normalize_item(row.item), []).append(FullBomOccurrence(
                            row.line_number, row.values[current_column] or None, row.values[2], row.values[4],
                        ))
                issues.extend(_revision_conflicts(root, current_full_bom[root], current_column,
                                                 workbook=workbook.path.name, source=oracle_path.name))
    if issues:
        diagnostics.skip("Revision comparison and export", "The input batch has blocking errors. No final files will be published.")
        return RevisionInputResult(None, unique_revision_issues(issues), unique_revision_issues(diagnostics.skipped))
    assert oracle is not None
    assert all(book.previous is not None for book in workbooks)
    return RevisionInputResult(RevisionBatchInput(
        oracle_path, oracle, tuple(book.previous for book in workbooks), current_full_bom, project,
    ), ())
