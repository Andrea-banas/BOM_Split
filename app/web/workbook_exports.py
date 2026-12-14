"""Soukromé dávky XLSX, vázané na verzi potvrzených skupin a snímek sourcingu."""

import json
import re
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from zipfile import ZipFile

from ..core.bom_export import assembly_group_output_name
from ..core.combined_export import export_bom_with_cost
from ..core.export_naming import split_zip_filename

from .assembly_groups import GroupDraft
from .sourcing_validation import SourcingReport



class ExportExpired(ValueError):
    """Platnost uploadu skončila ještě před zveřejněním dávky."""


def _batch_directory(directory: Path, version: int, batch: str) -> Path:
    return directory / f"export-{version}-{batch}"


def published_workbooks(directory: Path, draft: GroupDraft, batch: str) -> tuple[Path, ...]:
    if not draft.ready or not re.fullmatch(r"[a-f0-9]{64}", batch):
        return ()
    destination = _batch_directory(directory, draft.version, batch)
    if destination.is_symlink() or not destination.is_dir():
        return ()
    files = tuple(destination / assembly_group_output_name(group) for group in draft.to_assembly_groups())
    required = (*files, destination / split_zip_filename(draft.project)) if len(files) > 1 else files
    return files if all(path.is_file() and not path.is_symlink() for path in required) else ()


def generate_export(directory: Path, draft: GroupDraft, report: SourcingReport, expires_at: float) -> str:
    # Záznamy jsou z téhož čtecího snímku, který prošel validací všech skupin.
    records = tuple(item.to_sourcing_record() for _, item in sorted(report.stored.items()))
    snapshot = json.dumps((draft.version, [asdict(record) for record in records]), sort_keys=True).encode("utf-8")
    batch = sha256(snapshot).hexdigest()
    if time() >= expires_at:
        raise ExportExpired
    if published_workbooks(directory, draft, batch):
        return batch

    # Volající drží zámek uploadu. Stahování zpřístupní až finální adresář celé dávky.
    destination = _batch_directory(directory, draft.version, batch)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    with TemporaryDirectory(prefix=".export-", dir=directory) as work:
        staged = Path(work) / "workbooks"
        workbooks = export_bom_with_cost(directory / "oracle.tsv", draft.to_assembly_groups(), records, staged)
        if len(workbooks) > 1:
            with ZipFile(staged / split_zip_filename(draft.project), "x") as archive:
                for workbook in workbooks:
                    archive.write(workbook.path, workbook.path.name)
        if time() >= expires_at:
            raise ExportExpired
        staged.rename(destination)
    return batch
