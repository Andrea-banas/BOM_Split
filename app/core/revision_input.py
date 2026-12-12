"""Načtení a celodávková validace vstupů BOM Revision."""

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass, replace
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

    @property
    def next_sheet(self) -> str:
        return f"Revision_{self.next_revision.upper()}"


@dataclass(frozen=True)
class RevisionBatchInput:
    oracle_path: Path
    oracle: BomImport
    workbooks: tuple[PreviousWorkbook, ...]
    current_full_bom: FullBomIndex


@dataclass(frozen=True)
class RevisionInputResult:
    batch: RevisionBatchInput | None
    issues: tuple[RevisionIssue, ...]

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
    normalized = tuple(name.strip().casefold() for name in headers)
    required = {0: "Level", 1: "Item", 2: "Description", 4: "Type", 14: "Quantity", 17: "Extended Quantity"}
    for column, title in required.items():
        if len(headers) <= column or normalized[column] != title.casefold():
            raise _InvalidInput(
                "invalid_column", f"Chybí sloupec {title} na požadované pozici.", sheet=sheet, row=1,
                cell=f"{get_column_letter(column + 1)}1", found=headers[column] if column < len(headers) else "",
                expected=title, user_reason=f"The {title} heading is missing or in the wrong column.",
                remedy="Use the original export with its columns in their original positions.",
            )
    revision = _named_column(headers, "Revision", sheet)
    item_seq = _named_column(headers, "Item Seq", sheet)
    assert revision is not None and item_seq is not None
    return _Columns(revision, item_seq, _named_column(headers, "Unit Cost", sheet, optional=True))


def _text(value: object) -> str:
    return "" if value is None else str(value)


def _check_split_headers(original: tuple[str, ...], split: tuple[str, ...]) -> None:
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
    column = next(index for index, (actual, expected) in enumerate(zip(split, closest, strict=True))
                  if actual != expected)
    alternatives = tuple(dict.fromkeys(profile[column] for profile in profiles
                        if profile[:column] == closest[:column] and profile[column + 1:] == closest[column + 1:]))
    raise _InvalidInput(
        "invalid_header", "Záhlaví BOMs_Split neodpovídá původním sloupcům BOMs.", sheet="BOMs_Split", row=1,
        cell=f"{get_column_letter(column + 1)}1", found=split[column],
        expected=" or ".join(value or "(blank)" for value in alternatives),
        user_reason="The heading in BOMs_Split does not match the corresponding column in BOMs.",
        remedy="Upload the original BOM Split workbook. Keep the two sheets and their column order intact.",
    )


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


def _header(rows: Iterator[XlsxRow], sheet: str) -> tuple[str, ...]:
    first = next(rows, None)
    if first is None or not any(first.values):
        raise _InvalidInput("invalid_header", "List nemá platné textové záhlaví.", sheet=sheet, row=1,
                            found="", expected="A text header row", remedy="Use the original exported sheet with its header.")
    for column, value in enumerate(first.values):
        if column in first.formula_columns or (value is not None and not isinstance(value, str)):
            raise _InvalidInput("invalid_header", "List nemá platné textové záhlaví.", sheet=sheet, row=1,
                                cell=f"{get_column_letter(column + 1)}1", found=value, expected="A text heading",
                                remedy="Use the original exported heading instead of a formula or a number.")
    return tuple(map(_text, first.values))


def _historical_rows(rows: Iterator[XlsxRow], width: int, sheet: str) -> tuple[_HistoryRow, ...]:
    result = []
    for row in rows:
        if all(value in ("", None) for value in row.values):
            continue
        key = normalize_item(row.item_text)
        if row.formula_columns:
            column = min(row.formula_columns)
            raise _InvalidInput("formula_in_data", "Revizní vstupní data musí obsahovat konstanty.",
                                sheet=sheet, row=row.number, item=key or None,
                                cell=f"{get_column_letter(column + 1)}{row.number}", found=row.values[column],
                                expected="A fixed value", remedy="Use the original exported values in the BOM data sheets.")
        values = row.values + (None,) * (width - len(row.values))
        try:
            raw_level = values[0]
            level_text = _text(raw_level)
            if isinstance(raw_level, Decimal) and 0 <= raw_level < 1_048_576 and raw_level == raw_level.to_integral_value():
                level_text = str(int(raw_level))
            level = _parse_level(level_text, row.number)
        except BomImportError:
            raise _InvalidInput("invalid_level", "Historická hodnota Level není nezáporné celé číslo.",
                                sheet=sheet, row=row.number, item=key or None, cell=f"A{row.number}", found=raw_level,
                                expected="A non-negative integer", remedy="Use the original Oracle Level from the exported BOM.") from None
        if not key.strip() or not isinstance(values[1], (str, Decimal)):
            raise _InvalidInput("invalid_item", "Chybí platný Item.", sheet=sheet, row=row.number, cell=f"B{row.number}",
                                found=row.item_text, expected="A valid Item", remedy="Restore the original Item from the prior export.")
        quantity = _number(values[14], "Quantity", sheet, row.number, key, column=15)
        extended = _number(values[17], "Extended Quantity", sheet, row.number, key, column=18)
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
    unit_cost_column: int | None = None,
) -> tuple[int, ...]:
    positions: dict[tuple[object, ...], list[int]] = defaultdict(list)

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
            raise _InvalidInput("invalid_value", "Historické množství je mimo rozsah XLSX.",
                                sheet="BOMs", row=row.row.number, item=row.item_key) from None
        base = identity(row)
        for (quantity, numeric_o), (extended, numeric_r) in forms:
            positions[(base, quantity, extended, numeric_o, numeric_r)].append(index)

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
            raise _InvalidInput("ambiguous_occurrence",
                                f"Ponechaný výskyt má více přiřazení k BOMs (např. řádky {left_row.row.number} "
                                f"a {right_row.row.number}).", sheet="BOMs_Split", row=row.row.number,
                                assembly=left_root if left_root == right_root else None, item=row.item_key,
                                found=f"BOMs rows {left_row.row.number} and {right_row.row.number}",
                                expected="One matching occurrence in BOMs")
    return tuple(earliest)


def _assembly(row: _HistoryRow, parents: dict[int, tuple[str, ...]]) -> str | None:
    ancestors = parents.get(row.row.number)
    if ancestors is None:
        return None
    return ancestors[0] if ancestors else row.item_key


def _read_sourcing(rows: Iterator[XlsxRow]) -> dict[tuple[str, str, str], _Sourcing]:
    sheet = "Sourcing"
    raw_headers = _header(rows, sheet)
    headers = tuple(value.strip().casefold() for value in raw_headers)
    fixed = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")
    columns = fixed if len(headers) == 6 else (*fixed, "Unit Cost", "Total Cost")
    for index in range(max(len(headers), len(columns))):
        expected = columns[index] if index < len(columns) else ""
        actual = raw_headers[index] if index < len(headers) else ""
        if actual.strip().casefold() != expected.casefold() or index >= len(columns):
            raise _InvalidInput(
                "invalid_header", "List Sourcing musí mít podporované záhlaví A–F nebo A–H.",
                sheet=sheet, row=1, cell=f"{get_column_letter(index + 1)}1", found=actual, expected=expected or "(no extra column)",
                user_reason="The Sourcing column does not match the previous export format.",
                remedy="Use the original Sourcing sheet with columns A–F, or A–H including both cost columns.",
            )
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
        cost = _number(row.values[6], "Unit Cost", sheet, row.number, item, column=7, optional=True) if len(headers) == 8 else None
        by_item[key] = _Sourcing(_text(row.values[5]) or None, _text(row.values[4]) or None, cost,
                                len(headers) == 8 and isinstance(row.values[6], Decimal))
    return by_item


def _read_previous(path: Path, limits: RevisionInputLimits) -> PreviousWorkbook:
    match = _NAME.fullmatch(path.name)
    if match is None or _UNSAFE_NAME.search(path.name) or len(path.name.encode("utf-8")) > 240:
        raise _InvalidInput("invalid_filename", "Očekává se bezpečný název BOM_Sourcing_Split_<základ>_rev.A00.xlsx.",
                            found=path.name, expected="BOM_Sourcing_Split_<name>_rev.A00.xlsx")
    base, letter, digits, extension = match.groups()
    if digits == "99":
        raise _InvalidInput("revision_limit", "Vstup s revizí 99 nelze zvýšit.", found=f"{letter}{digits}",
                            expected="A revision between 00 and 98")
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
        _check_split_headers(original_headers, split_headers)
        original = _historical_rows(raw_rows, width, "BOMs")
        retained = _historical_rows(split_rows, width, "BOMs_Split")
        roots, parents = _root_membership(original)
        cost_scope = reader.cost_scope
        if cost_scope is not None:
            cost_scope.validate_roots(roots)
        indexes = _match_rows(original, retained, parents, columns.unit_cost)
        sourcing = _read_sourcing(reader.rows("Sourcing", 0))

    full_bom: FullBomIndex = {root: {} for root in roots}
    for row in original:
        assembly = _assembly(row, parents)
        if assembly is not None:
            values = row.row.values
            full_bom[assembly].setdefault(row.item_key, []).append(FullBomOccurrence(
                row.row.number, _text(values[columns.revision]) or None, _text(values[2]), _text(values[4]),
            ))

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
    return PreviousWorkbook(path, revision, next_revision, roots, output_name, history, tuple(occurrences),
                            full_bom, columns.revision, cost_scope)


def _read_oracle(path: Path, limits: RevisionInputLimits) -> BomImport:
    if path.suffix.casefold() != ".tsv" or _UNSAFE_NAME.search(path.name):
        raise _InvalidInput("invalid_tsv_name", "Očekává se soubor Oracle s bezpečným názvem a příponou TSV.")
    if path.stat().st_size > limits.tsv_bytes:
        raise _InvalidInput("tsv_limit", "Oracle TSV překračuje povolenou velikost souboru.")
    bom = import_bom(path)
    _bom_columns(bom.headers, None)
    try:
        find_unit_cost_column(bom.headers)
    except UnitCostLookupError:
        cells = ", ".join((f"{get_column_letter(index + 1)}1" if index < 16384 else f"column {index + 1}")
                          for index, name in enumerate(bom.headers) if name.strip() == "Unit Cost")
        raise _InvalidInput(
            "invalid_tsv", "Oracle TSV nemá jednoznačný sloupec Unit Cost.", row=1, cell=cells or None,
            found=cells or "(missing)", expected="Exactly one Unit Cost heading outside B1",
            user_reason="The Unit Cost heading is missing, duplicated or occupies the Item column.",
            remedy="Include Unit Cost exactly once in the Oracle export.",
        ) from None
    if not bom.rows:
        raise _InvalidInput("empty_tsv", "Oracle TSV neobsahuje datové řádky.")
    return bom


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
        issues.append(replace(error.issue, source=oracle_path.name))
    except BomImportError as error:
        issues.append(RevisionIssue(
            "invalid_tsv", str(error), row=error.line_number, source=oracle_path.name, cell=error.cell,
            found=error.found, expected=error.expected, assembly=error.assembly, item=error.item,
            user_reason=error.reason, remedy="Check the indicated row in Oracle and export the TSV again.",
        ))
    except OSError:
        issues.append(RevisionIssue("invalid_tsv", "Oracle TSV nelze načíst nebo nemá jednoznačný sloupec Unit Cost.",
                                    source=oracle_path.name))

    for path in inputs:
        try:
            workbooks.append(_read_previous(path, limits))
        except _InvalidInput as error:
            issues.append(replace(error.issue, workbook=path.name))
        except (RevisionXlsxError, CostScopeError) as error:
            issues.append(RevisionIssue(
                error.code, str(error), path.name, error.sheet, error.row, cell=error.cell,
                found=error.found, expected=error.expected, user_reason=error.user_reason, remedy=error.remedy,
            ))
        except (OSError, BadZipFile, InvalidFileException, ParseError, ZlibError, KeyError, ValueError,
                TypeError, IndexError, ArithmeticError, RuntimeError):
            issues.append(RevisionIssue("invalid_xlsx", "XLSX je poškozený, nečitelný nebo má nepodporovanou strukturu.",
                                        path.name))

    used = {name.casefold() for name in existing_output_names}
    if _REPORT_NAME.casefold() in used:
        issues.append(RevisionIssue("output_collision", f"Cílový soubor {_REPORT_NAME} již existuje."))
    ranges = _index_root_ranges(oracle) if oracle is not None else None
    current_full_bom: FullBomIndex = {}
    current_column = _bom_columns(oracle.headers, None).revision if oracle is not None else 0
    for workbook in workbooks:
        key = workbook.output_name.casefold()
        if key in used:
            issues.append(RevisionIssue("output_collision", f"Kolize názvu výstupu {workbook.output_name}.",
                                        workbook.path.name, found=workbook.output_name, expected="A unique output filename"))
        used.add(key)
        for root, items in workbook.full_bom.items():
            issues.extend(_revision_conflicts(root, items, workbook.revision_column,
                                             workbook=workbook.path.name, sheet="BOMs"))
        if ranges is not None:
            for root in workbook.roots:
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
        return RevisionInputResult(None, tuple(issues))
    assert oracle is not None
    return RevisionInputResult(RevisionBatchInput(oracle_path, oracle, tuple(workbooks), current_full_bom), ())
