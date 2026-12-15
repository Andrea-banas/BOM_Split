"""Společný export BOM Split a COST pro web i příkazovou řádku."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterable

from .bom_export import BomExportResult, assembly_group_output_name, export_bom_workbooks
from .bom_import import import_bom
from .bom_selection import AssemblyGroup, parse_assembly_groups, select_assembly_groups
from .cost_export import export_cost_workbook
from .cost_lookup import CostRowScope
from .cost_scope import CostScope, verify_saved_cost_scope
from .sourcing_lookup import SourcingRecord


def _publish(staged: tuple[BomExportResult, ...], output: Path) -> tuple[BomExportResult, ...]:
    results = tuple(
        BomExportResult(output / f"{entry.path.stem.removesuffix('_COST')}.xlsx", entry.precision_warnings)
        for entry in staged
    )
    existing = {path.name.casefold() for path in output.iterdir()} if output.is_dir() else set()
    for result in results:
        if result.path.name.casefold() in existing or result.path.exists() or result.path.is_symlink():
            raise FileExistsError(f"Výstupní soubor již existuje: {result.path}")

    output.mkdir(exist_ok=True)
    published: list[tuple[Path, os.stat_result]] = []
    try:
        for entry, result in zip(staged, results, strict=True):
            staged_stat = entry.path.stat()
            # Zveřejni hotový sešit atomicky a odmítni i cíl vytvořený mezi kontrolou a zápisem.
            if os.name == "nt":
                os.rename(entry.path, result.path)
            else:
                os.link(entry.path, result.path)
            published.append((result.path, staged_stat))
    except OSError as publish_error:
        for path, staged_stat in reversed(published):
            try:
                current = path.lstat()
                # Stejná cesta může od zveřejnění patřit jinému souboru.
                if (current.st_dev, current.st_ino) == (staged_stat.st_dev, staged_stat.st_ino):
                    path.unlink()
            except FileNotFoundError:
                continue
            except OSError as cleanup_error:
                publish_error.add_note(f"Úklid {path}: {cleanup_error}")
        raise
    return results


def export_bom_with_cost(
    tsv: Path, groups: str | tuple[AssemblyGroup, ...], records: Iterable[SourcingRecord], output: Path,
) -> tuple[BomExportResult, ...]:
    """Připraví a ocení celou dávku před zveřejněním finálních souborů."""
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    requested = parse_assembly_groups(groups) if isinstance(groups, str) else groups
    scopes: dict[str, CostRowScope] = {}
    manifests: dict[str, CostScope] = {}
    if any(group.full_bom_id is not None for group in requested):
        # Tentýž původní podstrom určuje BOM, sourcing i kandidáty cen.
        # Skupinový režim dál používá dosavadní hledání cen v celém TSV.
        for selected in select_assembly_groups(import_bom(tsv), requested):
            if selected.group.full_bom_id is not None:
                manifests[assembly_group_output_name(selected.group)] = CostScope.for_bom(selected.bom)
                scopes[assembly_group_output_name(selected.group)] = {
                    Path(tsv): frozenset(row.line_number for row in selected.bom.rows),
                }
    # Pracovní složka je na stejném svazku jako finální výstup.
    with TemporaryDirectory(prefix=".bom-split-cost-", dir=output.parent, ignore_cleanup_errors=True) as temp:
        splits = export_bom_workbooks(tsv, groups, records, temp, summarize_sourcing_errors=True)
        staged = []
        for split in splits:
            scope = scopes.get(split.path.name)
            cost = (export_cost_workbook(split.path, tsv, source_lines=scope) if scope is not None
                    else export_cost_workbook(split.path, tsv))
            verify_saved_cost_scope(cost.path, manifests.get(split.path.name))
            staged.append(BomExportResult(cost.path, split.precision_warnings + cost.precision_warnings))
        return _publish(tuple(staged), output)
