"""Samostatný lokální náhled, oddělený od produkční registrace Blueprintu."""

import os
from hmac import compare_digest
from secrets import token_bytes, token_urlsafe

from flask import Flask, Response, redirect, request, session, url_for

from .bom_split import create_blueprint


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.secret_key = token_bytes(32)
    app.config["BOM_SPLIT_DATABASE_PATH"] = os.environ.get("BOM_SPLIT_DATABASE_PATH")
    app.config["BOM_SPLIT_UPLOAD_DIR"] = os.environ.get("BOM_SPLIT_UPLOAD_DIR")
    app.config["BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT"] = os.environ.get("BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT") == "1"

    def local_identity() -> str | None:
        if request.remote_addr in ("127.0.0.1", "::1"):
            return "local-developer"
        return None

    def local_csrf_token() -> str:
        if "bom_split_csrf" not in session:
            session["bom_split_csrf"] = token_urlsafe(32)
        return session["bom_split_csrf"]

    def validate_local_csrf(token: str) -> bool:
        expected = session.get("bom_split_csrf")
        return isinstance(expected, str) and compare_digest(token.encode(), expected.encode())

    app.register_blueprint(create_blueprint(
        resolve_identity=local_identity,
        has_permission=lambda actor: actor == "local-developer",
        has_sourcing_edit_permission=lambda actor: (
            actor == "local-developer" and app.config["BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT"]
        ),
        issue_csrf_token=local_csrf_token,
        validate_csrf_token=validate_local_csrf,
    ))

    @app.get("/")
    def index() -> Response:
        return redirect(url_for("bom_split.index"))

    return app
