"""Katalog a audit sourcingu uvnitř autorizovaného Blueprintu."""

import ntpath
import sqlite3
from datetime import date
from typing import Callable

from flask import Blueprint, Response, abort, current_app, redirect, render_template, request, url_for

from app.core.database import ITEM_SORT_COLUMNS, ItemAuditEntry, ItemData, ItemDatabase, ItemVersionConflict
from app.core.item_normalization import normalize_item
from app.core.sourcing_editor import DuplicateSourcingItemError, SourcingEditor, SourcingEditValidationError
from app.core.sourcing_lookup import ALLOWED_SOURCING

from .sourcing_validation import sourcing_database_is_writable

SOURCING_ENDPOINTS = frozenset({"sourcing_catalog", "sourcing_audit", "sourcing_add", "sourcing_edit"})
_FIELDS = {
    "item": "Item", "description": "Description", "type": "Type", "sourcing": "Sourcing",
    "material_type": "Material type", "special_alert": "Special alert",
}
_SOURCE = "BOM Split sourcing database"


def _page_number() -> int:
    value = request.args.get("page", "1")
    if not value.isascii() or not value.isdecimal() or len(value) > 9 or int(value) < 1:
        abort(400, description="Choose a valid page number.")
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

    @blueprint.get("/sourcing")
    def sourcing_catalog() -> tuple[str, int]:
        number = _page_number()
        args = {name: request.args.get(name, default) for name, default in (
            ("q", ""), ("match", "partial"), ("sourcing", ""), ("material", ""), ("sort", "item"), ("direction", "asc"),
        )}
        if (args["match"] not in {"partial", "exact"} or args["direction"] not in {"asc", "desc"}
                or args["sort"] not in ITEM_SORT_COLUMNS
                or (args["sourcing"] and args["sourcing"] not in ALLOWED_SOURCING)):
            return page("sourcing_catalog", status=400, args=args, error="Choose valid filters and sorting options.")
        try:
            database = get_database()
            results = database.item_page(
                query=args["q"], exact=args["match"] == "exact", sourcing=args["sourcing"],
                material_type=args["material"].strip(), sort=args["sort"], descending=args["direction"] == "desc",
                page=number,
            )
            editable = may_write(current_actor(), database)
        except (ValueError, sqlite3.Error, OSError):
            return page("sourcing_catalog", status=503, args=args, error="The sourcing database is unavailable.")
        return page("sourcing_catalog", results=results, args=args, fields=_FIELDS, editable=editable)

    @blueprint.get("/sourcing/audit")
    def sourcing_audit() -> tuple[str, int]:
        number = _page_number()
        args = {name: request.args.get(name, "") for name in ("item", "actor", "action", "from_date", "to_date")}
        try:
            since, until = _filter_date(args["from_date"]), _filter_date(args["to_date"])
            if (since and until and since > until) or args["action"] not in {"", "insert", "update"}:
                raise ValueError
        except ValueError:
            return page("sourcing_audit", status=400, args=args, error="Choose a valid action and date range.")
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
            stored = None if adding else editor.get(key)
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
                error, status = "Enter a valid Item.", 400
            else:
                try:
                    if adding:
                        saved = editor.add(draft, actor=actor, source=_SOURCE)
                    else:
                        saved = editor.update_sourcing(
                            key, sourcing=sourcing, material_type=material,
                            expected_updated_at=version, actor=actor, source=_SOURCE,
                        )
                except DuplicateSourcingItemError:
                    error, status = "This Item already exists.", 409
                except ItemVersionConflict as failure:
                    current, conflict = failure.current.data, True
                    error, status = "This Item changed while you were editing. Reload the current values before saving.", 409
                except SourcingEditValidationError:
                    error, status = "Choose an allowed sourcing value and enter a material type using the current form.", 400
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
