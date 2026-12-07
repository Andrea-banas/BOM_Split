"""Diagnostika potvrzených skupin a oprava příslušných záznamů sourcingu."""

import json
import os
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from ..core.bom_export import BomExportSourcingError, SourcingItemDiagnostic, SourcingOccurrence, check_group_sourcing
from ..core.bom_import import BomImport
from ..core.bom_selection import AssemblyGroup, select_assembly_groups
from ..core.database import ItemBatchWriteError, ItemData, ItemDatabase, SourcingWrite, SourcingWriteConflict, StoredItem
from ..core.item_normalization import normalize_item
from ..core.sourcing_editor import SourcingEditor
from ..core.sourcing_lookup import validate_sourcing_fields
from .diagnostics import sourcing_form_error


class SourcingStateConflict(ValueError):
    """Výběr nebo záznam se od načtení formuláře změnil."""


class MetadataSelectionError(ValueError):
    """Vybraná dvojice hodnot nepochází z aktuální diagnostiky."""


class SourcingBatchError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        self.status = status
        super().__init__(message)


def sourcing_database_is_writable(path: Path) -> bool:
    return os.access(path, os.W_OK) and os.access(path.parent, os.W_OK)


@dataclass(frozen=True)
class ItemProblem:
    diagnostics: tuple[SourcingItemDiagnostic, ...]
    stored: StoredItem | None

    @property
    def first(self) -> SourcingItemDiagnostic:
        return self.diagnostics[0]

    @property
    def missing(self) -> bool:
        return any(reason.code == "missing_record" for reason in self.first.reasons)

    @property
    def version(self) -> str:
        return self.stored.updated_at if self.stored is not None else ""

    @property
    def metadata_choices(self) -> tuple[SourcingOccurrence, ...]:
        pairs: dict[tuple[str, str], SourcingOccurrence] = {}
        for diagnostic in self.diagnostics:
            for occurrence in diagnostic.occurrences:
                pairs.setdefault((occurrence.description, occurrence.type), occurrence)
        return tuple(pairs.values())

    @property
    def metadata_differs(self) -> bool:
        return len(self.metadata_choices) > 1


@dataclass(frozen=True)
class SourcingReport:
    checked: int
    problems: dict[str, ItemProblem]
    stored: dict[str, StoredItem]

    @property
    def valid(self) -> int:
        return self.checked - len(self.problems)

    @property
    def missing(self) -> int:
        return sum(problem.missing for problem in self.problems.values())

    @property
    def invalid(self) -> int:
        return len(self.problems) - self.missing


def build_sourcing_report(
    bom: BomImport, groups: tuple[AssemblyGroup, ...], database: ItemDatabase,
) -> SourcingReport:
    selected = select_assembly_groups(bom, groups)
    snapshot = database.read_sourcing_items()
    stored = {item.item_key: item for item in snapshot}
    records = tuple(item.to_sourcing_record() for item in snapshot)
    keys: set[str] = set()
    failures = []
    for group in selected:
        group_keys, _, error = check_group_sourcing(group, records)
        keys.update(group_keys)
        if error is not None:
            failures.append((group, error))
    by_item: dict[str, list[SourcingItemDiagnostic]] = {}
    if failures:
        for diagnostic in BomExportSourcingError(tuple(failures)).diagnostics:
            by_item.setdefault(diagnostic.normalized_item, []).append(diagnostic)
    problems = {
        key: ItemProblem(tuple(diagnostics), stored.get(key)) for key, diagnostics in by_item.items()
    }
    return SourcingReport(len(keys), problems, {key: stored[key] for key in keys if key in stored})


def repair_sourcing(
    database: ItemDatabase, report: SourcingReport, item: str, expected_version: str | None,
    sourcing: str, material_type: str, actor: str, metadata_line: str | None = None,
    *, source: str = "BOM Split sourcing validation",
) -> StoredItem:
    problem = report.problems.get(item)
    if problem is None or problem.version != expected_version:
        raise SourcingStateConflict("Sourcing changed. Review the current values before saving.")
    editor = SourcingEditor(database)
    if problem.missing:
        occurrence = _metadata_occurrence(problem, metadata_line)
        diagnostic = replace(problem.first, occurrences=(occurrence,))
        return editor.add_from_diagnostic(
            diagnostic, sourcing=sourcing, material_type=material_type, actor=actor, source=source,
        )
    return editor.update_sourcing(
        item, sourcing=sourcing, material_type=material_type, expected_updated_at=problem.version,
        actor=actor, source=source,
    )


def _metadata_occurrence(problem: ItemProblem, metadata_line: str | None) -> SourcingOccurrence:
    choices = problem.metadata_choices
    if len(choices) == 1 and not metadata_line:
        return choices[0]
    for entry in choices:
        if str(entry.tsv_line_number) == metadata_line:
            return entry
    raise MetadataSelectionError("Choose a Description and Type pair from the Oracle rows in Details.")


def save_sourcing_batch(
    database: ItemDatabase, report: SourcingReport, payload: str, *, actor: str, source: str,
) -> tuple[str, ...]:
    try:
        rows = json.loads(payload)
    except (ValueError, RecursionError):
        raise SourcingBatchError("The Save all request is invalid.") from None
    if not isinstance(rows, list) or not rows:
        raise SourcingBatchError("Choose at least one sourcing item to save.")
    if not actor.strip() or not source.strip():
        raise SourcingBatchError("The audit identity is unavailable. No items were saved.", 403)

    fields = ("item", "item_version", "sourcing", "material_type", "metadata_line")
    seen: set[str] = set()
    errors: list[str] = []
    changes: list[SourcingWrite] = []
    stale = False
    for number, row in enumerate(rows, 1):
        if not isinstance(row, dict) or any(not isinstance(row.get(field), str) for field in fields):
            errors.append(f"Entry {number}: the sourcing form is incomplete or invalid.")
            continue
        item, version, sourcing, material, metadata = (row[field] for field in fields)
        key = normalize_item(item)
        if not key:
            errors.append(f"Entry {number}: Item is missing.")
            continue
        if key in seen:
            errors.append(f"Item {key}: duplicate entry in the batch.")
            continue
        seen.add(key)
        problem = report.problems.get(key)
        if problem is None or problem.version != version:
            stale = True
            errors.append(f"Conflict for Item {key}: it changed or is no longer in the current validation.")
            continue
        if validate_sourcing_fields(sourcing, material):
            errors.append(sourcing_form_error(key, sourcing, material))
            continue
        if problem.missing:
            try:
                occurrence = _metadata_occurrence(problem, metadata)
            except MetadataSelectionError as error:
                errors.append(f"Item {key}: {error}")
                continue
            data = ItemData(occurrence.item, occurrence.description, occurrence.type,
                            sourcing=sourcing, material_type=material)
        else:
            data = ItemData(key, sourcing=sourcing, material_type=material)
        changes.append(SourcingWrite(data, version or None))

    if errors:
        raise SourcingBatchError("No items were saved. " + " ".join(errors), 409 if stale else 400)
    try:
        saved = database.write_sourcing_batch(changes, actor=actor, source=source)
    except SourcingWriteConflict as error:
        raise SourcingBatchError(
            f"Conflict for Item {error.item_key}: another user changed it. No items were saved.", 409,
        ) from error
    except ItemBatchWriteError as error:
        if getattr(error.__cause__, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_READONLY:
            raise SourcingBatchError("The sourcing database is read-only. No items were saved.", 503) from error
        raise SourcingBatchError(f"Item {error.item_key} could not be saved. No items were saved.", 503) from error
    return tuple(record.item_key for record in saved)
