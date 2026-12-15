"""Katalog a audit sourcingu uvnitř autorizovaného Blueprintu."""

import ntpath
import json
import sqlite3
from datetime import date
from typing import Callable

from flask import Blueprint, Response, abort, current_app, redirect, render_template, request, url_for

from ..core.database import ITEM_SORT_COLUMNS, ItemAuditEntry, ItemData, ItemDatabase, ItemVersionConflict, ItemStateChange
from ..core.item_normalization import normalize_item
from ..core.sourcing_editor import DuplicateSourcingItemError, SourcingEditor, SourcingEditValidationError
from ..core.sourcing_lookup import ALLOWED_SOURCING

from .diagnostics import input_error, sourcing_form_error
from .sourcing_import_routes import IMPORT_ENDPOINTS
from .sourcing_validation import sourcing_database_is_writable

SOURCING_ENDPOINTS = IMPORT_ENDPOINTS | {"sourcing_catalog", "sourcing_audit", "sourcing_add", "sourcing_edit", "sourcing_state"}
_FIELDS = {
    "item": "Item", "description": "Description", "type": "Type", "sourcing": "Sourcing",
    "material_type": "Material type", "special_alert": "Special alert",
}
_SOURCE = "BOM Split sourcing database"


def _selection_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate selection field.")
    return data


def _page_number() -> int:
    value = request.args.get("page", "1")
    if not value.isascii() or not value.isdecimal() or len(value) > 9 or int(value) < 1:
        abort(400, description=input_error("The page number is invalid.", found=value,
                                          expected="A positive integer with up to 9 digits", remedy="Choose a page number from the catalog."))
    return int(value)


def _filter_date(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


def _source_name(source: str | None) -> str | None:
    # Zdroje importu mohou obsahovat neveřejnou cestu. Soubor a označení listu zůstanou viditelné.
    if source and (source.startswith("/") or ntpath.isabs(source)):
        path, marker, sheet = source.rpartition(" [") if " [" in source and source.endswith("]") else (source, "", "")
        return ntpath.basename(path) + marker + sheet
    return source


def _audit_rows(entry: ItemAuditEntry) -> tuple[tuple[str, str | None, str | None], ...]:
    if entry.operation in {"delete", "reactivate"}:
        return (("Status", "Active" if entry.operation == "delete" else "Deleted",
                 "Deleted" if entry.operation == "delete" else "Active"),)
    changed = []
    for field, label in _FIELDS.items():
        before = getattr(entry.before, field, None)
        after = getattr(entry.after, field)
        if before != after:
            changed.append((label, before, after))
    return tuple(changed) or (("—", None, None),)


def register_sourcing_routes(
    blueprint: Blueprint, current_actor: Callable[[], str], get_csrf_token: Callable[[], str],
    check_csrf: Callable[[], None], get_database: Callable[[], ItemDatabase],
    can_edit: Callable[[str], bool], *, csrf_available: bool,
) -> None:
    choices = sorted(ALLOWED_SOURCING)

    def page(template: str, *, status: int = 200, **context: object) -> tuple[str, int]:
        return render_template(
            f"bom_split/{template}.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            choices=choices, **context,
        ), status

    def may_write(actor: str, database: ItemDatabase) -> bool:
        return csrf_available and can_edit(actor) and sourcing_database_is_writable(database.path)

    def catalog_args() -> dict[str, str]:
        args = {name: request.args.get(name, default) for name, default in (
            ("q", ""), ("match", "partial"), ("sourcing", ""), ("material", ""), ("sort", "item"), ("direction", "asc"), ("status", "active"),
        )}
        allowed = {"match": ("partial", "exact"), "direction": ("asc", "desc"),
                   "sort": tuple(ITEM_SORT_COLUMNS), "sourcing": ("", *choices), "status": ("active", "deleted")}
        for parameter, values in allowed.items():
            if args[parameter] not in values:
                abort(400, description=input_error(
                    f"The {parameter} filter is invalid.", found=args[parameter],
                    expected=", ".join(value or "(blank)" for value in values),
                    remedy="Select a value from the filter controls and search again.",
                ))
        return args

    def catalog_page(*, status: int = 200, error: str | None = None, message: str | None = None) -> tuple[str, int]:
        number = _page_number()
        args = catalog_args()
        try:
            database = get_database()
            results = database.item_page(
                query=args["q"], exact=args["match"] == "exact", sourcing=args["sourcing"],
                material_type=args["material"].strip(), sort=args["sort"], descending=args["direction"] == "desc",
                page=number,
                deleted=args["status"] == "deleted",
            )
            editable = may_write(current_actor(), database)
        except (ValueError, sqlite3.Error, OSError):
            return page("sourcing_catalog", status=503, args=args, error="The sourcing database is unavailable.")
        return page("sourcing_catalog", results=results, args=args, fields=_FIELDS, editable=editable,
                    csrf_token=get_csrf_token() if editable else None, status=status, error=error, message=message)

    @blueprint.route("/sourcing", methods=["GET", "POST"])
    def sourcing_catalog() -> tuple[str, int]:
        return sourcing_state() if request.method == "POST" else catalog_page()

    @blueprint.post("/sourcing/state")
    def sourcing_state():
        actor = current_actor()
        if not csrf_available or not can_edit(actor):
            abort(403)
        check_csrf()
        # Starý potvrzovací formulář se nesmí po aktualizaci změnit v přímé smazání.
        actions = request.form.getlist("action")
        if len(actions) != 1 or actions[0] not in {"delete", "reactivate"} or "step" in request.form:
            abort(400, description="Choose a valid catalog operation.")
        catalog_args()
        _page_number()
        action = actions[0]
        deleted = action == "delete"
        try:
            selected = request.form.getlist("selection")
            if not 1 <= len(selected) <= 100:
                raise ValueError("Select between 1 and 100 items on the current page.")
            changes = []
            for value in selected:
                data = json.loads(value, object_pairs_hook=_selection_object)
                if not isinstance(data, dict) or set(data) != {"item", "version"}:
                    raise ValueError("Invalid selection.")
                if not all(isinstance(v, str) for v in data.values()):
                    raise ValueError("Invalid selection.")
                changes.append(ItemStateChange(data["item"], data["version"]))
            database = get_database()
            if not may_write(actor, database):
                abort(403)
            rows = database.change_state(changes, deleted=deleted, actor=actor, source=_SOURCE)
        except ItemVersionConflict:
            return catalog_page(status=409,
                        error="A selected item changed or its status is no longer current. No items were changed. Reload the catalog.")
        except (ValueError, KeyError, TypeError, RecursionError):
            return catalog_page(status=400,
                        error="The selection is invalid or contains unknown items. No items were changed. Reload the catalog.")
        except (sqlite3.Error, OSError) as error:
            if getattr(error, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_READONLY:
                abort(403)
            return catalog_page(status=503,
                        error="The operation could not be saved. No items were changed.")
        operation = "deleted" if deleted else "reactivated"
        return catalog_page(message=f"{len(rows)} {'item' if len(rows) == 1 else 'items'} {operation}.")

    @blueprint.get("/sourcing/audit")
    def sourcing_audit() -> tuple[str, int]:
        number = _page_number()
        args = {name: request.args.get(name, "") for name in ("item", "actor", "action", "from_date", "to_date")}
        dates = []
        for field in ("from_date", "to_date"):
            try:
                dates.append(_filter_date(args[field]))
            except ValueError:
                return page("sourcing_audit", status=400, args=args, error=input_error(
                    f"The {'From' if field == 'from_date' else 'To'} date is invalid.", found=args[field],
                    expected="An ISO date (YYYY-MM-DD) or blank", remedy="Choose a valid date from the filter.",
                ))
        since, until = dates
        if since and until and since > until:
            return page("sourcing_audit", status=400, args=args, error=input_error(
                "The audit dates are reversed.", found=f"{since} to {until}",
                expected="From date on or before To date", remedy="Swap the dates or choose a new date range.",
            ))
        if args["action"] not in {"", "insert", "update", "delete", "reactivate"}:
            return page("sourcing_audit", status=400, args=args, error=input_error(
                "The audit action is invalid.", found=args["action"], expected="All actions, Add, Update, Delete or Reactivate",
                remedy="Choose an action from the filter controls.",
            ))
        try:
            results = get_database().audit_page(
                item=args["item"].strip(), actor=args["actor"].strip(), operation=args["action"],
                since=since, until=until, page=number,
            )
            rows = [(event, _source_name(event.source), _audit_rows(event)) for event in results.rows]
        except (ValueError, sqlite3.Error, OSError, TypeError):
            return page("sourcing_audit", status=503, args=args, error="The sourcing audit is unavailable.")
        return page("sourcing_audit", results=results, args=args, rows=rows)

    @blueprint.route("/sourcing/add", methods=["GET", "POST"], endpoint="sourcing_add")
    @blueprint.route("/sourcing/edit", methods=["GET", "POST"])
    def sourcing_edit() -> Response | tuple[str, int]:
        actor = current_actor()
        if not csrf_available or not can_edit(actor):
            abort(403)
        post = request.method == "POST"
        if post:
            check_csrf()
        adding = (request.endpoint or "").rpartition(".")[2] == "sourcing_add"
        key = normalize_item(request.args.get("item", ""))
        if not adding and not key:
            abort(404)
        try:
            database = get_database()
            if not sourcing_database_is_writable(database.path):
                abort(403, description="The sourcing database is read-only.")
            editor = SourcingEditor(database)
            stored = None if adding else database.get(key, include_deleted=True)
            if stored is not None and stored.is_deleted:
                abort(409, description="This Item was deleted. Reactivate it explicitly before editing.")
        except (ValueError, sqlite3.Error, OSError):
            return page("sourcing_edit", status=503, adding=adding, error="The sourcing database is unavailable.")
        if not adding and stored is None:
            abort(404)
        token = get_csrf_token()
        current = stored.data if stored else ItemData("")
        draft = current
        status, error, conflict = 200, None, False
        version = stored.updated_at if stored else ""
        if post:
            sourcing = request.form.get("sourcing", "")
            material = request.form.get("material_type", "")
            draft = ItemData(
                request.form.get("item", "") if adding else current.item,
                request.form.get("description", "") if adding else current.description,
                request.form.get("type", "") if adding else current.type,
                sourcing=sourcing, material_type=material,
            )
            version = request.form.get("version", "")
            if adding and not normalize_item(draft.item):
                error, status = input_error(
                    "Enter a valid Item.", found=draft.item, expected="An Item with at least one identifier character",
                    remedy="Enter the complete Oracle Item number.",
                ), 400
            else:
                try:
                    if adding:
                        saved = editor.add(draft, actor=actor, source=_SOURCE)
                    else:
                        saved = editor.update_sourcing(
                            key, sourcing=sourcing, material_type=material,
                            expected_updated_at=version, actor=actor, source=_SOURCE,
                        )
                except DuplicateSourcingItemError as failure:
                    error, status = input_error(
                        "This Item already exists. Deleted items require explicit reactivation in the Deleted catalog.", item=failure.item_key, found=draft.item,
                        expected="An unused Item key", remedy="Open the existing item in the Database tab and edit it.",
                    ), 409
                except ItemVersionConflict as failure:
                    current, conflict = failure.current.data, True
                    error, status = "This Item changed while you were editing. Reload the current values before saving.", 409
                except SourcingEditValidationError:
                    error, status = sourcing_form_error(draft.item, sourcing, material), 400
                except sqlite3.Error as failure:
                    if getattr(failure, "sqlite_errorcode", 0) & 0xFF == sqlite3.SQLITE_READONLY:
                        abort(403, description="The sourcing database is read-only.")
                    error, status = "The sourcing change could not be saved.", 503
                else:
                    return redirect(url_for(".sourcing_catalog", q=saved.item_key, match="exact"), code=303)
        return page(
            "sourcing_edit", status=status, adding=adding, error=error, draft=draft, current=current, conflict=conflict,
            key=key, version=version, csrf_token=token,
        )
