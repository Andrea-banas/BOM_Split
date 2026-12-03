"""Diagnostika potvrzených skupin a oprava příslušných záznamů sourcingu."""

import os
from dataclasses import dataclass
from pathlib import Path

from app.core.bom_export import BomExportSourcingError, SourcingItemDiagnostic, check_group_sourcing
from app.core.bom_import import BomImport
from app.core.bom_selection import AssemblyGroup, select_assembly_groups
from app.core.database import ItemDatabase, StoredItem
from app.core.sourcing_editor import SourcingEditor


class SourcingStateConflict(ValueError):
    """Výběr nebo záznam se od načtení formuláře změnil."""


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
    def metadata_differs(self) -> bool:
        return any(
            (occurrence.description, occurrence.type) != (self.first.description, self.first.type)
            for diagnostic in self.diagnostics
            for occurrence in diagnostic.occurrences
        )


@dataclass(frozen=True)
class SourcingReport:
    checked: int
    problems: dict[str, ItemProblem]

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
    return SourcingReport(len(keys), {
        key: ItemProblem(tuple(diagnostics), stored.get(key)) for key, diagnostics in by_item.items()
    })


def repair_sourcing(
    database: ItemDatabase, report: SourcingReport, item: str, expected_version: str | None,
    sourcing: str, material_type: str, actor: str,
) -> None:
    problem = report.problems.get(item)
    if problem is None or problem.version != expected_version:
        raise SourcingStateConflict("Sourcing changed. Review the current values before saving.")
    editor = SourcingEditor(database)
    source = "BOM Split sourcing validation"
    if problem.missing:
        editor.add_from_diagnostic(
            problem.first, sourcing=sourcing, material_type=material_type, actor=actor, source=source,
        )
    else:
        editor.update_sourcing(
            item, sourcing=sourcing, material_type=material_type, expected_updated_at=problem.version,
            actor=actor, source=source,
        )
