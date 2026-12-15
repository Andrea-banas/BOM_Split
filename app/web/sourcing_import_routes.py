"""Private Excel upload, read-only preview and confirmed sourcing import."""

import json
import sqlite3
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from pathlib import Path
from time import time
from uuid import UUID, uuid4
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from flask import abort, current_app, redirect, render_template, request, url_for
from openpyxl.utils.exceptions import InvalidFileException

from ..core.database import ImportSnapshotChanged, ItemBatchWriteError
from ..core.revision_xlsx import RevisionXlsxError
from ..core.sourcing_db_import import SOURCING_IMPORT_LIMITS, prepare_sourcing_import, sourcing_import_sheets
from ..core.sourcing_import import SourcingImportError, import_sourcing_xlsx
from .revision_storage import _safe_filename
from .sourcing_validation import sourcing_database_is_writable
from .upload_storage import UploadBusy, UploadDirectoryStore, UploadError

IMPORT_NAMESPACE = ".sourcing-imports"
IMPORT_MAX_BYTES = SOURCING_IMPORT_LIMITS.xlsx_bytes
IMPORT_ENDPOINTS = frozenset({"sourcing_import", "sourcing_import_session"})


@dataclass(frozen=True)
class ImportReceipt:
    filename: str
    digest: str
    sheets: dict[str, tuple[int, int]]
    expires_at: float
    sheet: str | None = None
    snapshot: str | None = None
    preview_id: str | None = None


class SourcingImportStore(UploadDirectoryStore[ImportReceipt]):
    @staticmethod
    def _read_receipt(directory: Path) -> ImportReceipt | None:
        path = directory / "receipt.json"
        if path.is_symlink() or directory.resolve() != directory:
            return None
        try:
            return ImportReceipt(**json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None

    @staticmethod
    def write_receipt(directory: Path, receipt: ImportReceipt) -> None:
        temporary = directory / ".receipt.tmp"
        temporary.unlink(missing_ok=True)
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(asdict(receipt), file)
        temporary.replace(directory / "receipt.json")

    def save(self, actor: str, filename: str, content: bytes, sheets: dict[str, tuple[int, int]]) -> UUID:
        owner = self._owner_directory(actor)
        owner.mkdir(mode=0o700, exist_ok=True)
        if owner.is_symlink() or owner.resolve() != owner:
            raise OSError("Invalid sourcing import owner directory")
        for _ in range(16):
            upload_id = uuid4()
            with self._upload_lock(upload_id) as acquired:
                if not acquired:
                    continue
                staging = owner / f".pending-{upload_id}"
                staging.mkdir(mode=0o700)
                try:
                    with (staging / "source.xlsx").open("xb") as file:
                        file.write(content)
                    self.write_receipt(staging, ImportReceipt(
                        filename, sha256(content).hexdigest(), sheets, time() + self.ttl_seconds,
                    ))
                    staging.rename(owner / str(upload_id))
                finally:
                    self._delete(staging)
                return upload_id
        raise UploadBusy("Import storage is busy. Please try again.")

    @staticmethod
    def read_content(directory: Path, receipt: ImportReceipt) -> bytes:
        path = directory / "source.xlsx"
        if path.is_symlink() or not path.is_file():
            raise UploadError("The uploaded workbook is unavailable. Upload it again.")
        with path.open("rb") as file:
            content = file.read(IMPORT_MAX_BYTES + 1)
        if len(content) > IMPORT_MAX_BYTES or sha256(content).hexdigest() != receipt.digest:
            raise UploadError("The uploaded workbook changed. Upload it again.")
        return content


def sourcing_import_page(*, status: int = 200, **context):
    return render_template(
        "bom_split/sourcing_import.html",
        parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
        **context,
    ), status


def _inspect(content: bytes) -> dict[str, tuple[int, int]]:
    try:
        return sourcing_import_sheets(content)
    except SourcingImportError as error:
        raise UploadError(str(error)) from error
    except RevisionXlsxError as error:
        message = ("The workbook exceeds the archive or worksheet limits." if error.code == "xlsx_limit"
                   else "The workbook contains unsafe or invalid XLSX data.")
        raise UploadError(message) from error
    except (BadZipFile, ParseError, InvalidFileException, OSError, ValueError, TypeError,
            KeyError, AttributeError, RuntimeError, OverflowError) as error:
        raise UploadError("Choose a valid, unencrypted XLSX workbook.") from error


def register_sourcing_import_routes(blueprint, actor_for_request, csrf_token, check_csrf, get_database,
                                    can_edit, get_store) -> None:
    @blueprint.route("/sourcing/import", methods=["GET", "POST"])
    @blueprint.route("/sourcing/import/<uuid:upload_id>", methods=["GET", "POST"], endpoint="sourcing_import_session")
    def sourcing_import(upload_id: UUID | None = None):
        actor = actor_for_request()
        if not can_edit(actor):
            abort(403)
        if request.method == "POST":
            check_csrf()
        token = csrf_token()
        context = {"csrf_token": token, "upload_id": upload_id}
        try:
            database = get_database()
            if not sourcing_database_is_writable(database.path):
                abort(403, description="The sourcing database is read-only.")
            store = get_store()
            if upload_id is None:
                if request.method == "GET":
                    return sourcing_import_page(**context)
                files = list(request.files.items(multi=True))
                if len(files) != 1 or files[0][0] != "sourcing_xlsx":
                    raise UploadError("Choose exactly one XLSX workbook.")
                upload = files[0][1]
                if not _safe_filename(upload.filename or "", ".xlsx"):
                    raise UploadError("Choose a workbook with a safe .xlsx file name.")
                content = upload.stream.read(IMPORT_MAX_BYTES + 1)
                if len(content) > IMPORT_MAX_BYTES:
                    return sourcing_import_page(status=413, error="Choose an XLSX of at most 8 MiB.", **context)
                new_id = store.save(actor, upload.filename, content, _inspect(content))
                return redirect(url_for(".sourcing_import_session", upload_id=new_id), code=303)

            with store.open_upload(actor, upload_id) as opened:
                if opened is None:
                    abort(404)
                directory, receipt = opened
                context["receipt"] = receipt
                automatic = request.method == "GET" and len(receipt.sheets) == 1
                if request.method == "GET" and not automatic:
                    return sourcing_import_page(**context)
                action = "preview" if automatic else request.form.get("action")
                if action == "cancel":
                    store.retire_replaced_upload(directory)
                    return redirect(url_for(".sourcing_catalog"), code=303)
                if action not in {"preview", "import"}:
                    raise UploadError("Choose Preview or Import.")
                sheet = next(iter(receipt.sheets)) if automatic else (
                    request.form.get("sheet") if action == "preview" else receipt.sheet
                )
                if sheet not in receipt.sheets:
                    raise UploadError("Choose a sheet with the required sourcing columns.")
                if action == "import" and (not receipt.preview_id or not receipt.snapshot
                                           or request.form.get("preview_id") != receipt.preview_id):
                    context["receipt"] = replace(receipt, preview_id=None, snapshot=None)
                    return sourcing_import_page(status=409, error="Create a new preview before importing.", **context)

                content = store.read_content(directory, receipt)
                workbook = import_sourcing_xlsx(
                    content, sheet_name=sheet, bounds=receipt.sheets[sheet], literal_only=True, filename=receipt.filename,
                )
                prepared = prepare_sourcing_import(workbook, english=True)
                if time() >= receipt.expires_at:
                    store.retire_replaced_upload(directory)
                    abort(404)
                if action == "preview":
                    plan, snapshot = database.preview_import(prepared.valid_items)
                    ready = bool(prepared.loaded and not prepared.invalid_rows and not plan.conflicts)
                    receipt = replace(receipt, sheet=sheet, snapshot=snapshot if ready else None,
                                      preview_id=uuid4().hex if ready else None)
                    store.write_receipt(directory, receipt)
                    context.update(receipt=receipt, prepared=prepared, plan=plan)
                    return sourcing_import_page(**context)

                if not prepared.loaded or prepared.invalid_rows:
                    raise UploadError("The selected sheet is invalid. Create a new preview.")
                result = database.import_batch(
                    prepared.valid_items, actor=actor, source=f"Excel import: {receipt.filename} [{sheet}]",
                    expected_snapshot=receipt.snapshot,
                )
                if result.conflicts:
                    raise ImportSnapshotChanged()
                try:
                    store.retire_replaced_upload(directory)
                except OSError:
                    current_app.logger.warning("BOM Split could not remove a completed sourcing upload.")
                return sourcing_import_page(inserted=result.inserted, **context)
        except ImportSnapshotChanged:
            if context.get("receipt"):
                context["receipt"] = replace(context["receipt"], preview_id=None, snapshot=None)
            return sourcing_import_page(status=409, error="Sourcing changed after preview. Create a new preview.", **context)
        except ItemBatchWriteError as error:
            return sourcing_import_page(
                status=503, error=f"Item {error.item_key} could not be saved. No items were imported.", **context,
            )
        except UploadBusy as error:
            return sourcing_import_page(status=409, error=str(error), **context)
        except (UploadError, SourcingImportError) as error:
            return sourcing_import_page(status=400, error=str(error), **context)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, RuntimeError, BadZipFile, ParseError):
            current_app.logger.warning("BOM Split could not complete a sourcing workbook import.")
            return sourcing_import_page(status=503, error="The sourcing import is unavailable.", **context)
