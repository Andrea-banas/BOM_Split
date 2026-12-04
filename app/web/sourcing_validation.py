"""Diagnostika potvrzených skupin a oprava příslušných záznamů sourcingu."""

import os
from dataclasses import dataclass, replace
from pathlib import Path

from app.core.bom_export import BomExportSourcingError, SourcingItemDiagnostic, SourcingOccurrence, check_group_sourcing
from app.core.bom_import import BomImport
from app.core.bom_selection import AssemblyGroup, select_assembly_groups
from app.core.database import ItemDatabase, StoredItem
from app.core.sourcing_editor import SourcingEditor


class SourcingStateConflict(ValueError):
    """Výběr nebo záznam se od načtení formuláře změnil."""


class MetadataSelectionError(ValueError):
    """Vybraná dvojice hodnot nepochází z aktuální diagnostiky."""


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
) -> StoredItem:
    problem = report.problems.get(item)
    if problem is None or problem.version != expected_version:
        raise SourcingStateConflict("Sourcing changed. Review the current values before saving.")
    editor = SourcingEditor(database)
    source = "BOM Split sourcing validation"
    if problem.missing:
        choices = problem.metadata_choices
        occurrence = choices[0] if len(choices) == 1 and not metadata_line else next(
            (entry for entry in choices if str(entry.tsv_line_number) == metadata_line), None,
        )
        if occurrence is None:
            raise MetadataSelectionError("Choose a Description and Type pair from the Oracle rows in Details.")
        diagnostic = replace(problem.first, occurrences=(occurrence,))
        return editor.add_from_diagnostic(
            diagnostic, sourcing=sourcing, material_type=material_type, actor=actor, source=source,
        )
    return editor.update_sourcing(
        item, sourcing=sourcing, material_type=material_type, expected_updated_at=problem.version,
        actor=actor, source=source,
    )
