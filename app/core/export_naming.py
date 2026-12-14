"""Jednotná pravidla identity exportu a bezpečných názvů souborů."""

import ntpath
import re
from dataclasses import dataclass
from pathlib import PureWindowsPath
from unicodedata import category

from .item_normalization import normalize_item

MAX_FILENAME_BYTES = 240
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_REVISION = re.compile(r"[A-Z][0-9]{2}", re.ASCII)
_TSV = re.compile(r"(.+)_([A-Z][0-9]{2})(?:_fullBOM)?\.tsv", re.IGNORECASE | re.ASCII)
_LEGACY_BASE = re.compile(r"BOM_Sourcing_Split_.+", re.IGNORECASE | re.ASCII)
_PROJECT_BASE = re.compile(r"([A-Za-z0-9][A-Za-z0-9_-]*)_(FULL_BOM_SPLIT|BOM_SPLIT_(.+))",
                           re.IGNORECASE | re.ASCII)
_WORKBOOK = re.compile(r"(.+)_rev\.([A-Z][0-9]{2})(?: \([1-9][0-9]*\))?(\.xlsx)", re.IGNORECASE | re.ASCII)


class ExportNameError(ValueError):
    """Neplatné projektové údaje nebo nevytvořitelný název."""


def safe_filename(name: str, suffix: str) -> bool:
    if not name or name != name.strip() or _FORBIDDEN.search(name) or any(category(char) == "Cf" for char in name):
        return False
    try:
        if len(name.encode("utf-8")) > MAX_FILENAME_BYTES:
            return False
    except UnicodeError:
        return False
    reserved = ntpath.isreserved(name) if hasattr(ntpath, "isreserved") else PureWindowsPath(name).is_reserved()
    return not reserved and PureWindowsPath(name).suffix.lower() == suffix


def project_id(value: str) -> str:
    if not isinstance(value, str) or not _PROJECT.fullmatch(value) or len(value) > MAX_FILENAME_BYTES:
        raise ExportNameError("Project ID must use letters, digits, hyphens or underscores and start with a letter or digit.")
    return value


def revision_code(value: str) -> str:
    if not isinstance(value, str) or not _REVISION.fullmatch(value.upper()) or not value.isascii():
        raise ExportNameError("Enter a revision as one letter and two digits, for example C00.")
    return value.upper()


def oracle_filename_fields(name: str) -> tuple[str, str]:
    match = _TSV.fullmatch(name)
    if match is None or not safe_filename(name, ".tsv"):
        return "", ""
    identifier, revision = match.groups()
    # Více revizních tokenů neumožňuje bezpečně odvodit projekt.
    if re.search(r"(?:^|_)[A-Z][0-9]{2}(?:_|$)", identifier, re.IGNORECASE | re.ASCII):
        return "", ""
    return (identifier if _PROJECT.fullmatch(identifier) else ""), revision.upper()


@dataclass(frozen=True)
class ExportProject:
    project_id: str
    oracle_revision: str

    def __post_init__(self) -> None:
        project_id(self.project_id)
        object.__setattr__(self, "oracle_revision", revision_code(self.oracle_revision))

    @classmethod
    def resolve(cls, filename: str, project: str | None = None, revision: str | None = None) -> "ExportProject":
        identifier, source_revision = oracle_filename_fields(filename)
        return cls(identifier if project is None else project.strip(),
                   source_revision if revision is None else revision.strip())


def _roots_label(roots: tuple[str, ...]) -> str:
    parts = tuple(re.sub(r"[^\w.-]+", "_", normalize_item(item)).strip("._") for item in roots)
    if not parts or not all(parts):
        raise ExportNameError("The selected assemblies cannot form a safe export filename.")
    return "_".join(parts)


def _checked_name(name: str, suffix: str = ".xlsx") -> str:
    if not safe_filename(name, suffix):
        raise ExportNameError(f"The export filename must be safe and at most {MAX_FILENAME_BYTES} UTF-8 bytes.")
    return name


def split_filename(project: ExportProject | None, roots: tuple[str, ...], full_bom_id: str | None) -> str:
    if project is not None:
        base = f"{project.project_id}_FULL_BOM_SPLIT" if full_bom_id is not None else (
            f"{project.project_id}_BOM_SPLIT_{_roots_label(roots)}"
        )
        return _checked_name(f"{base}_rev.{project.oracle_revision}.xlsx")
    if full_bom_id is not None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,49}", full_bom_id):
            raise ExportNameError("Invalid Full BOM output identifier.")
        return _checked_name(f"BOM_Sourcing_Split_{full_bom_id}_FULL_rev.A00.xlsx")
    return _checked_name(f"BOM_Sourcing_Split_{_roots_label(roots)}_rev.A00.xlsx")


def split_zip_filename(project: ExportProject | None) -> str:
    name = f"{project.project_id}_BOM_SPLIT_rev.{project.oracle_revision}" if project else "BOM_Sourcing_Split_rev.A00"
    return _checked_name(f"{name}.zip", ".zip")


@dataclass(frozen=True)
class WorkbookName:
    base: str
    revision: str
    extension: str
    revision_marker: str

    @property
    def requires_project(self) -> bool:
        # Staré názvy nemají povinná projektová metadata, i když zároveň
        # odpovídají novému formátu. Přítomná metadata se ověřují vždy.
        return _LEGACY_BASE.fullmatch(self.base) is None

    def next(self) -> tuple[str, str]:
        if self.revision[1:] == "99":
            raise ExportNameError("Revision 99 cannot be incremented.")
        revision = f"{self.revision[0]}{int(self.revision[1:]) + 1:02d}"
        return revision, _checked_name(f"{self.base}{self.revision_marker}{revision}{self.extension}")


def workbook_name(name: str) -> WorkbookName:
    match = _WORKBOOK.fullmatch(name)
    if not safe_filename(name, ".xlsx") or not match:
        raise ExportNameError("Choose a supported BOM Split workbook name ending in _rev.C00.xlsx or an equivalent revision.")
    base, revision, extension = match.groups()
    if not (_LEGACY_BASE.fullmatch(base) or _PROJECT_BASE.fullmatch(base)):
        raise ExportNameError("Choose a supported BOM Split workbook name.")
    return WorkbookName(base, revision, extension, name[len(base):len(base) + 5])
