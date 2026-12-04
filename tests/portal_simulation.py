"""Syntetický Flask hostitel pro integrační testy a místní ověření v prohlížeči."""

import csv
import io
import os
from hmac import compare_digest
from pathlib import Path
from secrets import token_bytes, token_urlsafe

from flask import Flask, Response, abort, redirect, request, session, url_for
from jinja2 import DictLoader

from app.web.bom_split import create_blueprint

PREFIX = "/tps/tools/oracle-bom"
EDITOR = "synthetic-editor"
SECOND_EDITOR = "synthetic-peer"
READER = "synthetic-reader"
DENIED = "synthetic-denied"


def create_portal(database: Path, uploads: Path, *, browser_actor: str | None = None) -> Flask:
    portal = Flask(__name__, static_folder=None)
    portal.config.update(
        SECRET_KEY=token_bytes(32), SESSION_COOKIE_NAME="bom_split_synthetic_portal",
        BOM_SPLIT_DATABASE_PATH=database, BOM_SPLIT_UPLOAD_DIR=uploads,
        BOM_SPLIT_BASE_TEMPLATE="qa/portal.html", MAX_CONTENT_LENGTH=4 * 1024 * 1024,
    )
    portal.jinja_loader = DictLoader({"qa/portal.html": """<!doctype html>
<html lang="en" data-theme="{{ request.args.get('theme', 'light') }}">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}{% endblock %} · Synthetic portal</title>
{% block head %}<script src="{{ url_for('host_script') }}" defer></script>{% endblock %}</head>
<body><header id="qa-portal-header">Synthetic TPS portal</header>
<div hidden data-assembly-board data-sourcing-validation data-bom-upload></div><main id="qa-portal-content">
{% block content %}{% endblock %}</main></body></html>"""})

    def identity() -> str | None:
        return session.get("qa_actor") or (browser_actor if request.remote_addr in {"127.0.0.1", "::1"} else None)

    def issue_token() -> str:
        if "qa_csrf" not in session:
            session["qa_csrf"] = token_urlsafe(32)
        return session["qa_csrf"]

    def valid_token(token: str) -> bool:
        expected = session.get("qa_csrf")
        return isinstance(expected, str) and compare_digest(token.encode(), expected.encode())

    @portal.before_request
    def portal_csrf() -> None:
        if request.method == "POST":
            values = request.form.getlist("csrf_token")
            if len(values) != 1 or not valid_token(values[0]):
                abort(403)

    @portal.after_request
    def same_origin_assets(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; form-action 'self'"
        )
        return response

    @portal.get("/")
    def home() -> Response:
        return redirect(url_for("bom_split.index"))

    @portal.get("/assets/portal.js")
    def host_script() -> Response:
        # Jména se záměrně shodují s lokálními proměnnými modulu.
        return Response(
            "const board = 'host', validation = 'host'; document.documentElement.dataset.portalScript = 'ready';",
            mimetype="text/javascript",
        )

    portal.register_blueprint(create_blueprint(
        url_prefix=PREFIX, resolve_identity=identity,
        has_permission=lambda actor: actor in {EDITOR, SECOND_EDITOR, READER},
        has_sourcing_edit_permission=lambda actor: actor in {EDITOR, SECOND_EDITOR},
        issue_csrf_token=issue_token, validate_csrf_token=valid_token,
    ))
    return portal


def create_browser_app() -> Flask:
    return create_portal(
        Path(os.environ["BOM_SPLIT_DATABASE_PATH"]), Path(os.environ["BOM_SPLIT_UPLOAD_DIR"]), browser_actor=EDITOR,
    )


def synthetic_tsv(children: int = 2) -> bytes:
    headers = [f"Column {index}" for index in range(48)]
    for index, name in ((0, "Level"), (1, "Item"), (2, "Description"), (4, "Type"), (14, "Quantity"),
                        (17, "Extended Quantity"), (18, "Unit Cost")):
        headers[index] = name
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter="\t")
    writer.writerow(headers)
    for level, item, price in [(1, "00001", "2.5"), *[(2, "00002", "0")] * children]:
        row = [""] * 48
        row[:5] = [level, item, f"Synthetic {item}", "", "Part"]
        row[14], row[17], row[18] = "1", "1.25", price
        writer.writerow(row)
    return stream.getvalue().encode("utf-16")
