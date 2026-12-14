"""Verzovaná identita projektu v neveřejných vlastnostech XLSX."""

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from zipfile import ZipFile

from openpyxl.packaging.custom import StringProperty
from openpyxl.workbook.workbook import Workbook

from .cost_scope import CostScopeError, MAX_MANIFEST_BYTES, _pairs_without_duplicates, read_custom_property
from .export_naming import ExportProject, project_id, revision_code, workbook_name
from .item_normalization import normalize_item

PROJECT_PROPERTY = "BOMSplit.Project"


class ProjectMetadataError(CostScopeError):
    def __init__(self) -> None:
        super().__init__("project_metadata", "Neplatná nebo nekompatibilní metadata projektu.",
                         "The workbook project metadata is invalid or does not match the workbook.",
                         expected="Valid BOMSplit.Project v1 metadata matching the workbook revision and BOMs roots")
        self.args = ("BOMSplit.Project: Neplatná nebo nekompatibilní metadata projektu.",)
        self.remedy = "Use an intact BOM Split export or export the original Oracle TSV again."


@dataclass(frozen=True)
class ProjectMetadata:
    project_id: str
    workbook_revision: str
    oracle_revision: str
    export_mode: str
    included_roots: tuple[str, ...]

    def __post_init__(self) -> None:
        try:
            project_id(self.project_id)
            if any(revision_code(value) != value for value in (self.workbook_revision, self.oracle_revision)):
                raise ValueError
            if self.export_mode not in ("full_bom", "groups", "legacy"):
                raise ValueError
            roots = self.included_roots
            if (not isinstance(roots, tuple) or not roots or any(
                not isinstance(root, str) or not root.strip() or normalize_item(root) != root for root in roots
            ) or len(set(roots)) != len(roots)):
                raise ValueError
        except ValueError:
            raise ProjectMetadataError() from None

    @classmethod
    def initial(cls, project: ExportProject, *, full: bool, roots: tuple[str, ...]) -> "ProjectMetadata":
        return cls(project.project_id, project.oracle_revision, project.oracle_revision,
                   "full_bom" if full else "groups", roots)

    def revised(self, workbook_revision: str, project: ExportProject, roots: tuple[str, ...]) -> "ProjectMetadata":
        if project.project_id.casefold() != self.project_id.casefold():
            raise ProjectMetadataError()
        return replace(self, workbook_revision=revision_code(workbook_revision), oracle_revision=project.oracle_revision,
                       included_roots=roots)

    def validate(self, filename: str, roots: tuple[str, ...], *, scoped: bool) -> None:
        try:
            name = workbook_name(filename)
            if name.revision.upper() != self.workbook_revision or roots != self.included_roots:
                raise ValueError
            if self.export_mode == "legacy":
                if name.requires_project:
                    raise ValueError
                return
            full = self.export_mode == "full_bom"
            prefix = f"{self.project_id}_{'FULL_BOM_SPLIT' if full else 'BOM_SPLIT_'}"
            if scoped != full or (name.base != prefix if full else not name.base.startswith(prefix)):
                raise ValueError
        except ValueError:
            raise ProjectMetadataError() from None

    def to_json(self) -> str:
        text = json.dumps({"version": 1, **asdict(self)}, ensure_ascii=True, separators=(",", ":"))
        if len(text) > MAX_MANIFEST_BYTES:
            raise ProjectMetadataError()
        return text


def read_project_metadata(archive: ZipFile) -> ProjectMetadata | None:
    try:
        text = read_custom_property(archive, PROJECT_PROPERTY)
        if text is None:
            return None
        if len(text.encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError
        data = json.loads(text, object_pairs_hook=_pairs_without_duplicates)
        if not isinstance(data, dict) or set(data) != {
            "version", "project_id", "workbook_revision", "oracle_revision", "export_mode", "included_roots",
        } or type(data["version"]) is not int or data.pop("version") != 1 or not isinstance(data["included_roots"], list):
            raise ValueError
        data["included_roots"] = tuple(data["included_roots"])
        return ProjectMetadata(**data)
    except (ValueError, RecursionError, UnicodeError):
        raise ProjectMetadataError() from None


def write_project_metadata(book: Workbook, metadata: ProjectMetadata) -> None:
    if any(prop.name.casefold() == PROJECT_PROPERTY.casefold() for prop in book.custom_doc_props):
        raise ProjectMetadataError()
    book.custom_doc_props.append(StringProperty(name=PROJECT_PROPERTY, value=metadata.to_json()))


def verify_project_metadata(path: Path, expected: ProjectMetadata | None) -> None:
    with ZipFile(path) as archive:
        if read_project_metadata(archive) != expected:
            raise ProjectMetadataError()
