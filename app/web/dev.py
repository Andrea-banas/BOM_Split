"""Samostatný lokální náhled, oddělený od produkční registrace Blueprintu."""

import os

from flask import Flask, Response, redirect, request, url_for

from .bom_split import create_blueprint


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["BOM_SPLIT_DATABASE_PATH"] = os.environ.get("BOM_SPLIT_DATABASE_PATH")

    def local_identity() -> str | None:
        if request.remote_addr in ("127.0.0.1", "::1"):
            return "local-developer"
        return None

    app.register_blueprint(create_blueprint(
        resolve_identity=local_identity,
        has_permission=lambda actor: actor == "local-developer",
    ))

    @app.get("/")
    def index() -> Response:
        return redirect(url_for("bom_split.index"))

    return app
