"""Export jedné ověřené skupiny Oracle BOM do osmilistového XLSX."""

import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable, Iterable

from openpyxl import Workbook
from openpyxl.cell import Cell
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import IllegalCharacterError
from openpyxl.worksheet.worksheet import Worksheet

from .bom_aggregation import AggregatedItem, BomAggregationResult, aggregate_bom
from .bom_filtering import filter_documentation
from .bom_import import BomRow, import_bom
from .bom_selection import AssemblyGroup, SelectedAssemblyGroup, parse_assembly_groups, select_assembly_groups
from .bom_split import BomSplitResult, split_bom
from .cost_scope import CostScope, verify_saved_cost_scope, write_cost_scope
from .excel_formatting import DATA_BORDER, excel_numeric_value, number_format, style_header
from .excel_numeric_xml import ExcelNumericValues
from .export_naming import ExportNameError, split_filename
from .hsbt_filtering import filter_hsbt
from .item_normalization import normalize_item
from .project_metadata import ProjectMetadata, verify_project_metadata, write_project_metadata
from .sourcing_lookup import (
    SourcingIssueReason, SourcingLookupResult, SourcingRecord, SourcingValidationError, lookup_sourcing,
)

_SUMMARY_HEADERS = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")
_MIN_COLUMN_WIDTHS = {"Item": 18, "Description": 24, "Material type": 16, "Sourcing": 18}


class BomExportError(ValueError):
    """Výstupní sešit nelze bezpečně vytvořit."""


class BomExportCellError(BomExportError):
    def __init__(self, message: str, cell: Cell, found: str | int | Decimal, expected: str, user_reason: str) -> None:
        super().__init__(f"{cell.parent.title}!{cell.coordinate}: {message}")
        self.sheet, self.cell = cell.parent.title, cell.coordinate
        self.found, self.expected, self.user_reason = found, expected, user_reason


@dataclass(frozen=True)
class SourcingOccurrence:
    item: str
    description: str
    type: str
    tsv_line_number: int
    root_item: str
    root_line_number: int


@dataclass(frozen=True)
class SourcingItemDiagnostic:
    group: AssemblyGroup
    normalized_item: str
    occurrences: tuple[SourcingOccurrence, ...]
    reasons: tuple[SourcingIssueReason, ...]

    @property
    def item(self) -> str:
        return self.occurrences[0].item

    @property
    def description(self) -> str:
        return self.occurrences[0].description

    @property
    def type(self) -> str:
        return self.occurrences[0].type

    @property
    def tsv_line_numbers(self) -> tuple[int, ...]:
        return tuple(occurrence.tsv_line_number for occurrence in self.occurrences)


def _sourcing_diagnostics(
    group: SelectedAssemblyGroup, error: SourcingValidationError,
) -> tuple[SourcingItemDiagnostic, ...]:
    missing_reason = SourcingIssueReason("missing_record", "Chybí sourcingový záznam.")
    problems = [
        *((item.normalized_item, item.occurrences, (missing_reason,)) for item in error.missing_items),
        *((item.normalized_item, item.occurrences, item.reasons) for item in error.invalid_items),
    ]
    relevant_lines = {row.line_number for _, rows, _ in problems for row in rows}
    occurrences: dict[int, SourcingOccurrence] = {}
    root = group.bom.rows[0]
    # Kořen určujeme z původního výběru i tehdy, když ho některý filtr odstranil.
    for row in group.bom.rows:
        if row.level == 1:
            root = row
        if row.line_number in relevant_lines:
            occurrences[row.line_number] = SourcingOccurrence(
                row.item, row.values[2], row.values[4], row.line_number, root.item, root.line_number,
            )
    problems.sort(key=lambda problem: problem[1][0].line_number)
    return tuple(
        SourcingItemDiagnostic(group.group, item, tuple(occurrences[row.line_number] for row in rows), reasons)
        for item, rows, reasons in problems
    )


class BomExportSourcingError(BomExportError):
    """Souhrn problémů sourcingu všech zadaných skupin."""

    def __init__(self, failures: tuple[tuple[SelectedAssemblyGroup, SourcingValidationError], ...]) -> None:
        self.failures = tuple((group.group.line_number, error) for group, error in failures)
        self.diagnostics = tuple(
            item for group, error in failures for item in _sourcing_diagnostics(group, error)
        )
        details = "\n".join(f"Skupina {line}:\n{error}" for line, error in self.failures)
        super().__init__(f"Sourcing není kompletní. Žádný sešit nebyl vytvořen.\n{details}")


def check_group_sourcing(
    group: SelectedAssemblyGroup, records: Iterable[SourcingRecord], *,
    diagnostic: Callable[[BomRow, SourcingIssueReason], None] | None = None,
) -> tuple[frozenset[str], SourcingLookupResult | None, SourcingValidationError | None]:
    """Ověří stejné položky pro webovou diagnostiku i export."""
    filtered = filter_hsbt(group, filter_documentation(group))
    keys = frozenset(normalize_item(row.item) for row in filtered.filtered_group.bom.rows)
    try:
        sourcing = lookup_sourcing(filtered, records, diagnostic=diagnostic)
    except SourcingValidationError as error:
        return keys, None, error
    if sourcing.missing_items:
        return keys, sourcing, SourcingValidationError((), sourcing.missing_items)
    return keys, sourcing, None


@dataclass(frozen=True)
class ExcelPrecisionWarning:
    sheet: str
    cell: str
    value: Decimal


@dataclass(frozen=True)
class BomExportResult:
    path: Path
    precision_warnings: tuple[ExcelPrecisionWarning, ...]


def assembly_group_output_name(group: AssemblyGroup) -> str:
    """Vrátí název výstupního sešitu pro skupinu bez vytváření souboru."""
    try:
        return split_filename(group.project, group.root_items, group.full_bom_id)
    except ExportNameError as error:
        raise BomExportError(str(error)) from None


def _split_headers(headers: tuple[str, ...]) -> tuple[str, ...]:
    bases = tuple(header if header.strip() else f"Blank_{index}" for index, header in enumerate(headers, 1))
    reserved = {base.casefold() for base in bases}
    used: set[str] = set()
    result: list[str] = []
    for base in bases:
        name = base
        suffix = 2
        while name.casefold() in used or (name != base and name.casefold() in reserved):
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name.casefold())
        result.append(name)
    return tuple(result)


def _append_row(
    sheet: Worksheet, row_number: int, values: Iterable[str | Decimal | None], warnings: list[ExcelPrecisionWarning],
    numeric: ExcelNumericValues,
) -> None:
    for column, value in enumerate(values, start=1):
        cell = sheet.cell(row_number, column)
        if isinstance(value, Decimal):
            try:
                stored = excel_numeric_value(value)
            except OverflowError as error:
                raise BomExportCellError(str(error), cell, value, "A number within the Excel numeric range",
                                         "The number cannot be written to Excel.") from error
            if stored != value:
                warnings.append(ExcelPrecisionWarning(sheet.title, cell.coordinate, value))
            numeric.write(cell, stored)
            cell.number_format = number_format(stored)
        elif value is not None:
            if len(value) > 32767:
                raise BomExportCellError("Text je delší než kapacita buňky XLSX.", cell, len(value),
                                         "Up to 32,767 characters", "The text exceeds Excel's cell length limit.")
            try:
                cell.value = value
            except IllegalCharacterError as error:
                raise BomExportCellError("Text obsahuje nepovolený znak.", cell, repr(value),
                                         "Text without unsupported control characters",
                                         "The text contains a character that Excel cannot store.") from error
            # Text z Oracle včetně Item nebo hodnot začínajících '=' zůstane textem.
            cell.data_type = "s"


def _finish_sheet(sheet: Worksheet) -> None:
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        style_header(cell)
    for index, cells in enumerate(sheet.columns, 1):
        for cell in cells[1:]:
            cell.border = DATA_BORDER
        width = max((len(str(cell.value)) for cell in cells if cell.value is not None), default=0)
        minimum = _MIN_COLUMN_WIDTHS.get(cells[0].value, 12)
        sheet.column_dimensions[get_column_letter(index)].width = min(45, max(minimum, width + 2))


def _summary_sheet(
    sheet: Worksheet,
    items: tuple[AggregatedItem, ...],
    warnings: list[ExcelPrecisionWarning],
    numeric: ExcelNumericValues,
    *,
    with_cost_headers: bool = False,
) -> None:
    headers = (*_SUMMARY_HEADERS, "Unit Cost", "Total Cost") if with_cost_headers else _SUMMARY_HEADERS
    _append_row(sheet, 1, headers, warnings, numeric)
    for row_number, item in enumerate(items, start=2):
        _append_row(
            sheet, row_number, (item.item, item.description, item.type, item.total, item.material_type, item.sourcing),
            warnings, numeric,
        )
    _finish_sheet(sheet)


def _raw_sheet(
    sheet: Worksheet,
    headers: tuple[str, ...],
    rows: Iterable[BomRow],
    warnings: list[ExcelPrecisionWarning],
    numeric: ExcelNumericValues,
    *,
    normalize: bool = False,
) -> None:
    _append_row(sheet, 1, _split_headers(headers) if normalize else headers, warnings, numeric)
    for row_number, row in enumerate(rows, start=2):
        values: list[str | Decimal] = list(row.values)
        if normalize:
            values[1] = normalize_item(row.item)
            # Pouze BOMs_Split zapisuje fyzické sloupce O a R jako čísla.
            values[14] = row.quantity
            values[17] = row.extended_quantity
        _append_row(sheet, row_number, values, warnings, numeric)
    _finish_sheet(sheet)


def _save_workbook(
    path: Path, group: SelectedAssemblyGroup, split: BomSplitResult, aggregation: BomAggregationResult,
    *, cost_scope: CostScope | None = None,
) -> tuple[ExcelPrecisionWarning, ...]:
    warnings: list[ExcelPrecisionWarning] = []
    numeric = ExcelNumericValues()
    workbook = Workbook()
    try:
        if cost_scope is None and group.group.full_bom_id is not None:
            cost_scope = CostScope.for_bom(group.bom)
        if cost_scope is not None:
            cost_scope.validate_roots(tuple(row.item for row in group.bom.rows if row.level == 1))
            write_cost_scope(workbook, cost_scope)
        project = group.group.project
        metadata = None
        if project is not None:
            metadata = ProjectMetadata.initial(
                project, full=group.group.full_bom_id is not None,
                roots=tuple(normalize_item(row.item) for row in group.bom.rows if row.level == 1),
            )
            write_project_metadata(workbook, metadata)
        workbook.remove(workbook.active)
        for category in aggregation.categories:
            _summary_sheet(workbook.create_sheet(category.name), category.items, warnings, numeric)
        _summary_sheet(
            workbook.create_sheet("Sourcing"), aggregation.sourcing_items, warnings, numeric, with_cost_headers=True
        )
        _raw_sheet(workbook.create_sheet("BOMs"), group.bom.headers, group.bom.rows, warnings, numeric)
        _raw_sheet(
            workbook.create_sheet("BOMs_Split"), group.bom.headers, (entry.row for entry in split.kept_rows),
            warnings, numeric, normalize=True,
        )
        numeric.save(workbook, path)
        verify_saved_cost_scope(path, cost_scope)
        if metadata is not None:
            verify_project_metadata(path, metadata)
    finally:
        workbook.close()
    return tuple(warnings)


@dataclass(frozen=True)
class PreparedBomGroup:
    group: SelectedAssemblyGroup
    split: BomSplitResult
    aggregation: BomAggregationResult


def prepare_bom_groups(
    groups: Iterable[SelectedAssemblyGroup], records: tuple[SourcingRecord, ...], *,
    summarize_sourcing_errors: bool = True,
    diagnostic: Callable[[BomRow, SourcingIssueReason], None] | None = None,
) -> tuple[PreparedBomGroup, ...]:
    """Ověří sourcing celé dávky před splitem a agregací."""
    checked: list[tuple[SelectedAssemblyGroup, SourcingLookupResult]] = []
    failures: list[tuple[SelectedAssemblyGroup, SourcingValidationError]] = []
    for group in groups:
        _, sourcing, error = check_group_sourcing(group, records, diagnostic=diagnostic)
        if error is not None and summarize_sourcing_errors:
            failures.append((group, error))
            continue
        if sourcing is None:
            assert error is not None
            raise error
        checked.append((group, sourcing))
    if failures:
        raise BomExportSourcingError(tuple(failures))

    prepared = []
    for group, sourcing in checked:
        split = split_bom(group, sourcing)
        prepared.append(PreparedBomGroup(group, split, aggregate_bom(split)))
    return tuple(prepared)


def export_bom_workbooks(
    tsv_path: str | Path,
    groups_text: str | tuple[AssemblyGroup, ...],
    sourcing_records: Iterable[SourcingRecord],
    output_directory: str | Path,
    *,
    overwrite: bool = False,
    summarize_sourcing_errors: bool = False,
) -> tuple[BomExportResult, ...]:
    """Ověří všechny skupiny a uloží jeden XLSX pro každý řádek zadání."""
    bom = import_bom(tsv_path)
    requested = parse_assembly_groups(groups_text) if isinstance(groups_text, str) else groups_text
    groups = select_assembly_groups(bom, requested)
    records = tuple(sourcing_records)
    directory = Path(output_directory)
    names: set[str] = set()
    existing = {path.name.casefold() for path in directory.iterdir()} if directory.is_dir() else set()
    targets: list[Path] = []

    def checked_targets() -> Iterable[SelectedAssemblyGroup]:
        for group in groups:
            name = assembly_group_output_name(group.group)
            target = directory / name
            if name.casefold() in names:
                raise BomExportError(f"Kolize názvu výstupního souboru: {name}")
            names.add(name.casefold())
            if not overwrite and (name.casefold() in existing or target.exists() or target.is_symlink()):
                raise FileExistsError(f"Výstupní soubor již existuje: {target}")
            targets.append(target)
            yield group

    prepared = prepare_bom_groups(checked_targets(), records, summarize_sourcing_errors=summarize_sourcing_errors)

    directory.mkdir(parents=True, exist_ok=True)
    results: list[BomExportResult] = []
    with TemporaryDirectory(prefix=".bom-export-", dir=directory) as staging:
        # Nejdřív se zapíšou všechny sešity. Zveřejní se až jako hotové soubory.
        for target, prepared_group in zip(targets, prepared, strict=True):
            warnings = _save_workbook(
                Path(staging) / target.name, prepared_group.group, prepared_group.split, prepared_group.aggregation,
            )
            results.append(BomExportResult(target, warnings))
        for result in results:
            source = Path(staging) / result.path.name
            if overwrite:
                os.replace(source, result.path)
            elif os.name == "nt":
                # Windows rename selže, pokud mezitím vznikl cílový soubor.
                os.rename(source, result.path)
            else:
                # Na POSIXu zabrání přepsání existujícího cíle pevný odkaz.
                os.link(source, result.path)
    return tuple(results)
