import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import copy
from io import BytesIO
from threading import Barrier
from uuid import UUID

import pytest
from flask import Flask, request
from jinja2 import DictLoader
from openpyxl import load_workbook

from app.core.bom_export import BomExportSourcingError, export_bom_workbooks
from app.core.bom_import import import_bom
from app.core.bom_selection import parse_assembly_groups
from app.core.database import ItemData, ItemDatabase
from app.core.sourcing_lookup import ALLOWED_SOURCING
from app.web import upload_storage
from app.web.bom_split import create_blueprint
from app.web.sourcing_validation import build_sourcing_report
from scripts.export_bom_with_cost import main as export_cli

from sourcing_qa_data import GROUPS, ROOTS, create_qa_data
from test_oracle_upload import TOKEN, edit, upload
from test_web_sourcing_validation import OWNER, counts, repair, submit


@pytest.fixture
def qa_workflow(tmp_path):
    tsv, database = create_qa_data(tmp_path)
    directory = tmp_path / "uploads"
    directory.mkdir()
    app = Flask(__name__)
    app.config.update(
        TESTING=True, BOM_SPLIT_DATABASE_PATH=database.path, BOM_SPLIT_UPLOAD_DIR=directory,
        BOM_SPLIT_BASE_TEMPLATE="portal-test.html", QA_ALLOW_EDIT=True,
    )
    app.jinja_loader = DictLoader({"portal-test.html": (
        '<main id="portal-shell"><title>{% block title %}{% endblock %}</title>'
        '{% block head %}{% endblock %}{% block content %}{% endblock %}</main>'
    )})
    app.register_blueprint(create_blueprint(
        resolve_identity=lambda: request.headers.get("Synthetic-Actor"),
        has_permission=lambda actor: actor in ("user-a", "user-b", "viewer"),
        has_sourcing_edit_permission=lambda actor: app.config["QA_ALLOW_EDIT"] and actor in ("user-a", "user-b"),
        issue_csrf_token=lambda: TOKEN,
        validate_csrf_token=lambda token: token == TOKEN,
    ))
    return app, tsv, database


def prepare(client, tsv, actor="user-a"):
    groups = upload(client, tsv.read_bytes(), actor=actor).location
    for version, root in enumerate(ROOTS):
        response = edit(client, groups, "assign", version, target=str(version + 1), item=root, actor=actor)
        assert response.status_code == 303
    response = edit(client, groups, "confirm", 3, actor=actor)
    assert response.status_code == 303 and response.location == groups.removesuffix("/groups") + "/validation"
    return response.location


def test_complex_web_diagnostics_match_export_and_cli(qa_workflow, tmp_path, capsys):
    app, tsv, db = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    result = client.get(url, headers=OWNER)
    assert result.status_code == 200 and '<main id="portal-shell">' in result.text
    assert counts(result.text) == {"Checked items": "13", "Valid": "9", "Missing": "2", "Invalid sourcing": "2"}
    assert "Description or Type differs" in result.text
    assert "Shared &lt;QA &amp; first&gt; description" in result.text
    assert "Alternate description" in result.text and "Part variant" in result.text
    assert "<QA invalid>" not in result.text and "&lt;QA invalid&gt;" in result.text
    for occurrence in ("00001 · TSV row 7", "00002 · TSV row 13", "00003 · TSV row 17"):
        assert occurrence in result.text
    excluded = ("DOC-ZERO", "HSBT456401R0001", "HSBT-CHILD", "00004", "UNSELECTED")
    assert not any(item in result.text for item in excluded)
    assert submit(client, url, "continue", group_version="4").status_code == 409

    report = build_sourcing_report(import_bom(tsv), parse_assembly_groups(GROUPS), db)
    failed_output = tmp_path / "failed"
    with pytest.raises(BomExportSourcingError) as failed:
        export_bom_workbooks(tsv, GROUPS, db.read_sourcing_records(), failed_output, summarize_sourcing_errors=True)
    assert not failed_output.exists()
    actual = [diagnostic for problem in report.problems.values() for diagnostic in problem.diagnostics]
    sort_key = lambda diag: (diag.group.line_number, diag.normalized_item)
    assert sorted(actual, key=sort_key) == sorted(failed.value.diagnostics, key=sort_key)
    assert set(report.problems) == {"00009", "00077", "BAD-SOURCE", "BAD-MATERIAL"}
    assert len(report.problems["00077"].diagnostics) == 3

    for metadata_line in ("", "2"):
        response = repair(client, url, "00077", group_version="4", metadata_line=metadata_line)
        assert response.status_code == 400
        assert "Choose a Description and Type pair" in response.text and db.get("00077") is None
    assert repair(client, url, "00077", group_version="4", metadata_line="13").status_code == 303
    for key, sourcing in (("BAD-SOURCE", "Buy Secheron"), ("BAD-MATERIAL", "Buy America")):
        assert repair(client, url, key, report.problems[key].version, sourcing, group_version="4").status_code == 303
    assert db.get("00077").data.description == "Alternate description"
    assert db.get("00077").data.type == "Part variant"
    assert submit(client, url, "continue", group_version="4").status_code == 409
    assert "00009" in client.get(url, headers=OWNER).text
    assert repair(client, url, "00009", sourcing="Noble parts", group_version="4").status_code == 303
    assert db.get("00009").item_key == "00009"
    assert db.history("00009")[0].actor == "user-a"
    assert counts(client.get(url, headers=OWNER).text) == {
        "Checked items": "13", "Valid": "13", "Missing": "0", "Invalid sourcing": "0",
    }
    export = submit(client, url, "continue", group_version="4")
    assert export.status_code == 303
    page = client.get(export.location, headers=OWNER)
    assert page.status_code == 200 and '<main id="portal-shell">' in page.text
    assert "3 Excel workbooks created" in page.text
    assert {record.sourcing for record in db.read_sourcing_records()} == ALLOWED_SOURCING

    snapshot = db.path.read_bytes()
    output = tmp_path / "cli-output"
    assert export_cli([str(tsv), "--sqlite", str(db.path), "--groups", GROUPS, "--output", str(output)]) == 0
    assert len(list(output.glob("*.xlsx"))) == 3
    assert "Vytvořeno:" in capsys.readouterr().out
    assert db.path.read_bytes() == snapshot
    for index, root in enumerate(ROOTS, start=1):
        response = client.get(f"{export.location}/download/{index}", headers=OWNER, buffered=True)
        assert response.status_code == 200
        cli_file = output / f"BOM_Sourcing_Split_{root}_rev.A00.xlsx"
        with closing(load_workbook(BytesIO(response.data))) as web, closing(load_workbook(cli_file)) as cli:
            assert tuple(web.sheetnames) == tuple(cli.sheetnames) == (
                "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
                "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
            )
            for name in web.sheetnames:
                left, right = web[name], cli[name]
                assert (left.dimensions, left.freeze_panes, left.auto_filter.ref) == (
                    right.dimensions, right.freeze_panes, right.auto_filter.ref,
                )
                assert {key: col.width for key, col in left.column_dimensions.items()} == {
                    key: col.width for key, col in right.column_dimensions.items()
                }
                for left_row, right_row in zip(left.rows, right.rows, strict=True):
                    for a, b in zip(left_row, right_row, strict=True):
                        assert (a.value, a.data_type, a.number_format) == (b.value, b.data_type, b.number_format)
                        assert all(copy(getattr(a, style)) == copy(getattr(b, style)) for style in (
                            "font", "fill", "border", "alignment",
                        ))
    first = output / "BOM_Sourcing_Split_00001_rev.A00.xlsx"
    with closing(load_workbook(first)) as workbook:
        sourcing = workbook["Sourcing"]
        assert [row[0].value for row in sourcing.iter_rows(min_row=2)] == ["00001", "00009"]
        assert sourcing["G2"].value == 1.25
        assert sourcing["H2"].value == '=IF(G2="","",G2*D2)'


def test_validation_rejects_unauthorized_and_forged_requests(qa_workflow):
    app, tsv, database = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    assert client.get(url).status_code == 403
    assert client.get(url, headers={"Synthetic-Actor": "no-module-role"}).status_code == 403
    assert client.get(url, headers={"Synthetic-Actor": "user-b"}).status_code == 404
    assert client.post(url, data={"action": "repair", "version": "4"}, headers=OWNER).status_code == 403
    assert repair(client, url, "UNSELECTED", group_version="4").status_code == 409
    assert repair(client, url, "00001", group_version="4").status_code == 409
    assert submit(client, url, "not-an-action", group_version="4").status_code == 400
    assert submit(client, url, "repair", group_version="4", item="00009", item_version="",
                  sourcing="Noble parts", material_type="  ").status_code == 400
    viewer_url = prepare(client, tsv, actor="viewer")
    viewer = {"Synthetic-Actor": "viewer"}
    assert "Editing requires sourcing permission." in client.get(viewer_url, headers=viewer).text
    assert client.post(viewer_url, data={
        "action": "repair", "version": "4", "csrf_token": TOKEN, "item": "00009", "item_version": "",
        "sourcing": "Noble parts", "material_type": "Synthetic",
    }, headers=viewer).status_code == 403
    assert database.get("00009") is None


@pytest.mark.parametrize("kind", ["unavailable", "wrong-schema"])
def test_validation_hides_database_paths_and_stops_when_db_unavailable(qa_workflow, tmp_path, kind):
    app, tsv, _ = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    path = tmp_path / "private-path-canary.sqlite3"
    if kind == "wrong-schema":
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("CREATE TABLE unrelated (secret TEXT)")
    app.config["BOM_SPLIT_DATABASE_PATH"] = path
    for response in (client.get(url, headers=OWNER), submit(client, url, "continue", group_version="4")):
        assert response.status_code == 503
        assert "private-path-canary" not in response.text and "Traceback" not in response.text
        assert "All checked items have valid sourcing." not in response.text


def test_read_only_storage_hides_editor_and_refuses_changes(qa_workflow, monkeypatch):
    app, tsv, database = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    monkeypatch.setattr("app.web.upload_routes.sourcing_database_is_writable", lambda _: False)
    before = database.path.read_bytes()
    response = client.get(url, headers=OWNER)
    assert response.status_code == 200 and "The sourcing database is read-only." in response.text
    assert "Save sourcing" not in response.text
    response = repair(client, url, "00009", group_version="4")
    assert response.status_code == 503 and "No changes were saved." in response.text
    assert database.path.read_bytes() == before and not database.history("00009")


def test_database_becoming_read_only_during_repair(qa_workflow, monkeypatch):
    app, tsv, database = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)

    def refuse_write(self, data, **kwargs):
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)) as conn:
            conn.execute("UPDATE items SET sourcing = NULL")

    monkeypatch.setattr(ItemDatabase, "insert", refuse_write)
    response = repair(client, url, "00009", group_version="4")
    assert response.status_code == 503 and "The sourcing database is read-only." in response.text
    assert not database.history("00009")


def test_two_users_cannot_insert_same_missing_item_twice(qa_workflow, monkeypatch):
    app, tsv, database = qa_workflow
    ids = iter([UUID("10000000-0000-4000-8000-000000000001"), UUID("20000000-0000-4000-8000-000000000002")])
    monkeypatch.setattr(upload_storage, "uuid4", lambda: next(ids))
    client = app.test_client()
    owners = ("user-a", "user-b")
    urls = [prepare(client, tsv, actor=owner) for owner in owners]
    gate = Barrier(2, timeout=5)
    original = ItemDatabase.insert

    def concurrent_insert(self, data, **kwargs):
        gate.wait()
        return original(self, data, **kwargs)

    def save(pair):
        owner, url = pair
        return owner, app.test_client().post(url, data={
            "action": "repair", "version": "4", "csrf_token": TOKEN, "item": "00009", "item_version": "",
            "sourcing": "Noble parts", "material_type": "Synthetic",
        }, headers={"Synthetic-Actor": owner}).status_code

    monkeypatch.setattr(ItemDatabase, "insert", concurrent_insert)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = dict(pool.map(save, zip(owners, urls, strict=True)))
    assert sorted(outcomes.values()) == [303, 409]
    audit, = database.history("00009")
    assert audit.actor in owners and outcomes[audit.actor] == 303


def test_large_validation_table_and_inline_save(qa_workflow, tmp_path):
    app, _, _ = qa_workflow
    dataset = tmp_path / "large"
    dataset.mkdir()
    tsv, database = create_qa_data(dataset, extra_missing=80)
    app.config["BOM_SPLIT_DATABASE_PATH"] = database.path
    client = app.test_client()
    url = prepare(client, tsv)
    page = client.get(url, headers=OWNER).text
    keys = re.findall(r'data-sourcing-key="([^"]*)" data-sourcing-issue="(?:missing|invalid)"', page)
    assert len(keys) == len(set(keys)) == 84
    assert re.search(r'data-sourcing-details aria-controls="sourcing-00077-detail" aria-expanded="false"', page)
    assert '<tr id="sourcing-00077-detail" class="bom-split__sourcing-detail" hidden>' in page
    assert 'role="img" aria-label="Oracle Description or Type differs"' in page
    assert 'aria-label="Material type for 0000001"' in page
    response = client.post(url, headers={**OWNER, "X-BOM-Row-Save": "1"}, data={
        "action": "repair", "version": "4", "csrf_token": TOKEN, "item": "0000001",
        "item_version": "", "sourcing": "Buy America", "material_type": " Synthetic material ",
    })
    assert response.status_code == 200 and response.cache_control.no_store
    assert response.headers["X-BOM-Sourcing-Response"] == "saved"
    assert 'data-sourcing-saved-key="0000001"' in response.text
    assert counts(response.text) == {"Checked items": "93", "Valid": "10", "Missing": "81", "Invalid sourcing": "2"}
    assert 'data-sourcing-key="0000001" data-sourcing-issue="resolved"' in response.text
    assert 'data-sourcing-key="0000002" data-sourcing-issue="missing"' in response.text
    assert database.get("0000001").data.material_type == " Synthetic material "


def inline_request(client, url, action, item, **fields):
    return client.post(url, headers={**OWNER, "X-BOM-Row-Save": "1"}, data={
        "action": action, "item": item, "version": "4", "csrf_token": TOKEN, **fields,
    })


def test_refresh_returns_externally_resolved_draft_and_latest_database_state(qa_workflow):
    app, tsv, database = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    database.insert(ItemData("00009", sourcing="Noble part", material_type="First external value"), actor="user-b")
    database.insert(ItemData("UNSELECTED", sourcing="Buy America", material_type="Outside current groups"))
    response = inline_request(
        client, url, "repair", "00077", item_version="", sourcing="Buy America", material_type="WEB",
        metadata_line="13", tracked_item=["00009", "UNSELECTED"],
    )
    assert response.headers["X-BOM-Sourcing-Response"] == "saved"
    assert 'data-sourcing-key="00009" data-sourcing-issue="resolved"' in response.text
    assert 'data-sourcing-db-material="First external value"' in response.text
    assert "Outside current groups" not in response.text

    for current in ("Second external value", "Third external value"):
        stored = database.update(ItemData("00009", sourcing="Noble parts", material_type=current), actor="user-b")
        response = inline_request(client, url, "snapshot", "00009")
        assert response.status_code == 200 and response.headers["X-BOM-Sourcing-Response"] == "snapshot"
        assert f'data-sourcing-db-material="{current}"' in response.text
        assert f'data-sourcing-revision="{stored.updated_at}"' in response.text
        assert "data-sourcing-saved-key" not in response.text

    stale = inline_request(client, url, "repair", "00009", item_version="", sourcing="Noble part", material_type="STALE")
    assert stale.status_code == 409 and stale.headers["X-BOM-Sourcing-Response"] == "rejected"
    assert 'data-sourcing-db-material="Third external value"' in stale.text
    assert database.get("00009").data.material_type == "Third external value"


@pytest.mark.parametrize(("cause", "expected"), [("permission", 403), ("readonly", 503)])
def test_inline_permission_changes_return_authoritative_read_only_table(qa_workflow, monkeypatch, cause, expected):
    app, tsv, database = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    assert 'data-sourcing-editable="true"' in client.get(url, headers=OWNER).text
    if cause == "permission":
        app.config["QA_ALLOW_EDIT"] = False
    else:
        monkeypatch.setattr("app.web.upload_routes.sourcing_database_is_writable", lambda _: False)
    response = inline_request(client, url, "repair", "00009", item_version="", sourcing="Noble parts", material_type="DRAFT")
    assert response.status_code == expected
    assert response.headers["X-BOM-Sourcing-Response"] == "rejected"
    assert 'data-sourcing-editable="false"' in response.text
    assert "Save sourcing" not in response.text and "data-sourcing-saved-key" not in response.text
    assert database.get("00009") is None


def test_inline_unknown_response_never_carries_save_acknowledgement(qa_workflow, tmp_path):
    app, tsv, database = qa_workflow
    client = app.test_client()
    url = prepare(client, tsv)
    app.config["BOM_SPLIT_DATABASE_PATH"] = tmp_path / "offline.sqlite3"
    response = inline_request(client, url, "repair", "00009", item_version="", sourcing="Noble parts", material_type="DRAFT")
    assert response.status_code == 503
    assert "X-BOM-Sourcing-Response" not in response.headers and "data-sourcing-saved-key" not in response.text
    assert database.get("00009") is None
