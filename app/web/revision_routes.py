"""Revizní postup ve stávajícím Blueprintu BOM Split."""

import sqlite3
from contextlib import ExitStack
from typing import Callable
from uuid import UUID, uuid4

from flask import Blueprint, Response, abort, current_app, redirect, render_template, request, url_for

from ..core.bom_selection import AssemblyGroup
from ..core.database import ItemDatabase, ItemVersionConflict
from ..core.diagnostic_limit import MAX_REVISION_DIAGNOSTICS
from ..core.export_naming import ExportNameError, ExportProject, oracle_filename_fields
from ..core.revision_input import RevisionBatchInput, RevisionIssue, unique_revision_issues, validate_revision_inputs
from ..core.sourcing_editor import DuplicateSourcingItemError, SourcingEditValidationError
from ..core.sourcing_lookup import ALLOWED_SOURCING
from .diagnostics import sourcing_form_error
from .revision_storage import REPORT_NAME, ZIP_NAME, generate_revision, published_revision
from .sourcing_validation import (
    MetadataSelectionError, SourcingBatchError, SourcingReport, SourcingStateConflict, build_sourcing_report,
    repair_sourcing, save_sourcing_batch,
    sourcing_database_is_writable,
)
from .upload_routes import _revision_store, stream_download
from .upload_storage import UploadBusy, UploadError, UploadTooLarge
from .workbook_exports import ExportExpired

_MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_ISSUE_MESSAGES = {
    "invalid_filename": "Use a BOM Split workbook with a revision such as rev.C00.xlsx.",
    "invalid_column": "A required column is missing, is in the wrong position or is ambiguous.",
    "invalid_header": "This worksheet has missing or incompatible headers.",
    "invalid_tsv": "Check the Oracle TSV encoding, structure, Level, quantities and unique Unit Cost header.",
    "invalid_tsv_name": "Choose an Oracle file with a safe .tsv name.",
    "invalid_xlsx": "This workbook is damaged, unreadable or has an unsupported structure.",
    "empty_tsv": "The Oracle TSV has no BOM rows.",
    "tsv_limit": "The Oracle TSV exceeds its size limit.",
    "xlsx_limit": "The workbook exceeds the size or worksheet limit.",
    "missing_workbooks": "Choose at least one previous workbook.",
    "missing_sheet": "This workbook is missing a required worksheet.",
    "invalid_level": "This historical row has an invalid Level.",
    "invalid_item": "This historical row has a missing or invalid Item.",
    "invalid_value": "This historical row has a missing or invalid value.",
    "formula_in_data": "Historical BOM rows must contain values.",
    "ambiguous_occurrence": "This retained row matches more than one historical BOM row.",
    "unmatched_occurrence": "This retained row cannot be matched to the historical BOM.",
    "ambiguous_revision": "Occurrences of this Item have different Oracle Revision values in this assembly.",
    "ambiguous_sourcing": "The historical Sourcing sheet repeats an Item, Description and Type combination.",
    "duplicate_historical_root": "This root appears more than once in the historical workbook.",
    "missing_historical_root": "A historical row has no Level 1 root assembly.",
    "missing_current_root": "This root assembly does not appear in the current Oracle TSV.",
    "duplicate_current_root": "This root assembly appears more than once in the current Oracle TSV.",
    "revision_limit": "File revision 99 cannot be incremented.",
    "sheet_collision": "The sheet for the next revision already exists.",
    "output_collision": "The batch contains conflicting output names or its output already exists.",
    "unsafe_archive": "The workbook archive contains an unsafe or duplicate part.",
    "unsafe_workbook": "This workbook has an external link or unsupported active content.",
    "unsupported_history": "This history sheet, style, setting or formula cannot be safely preserved.",
    "conflicting_price": "The current Oracle TSV has conflicting Unit Cost values for this Item.",
    "invalid_price": "The current Oracle TSV has an invalid, non-empty Unit Cost.",
    "quantity_limit": "An exact quantity total would exceed the allowed calculation range.",
    "sourcing_database": "The sourcing database is unavailable.",
    "missing_record": "The sourcing record is missing.",
    "missing_item": "Item is missing from the sourcing record.",
    "missing_sourcing": "Sourcing is missing.",
    "unsupported_sourcing": "The sourcing value is not allowed.",
    "invalid_sourcing_type": "Sourcing must be text.",
    "missing_material_type": "Material type is missing.",
    "invalid_material_type": "Material type must be text.",
    "duplicate_record": "The item has multiple sourcing records.",
    "input_read": "The uploaded file could not be read.",
    "input_changed": "The uploaded file changed during processing. Start a new revision.",
    "publication_failed": "The completed batch could not be published.",
    "output_check": "The generated workbook failed the final structure check.",
    "workbook_export": "The workbook could not be generated. Check the historical workbook and Oracle prices.",
    "batch_export": "The revision batch could not be prepared.",
}


_ISSUE_REMEDIES = {
    "invalid_filename": "Choose a previously exported Full BOM Split or grouped workbook.",
    "invalid_tsv": "Export a fresh tab-separated Oracle file with the required columns.",
    "invalid_xlsx": "Open the workbook in Excel to check it, then use an intact original export.",
    "missing_sheet": "Use a previous BOM Split export with all eight base sheets.",
    "ambiguous_occurrence": "Use the original export with unchanged BOMs and BOMs_Split rows.",
    "unmatched_occurrence": "Use the original export with unchanged BOMs and BOMs_Split rows.",
    "ambiguous_revision": "Check the Oracle Revision for every occurrence of this Item under this root, then export again.",
    "output_collision": "Keep one previous copy for each expected output workbook and start the batch again.",
    "sheet_collision": "Choose the original workbook for the stated revision.",
    "revision_limit": "Ask the BOM owner for a supported starting revision.",
    "unsafe_archive": "Upload a fresh, unencrypted workbook from the approved export process.",
    "unsafe_workbook": "Use an original workbook without external links or active content.",
    "unsupported_history": "Use an original workbook whose history does not depend on unsupported objects or rebuilt sheets.",
    "publication_failed": "Contact the portal administrator to inspect the private publication log before trying again.",
}


def register_revision_routes(
    blueprint: Blueprint,
    current_actor: Callable[[], str],
    get_csrf_token: Callable[[], str],
    check_csrf: Callable[[], None],
    get_sourcing_database: Callable[[], ItemDatabase],
    can_edit_sourcing: Callable[[str], bool],
) -> None:
    def render(template: str, *, status: int = 200, **context: object) -> tuple[str, int]:
        return render_template(
            f"bom_split/{template}.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            **context,
        ), status

    @blueprint.route("/revision/upload", methods=["GET", "POST"])
    def revision_upload() -> Response | tuple[str, int]:
        if request.method == "POST":
            check_csrf()
        token = get_csrf_token()
        error, status = None, 200
        if request.method == "POST":
            oracle = request.files.getlist("oracle_tsv")
            history = request.files.getlist("previous_xlsx")
            attempts = request.form.getlist("attempt")
            try:
                if set(request.files) - {"oracle_tsv", "previous_xlsx"} or len(oracle) != 1 or len(attempts) != 1:
                    raise UploadError("Choose exactly one current Oracle TSV and one or more previous workbooks.")
                try:
                    attempt = UUID(attempts[0])
                except ValueError:
                    raise UploadError("The upload form expired. Choose the files again.") from None
                if attempt.version != 4:
                    raise UploadError("The upload form expired. Choose the files again.")
                upload_id = _revision_store().save_batch(current_actor(), attempt, oracle[0], history)
            except UploadBusy as failure:
                error, status = str(failure), 409
            except UploadTooLarge as failure:
                error, status = str(failure), 413
            except UploadError as failure:
                error, status = str(failure), 400
            except (OSError, RuntimeError, TypeError, ValueError):
                error, status = "Revision upload is unavailable. Contact your administrator.", 503
            else:
                return redirect(url_for(".revision_validation", upload_id=upload_id), code=303)
        return render("revision_upload", status=status, csrf_token=token, attempt=uuid4(), error=error)

    @blueprint.post("/revision/<uuid:upload_id>/cancel")
    def revision_cancel(upload_id: UUID) -> Response | tuple[str, int]:
        check_csrf()
        try:
            if not _revision_store().remove(current_actor(), upload_id):
                abort(404)
        except UploadBusy as failure:
            return render("revision_upload", status=409, error=str(failure))
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return render("revision_upload", status=503, error="The revision could not be removed. Try again.")
        return redirect(url_for(".revision_upload"), code=303)

    @blueprint.route("/revision/<uuid:upload_id>/validation", methods=["GET", "POST"])
    def revision_validation(upload_id: UUID) -> Response | tuple[str, int] | tuple[str, int, dict[str, str]]:
        post = request.method == "POST"
        if post:
            check_csrf()
        token, actor = get_csrf_token(), current_actor()
        can_edit = can_edit_sourcing(actor)
        action = request.form.get("action") if post else None
        inline = post and request.headers.get("X-BOM-Row-Save") == "1"
        if action in {"repair", "save_all"} and not can_edit and not inline:
            abort(403)

        error, status = None, 200
        issues: tuple[RevisionIssue, ...] = ()
        skipped: tuple[RevisionIssue, ...] = ()
        batch: RevisionBatchInput | None = None
        report: SourcingReport | None = None
        read_only, outcome, saved_key = False, "", None
        saved_keys: tuple[str, ...] = ()
        project_fields = ("", "")
        try:
            store = _revision_store()
            with store.open_upload(actor, upload_id) as opened:
                if opened is None:
                    abort(404)
                directory, receipt = opened
                if not inline and action in {None, "continue", "project"} and published_revision(directory):
                    return redirect(url_for(".revision_results", upload_id=upload_id), code=303)

                project = store.project_override(directory)
                project_fields = ((project.project_id, project.oracle_revision) if project
                                  else oracle_filename_fields(receipt.files[0].name))
                if action == "project" and not inline:
                    values = [request.form.getlist(field) for field in ("project_id", "oracle_revision")]
                    if request.form.getlist("version") != [str(upload_id)]:
                        error, status = "This form is out of date. Review the current validation result.", 409
                    elif any(len(field) != 1 for field in values):
                        error, status = "Submit one Project ID and one Oracle revision.", 400
                    else:
                        project_fields = tuple(field[0] for field in values)
                        try:
                            project = ExportProject.resolve(receipt.files[0].name, *project_fields)
                        except ExportNameError as failure:
                            error, status = str(failure), 400
                        else:
                            store.save_project(directory, project)
                            return redirect(url_for(".revision_validation", upload_id=upload_id), code=303)

                availability_issues: list[RevisionIssue] = []
                oracle, *history = store.checked_inputs(directory, receipt, issues=availability_issues)
                validation = validate_revision_inputs(oracle, (path for path in history if path is not None),
                                                      limits=store.limits, initial_issues=availability_issues,
                                                      project_override=project)
                batch, issues = validation.batch, validation.issues
                skipped = validation.skipped
                if batch is None:
                    status = status if error else 422
                else:
                    try:
                        database = get_sourcing_database()
                    except ValueError as failure:
                        error, status = str(failure), 503
                    else:
                        read_only = not sourcing_database_is_writable(database.path)
                        groups = tuple(AssemblyGroup(index, book.roots) for index, book in enumerate(batch.workbooks, 1))
                        report = build_sourcing_report(batch.oracle, groups, database)
                        if action == "snapshot" and inline:
                            outcome = "snapshot"
                        elif action in {"repair", "save_all"} and not can_edit:
                            error, status = "Sourcing editing permission is no longer available. No changes were saved.", 403
                        elif post and request.form.get("version") != str(upload_id):
                            error, status = "This form is out of date. Review the current validation result.", 409
                        elif action in {"repair", "save_all"} and read_only:
                            error, status = "The sourcing database is read-only. No changes were saved.", 503
                        elif action == "save_all":
                            try:
                                saved_keys = save_sourcing_batch(
                                    database, report, request.form.get("changes", ""), actor=actor,
                                    source="BOM Revision sourcing validation",
                                )
                            except SourcingBatchError as failure:
                                error, status = str(failure), failure.status
                            else:
                                outcome = "saved"
                            report = build_sourcing_report(batch.oracle, groups, database)
                        elif action == "repair":
                            try:
                                saved = repair_sourcing(
                                    database, report, request.form.get("item", ""), request.form.get("item_version"),
                                    request.form.get("sourcing", ""), request.form.get("material_type", ""), actor,
                                    request.form.get("metadata_line"), source="BOM Revision sourcing validation",
                                )
                            except (SourcingStateConflict, DuplicateSourcingItemError, ItemVersionConflict, KeyError):
                                error, status = "Sourcing changed. Review the current values before saving.", 409
                                report = build_sourcing_report(batch.oracle, groups, database)
                            except SourcingEditValidationError:
                                error, status = sourcing_form_error(
                                    request.form.get("item", ""), request.form.get("sourcing", ""),
                                    request.form.get("material_type", ""),
                                    filename=receipt.files[0].name,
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
                                    return redirect(url_for(".revision_validation", upload_id=upload_id), code=303)
                                report = build_sourcing_report(batch.oracle, groups, database)
                                outcome, saved_key = "saved", saved.item_key
                        elif action == "continue" and not inline:
                            if report.problems:
                                error, status = "Resolve all sourcing issues before exporting.", 409
                            else:
                                publication, issues, skipped = generate_revision(store, directory, receipt, database.path)
                                if publication:
                                    return redirect(url_for(".revision_results", upload_id=upload_id), code=303)
                                # Při souběžné editaci může novější snímek jádra odhalit další sourcingové problémy.
                                report = build_sourcing_report(batch.oracle, groups, database)
                                status = 422
                        elif post and action != "project":
                            error, status = "Choose a valid revision action.", 400
        except UploadBusy as failure:
            return render("revision_upload", status=409, error=str(failure))
        except UploadTooLarge as failure:
            return render("revision_upload", status=413, error=str(failure))
        except UploadError as failure:
            return render("revision_upload", status=422, error=str(failure))
        except ExportExpired:
            return render("revision_upload", status=410, error="The revision expired before export completed.")
        except (OSError, sqlite3.Error, RuntimeError, ValueError, KeyError, TypeError):
            current_app.logger.warning("BOM Revision could not complete its validation or export.")
            return render(
                "revision_upload", status=503, error="Revision processing is unavailable. No new files were published.",
            )

        resolved = []
        issues = unique_revision_issues(issues)
        if (issues and len(issues) + len(skipped) < MAX_REVISION_DIAGNOSTICS
                and not any(issue.code in {"publication_failed", "diagnostic_limit"} for issue in issues)):
            skipped = unique_revision_issues((*skipped, RevisionIssue(
                "check_skipped", "The batch has blocking errors.", parameter="Final batch publication",
                user_reason="Final batch publication was skipped because validation or generation failed.",
                remedy="Resolve the reported errors before creating a revision.",
            )))
        names = {file.name for file in receipt.files}
        affected = {issue.source or issue.workbook for issue in issues} & names
        summary = {"checked": len(receipt.files), "errors": len(issues), "affected": len(affected)}
        if inline and report is not None:
            tracked = dict.fromkeys([*saved_keys, *request.form.getlist("tracked_item"), request.form.get("item")])
            resolved = [report.stored[key] for key in tracked if key in report.stored and key not in report.problems]
            outcome = outcome or "rejected"
        html, status = render(
            "sourcing_validation", status=status, revision_workflow=True, revision_batch=batch,
            revision_issues=issues, revision_messages=_ISSUE_MESSAGES, revision_remedies=_ISSUE_REMEDIES,
            revision_skipped=skipped, revision_summary=summary,
            revision_diagnostics_incomplete=any(issue.code == "diagnostic_limit" for issue in issues),
            project_fields=project_fields,
            revision_files=receipt.files, csrf_token=token, upload_id=upload_id, receipt=receipt,
            report=report, resolved=resolved, saved_key=saved_key, saved_keys=saved_keys, version=str(upload_id),
            can_edit=can_edit, read_only=read_only, choices=sorted(ALLOWED_SOURCING), error=error,
        )
        return html, status, {"X-BOM-Sourcing-Response": outcome} if outcome else {}

    @blueprint.get("/revision/<uuid:upload_id>/results")
    @blueprint.get("/revision/<uuid:upload_id>/results/workbook/<int:number>", endpoint="revision_download")
    @blueprint.get("/revision/<uuid:upload_id>/results/report", endpoint="revision_download_report")
    @blueprint.get("/revision/<uuid:upload_id>/results/zip", endpoint="revision_download_zip")
    def revision_results(upload_id: UUID, number: int | None = None) -> Response | tuple[str, int]:
        endpoint = (request.endpoint or "").rpartition(".")[2]
        try:
            with ExitStack() as lease:
                opened = lease.enter_context(_revision_store().open_upload(current_actor(), upload_id))
                if opened is None:
                    abort(404)
                directory, _ = opened
                published = published_revision(directory)
                if published is None:
                    abort(404)
                if endpoint == "revision_results":
                    return render("revision_results", upload_id=upload_id, publication=published)
                mimetype = _MIME_XLSX
                if endpoint == "revision_download_zip":
                    name, mimetype = ZIP_NAME, "application/zip"
                elif endpoint == "revision_download_report":
                    name = REPORT_NAME
                else:
                    if number is None or not 1 <= number <= len(published.workbooks):
                        abort(404)
                    name = published.workbooks[number - 1].name
                return stream_download(directory / "result" / name, mimetype, lease)
        except UploadBusy as failure:
            return render("revision_upload", status=409, error=str(failure))
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return render("revision_upload", status=503, error="The revision results are unavailable. Try again.")
