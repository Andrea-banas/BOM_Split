"""Soukromé vstupy a výsledky BOM Revision, vázané na životnost uploadu."""

import json
import ntpath
import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import time
from typing import BinaryIO
from unicodedata import category
from uuid import UUID
from zipfile import BadZipFile, ZipFile

from werkzeug.datastructures import FileStorage

from ..core.revision_export import _publish_directory, export_bom_revision, log_publication_failure
from ..core.export_naming import ExportProject
from ..core.revision_input import RevisionIssue
from ..core.revision_xlsx import RevisionInputLimits
from .diagnostics import input_error
from .upload_storage import UploadBusy, UploadDirectoryStore, UploadError, UploadTooLarge
from .workbook_exports import ExportExpired

REPORT_NAME = "Revision_Report.xlsx"
ZIP_NAME = "BOM_Revision.zip"
MAX_BATCH_BYTES = 192 * 1024**2
MAX_BATCH_UNPACKED = 512 * 1024**2
MAX_WORKBOOKS = 12
_BAD_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


@dataclass(frozen=True)
class RevisionFile:
    name: str
    size: int
    digest: str


@dataclass(frozen=True)
class RevisionReceipt:
    files: tuple[RevisionFile, ...]
    expires_at: float


@dataclass(frozen=True)
class RevisionDownload:
    name: str
    changes: int
    cleared_revisions: int


@dataclass(frozen=True)
class RevisionPublication:
    workbooks: tuple[RevisionDownload, ...]

    @property
    def changes(self) -> int:
        return sum(entry.changes for entry in self.workbooks)

    @property
    def cleared_revisions(self) -> int:
        return sum(entry.cleared_revisions for entry in self.workbooks)


def _windows_reserved(name: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def _safe_filename(name: str, suffix: str) -> bool:
    return (
        bool(name) and name == name.strip() and len(name.encode("utf-8")) <= 240
        and not _BAD_NAME.search(name) and not any(category(character) == "Cf" for character in name)
        and Path(name).suffix.lower() == suffix and not _windows_reserved(name)
    )


def _read_file(stream: BinaryIO, limit: int, target: BinaryIO | None = None) -> tuple[int, str]:
    digest = sha256()
    size = 0
    while chunk := stream.read(64 * 1024):
        size += len(chunk)
        if size > limit:
            raise UploadTooLarge(input_error("A file or the batch exceeds the upload size limit.",
                                            found=f"At least {size} bytes", expected=f"At most {limit} bytes for this file",
                                            remedy="Choose fewer or smaller files and upload them again."))
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    return size, digest.hexdigest()


class RevisionStore(UploadDirectoryStore[RevisionReceipt]):
    @staticmethod
    def project_override(directory: Path) -> ExportProject | None:
        path = directory / "project.json"
        if path.is_symlink():
            raise OSError("Invalid revision project settings.")
        try:
            return ExportProject(**json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None

    @staticmethod
    def save_project(directory: Path, project: ExportProject) -> None:
        # Volající drží zámek uploadu. Hotový soubor nahradí předchozí stav najednou.
        pending = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", prefix=".project-", dir=directory,
                                    delete=False) as stream:
                pending = Path(stream.name)
                json.dump(asdict(project), stream)
            pending.replace(directory / "project.json")
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)

    def __init__(
        self, directory: Path, ttl_seconds: int, limits: RevisionInputLimits, *,
        max_workbooks: int, max_bytes: int, max_unpacked: int,
    ) -> None:
        super().__init__(directory, ttl_seconds)
        self.limits = limits
        self.max_workbooks = max_workbooks
        self.max_bytes = max_bytes
        self.max_unpacked = max_unpacked

    def save_batch(self, actor: str, attempt: UUID, oracle: FileStorage, history: list[FileStorage]) -> UUID:
        if not 1 <= len(history) <= self.max_workbooks:
            raise UploadError(input_error("Invalid number of previous workbooks.", found=len(history),
                                          expected=f"1 to {self.max_workbooks}",
                                          remedy="Select the previous workbooks in the XLSX upload area."))
        for index, file in enumerate((oracle, *history)):
            suffix = ".tsv" if index == 0 else ".xlsx"
            if not _safe_filename(file.filename or "", suffix):
                name = PureWindowsPath(file.filename or "").name
                raise UploadError(input_error(f"Choose a {suffix} file with a safe file name.", found=name,
                                              expected=f"A plain filename ending in {suffix}",
                                              remedy="Select a local Oracle TSV or original BOM Split workbook."))

        owner = self._owner_directory(actor)
        owner.mkdir(mode=0o700, exist_ok=True)
        if owner.resolve() != owner or not owner.is_dir():
            raise OSError("Invalid revision owner directory")
        # Každé zobrazení formuláře vydá nový nonce. Stejný POST se stejným vlastníkem znovu spočítá stejné ID.
        digest = sha256(bytes.fromhex(owner.name) + attempt.bytes).digest()
        upload_id = UUID(bytes=digest[:16], version=4)
        with self._upload_lock(upload_id) as acquired:
            if not acquired:
                raise UploadBusy("This revision request is already being processed.")
            final = owner / str(upload_id)
            if final.is_symlink():
                raise OSError("Invalid revision directory")
            existing = self._read_receipt(final)
            if existing is not None:
                if existing.expires_at <= time():
                    raise UploadError("This upload expired. Choose the files again.")
                files = (oracle, *history)
                if tuple(file.filename for file in files) != tuple(entry.name for entry in existing.files) or any(
                    _read_file(file.stream, entry.size) != (entry.size, entry.digest)
                    for file, entry in zip(files, existing.files, strict=True)
                ):
                    raise UploadError("These files differ from the original upload. Use a fresh upload form.")
                return upload_id
            pending = owner / f".pending-{upload_id}"
            if pending.is_symlink():
                raise OSError("Invalid staging directory")
            self._delete(pending)
            pending.mkdir(mode=0o700)
            try:
                receipts = []
                remaining = self.max_bytes
                for index, file in enumerate((oracle, *history)):
                    name = file.filename
                    assert name is not None
                    folder = pending / str(index)
                    folder.mkdir(mode=0o700)
                    limit = self.limits.tsv_bytes if index == 0 else self.limits.xlsx_bytes
                    with (folder / name).open("xb") as target:
                        try:
                            size, checksum = _read_file(file.stream, min(limit, remaining), target)
                        except UploadTooLarge as error:
                            raise UploadTooLarge(f"{name}: {error}") from None
                    if not size:
                        raise UploadError(input_error(f"The file '{name}' is empty.", found="0 bytes",
                                                      expected="An exported file containing BOM data",
                                                      remedy="Use the original export or export the BOM again."))
                    remaining -= size
                    receipts.append(RevisionFile(name, size, checksum))
                receipt = RevisionReceipt(tuple(receipts), time() + self.ttl_seconds)
                (pending / "receipt.json").write_text(json.dumps(asdict(receipt)), encoding="utf-8")
                _publish_directory(pending, final)
            finally:
                self._delete(pending)
        return upload_id

    @staticmethod
    def _read_receipt(directory: Path) -> RevisionReceipt | None:
        metadata = directory / "receipt.json"
        if directory.is_symlink() or metadata.is_symlink():
            return None
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        files = tuple(RevisionFile(**entry) for entry in data["files"])
        if len(files) < 2 or any(
            not _safe_filename(entry.name, ".tsv" if index == 0 else ".xlsx")
            for index, entry in enumerate(files)
        ):
            raise ValueError("Invalid revision receipt")
        return RevisionReceipt(files, data["expires_at"])

    def checked_inputs(
        self, directory: Path, receipt: RevisionReceipt, *, issues: list[RevisionIssue] | None = None,
    ) -> tuple[Path | None, ...]:
        paths = []
        expanded = 0
        for index, entry in enumerate(receipt.files):
            folder = directory / str(index)
            path = folder / entry.name
            try:
                if folder.is_symlink() or path.is_symlink() or not path.is_file():
                    raise OSError
                with path.open("rb") as stream:
                    file_info = _read_file(stream, entry.size)
                if file_info != (entry.size, entry.digest):
                    raise OSError
            except (OSError, UploadTooLarge):
                message = "The uploaded file changed or is no longer available."
                if issues is None:
                    raise UploadError(message + " Start a new revision.") from None
                issues.append(RevisionIssue("input_changed", message, workbook=entry.name if index else None,
                                            source=None if index else entry.name, user_reason=message,
                                            remedy="Upload the original inputs again in a new revision."))
                paths.append(None)
                continue
            if index:
                # Neplatný ZIP popíše validátor. Součet deklarovaných velikostí omezí dávku před rozbalováním.
                try:
                    with ZipFile(path) as archive:
                        expanded += sum(member.file_size for member in archive.infolist())
                except BadZipFile:
                    pass
                if expanded > self.max_unpacked:
                    raise UploadTooLarge(input_error("The workbooks exceed the combined expanded-size limit.",
                                                     file=entry.name, found=f"{expanded} bytes so far",
                                                     expected=f"At most {self.max_unpacked} bytes in total",
                                                     remedy="Split the workbooks into smaller revision batches."))
            paths.append(path)
        return tuple(paths)


def published_revision(directory: Path) -> RevisionPublication | None:
    result = directory / "result"
    metadata = result / "manifest.json"
    if result.is_symlink() or metadata.is_symlink():
        return None
    try:
        data = json.loads(metadata.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    workbooks = tuple(RevisionDownload(**entry) for entry in data)
    if not workbooks or any(not _safe_filename(entry.name, ".xlsx") for entry in workbooks):
        return None
    files = (result / REPORT_NAME, result / ZIP_NAME, *(result / entry.name for entry in workbooks))
    if any(path.is_symlink() or not path.is_file() for path in files):
        return None
    return RevisionPublication(workbooks)


def generate_revision(
    store: RevisionStore, directory: Path, receipt: RevisionReceipt, database: Path,
) -> tuple[RevisionPublication | None, tuple[RevisionIssue, ...], tuple[RevisionIssue, ...]]:
    """Připojí ZIP a seznam výstupů, než se pod zámkem zpřístupní celá dávka."""
    if time() >= receipt.expires_at:
        raise ExportExpired
    if existing := published_revision(directory):
        return existing, (), ()
    oracle, *history = store.checked_inputs(directory, receipt)
    assert oracle is not None and all(path is not None for path in history)
    with TemporaryDirectory(prefix=".revision-", dir=directory, ignore_cleanup_errors=True) as temp:
        staged = Path(temp) / "ready"
        exported = export_bom_revision(oracle, history, database, staged, limits=store.limits,
                                       project_override=store.project_override(directory))
        if exported.issues:
            return None, exported.issues, exported.skipped
        assert exported.report_path is not None
        workbooks = tuple(
            RevisionDownload(entry.path.name, len(entry.events), sum(
                event.oracle_revision_changed and event.oracle_revision is None
                for event in entry.events
            ))
            for entry in exported.workbooks
        )
        with ZipFile(staged / ZIP_NAME, "x") as archive:
            for path in (*(entry.path for entry in exported.workbooks), exported.report_path):
                archive.write(path, path.name)
        (staged / "manifest.json").write_text(json.dumps([asdict(entry) for entry in workbooks]), encoding="utf-8")
        store.checked_inputs(directory, receipt)
        if time() >= receipt.expires_at:
            raise ExportExpired
        try:
            _publish_directory(staged, directory / "result")
        except FileExistsError:
            return None, (RevisionIssue("output_collision", "Cílový adresář dávky již existuje."),), ()
        except OSError as error:
            log_publication_failure(error, "web.batch_publication")
            return None, (RevisionIssue("publication_failed", "Adresář dávky nelze atomicky zveřejnit."),), ()
    return RevisionPublication(workbooks), (), ()
