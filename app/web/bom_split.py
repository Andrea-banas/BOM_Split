"""Blueprint pro připojení BOM Splitu do existujícího Flask portálu."""

import sqlite3
from pathlib import Path
from typing import Callable

from flask import Blueprint, abort, current_app, g, render_template, request

from ..core.database import DatabaseSchemaError, ItemDatabase
from ..core.sourcing_editor import SourcingEditor
from .revision_routes import register_revision_routes
from .sourcing_routes import register_sourcing_routes
from .sourcing_validation import sourcing_database_is_writable
from .upload_routes import register_upload_routes

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class SourcingConfigurationError(ValueError):
    """Diagnostika nastavení úložiště, kterou lze zobrazit uživateli."""


def current_actor() -> str:
    """Serverem potvrzená identita v aktuálním požadavku Blueprintu."""
    actor = getattr(g, "bom_split_actor", None)
    if actor is None:
        abort(403)
    return actor


def get_sourcing_database(*, writable: bool = False) -> ItemDatabase:
    """Otevře existující sourcingovou databázi, bez inicializace nebo migrace."""
    current_actor()
    value = current_app.config.get("BOM_SPLIT_DATABASE_PATH")
    if not isinstance(value, (str, Path)) or not Path(value).is_absolute():
        raise SourcingConfigurationError("Configure an absolute path for the sourcing database.")
    deployment = current_app.config.get("BOM_SPLIT_DEPLOYMENT_ROOT", current_app.root_path)
    if not isinstance(deployment, (str, Path)) or not Path(deployment).is_absolute():
        raise SourcingConfigurationError("Configure an absolute path for the portal deployment directory.")

    try:
        path = Path(value).resolve(strict=True)
        if current_app.static_folder and path.is_relative_to(Path(current_app.static_folder).resolve()):
            raise SourcingConfigurationError("Store the sourcing database outside public static directories.")
        if path.is_relative_to(_PROJECT_ROOT) or path.is_relative_to(Path(deployment).resolve()):
            raise SourcingConfigurationError("Store the sourcing database outside the deployment directory.")
        if not path.is_file():
            raise SourcingConfigurationError("The sourcing database is unavailable. Contact your administrator.")
        if writable and not sourcing_database_is_writable(path):
            raise SourcingConfigurationError("The sourcing database must be on writable storage.")
        database = ItemDatabase(path)
        database.check_schema()
    except DatabaseSchemaError:
        raise SourcingConfigurationError("Use an existing BOM Split database with schema version 3.") from None
    except SourcingConfigurationError:
        raise
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        raise SourcingConfigurationError("The sourcing database is unavailable. Contact your administrator.") from None
    return database


def get_sourcing_editor() -> SourcingEditor:
    return SourcingEditor(get_sourcing_database(writable=True))


def create_blueprint(
    *,
    url_prefix: str = "/bom-split",
    resolve_identity: Callable[[], str | None] | None = None,
    has_permission: Callable[[str], bool] | None = None,
    has_sourcing_edit_permission: Callable[[str], bool] | None = None,
    issue_csrf_token: Callable[[], str] | None = None,
    validate_csrf_token: Callable[[str], bool] | None = None,
) -> Blueprint:
    """Vytvoří samostatný Blueprint s volitelnými bezpečnostními adaptéry portálu."""
    blueprint = Blueprint(
        "bom_split", __name__, url_prefix=url_prefix, template_folder="templates",
        static_folder="static", static_url_path="/bom-split-assets",
    )

    @blueprint.before_request
    def authorize() -> None:
        # Adaptéry běží pouze na serveru. Bez obou adaptérů zůstane modul nepřístupný.
        if resolve_identity is None or has_permission is None:
            abort(403)
        try:
            actor = resolve_identity()
            allowed = isinstance(actor, str) and bool(actor.strip()) and has_permission(actor) is True
        except Exception:
            current_app.logger.warning("BOM Split authorization adapter failed.")
            abort(403)
        if not allowed:
            abort(403)
        g.bom_split_actor = actor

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

    @blueprint.get("/")
    def index() -> str:
        database_notice = None
        try:
            get_sourcing_database()
        except SourcingConfigurationError as error:
            database_notice = str(error)
        return render_template(
            "bom_split/index.html",
            parent_template=current_app.config.get("BOM_SPLIT_BASE_TEMPLATE", "bom_split/local_base.html"),
            database_notice=database_notice,
        )

    register_upload_routes(
        blueprint, current_actor, get_csrf_token, check_csrf, get_sourcing_database, can_edit_sourcing,
    )
    register_sourcing_routes(
        blueprint, current_actor, get_csrf_token, check_csrf, get_sourcing_database, can_edit_sourcing,
        csrf_available=issue_csrf_token is not None and validate_csrf_token is not None,
    )
    register_revision_routes(
        blueprint, current_actor, get_csrf_token, check_csrf, get_sourcing_database, can_edit_sourcing,
    )
    return blueprint
