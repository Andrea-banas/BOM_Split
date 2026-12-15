"""Příprava a atomická publikace oceněné dávky revizí BOM."""

import ctypes
import logging
import os
import sqlite3
import sys
from bisect import bisect_right
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from itertools import chain
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory
from typing import BinaryIO, Iterable, Iterator
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from .bom_aggregation import BomAggregationError, quantity_precision
from .bom_export import (
    BomExportCellError, BomExportError, BomExportSourcingError, ExcelPrecisionWarning, _save_workbook, prepare_bom_groups,
)
from .bom_selection import AssemblyGroup, BomSelectionError, select_assembly_groups
from .cost_export import CostDataError, CostExportError, CostValidationError, export_cost_workbook
from .cost_lookup import UnitCostConflict, UnitCostLookupError, UnitCostValidationError
from .cost_scope import CostScope, CostScopeError, verify_saved_cost_scope, workbook_roots
from .export_naming import ExportProject
from .project_metadata import verify_project_metadata, write_project_metadata
from .database import DatabaseSchemaError, ItemDatabase
from .diagnostic_limit import DiagnosticLimitReached, DiagnosticList, MAX_REVISION_DIAGNOSTICS
from .excel_numeric_xml import ExcelNumericValues
from .item_normalization import normalize_item
from .revision_comparison import RevisionEvent, compare_full_bom, compare_split, merge_revision_events
from .revision_history import transfer_history
from .revision_input import RevisionIssue, _REPORT_NAME, limited_revision_issues, unique_revision_issues, validate_revision_inputs
from .revision_report import write_revision_report
from .revision_xlsx import RevisionInputLimits, RevisionXlsxError, _sheet_members


@dataclass(frozen=True)
class WorkbookRevisionResult:
    previous_name: str
    path: Path
    events: tuple[RevisionEvent, ...]
    precision_warnings: tuple[ExcelPrecisionWarning, ...]


@dataclass(frozen=True)
class RevisionExportResult:
    workbooks: tuple[WorkbookRevisionResult, ...] = ()
    report_path: Path | None = None
    issues: tuple[RevisionIssue, ...] = ()
    report_precision_warnings: tuple[ExcelPrecisionWarning, ...] = ()
    skipped: tuple[RevisionIssue, ...] = ()


def log_publication_failure(error: OSError, phase: str) -> None:
    """Technické podrobnosti patří pouze do existujícího neveřejného serverového logu."""
    logging.getLogger(__name__).error(
        "BOM Revision publication_failed phase=%s exception_type=%s errno=%s winerror=%s",
        phase, type(error).__name__, error.errno, getattr(error, "winerror", None),
        extra={"revision_phase": phase, "revision_exception_type": type(error).__name__,
               "revision_errno": error.errno, "revision_winerror": getattr(error, "winerror", None)},
    )


@dataclass(frozen=True)
class _InputSnapshot:
    original: Path
    path: Path
    limit: int
    signature: tuple[int, int, int, int, int, bytes]
    oracle: bool


def _signature(path: Path, limit: int, target: BinaryIO | None = None) -> tuple[int, int, int, int, int, bytes]:
    def metadata(stat: os.stat_result) -> tuple[int, int, int, int, int]:
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    entry = path.stat()
    if not S_ISREG(entry.st_mode):
        raise OSError("Vstup není běžný soubor.")
    source_entry = metadata(entry)
    with path.open("rb") as stream:
        before = metadata(os.fstat(stream.fileno()))
        digest = sha256()
        size = 0
        if before[2] > limit:
            raise OverflowError
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                raise OverflowError
            digest.update(chunk)
            if target is not None:
                target.write(chunk)
        if (size != before[2] or before[:3] != source_entry[:3]
                or before != metadata(os.fstat(stream.fileno())) or source_entry != metadata(path.stat())):
            raise OSError("Vstup se změnil během čtení.")
        return (*source_entry, digest.digest())


def _snapshot_inputs(
    stage: Path, oracle_tsv: Path, workbooks: Iterable[Path], limits: RevisionInputLimits,
    issues: DiagnosticList[RevisionIssue],
) -> list[_InputSnapshot]:
    snapshots: list[_InputSnapshot] = []
    for index, original in enumerate(chain((oracle_tsv,), workbooks)):
        oracle = index == 0
        limit = limits.tsv_bytes if oracle else limits.xlsx_bytes
        if not original.name:
            issues.append(RevisionIssue("input_read", "Očekává se cesta ke vstupnímu souboru."))
            continue
        folder = stage / f"input-{index}"
        folder.mkdir()
        path = folder / original.name
        try:
            with path.open("xb") as target:
                signature = _signature(original, limit, target)
        except OverflowError:
            issues.append(RevisionIssue("tsv_limit" if oracle else "xlsx_limit", "Vstup překračuje velikostní limit.",
                                        workbook=None if oracle else original.name, source=original.name if oracle else None))
        except OSError:
            issues.append(RevisionIssue("input_read", "Vstup nelze načíst do pracovní složky.",
                                        workbook=None if oracle else original.name, source=original.name if oracle else None))
        else:
            snapshots.append(_InputSnapshot(original, path, limit, signature, oracle))
    return snapshots


def _changed_inputs(snapshots: Iterable[_InputSnapshot]) -> Iterator[RevisionIssue]:
    for snapshot in snapshots:
        try:
            if _signature(snapshot.original, snapshot.limit) == snapshot.signature:
                continue
        except (OSError, OverflowError):
            pass
        yield RevisionIssue(
            "input_changed", "Vstup se po vytvoření snímku změnil nebo již není čitelný.",
            workbook=None if snapshot.oracle else snapshot.original.name,
            source=snapshot.original.name if snapshot.oracle else None,
        )


def _publish_directory(staged: Path, destination: Path) -> None:
    # Jediná operace zpřístupní celou složku a závod o cílový název nesmí přepsat vítěze.
    if os.name == "nt":
        staged.rename(destination)
        return
    if sys.platform == "linux":
        try:
            rename_no_replace = ctypes.CDLL(None, use_errno=True).renameat2
        except AttributeError as error:
            raise OSError("Systém nepodporuje atomickou publikaci adresáře bez přepsání.") from error
        rename_no_replace.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        rename_no_replace.restype = ctypes.c_int
        if rename_no_replace(-100, os.fsencode(staged), -100, os.fsencode(destination), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), destination)
        return
    raise OSError("Atomická publikace dávky je podporována ve Windows a v Linuxu s renameat2.")


def _verify_workbook(path: Path, sheet_names: tuple[str, ...]) -> None:
    with ZipFile(path) as archive:
        if archive.testzip() is not None or tuple(_sheet_members(archive)) != sheet_names:
            raise RevisionXlsxError("output_check", "Výstupní XLSX nemá očekávanou strukturu.")


def _price_issue(issue, book: str, source: str) -> RevisionIssue:
    if isinstance(issue, UnitCostConflict):
        return RevisionIssue(
            "conflicting_price",
            "Konfliktní Unit Cost: " + ", ".join(
                f"{candidate.price} ({', '.join(path.name for path in candidate.sources)})"
                for candidate in issue.candidates
            ),
            book, item=issue.item, source=source,
            found=", ".join(f"{entry.price} ({', '.join(entry.locations)})" for entry in issue.candidates),
            expected="One distinct Unit Cost",
            remedy="Check the different Unit Cost entries for this Item in Oracle and export consistent prices.",
        )
    return RevisionIssue("invalid_price", f"Neplatná Unit Cost {issue.value!r}.",
                      book, row=issue.line_number, item=issue.item, source=issue.source.name, cell=issue.cell, found=issue.value,
                      expected="A finite decimal price or an empty cell",
                      remedy="Correct the Unit Cost in Oracle, or leave it blank if no price exists.")


def _cost_data_issue(error: CostDataError, book: str) -> RevisionIssue:
    return RevisionIssue("workbook_export", str(error), book, sheet=error.sheet, row=error.row,
                         item=error.item, source=error.workbook or error.source, cell=error.cell, found=error.found,
                         expected=error.expected, user_reason=error.reason, remedy=error.remedy)


def _generation_skipped(book: str) -> RevisionIssue:
    return RevisionIssue("check_skipped", "Workbook generation is blocked.", book, parameter="Final workbook checks",
                         user_reason="The workbook cannot be completed and checked while these errors remain.",
                         remedy="Correct the reported errors and generate the revision again.")


def _render_batch(
    stage: Path, destination: Path, snapshots: list[_InputSnapshot], database: Path, limits: RevisionInputLimits,
    project_override: ExportProject | None, issues: DiagnosticList[RevisionIssue], skipped: DiagnosticList[RevisionIssue],
) -> RevisionExportResult:
    oracle, *history = snapshots
    validation = validate_revision_inputs(oracle.path, (entry.path for entry in history), limits=limits,
                                          project_override=project_override)
    batch = validation.batch
    if batch is None:
        return RevisionExportResult(issues=validation.issues, skipped=validation.skipped)
    try:
        records = ItemDatabase(database).read_sourcing_records()
    except (OSError, DatabaseSchemaError, sqlite3.Error):
        return RevisionExportResult(issues=(RevisionIssue(
            "sourcing_database", "Sourcingovou databázi SQLite v3 nelze bezpečně načíst.", source=database.name,
        ),))
    groups = tuple(AssemblyGroup(index, book.roots) for index, book in enumerate(batch.workbooks, 1))
    selected = select_assembly_groups(batch.oracle, groups)
    output = stage / "ready"
    output.mkdir()
    results = []
    for index, (previous, selection) in enumerate(zip(batch.workbooks, selected, strict=True)):
        issue_start = len(issues)
        current = (row.extended_quantity for row in selection.bom.rows)
        old = (row.extended_quantity for row in previous.occurrences)
        # Krátký exponent v TSV může vyžadovat obrovský mezivýsledek.
        too_precise = max(quantity_precision(current), quantity_precision(old)) > limits.quantity_digits
        if too_precise:
            issues.append(RevisionIssue("quantity_limit", "Přesný součet množství by překročil povolený výpočetní rozsah.",
                                        previous.path.name))
            skipped.append(_generation_skipped(previous.path.name))
            continue
        work = stage / f"export-{index}"
        work.mkdir()
        roots_by_line = {row.line_number: normalize_item(row.item) for row in selection.bom.rows if row.level == 1}
        root_lines = sorted(roots_by_line)

        def sourcing_diagnostic(row, reason):
            root_line = root_lines[bisect_right(root_lines, row.line_number) - 1]
            issues.append(RevisionIssue(reason.code, reason.message, previous.path.name,
                row=row.line_number, assembly=roots_by_line[root_line], item=normalize_item(row.item),
                source=oracle.original.name))

        def price_diagnostic(issue):
            issues.append(_cost_data_issue(issue, previous.path.name) if isinstance(issue, CostDataError)
                          else _price_issue(issue, previous.path.name, oracle.original.name))

        try:
            (group,) = prepare_bom_groups((selection,), records, diagnostic=sourcing_diagnostic)
            original = work / "BOM_Sourcing_Split_current.xlsx"
            scope = CostScope.for_bom(group.group.bom) if previous.cost_scope is not None else None
            if scope is None:
                warnings = _save_workbook(original, group.group, group.split, group.aggregation)
                cost = export_cost_workbook(original, oracle.path, summarize_errors=True, diagnostic=price_diagnostic)
            else:
                warnings = _save_workbook(original, group.group, group.split, group.aggregation, cost_scope=scope)
                cost = export_cost_workbook(original, oracle.path, source_lines={
                    oracle.path: frozenset(row.line_number for row in group.group.bom.rows),
                }, summarize_errors=True, diagnostic=price_diagnostic)
            split = compare_split(previous, group, cost.unit_costs, oracle.original.name, diagnostic=issues.append)
            if split.issues:
                skipped.append(_generation_skipped(previous.path.name))
                continue
            events = merge_revision_events(
                previous, batch.current_full_bom,
                split, compare_full_bom(previous, batch.current_full_bom),
            )
            numeric = ExcelNumericValues()
            numeric.preserve_from(cost.path)
            with closing(load_workbook(cost.path)) as book:
                history_xml = transfer_history(previous, book, limits)
                details = book.create_sheet(previous.next_sheet)
                detail_warnings = write_revision_report(details, events, numeric, detail=True)
                target = output / previous.output_name
                metadata = None
                if previous.project is not None:
                    assert batch.project is not None
                    roots = tuple(normalize_item(root) for root in workbook_roots(book))
                    metadata = previous.project.revised(previous.next_revision, batch.project, roots)
                    metadata.validate(target.name, roots, scoped=scope is not None)
                    write_project_metadata(book, metadata)
                numeric.save(book, target, sheet_payloads=history_xml)
                _verify_workbook(target, tuple(book.sheetnames))
                verify_saved_cost_scope(target, scope)
                verify_project_metadata(target, metadata)
            results.append(WorkbookRevisionResult(
                previous.path.name, destination / target.name, events,
                warnings + cost.precision_warnings + detail_warnings,
            ))
        except (BomExportSourcingError, CostValidationError, UnitCostValidationError):
            if len(issues) == issue_start:
                issues.append(RevisionIssue("workbook_export", "Sešit neprošel validací.", previous.path.name))
        except (RevisionXlsxError, CostScopeError) as error:
            issues.append(RevisionIssue(
                error.code, str(error), previous.path.name, error.sheet, error.row, cell=error.cell,
                found=error.found, expected=error.expected, user_reason=error.user_reason, remedy=error.remedy,
            ))
        except BomExportCellError as error:
            issues.append(RevisionIssue(
                "workbook_export", str(error), previous.path.name, sheet=error.sheet, cell=error.cell,
                found=error.found, expected=error.expected, user_reason=error.user_reason,
                remedy="Check the field in the current Oracle export and correct it in Oracle.",
            ))
        except CostDataError as error:
            issues.append(_cost_data_issue(error, previous.path.name))
        except (BomExportError, CostExportError, UnitCostLookupError) as error:
            issues.append(RevisionIssue("workbook_export", str(error), previous.path.name))
        except (OSError, ParseError, BadZipFile, InvalidFileException, ValueError, KeyError, TypeError, IndexError,
                ArithmeticError, RuntimeError):
            issues.append(RevisionIssue("workbook_export", "Sešit nelze bezpečně vytvořit nebo ověřit.", previous.path.name))
        if len(issues) != issue_start:
            skipped.append(_generation_skipped(previous.path.name))
    if issues:
        return RevisionExportResult(issues=unique_revision_issues(issues), skipped=tuple(skipped))
    with closing(Workbook()) as report:
        report.active.title = "Revision Report"
        numeric = ExcelNumericValues()
        warnings = write_revision_report(report.active, (event for result in results for event in result.events), numeric)
        numeric.save(report, output / _REPORT_NAME)
        _verify_workbook(output / _REPORT_NAME, ("Revision Report",))

    issues.extend(_changed_inputs(snapshots))
    if issues:
        return RevisionExportResult(issues=tuple(issues))
    try:
        _publish_directory(output, destination)
    except FileExistsError:
        return RevisionExportResult(issues=(RevisionIssue("output_collision", "Cílový adresář dávky již existuje."),))
    except OSError as error:
        log_publication_failure(error, "core.batch_publication")
        return RevisionExportResult(issues=(RevisionIssue("publication_failed", "Adresář dávky nelze atomicky zveřejnit."),))
    return RevisionExportResult(tuple(results), destination / _REPORT_NAME, report_precision_warnings=warnings)


def export_bom_revision(
    oracle_tsv: str | Path, previous_workbooks: Iterable[str | Path], sourcing_database: str | Path,
    output_directory: str | Path, *, limits: RevisionInputLimits | None = None,
    project_override: ExportProject | None = None,
) -> RevisionExportResult:
    """Vytvoří celou dávku revizí v novém adresáři s existujícím rodičem."""
    requested = Path(output_directory)
    limits = limits or RevisionInputLimits()
    try:
        destination = requested.parent.resolve(strict=True) / requested.name
        initial = []
        if destination.exists() or destination.is_symlink():
            initial.append(RevisionIssue("output_collision", "Cílový adresář dávky již existuje."))
        with TemporaryDirectory(prefix=".bom-revision-", dir=destination.parent, ignore_cleanup_errors=True) as temp:
            stage = Path(temp)
            diagnostics = DiagnosticList[RevisionIssue](lambda: MAX_REVISION_DIAGNOSTICS - len(skipped))
            skipped = DiagnosticList[RevisionIssue](lambda: MAX_REVISION_DIAGNOSTICS - len(diagnostics))
            try:
                diagnostics.extend(initial)
                snapshots = _snapshot_inputs(stage, Path(oracle_tsv), map(Path, previous_workbooks), limits, diagnostics)
                if diagnostics:
                    oracle = next((entry.path for entry in snapshots if entry.oracle), None)
                    history = (entry.path for entry in snapshots if not entry.oracle)
                    validation = validate_revision_inputs(oracle, history, limits=limits, initial_issues=diagnostics,
                                                          project_override=project_override)
                    return RevisionExportResult(issues=validation.issues, skipped=validation.skipped)
                return _render_batch(stage, destination, snapshots, Path(sourcing_database), limits, project_override,
                                     diagnostics, skipped)
            except DiagnosticLimitReached:
                issues = limited_revision_issues(diagnostics)
                return RevisionExportResult(issues=issues, skipped=tuple(skipped[:MAX_REVISION_DIAGNOSTICS - len(issues)]))
    except (BomSelectionError, BomAggregationError, BomExportError, RevisionXlsxError) as error:
        return RevisionExportResult(issues=(RevisionIssue("batch_export", str(error)),))
    except (OSError, BadZipFile, ParseError, ValueError, ArithmeticError):
        return RevisionExportResult(issues=(RevisionIssue("batch_export", "Dávku nelze připravit nebo uložit."),))
