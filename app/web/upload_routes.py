"""Krok Upload v portálu a správa životnosti uložených souborů."""

import sqlite3
from contextlib import nullcontext
from os import fstat
from pathlib import Path
from typing import Callable
from uuid import UUID
from zipfile import BadZipFile

import click
from flask import Blueprint, Response, abort, current_app, redirect, render_template, request, send_file, url_for
from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException
from werkzeug.exceptions import RequestEntityTooLarge

from app.core.bom_import import import_bom
from app.core.cost_export import CostExportError
from app.core.cost_lookup import UnitCostValidationError
from app.core.database import ItemDatabase, ItemVersionConflict
from app.core.item_normalization import normalize_item
from app.core.sourcing_editor import DuplicateSourcingItemError, SourcingEditValidationError
from app.core.sourcing_lookup import ALLOWED_SOURCING

from .assembly_groups import GroupDraft, GroupEditError, edit_groups, expected_name
from .sourcing_validation import (
    MetadataSelectionError, SourcingStateConflict, build_sourcing_report, repair_sourcing,
    sourcing_database_is_writable,
)
from .upload_storage import UploadBusy, UploadError, UploadReceipt, UploadStore, UploadTooLarge
from .workbook_exports import ZIP_NAME, ExportExpired, generate_export, published_workbooks

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_MAX_BYTES = 25 * 1024 * 1024
_MULTIPART_OVERHEAD = 64 * 1024
_UPLOAD_ENDPOINTS = {
    "upload", "replace_upload", "upload_receipt", "remove_upload", "assembly_groups", "sourcing_validation",
    "export_results", "download_workbook", "download_zip",
}


def _price_error(error: UnitCostValidationError) -> str:
    conflicts = [f"Conflicting Unit Cost for {entry.item}: {', '.join(str(price.price) for price in entry.candidates)}."
                 for entry in error.conflicts]
    invalid = [f"Invalid Unit Cost for {entry.item} at Oracle TSV row {entry.line_number}: {entry.value!r}."
               for entry in error.invalid_prices]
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
    if any(directory.is_relative_to(path) for path in protected):
        raise UploadError("Upload storage must be outside the deployment and static directories.")
    if not directory.is_dir():
        raise UploadError("Private upload storage is unavailable. Contact your administrator.")
    return UploadStore(
        directory,
        _positive_int("BOM_SPLIT_UPLOAD_MAX_BYTES", _DEFAULT_MAX_BYTES),
        _positive_int("BOM_SPLIT_UPLOAD_TTL_SECONDS", 3600),
    )


def register_upload_routes(
    blueprint: Blueprint,
    current_actor: Callable[[], str],
    issue_csrf_token: Callable[[], str] | None,
    validate_csrf_token: Callable[[str], bool] | None,
    get_sourcing_database: Callable[[], ItemDatabase],
    has_sourcing_edit_permission: Callable[[str], bool] | None,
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

    def get_csrf_token() -> str:
        if issue_csrf_token is not None and validate_csrf_token is not None:
            try:
                token = issue_csrf_token()
                if isinstance(token, str) and token:
                    return token
            except Exception:
                current_app.logger.warning("BOM Split CSRF token adapter failed.")
        abort(403)

    def check_csrf() -> None:
        if issue_csrf_token is None or validate_csrf_token is None:
            abort(403)
        tokens = request.form.getlist("csrf_token")
        if len(tokens) == 1 and tokens[0]:
            try:
                if validate_csrf_token(tokens[0]) is True:
                    return
            except Exception:
                current_app.logger.warning("BOM Split CSRF validation adapter failed.")
        abort(403)

    def can_edit_sourcing(actor: str) -> bool:
        if has_sourcing_edit_permission is None:
            return False
        try:
            return has_sourcing_edit_permission(actor) is True
        except Exception:
            current_app.logger.warning("BOM Split sourcing permission adapter failed.")
            return False

    @blueprint.url_value_preprocessor
    def limit_multipart(endpoint: str | None, values: dict | None) -> None:
        # Nastavíme limit před případnou kontrolou CSRF v portálu, která může načíst formulář.
        if request.method != "POST" or (endpoint or "").rpartition(".")[2] not in _UPLOAD_ENDPOINTS:
            return
        configured = current_app.config.get("BOM_SPLIT_UPLOAD_MAX_BYTES", _DEFAULT_MAX_BYTES)
        limit = (configured if type(configured) is int and configured > 0 else _DEFAULT_MAX_BYTES) + _MULTIPART_OVERHEAD
        if (endpoint or "").rpartition(".")[2] in {"assembly_groups", "sourcing_validation"}:
            limit = _MULTIPART_OVERHEAD
        existing_limit = request.max_content_length
        request.max_content_length = limit if existing_limit is None else min(existing_limit, limit)
        parts_limit = request.max_form_parts
        request.max_form_parts = 8 if parts_limit is None else min(parts_limit, 8)

    @blueprint.after_request
    def private_upload_response(response: Response) -> Response:
        if (request.endpoint or "").rpartition(".")[2] in _UPLOAD_ENDPOINTS:
            response.cache_control.no_store = True
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @blueprint.errorhandler(RequestEntityTooLarge)
    def request_too_large(error: RequestEntityTooLarge) -> tuple[str, int]:
        if (request.endpoint or "").rpartition(".")[2] in {"assembly_groups", "sourcing_validation"}:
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
        if request.method == "POST":
            check_csrf()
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
                if request.method == "POST":
                    if request.form.get("version") != str(draft.version):
                        error, status = "The groups changed in another request. Review the current selection.", 409
                    else:
                        try:
                            updated = edit_groups(
                                draft, bom, request.form.get("action", ""), request.form.get("target", ""),
                                request.form.get("source", ""), request.form.getlist("item"),
                            )
                        except GroupEditError as failure:
                            error, status = str(failure), 400
                        else:
                            if not (draft.confirmed and updated.confirmed and updated.groups == draft.groups):
                                updated.write(directory)
                            next_step = ".sourcing_validation" if updated.confirmed else ".assembly_groups"
                            return redirect(url_for(next_step, upload_id=upload_id), code=303)
        except UploadBusy as failure:
            return page(error=str(failure), status=409)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return page(error="The assembly groups are unavailable. Contact your administrator.", status=503)
        roots = [(normalize_item(row.item), row.values[2]) for row in bom.rows if row.level == 1]
        previews = [expected_name(items, number) for number, items in enumerate(draft.groups, start=1)]
        memberships: dict[str, list[int]] = {}
        for number, items in enumerate(draft.groups, start=1):
            for item in items:
                memberships.setdefault(item, []).append(number)
        return render_template(
            "bom_split/groups.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            csrf_token=token, upload_id=upload_id, receipt=receipt, roots=roots, descriptions=dict(roots),
            draft=draft, previews=previews, memberships=memberships,
            output_count=sum(name is not None for name in previews), error=error,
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
        if action == "repair" and not can_edit and not inline:
            abort(403)
        error, status = None, 200
        read_only = False
        report = None
        outcome = ""
        saved_key = None
        try:
            with _store().open_upload(actor, upload_id) as opened:
                if opened is None:
                    abort(404)
                directory, receipt = opened
                draft = GroupDraft.read(directory)
                if not draft.confirmed or not draft.groups or not all(draft.groups):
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
                    elif action == "repair" and not can_edit:
                        error, status = "Sourcing editing permission is no longer available. No changes were saved.", 403
                    elif post and request.form.get("version") != str(draft.version):
                        error, status = "Assembly groups changed. Review the current validation result.", 409
                    elif action == "repair" and read_only:
                        error, status = "The sourcing database is read-only. No changes were saved.", 503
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
                            error, status = "Choose an allowed sourcing value and enter a material type.", 400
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
                                error, status = _price_error(failure), 422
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
            tracked = dict.fromkeys([*request.form.getlist("tracked_item"), request.form.get("item")])
            resolved = [report.stored[key] for key in tracked if key in report.stored and key not in report.problems]
            outcome = outcome or "rejected"
        return render_template(
            "bom_split/sourcing_validation.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            csrf_token=token, upload_id=upload_id, receipt=receipt, version=draft.version, report=report,
            resolved=resolved, saved_key=saved_key,
            can_edit=can_edit, read_only=read_only, choices=sorted(ALLOWED_SOURCING),
            error=error,
        ), status, {"X-BOM-Sourcing-Response": outcome} if outcome else {}

    @blueprint.get("/new/upload/<uuid:upload_id>/export/<batch>")
    @blueprint.get("/new/upload/<uuid:upload_id>/export/<batch>/download/<int:number>", endpoint="download_workbook")
    @blueprint.get("/new/upload/<uuid:upload_id>/export/<batch>/download-all", endpoint="download_zip")
    def export_results(upload_id: UUID, batch: str, number: int | None = None) -> Response | tuple[str, int]:
        endpoint = (request.endpoint or "").rpartition(".")[2]
        try:
            with _store().open_upload(current_actor(), upload_id) as opened:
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
                        upload_id=upload_id, batch=batch, workbooks=tuple(zip(draft.groups, files, strict=True)),
                    ), 200
                if endpoint == "download_zip":
                    if len(files) < 2:
                        abort(404)
                    path, mimetype = files[0].with_name(ZIP_NAME), "application/zip"
                else:
                    if number is None or not 1 <= number <= len(files):
                        abort(404)
                    path = files[number - 1]
                    mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                # Otevřený deskriptor drží soubor po uvolnění zámku i během přenosu.
                stream = path.open("rb")
                try:
                    size = fstat(stream.fileno()).st_size
                    response = send_file(stream, mimetype=mimetype, as_attachment=True, download_name=path.name)
                    response.content_length = size
                    return response
                except BaseException:
                    stream.close()
                    raise
        except UploadBusy as failure:
            return page(error=str(failure), status=409)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return page(error="The export is unavailable. Contact your administrator.", status=503)

    @blueprint.cli.command("cleanup-uploads")
    def cleanup_uploads() -> None:
        """Odstraní expirované a osiřelé Oracle TSV ze soukromého úložiště."""
        try:
            removed = _store().cleanup()
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            raise click.ClickException("Upload cleanup failed. Check the private storage configuration.") from None
        click.echo(f"Expired or orphaned uploads removed: {removed}")
