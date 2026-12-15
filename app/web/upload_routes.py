"""Krok Upload v portálu a správa životnosti uložených souborů."""

import sqlite3
from contextlib import ExitStack, nullcontext
from os import fstat
from pathlib import Path
from typing import Callable
from uuid import UUID
from zipfile import BadZipFile

import click
from flask import Blueprint, Response, abort, current_app, redirect, render_template, request, send_file, url_for
from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException
from werkzeug.exceptions import RequestEntityTooLarge

from ..core.bom_export import BomExportCellError
from ..core.bom_import import import_bom
from ..core.cost_export import CostDataError, CostExportError
from ..core.cost_lookup import UnitCostValidationError
from ..core.cost_scope import CostScopeError
from ..core.database import ItemDatabase, ItemVersionConflict
from ..core.export_naming import ExportNameError, ExportProject, oracle_filename_fields, split_zip_filename
from ..core.item_normalization import normalize_item
from ..core.sourcing_editor import DuplicateSourcingItemError, SourcingEditValidationError
from ..core.sourcing_lookup import ALLOWED_SOURCING
from ..core.revision_xlsx import RevisionInputLimits

from .diagnostics import input_error, sourcing_form_error
from .assembly_groups import GroupDraft, GroupEditError, confirm_full_bom, edit_groups, expected_name
from .sourcing_routes import SOURCING_ENDPOINTS
from .sourcing_import_routes import (
    IMPORT_MAX_BYTES, IMPORT_NAMESPACE, SourcingImportStore, register_sourcing_import_routes, sourcing_import_page,
)
from .sourcing_validation import (
    MetadataSelectionError, SourcingBatchError, SourcingStateConflict, build_sourcing_report, repair_sourcing,
    save_sourcing_batch,
    sourcing_database_is_writable,
)
from .revision_storage import MAX_BATCH_BYTES, MAX_BATCH_UNPACKED, MAX_WORKBOOKS, RevisionStore
from .upload_storage import UploadBusy, UploadError, UploadReceipt, UploadStore, UploadTooLarge
from .workbook_exports import ExportExpired, generate_export, published_workbooks

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_MAX_BYTES = 25 * 1024 * 1024
_MULTIPART_OVERHEAD = 64 * 1024
_REVISION_NAMESPACE = ".revisions"
_REVISION_ENDPOINTS = {
    "revision_upload", "revision_validation", "revision_cancel", "revision_results", "revision_download",
    "revision_download_report", "revision_download_zip",
}
_PRIVATE_ENDPOINTS = SOURCING_ENDPOINTS | _REVISION_ENDPOINTS | {
    "upload", "replace_upload", "upload_receipt", "remove_upload", "assembly_groups", "sourcing_validation",
    "export_results", "download_workbook", "download_zip",
}


def _price_error(error: UnitCostValidationError, filename: str) -> str:
    conflicts = [input_error(
        "Conflicting Unit Cost values.", file=filename, item=entry.item,
        found=", ".join(f"{price.price} ({', '.join(price.locations)})" for price in entry.candidates), expected="One distinct Unit Cost",
        remedy="Check all Unit Cost entries for this Item in Oracle and export consistent prices.",
    ) for entry in error.conflicts]
    invalid = [input_error(
        "Invalid Unit Cost.", file=filename, row=entry.line_number, item=entry.item, cell=entry.cell,
        found=entry.value, expected="A finite decimal price or an empty cell",
        remedy="Correct the Unit Cost in Oracle, or leave it blank if no price exists.",
    ) for entry in error.invalid_prices]
    return " ".join(conflicts + invalid)


def _positive_int(key: str, default: int) -> int:
    value = current_app.config.get(key, default)
    if type(value) is not int or value <= 0:
        raise UploadError("The upload limits are not configured correctly.")
    return value


def _store() -> UploadStore:
    value = current_app.config.get("BOM_SPLIT_UPLOAD_DIR")
    deployment = current_app.config.get("BOM_SPLIT_DEPLOYMENT_ROOT", current_app.root_path)
    if any(not isinstance(path, (str, Path)) or not Path(path).is_absolute() for path in (value, deployment)):
        raise UploadError("Configure an absolute path for private upload storage.")
    directory = Path(value).resolve()
    protected = [_PROJECT_ROOT, Path(deployment).resolve()]
    if current_app.static_folder:
        protected.append(Path(current_app.static_folder).resolve())
    if any(directory.is_relative_to(path) or path.is_relative_to(directory) for path in protected):
        raise UploadError("Upload storage must be outside the deployment and static directories.")
    if not directory.is_dir():
        raise UploadError("Private upload storage is unavailable. Contact your administrator.")
    return UploadStore(
        directory,
        _positive_int("BOM_SPLIT_UPLOAD_MAX_BYTES", _DEFAULT_MAX_BYTES),
        _positive_int("BOM_SPLIT_UPLOAD_TTL_SECONDS", 3600),
    )


def _revision_store(base: UploadStore | None = None) -> RevisionStore:
    base = base or _store()
    directory = base.directory / _REVISION_NAMESPACE
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.resolve() != directory or not directory.is_dir():
        raise UploadError("Private revision storage is unavailable.")
    return RevisionStore(
        directory, base.ttl_seconds,
        RevisionInputLimits(tsv_bytes=base.max_bytes,
                            xlsx_bytes=_positive_int("BOM_SPLIT_REVISION_XLSX_MAX_BYTES", 64 * 1024**2)),
        max_workbooks=_positive_int("BOM_SPLIT_REVISION_MAX_WORKBOOKS", MAX_WORKBOOKS),
        max_bytes=_positive_int("BOM_SPLIT_REVISION_MAX_BYTES", MAX_BATCH_BYTES),
        max_unpacked=_positive_int("BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES", MAX_BATCH_UNPACKED),
    )


def _sourcing_import_store(base: UploadStore | None = None) -> SourcingImportStore:
    base = base or _store()
    directory = base.directory / IMPORT_NAMESPACE
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.resolve() != directory or not directory.is_dir():
        raise UploadError("Private sourcing import storage is unavailable.")
    return SourcingImportStore(directory, base.ttl_seconds)


def stream_download(path: Path, mimetype: str, lease: ExitStack) -> Response:
    stream = lease.enter_context(path.open("rb"))
    response = send_file(stream, mimetype=mimetype, as_attachment=True, download_name=path.name)
    response.content_length = fstat(stream.fileno()).st_size
    # WSGI při dokončení nebo přerušení streamu zavře soubor i zámek uploadu.
    response.direct_passthrough = False
    response.call_on_close(lease.pop_all().close)
    return response


def register_upload_routes(
    blueprint: Blueprint,
    current_actor: Callable[[], str],
    get_csrf_token: Callable[[], str],
    check_csrf: Callable[[], None],
    get_sourcing_database: Callable[[], ItemDatabase],
    can_edit_sourcing: Callable[[str], bool],
) -> None:
    def page(
        *, error: str | None = None, status: int = 200, receipt: UploadReceipt | None = None,
        upload_id: UUID | None = None, token: str | None = None,
        replacing: UploadReceipt | None = None, draft: GroupDraft | None = None,
    ) -> tuple[str, int]:
        return render_template(
            "bom_split/upload.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            error=error, receipt=receipt, upload_id=upload_id, csrf_token=token, replacing=replacing, draft=draft,
        ), status

    @blueprint.url_value_preprocessor
    def limit_multipart(endpoint: str | None, values: dict | None) -> None:
        # Nastavíme limit před případnou kontrolou CSRF v portálu, která může načíst formulář.
        name = (endpoint or "").rpartition(".")[2]
        if request.method != "POST" or name not in _PRIVATE_ENDPOINTS:
            return
        configured = current_app.config.get("BOM_SPLIT_UPLOAD_MAX_BYTES", _DEFAULT_MAX_BYTES)
        limit = (configured if type(configured) is int and configured > 0 else _DEFAULT_MAX_BYTES) + _MULTIPART_OVERHEAD
        max_parts = 8
        if name == "revision_upload":
            try:
                limit = _positive_int("BOM_SPLIT_REVISION_MAX_BYTES", MAX_BATCH_BYTES) + _MULTIPART_OVERHEAD
                max_parts = _positive_int("BOM_SPLIT_REVISION_MAX_WORKBOOKS", MAX_WORKBOOKS) + 3
            except UploadError as error:
                abort(503, description=str(error))
        if name in SOURCING_ENDPOINTS | {"assembly_groups", "sourcing_validation", "revision_validation", "revision_cancel"}:
            limit = _MULTIPART_OVERHEAD
        if name in {"sourcing_validation", "revision_validation"}:
            limit = 1024 * 1024
        if name == "sourcing_import":
            limit = IMPORT_MAX_BYTES + _MULTIPART_OVERHEAD
        if name in {"sourcing_state", "sourcing_catalog"}:
            max_parts = 104
        existing_limit = request.max_content_length
        request.max_content_length = limit if existing_limit is None else min(existing_limit, limit)
        parts_limit = request.max_form_parts
        request.max_form_parts = max_parts if parts_limit is None else min(parts_limit, max_parts)

    @blueprint.after_request
    def private_upload_response(response: Response) -> Response:
        if (request.endpoint or "").rpartition(".")[2] in _PRIVATE_ENDPOINTS:
            response.cache_control.no_store = True
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @blueprint.errorhandler(RequestEntityTooLarge)
    def request_too_large(error: RequestEntityTooLarge) -> tuple[str, int]:
        name = (request.endpoint or "").rpartition(".")[2]
        if name == "sourcing_import":
            return sourcing_import_page(status=413, error="Choose an XLSX of at most 8 MiB.",
                                        csrf_token=get_csrf_token())
        if name in SOURCING_ENDPOINTS:
            return "The sourcing request is too large.", 413
        if name == "revision_upload":
            return render_template(
                "bom_split/revision_upload.html",
                parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
                error="The revision upload exceeds the request limit. Choose fewer or smaller files.",
            ), 413
        if name in _REVISION_ENDPOINTS:
            return "The revision request is too large.", 413
        if name in {"assembly_groups", "sourcing_validation"}:
            return page(error="The workflow request is too large.", status=413)
        return page(error="The upload exceeds the request limit. Choose a single TSV within the size limit.", status=413)

    @blueprint.route("/new/upload", methods=["GET", "POST"])
    @blueprint.route("/new/upload/<uuid:upload_id>/change", methods=["GET", "POST"], endpoint="replace_upload")
    def upload(upload_id: UUID | None = None) -> Response | tuple[str, int]:
        if request.method == "POST":
            check_csrf()
        token = get_csrf_token()
        try:
            store = _store()
        except UploadError as error:
            return page(error=str(error), status=503)
        except (OSError, RuntimeError, ValueError):
            return page(error="Private upload storage is unavailable. Contact your administrator.", status=503)
        actor = current_actor()
        try:
            with (store.open_upload(actor, upload_id) if upload_id is not None else nullcontext()) as original:
                context = {"token": token}
                if upload_id is not None:
                    if original is None:
                        abort(404)
                    directory, receipt = original
                    draft = GroupDraft.read(directory)
                    context.update(upload_id=upload_id, replacing=receipt, draft=draft)
                if request.method == "GET":
                    return page(**context)
                if original is not None and request.form.get("version") != str(draft.version):
                    return page(error="The assembly groups changed. Review them before replacing this file.",
                                status=409, **context)
                files = list(request.files.items(multi=True))
                if len(files) != 1 or files[0][0] != "oracle_tsv":
                    return page(error="Choose exactly one Oracle TSV.", status=400, **context)
                file = files[0][1]
                try:
                    new_id = store.save(actor, file.filename or "", file.stream)
                except UploadTooLarge as error:
                    return page(error=str(error), status=413, **context)
                except UploadError as error:
                    return page(error=str(error), status=400, **context)
                if original is not None:
                    try:
                        store.retire_replaced_upload(directory)
                    except OSError:
                        try:
                            store.remove(actor, new_id)
                        except (OSError, UploadError):
                            current_app.logger.warning("BOM Split could not roll back a replacement upload.")
                        raise
        except UploadBusy as error:
            return page(error=str(error), status=409)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return page(error="Private upload storage is unavailable. Contact your administrator.", status=503)
        return redirect(url_for(".assembly_groups", upload_id=new_id), code=303)

    @blueprint.get("/new/upload/<uuid:upload_id>")
    def upload_receipt(upload_id: UUID) -> tuple[str, int]:
        token = get_csrf_token()
        try:
            receipt = _store().get(current_actor(), upload_id)
        except UploadBusy as error:
            return page(error=str(error), status=409)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return page(error="The upload could not be opened. Contact your administrator.", status=503)
        if receipt is None:
            abort(404)
        return page(receipt=receipt, upload_id=upload_id, token=token)

    @blueprint.post("/new/upload/<uuid:upload_id>/remove")
    def remove_upload(upload_id: UUID) -> Response | tuple[str, int]:
        check_csrf()
        try:
            removed = _store().remove(current_actor(), upload_id)
        except UploadBusy as error:
            return page(error=str(error), status=409)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return page(error="The upload could not be removed. Contact your administrator.", status=503)
        if not removed:
            abort(404)
        return redirect(url_for(".upload"), code=303)

    @blueprint.route("/new/upload/<uuid:upload_id>/groups", methods=["GET", "POST"])
    def assembly_groups(upload_id: UUID) -> Response | tuple[str, int]:
        show_full_bom = request.args.get("mode") == "full"
        if request.method == "POST":
            check_csrf()
        show_groups = request.args.get("mode") == "groups"
        token = get_csrf_token()
        error = None
        status = 200
        try:
            with _store().open_upload(current_actor(), upload_id) as opened:
                if opened is None:
                    abort(404)
                directory, receipt = opened
                source = directory / "oracle.tsv"
                if source.is_symlink() or not source.is_file():
                    abort(404)
                bom = import_bom(source)
                draft = GroupDraft.read(directory)
                project_fields = ((draft.project.project_id, draft.project.oracle_revision) if draft.project else
                                  oracle_filename_fields(receipt.filename))
                if request.method == "POST":
                    if request.form.getlist("version") != [str(draft.version)]:
                        error, status = "The groups changed in another request. Review the current selection.", 409
                    else:
                        try:
                            action = request.form.get("action", "")
                            if action == "full":
                                raise GroupEditError("Open Full BOM Split and confirm the included assemblies.")
                            project = None
                            if action in {"confirm", "confirm_full"}:
                                submitted = [request.form.getlist(field) for field in ("project_id", "oracle_revision")]
                                if any(len(values) > 1 for values in submitted):
                                    raise GroupEditError("Submit one Project ID and one Oracle revision.")
                                project_fields = tuple(values[0] if values else default
                                                       for values, default in zip(submitted, project_fields, strict=True))
                                project = ExportProject.resolve(receipt.filename, *project_fields)
                            if show_full_bom:
                                if request.args.getlist("mode") != ["full"] or request.form.getlist("action") != ["confirm_full"]:
                                    raise GroupEditError("Confirm the included assemblies using Full BOM Split.")
                                updated = confirm_full_bom(
                                    draft, bom, project, request.form.getlist("item"),
                                )
                            else:
                                updated = edit_groups(
                                    draft, bom, action, request.form.get("target", ""),
                                    request.form.get("source", ""), request.form.getlist("item"),
                                    project=project,
                                )
                        except (GroupEditError, ExportNameError) as failure:
                            error, status = f"{receipt.filename}: {failure}", 400
                        else:
                            if not (draft.confirmed and updated.confirmed
                                    and updated.to_assembly_groups() == draft.to_assembly_groups()):
                                updated.write(directory)
                            if updated.confirmed:
                                return redirect(url_for(".sourcing_validation", upload_id=upload_id), code=303)
                            return redirect(url_for(".assembly_groups", upload_id=upload_id, mode="groups"), code=303)
        except UploadBusy as failure:
            return page(error=str(failure), status=409)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return page(error="The assembly groups are unavailable. Contact your administrator.", status=503)
        root_rows = [(index, normalize_item(row.item), row.values[2], row.line_number)
                     for index, row in enumerate(bom.rows) if row.level == 1]
        roots = [(item, description) for _, item, description, _ in root_rows]
        ambiguous_lines: dict[str, list[int]] = {item: [] for item in receipt.ambiguous_roots}
        for _, item, _, line in root_rows:
            if item in ambiguous_lines:
                ambiguous_lines[item].append(line)
        included_items = set(draft.full_bom.root_items) if draft.full_bom is not None else {item for item, _ in roots}
        try:
            preview_project = ExportProject.resolve(receipt.filename, *project_fields)
        except ExportNameError:
            preview_project = None
        previews = [expected_name(items, number, preview_project) if preview_project else None
                    for number, items in enumerate(draft.groups, start=1)]
        memberships: dict[str, list[int]] = {}
        for number, items in enumerate(draft.groups, start=1):
            for item in items:
                memberships.setdefault(item, []).append(number)
        return render_template(
            "bom_split/groups.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            csrf_token=token, upload_id=upload_id, receipt=receipt, roots=roots, descriptions=dict(roots),
            draft=draft, previews=previews, memberships=memberships, show_groups=show_groups,
            show_full_bom=show_full_bom, included_items=included_items,
            root_rows=root_rows, ambiguous_lines=ambiguous_lines,
            project_fields=project_fields,
            output_count=sum(bool(items) for items in draft.groups), error=error,
        ), status

    @blueprint.route("/new/upload/<uuid:upload_id>/validation", methods=["GET", "POST"])
    def sourcing_validation(upload_id: UUID) -> Response | tuple[str, int] | tuple[str, int, dict[str, str]]:
        post = request.method == "POST"
        if post:
            check_csrf()
        token = get_csrf_token()
        actor = current_actor()
        can_edit = can_edit_sourcing(actor)
        action = request.form.get("action") if post else None
        inline = post and request.headers.get("X-BOM-Row-Save") == "1"
        if action in {"repair", "save_all"} and not can_edit and not inline:
            abort(403)
        error, status = None, 200
        read_only = False
        report = None
        outcome = ""
        saved_key = None
        saved_keys: tuple[str, ...] = ()
        try:
            with _store().open_upload(actor, upload_id) as opened:
                if opened is None:
                    abort(404)
                directory, receipt = opened
                draft = GroupDraft.read(directory)
                if not draft.ready:
                    if post:
                        abort(409, description="Confirm the current assembly groups before validating sourcing.")
                    return redirect(url_for(".assembly_groups", upload_id=upload_id), code=303)
                source = directory / "oracle.tsv"
                if source.is_symlink() or not source.is_file():
                    abort(404)
                try:
                    database = get_sourcing_database()
                except ValueError as failure:
                    error, status = str(failure), 503
                else:
                    read_only = not sourcing_database_is_writable(database.path)
                    bom = import_bom(source)
                    groups = draft.to_assembly_groups()
                    report = build_sourcing_report(bom, groups, database)
                    if action == "snapshot" and inline:
                        outcome = "snapshot"
                    elif action in {"repair", "save_all"} and not can_edit:
                        error, status = "Sourcing editing permission is no longer available. No changes were saved.", 403
                    elif post and request.form.get("version") != str(draft.version):
                        error, status = "Assembly groups changed. Review the current validation result.", 409
                    elif action in {"repair", "save_all"} and read_only:
                        error, status = "The sourcing database is read-only. No changes were saved.", 503
                    elif action == "save_all":
                        try:
                            saved_keys = save_sourcing_batch(
                                database, report, request.form.get("changes", ""), actor=actor,
                                source="BOM Split sourcing validation",
                            )
                        except SourcingBatchError as failure:
                            error, status = str(failure), failure.status
                        else:
                            outcome = "saved"
                        report = build_sourcing_report(bom, groups, database)
                    elif action == "repair":
                        try:
                            saved = repair_sourcing(
                                database, report, request.form.get("item", ""), request.form.get("item_version"),
                                request.form.get("sourcing", ""), request.form.get("material_type", ""), actor,
                                request.form.get("metadata_line"),
                            )
                        except (SourcingStateConflict, DuplicateSourcingItemError, ItemVersionConflict, KeyError):
                            error, status = "Sourcing changed. Review the current values before saving.", 409
                            report = build_sourcing_report(bom, groups, database)
                        except SourcingEditValidationError:
                            error, status = sourcing_form_error(
                                    request.form.get("item", ""), request.form.get("sourcing", ""),
                                    request.form.get("material_type", ""),
                                    filename=receipt.filename,
                                ), 400
                        except MetadataSelectionError as failure:
                            error, status = str(failure), 400
                        except sqlite3.Error as failure:
                            if getattr(failure, "sqlite_errorcode", 0) & 0xFF != sqlite3.SQLITE_READONLY:
                                raise
                            read_only = True
                            error, status = "The sourcing database is read-only. No changes were saved.", 503
                        else:
                            if not inline:
                                return redirect(url_for(".sourcing_validation", upload_id=upload_id), code=303)
                            # Inline odpověď je nový snímek všech skupin, ne jen uložené položky.
                            report = build_sourcing_report(bom, groups, database)
                            outcome, saved_key = "saved", saved.item_key
                    elif action == "continue":
                        if inline:
                            error, status = "Choose a valid sourcing action.", 400
                        elif report.problems:
                            error, status = "Resolve all sourcing issues before exporting.", 409
                        else:
                            try:
                                batch = generate_export(directory, draft, report, receipt.expires_at)
                            except UnitCostValidationError as failure:
                                error, status = _price_error(failure, receipt.filename), 422
                            except CostScopeError as failure:
                                error, status = f"{receipt.filename}: {failure.user_reason} {failure.remedy}", 422
                            except BomExportCellError as failure:
                                error, status = input_error(
                                    failure.user_reason, file=receipt.filename, sheet=failure.sheet, cell=failure.cell,
                                    found=failure.found, expected=failure.expected,
                                    remedy="Check the field in the current Oracle export and correct it in Oracle.",
                                ), 422
                            except CostDataError as failure:
                                error, status = input_error(
                                    failure.reason, file=failure.workbook or (receipt.filename if failure.source else None),
                                    sheet=failure.sheet,
                                    cell=failure.cell, row=failure.row, item=failure.item, found=failure.found,
                                    expected=failure.expected, remedy=failure.remedy,
                                ), 422
                            except CostExportError:
                                error, status = "The workbooks could not be priced. Check the Unit Cost values, currency and price units in the Oracle TSV.", 422
                            except ExportExpired:
                                return page(error="This upload expired before the export completed. Upload the TSV again.", status=410)
                            except (OSError, ValueError, ArithmeticError, BadZipFile, InvalidFileException,
                                    IllegalCharacterError, SyntaxError, KeyError):
                                current_app.logger.warning("BOM Split could not generate the workbook batch.")
                                error, status = "The export failed. No workbooks were published. Try again or contact your administrator.", 503
                            else:
                                return redirect(url_for(".export_results", upload_id=upload_id, batch=batch), code=303)
                    elif post:
                        error, status = "Choose a valid sourcing action.", 400
        except UploadBusy as failure:
            return page(error=str(failure), status=409)
        except (OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, TypeError):
            return page(error="Sourcing validation is unavailable. Contact your administrator.", status=503)
        resolved = []
        if inline and report is not None:
            tracked = dict.fromkeys([*saved_keys, *request.form.getlist("tracked_item"), request.form.get("item")])
            resolved = [report.stored[key] for key in tracked if key in report.stored and key not in report.problems]
            outcome = outcome or "rejected"
        return render_template(
            "bom_split/sourcing_validation.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            csrf_token=token, upload_id=upload_id, receipt=receipt, version=draft.version, report=report,
            resolved=resolved, saved_key=saved_key, saved_keys=saved_keys, full_bom=draft.full_bom is not None,
            can_edit=can_edit, read_only=read_only, choices=sorted(ALLOWED_SOURCING),
            error=error,
        ), status, {"X-BOM-Sourcing-Response": outcome} if outcome else {}

    @blueprint.get("/new/upload/<uuid:upload_id>/export/<batch>")
    @blueprint.get("/new/upload/<uuid:upload_id>/export/<batch>/download/<int:number>", endpoint="download_workbook")
    @blueprint.get("/new/upload/<uuid:upload_id>/export/<batch>/download-all", endpoint="download_zip")
    def export_results(upload_id: UUID, batch: str, number: int | None = None) -> Response | tuple[str, int]:
        endpoint = (request.endpoint or "").rpartition(".")[2]
        try:
            with ExitStack() as lease:
                opened = lease.enter_context(_store().open_upload(current_actor(), upload_id))
                if opened is None:
                    abort(404)
                directory, _ = opened
                draft = GroupDraft.read(directory)
                files = published_workbooks(directory, draft, batch)
                if not files:
                    abort(404)
                if endpoint == "export_results":
                    return render_template(
                        "bom_split/export.html",
                        parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
                        upload_id=upload_id, batch=batch, full_bom=draft.full_bom is not None,
                        export_revision=draft.project.oracle_revision if draft.project else "A00",
                        workbooks=tuple((group.root_items, file) for group, file in
                                        zip(draft.to_assembly_groups(), files, strict=True)),
                    ), 200
                if endpoint == "download_zip":
                    if len(files) < 2:
                        abort(404)
                    path, mimetype = files[0].with_name(split_zip_filename(draft.project)), "application/zip"
                else:
                    if number is None or not 1 <= number <= len(files):
                        abort(404)
                    path = files[number - 1]
                    mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                return stream_download(path, mimetype, lease)
        except UploadBusy as failure:
            return page(error=str(failure), status=409)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return page(error="The export is unavailable. Contact your administrator.", status=503)

    @blueprint.cli.command("cleanup-uploads")
    def cleanup_uploads() -> None:
        """Odstraní expirované a osiřelé Oracle TSV ze soukromého úložiště."""
        try:
            store = _store()
            removed = store.cleanup()
            if (store.directory / _REVISION_NAMESPACE).exists():
                removed += _revision_store(store).cleanup()
            if (store.directory / IMPORT_NAMESPACE).exists():
                removed += _sourcing_import_store(store).cleanup()
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            raise click.ClickException("Upload cleanup failed. Check the private storage configuration.") from None
        click.echo(f"Expired or orphaned uploads removed: {removed}")

    register_sourcing_import_routes(
        blueprint, current_actor, get_csrf_token, check_csrf, get_sourcing_database, can_edit_sourcing,
        _sourcing_import_store,
    )
