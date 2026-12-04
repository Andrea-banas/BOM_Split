import re
import sqlite3
from contextlib import closing
from importlib import import_module
from pathlib import Path

import pytest
from flask import Flask
from jinja2 import DictLoader

from app.core.database import ItemData, ItemDatabase
from app.web.bom_split import create_blueprint, current_actor
from app.web.dev import create_app


def portal(**config: object) -> Flask:
    app = Flask(__name__)
    app.config.update(TESTING=True, **config)
    return app


def register_authorized(app: Flask, *, prefix: str = "/tps/bom-split") -> None:
    app.register_blueprint(create_blueprint(
        url_prefix=prefix, resolve_identity=lambda: "portal-operator-01",
        has_permission=lambda actor: actor == "portal-operator-01",
    ))


def test_blueprint_renders_using_the_portal_layout_and_generates_prefixed_asset_url() -> None:
    app = portal(BOM_SPLIT_BASE_TEMPLATE="portal/shell.html")
    app.jinja_loader = DictLoader({
        "portal/shell.html": (
            '<title>{% block title %}{% endblock %}</title>'
            '<meta name="portal-shell"><main>{% block content %}{% endblock %}</main>'
            '{% block head %}<meta name="portal-head">{% endblock %}'
        ),
    })

    @app.get("/portal/")
    def portal_index() -> str:
        return "Portal"

    register_authorized(app, prefix="/tools/bom")
    with app.test_client() as client:
        response = client.get("/tools/bom/", headers={"X-User": "untrusted"})
        assert current_actor() == "portal-operator-01"
        assert response.status_code == 200
        page = response.get_data(as_text=True)
        assert "<title>BOM Split</title>" in page and 'name="portal-shell"' in page
        assert 'name="portal-head"' in page
        assert 'class="bom-split-preview"' not in page
        assert re.findall(r'<h2 id="[^"]+">([^<]+)</h2>', page) == [
            "New BOM Split", "BOM Revision", "Sourcing Database",
        ]
        assert page.count('<svg class="bom-split__icon" aria-hidden="true"') == 3
        assert page.count('fill="none" stroke="currentColor"') == 3
        assert "BOM Inspection" not in page
        revision_content = page.split('aria-labelledby="bom-split-revision-title">', 1)[1].split("</section>", 1)[0]
        assert 'href="/tools/bom/revision/upload"' in revision_content and "Start revision" in revision_content
        assert 'href="/tools/bom/new/upload"' in page
        sourcing_content = page.split('id="bom-split-sourcing-title"', 1)[1].split("</section>", 1)[0]
        assert '<h3 id="bom-split-audit-title">Audit history</h3>' in sourcing_content
        assert 'href="/tools/bom/sourcing">Open database</a>' in page
        assert 'href="/tools/bom/sourcing/audit"' in sourcing_content
        assert "Generate a BOM Split workbook with cost from an Oracle TSV." in page
        assert "bom-split__workflow" not in page and "Select assembly groups" not in page
        asset_url = "/tools/bom/bom-split-assets/bom_split.css"
        assert f'href="{asset_url}"' in page
        asset = client.get(asset_url)
        assert asset.status_code == 200 and asset.mimetype == "text/css"
        assert ".bom-split" in asset.text and "prefers-color-scheme: dark" in asset.text
        assert re.findall(r"\.bom-split \.bom-split__cards\s*\{[^}]*grid-template-columns: ([^;]+);", asset.text) == [
            "minmax(0, 1fr)", "repeat(2, minmax(0, 1fr))", "repeat(3, minmax(0, 1fr))",
        ]
        assert "grid-auto-rows: 1fr" in asset.text
        assert "@container bom-split-layout" in asset.text
        assert '[data-theme="light"] .bom-split' in asset.text
        assert '[data-theme="dark"] .bom-split' in asset.text
        assert client.get("/portal/").text == "Portal"
        assert client.get("/bom-split/").status_code == 404


@pytest.mark.parametrize("problem", ["unconfigured", "identity_missing", "permission_missing", "anonymous", "denied", "failure"])
def test_production_fails_closed_for_pages_and_assets(problem: str) -> None:
    app = portal()

    def permission(actor: str) -> bool:
        if problem == "failure":
            raise RuntimeError("sensitive integration detail")
        return actor == "operator" and problem != "denied"

    app.register_blueprint(create_blueprint(
        resolve_identity=(None if problem in ("unconfigured", "identity_missing")
                          else lambda: None if problem == "anonymous" else "operator"),
        has_permission=None if problem in ("unconfigured", "permission_missing") else permission,
    ))
    with app.test_client() as client:
        for path in ("/bom-split/", "/bom-split/bom-split-assets/bom_split.css"):
            response = client.get(path, headers={"X-User": "operator"})
            assert response.status_code == 403
            assert "sensitive integration detail" not in response.text


def test_existing_database_is_checked_read_only(tmp_path: Path) -> None:
    database = ItemDatabase(tmp_path / "persistent" / "catalog.sqlite3")
    database.path.parent.mkdir()
    database.initialize()
    database.insert(ItemData("0007", sourcing="Buy America", material_type="Synthetic"), actor="test")
    before = database.path.read_bytes()
    audit = database.history("0007")
    app = portal(BOM_SPLIT_DATABASE_PATH=database.path)
    register_authorized(app)

    response = app.test_client().get("/tps/bom-split/")

    assert response.status_code == 200
    assert 'class="bom-split__notice"' not in response.text
    assert database.path.read_bytes() == before
    assert database.history("0007") == audit


@pytest.mark.parametrize("problem", ["absent", "relative", "missing", "corrupt", "v1", "deployment"])
def test_database_configuration_issues_are_readable_safe_and_nonmutating(tmp_path: Path, problem: str) -> None:
    path = tmp_path / "synthetic-secret-component.sqlite3"
    app = portal()
    if problem == "relative":
        app.config["BOM_SPLIT_DATABASE_PATH"] = path.name
    elif problem != "absent":
        app.config["BOM_SPLIT_DATABASE_PATH"] = path
    if problem == "corrupt":
        path.write_bytes(b"synthetic invalid database")
    if problem in ("v1", "deployment"):
        ItemDatabase(path).initialize()
    if problem == "v1":
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA user_version = 1")
    if problem == "deployment":
        app.config["BOM_SPLIT_DEPLOYMENT_ROOT"] = tmp_path
    before = path.read_bytes() if path.exists() else None
    register_authorized(app)

    response = app.test_client().get("/tps/bom-split/")

    assert response.status_code == 200 and 'class="bom-split__notice"' in response.text
    assert path.name not in response.text
    assert "Traceback" not in response.text
    expected = {
        "absent": "Configure an absolute path", "relative": "Configure an absolute path",
        "missing": "database is unavailable", "corrupt": "database is unavailable",
        "v1": "schema version 2", "deployment": "outside the deployment directory",
    }
    assert expected[problem] in response.text
    assert (path.read_bytes() if path.exists() else None) == before


def test_local_development_app_only_grants_loopback_access(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOM_SPLIT_DATABASE_PATH", raising=False)
    app = create_app()
    with app.test_client() as client:
        response = client.get("/", follow_redirects=True)
        assert response.status_code == 200 and "<title>BOM Split</title>" in response.text
        assert current_actor() == "local-developer"
        response = client.get("/bom-split/", environ_overrides={"REMOTE_ADDR": "192.0.2.1"})
        assert response.status_code == 403


@pytest.mark.parametrize("module", [
    "diagnose_bom", "diagnose_cost", "diagnose_full_split", "diagnose_sourcing",
    "export_bom", "export_bom_with_cost", "export_cost", "import_sourcing_db",
])
def test_existing_cli_entry_points_still_load(module: str) -> None:
    with pytest.raises(SystemExit) as caught:
        import_module(f"scripts.{module}").main(["--help"])
    assert caught.value.code == 0
