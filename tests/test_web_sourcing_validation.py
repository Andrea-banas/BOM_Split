import csv
import io
import re
import sqlite3
from contextlib import closing

import pytest
from flask import Flask, request

from app.core.database import ItemData, ItemDatabase
from app.web import upload_storage
from app.web.bom_split import create_blueprint

from test_oracle_upload import TOKEN, edit, new_group_page, oracle_tsv, upload

OWNER = {"Synthetic-Actor": "user-a"}
EDITABLE_SOURCING = "Buy America"


@pytest.fixture
def workflow(tmp_path):
    database = ItemDatabase(tmp_path / "synthetic.sqlite3")
    database.initialize()
    directory = tmp_path / "uploads"
    directory.mkdir()

    def app_for(permission=True):
        app = Flask(__name__)
        app.config.update(TESTING=True, BOM_SPLIT_DATABASE_PATH=database.path, BOM_SPLIT_UPLOAD_DIR=directory)
        app.register_blueprint(create_blueprint(
            resolve_identity=lambda: request.headers.get("Synthetic-Actor"),
            has_permission=lambda actor: actor in ("user-a", "user-b"),
            has_sourcing_edit_permission=(lambda actor: actor == "user-a") if permission else None,
            issue_csrf_token=lambda: TOKEN,
            validate_csrf_token=lambda token: token == TOKEN,
        ))
        return app

    return app_for, database


def confirm_groups(client, groups):
    # První kořen je v obou skupinách a čtvrtý není vybrán.
    assert edit(client, groups, "assign", 0, target="1", item=["0007", "0004"]).status_code == 303
    assert edit(client, groups, "assign", 1, target="2", item="0007").status_code == 303
    result = edit(client, groups, "confirm", 2)
    page = client.get(groups + "?mode=groups", headers=OWNER).text
    url = groups.removesuffix("/groups") + "/validation"
    assert result.status_code == 303 and result.location == url
    assert page.count(">Continue to validation</button>") == 1
    assert "Confirm groups" not in page
    return url


def submit(client, url, action, *, group_version="3", token=TOKEN, **fields):
    return client.post(
        url, data=dict(action=action, version=group_version, csrf_token=token, **fields), headers=OWNER,
    )


def repair(client, url, item, version="", sourcing=EDITABLE_SOURCING, **kwargs):
    return submit(
        client, url, "repair", item=item, item_version=version, sourcing=sourcing,
        material_type="Synthetic material", **kwargs,
    )


def seed(database, item, sourcing=EDITABLE_SOURCING, material_type="Synthetic"):
    return database.insert(ItemData(item, "Original DB description", "Original DB type",
                                    sourcing=sourcing, material_type=material_type))


def counts(page):
    return dict(re.findall(r"<dt>(Checked items|Valid|Missing|Invalid sourcing)</dt><dd>(\d+)</dd>", page))


def test_complete_sourcing_revalidates_before_continue(workflow, tmp_path):
    app_for, db = workflow
    client = app_for().test_client()
    _, groups = new_group_page(client)
    target = groups.removesuffix("/groups") + "/validation"
    assert client.get(target, headers=OWNER).location == groups
    assert submit(client, target, "continue").status_code == 409
    seed(db, "0007", sourcing="Assemble Secheron")
    seed(db, "COMPONENT", sourcing="Noble parts")
    seed(db, "0004")
    url = confirm_groups(client, groups)
    before = db.path.read_bytes()
    response = client.get(url, headers=OWNER)
    assert response.status_code == 200 and response.cache_control.no_store
    assert counts(response.text) == {"Checked items": "3", "Valid": "3", "Missing": "0", "Invalid sourcing": "0"}
    assert "All checked items have valid sourcing." in response.text
    assert 'data-sourcing-valid="true"' in response.text
    assert 'data-sourcing-issues hidden' in response.text
    assert 'data-sourcing-passed role="status">' in response.text
    assert edit(client, groups, "confirm", 3).location == url
    assert f'href="{groups}?mode=groups">Back to Groups</a>' in response.text
    result = submit(client, url, "continue")
    assert result.status_code == 303
    assert "Export completed" in client.get(result.location, headers=OWNER).text
    assert db.path.read_bytes() == before
    assert len(list(tmp_path.rglob("*.xlsx"))) == 2

    db.update(ItemData("COMPONENT"))
    assert submit(client, url, "continue").status_code == 409
    assert "Resolve all sourcing issues" in submit(client, url, "continue").text
    assert edit(client, groups, "remove", 3, source="1", item="0004").status_code == 303
    assert submit(client, url, "continue").status_code == 409


def test_missing_invalid_common_items_and_repair_audit(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    seed(db, "0007", sourcing="Assemble Secheron")
    incomplete = seed(db, "0004", material_type=None)
    receipt, groups = new_group_page(client)
    url = confirm_groups(client, groups)
    response = client.get(url, headers=OWNER)
    assert counts(response.text) == {"Checked items": "3", "Valid": "1", "Missing": "1", "Invalid sourcing": "1"}
    assert "The sourcing record is missing." in response.text
    assert "Material type is missing." in response.text
    assert response.text.count('data-sourcing-issue="missing"') == 1
    assert response.text.count("0007 · TSV row 3") == 2
    assert "Group 1" in response.text and "Group 2" in response.text
    assert "Search" in response.text and "All statuses" in response.text and "Synthetic description 2" in response.text
    assert response.text.count("data-sourcing-save-all") == 1
    assert 'aria-label="Save sourcing for COMPONENT"' not in response.text
    assert 'aria-label="Save sourcing for 0004"' not in response.text
    assert client.get("/bom-split/bom-split-assets/sourcing_validation.js", headers=OWNER).status_code == 200
    assert submit(client, url, "continue").status_code == 409

    assert repair(client, url, "COMPONENT", sourcing="unsupported").status_code == 400
    assert db.get("COMPONENT") is None
    assert repair(client, url, "COMPONENT", sourcing="Noble part").status_code == 303
    assert db.get("COMPONENT").data.description == "Synthetic description 2"
    audit, = db.history("COMPONENT")
    assert audit.operation == "insert" and audit.actor == "user-a"
    assert audit.source == "BOM Split sourcing validation"
    assert counts(client.get(url, headers=OWNER).text)["Missing"] == "0"
    assert repair(client, url, "0004", version=incomplete.updated_at).status_code == 303
    assert db.get("0004").data.description == "Original DB description"
    assert db.get("0004").data.type == "Original DB type"
    assert db.history("0004")[-1].actor == "user-a"
    assert "All checked items have valid sourcing." in client.get(url, headers=OWNER).text
    assert client.get(receipt, headers=OWNER).status_code == 200


def test_last_inline_repair_returns_verified_pass_layout(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    seed(db, "0007")
    seed(db, "0004")
    _, groups = new_group_page(client)
    url = confirm_groups(client, groups)
    before = client.get(url, headers=OWNER).text
    assert 'data-sourcing-valid="false"' in before and 'data-sourcing-passed role="status" hidden' in before
    assert submit(client, url, "continue", group_version="2").status_code == 409
    result = client.post(url, headers={**OWNER, "X-BOM-Row-Save": "1"}, data={
        "action": "repair", "version": "3", "csrf_token": TOKEN, "item": "COMPONENT", "item_version": "",
        "sourcing": "Buy America", "material_type": "Synthetic",
    })
    assert result.status_code == 200 and result.headers["X-BOM-Sourcing-Response"] == "saved"
    assert 'data-sourcing-valid="true"' in result.text
    assert 'data-sourcing-issues hidden' in result.text
    assert 'data-sourcing-passed role="status">' in result.text
    assert counts(result.text) == {"Checked items": "3", "Valid": "3", "Missing": "0", "Invalid sourcing": "0"}


def test_unsupported_stored_sourcing_and_edit_permission(workflow):
    app_for, db = workflow
    client = app_for(permission=False).test_client()
    seed(db, "0007")
    seed(db, "COMPONENT")
    bad = seed(db, "0004")
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("UPDATE items SET sourcing = ? WHERE item_key = ?", ("Synthetic unsupported sourcing", "0004"))
    _, groups = new_group_page(client)
    url = confirm_groups(client, groups)
    response = client.get(url, headers=OWNER)
    assert "The sourcing value is not allowed." in response.text
    assert "Editing requires sourcing permission." in response.text
    assert "Save sourcing" not in response.text
    assert repair(client, url, "0004", bad.updated_at).status_code == 403
    assert len(db.history("0004")) == 1


def test_sourcing_edit_csrf_upload_owner_and_expiry(workflow, monkeypatch):
    app_for, db = workflow
    app = app_for()
    app.config["BOM_SPLIT_UPLOAD_TTL_SECONDS"] = 10
    now = 100
    monkeypatch.setattr(upload_storage, "time", lambda: now)
    client = app.test_client()
    _, groups = new_group_page(client)
    url = confirm_groups(client, groups)
    assert client.get(url, headers={"Synthetic-Actor": "user-b"}).status_code == 404
    assert repair(client, url, "0007", token="bad-token").status_code == 403
    assert repair(client, url, "0007", group_version="1").status_code == 409
    now = 110
    assert client.get(url, headers=OWNER).status_code == 404
    assert repair(client, url, "0007").status_code == 404
    assert db.get("0007") is None


def test_repair_rejects_stale_items_and_preserves_audited_state(workflow, monkeypatch):
    app_for, db = workflow
    client = app_for().test_client()
    old = seed(db, "0004", material_type=None)
    _, groups = new_group_page(client)
    url = confirm_groups(client, groups)
    seed(db, "0007")
    assert repair(client, url, "0007").status_code == 409
    original = ItemDatabase.update_sourcing

    def competing_update(self, item, **fields):
        original(self, item, sourcing="Buy Secheron", material_type="Concurrent",
                 expected_updated_at=fields["expected_updated_at"], actor="synthetic-other", source="Test")
        return original(self, item, **fields)

    monkeypatch.setattr(ItemDatabase, "update_sourcing", competing_update)
    response = repair(client, url, "0004", old.updated_at)
    assert response.status_code == 409 and "Sourcing changed." in response.text
    assert db.get("0004").data.sourcing == "Buy Secheron"
    assert [entry.actor for entry in db.history("0004")] == [None, "synthetic-other"]


def test_failed_audit_rolls_back_sourcing_repair(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    stored = seed(db, "0004", material_type=None)
    _, groups = new_group_page(client)
    url = confirm_groups(client, groups)
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("""
            CREATE TRIGGER synthetic_audit_failure BEFORE INSERT ON item_audit
            BEGIN SELECT RAISE(ABORT, 'synthetic rollback test'); END;
        """)
    response = repair(client, url, "0004", stored.updated_at)
    assert response.status_code == 503
    assert "synthetic rollback test" not in response.text
    assert db.get("0004") == stored and len(db.history("0004")) == 1


def test_validation_matches_existing_filter_order(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    seed(db, "0007", sourcing="Assemble Secheron")
    seed(db, "0004")
    seed(db, "COMPONENT", sourcing="Noble parts")
    headers, root, child, second = csv.reader(io.StringIO(oracle_tsv().decode()), delimiter="\t")
    documentation = child.copy()
    documentation[1], documentation[4], documentation[17] = "IGNORED-DOC", "S-Drawing-Doc", "0"
    hsbt = child.copy()
    hsbt[1] = " --HSBT456401R0001"
    descendant = child.copy()
    descendant[0], descendant[1] = "3", "IGNORED-HSBT-CHILD"
    kept = child.copy()
    kept[0], kept[1] = "3", "CHILD-REQUIRES-SOURCING"
    tsv = io.StringIO(newline="")
    csv.writer(tsv, delimiter="\t").writerows([headers, root, documentation, hsbt, descendant, child, kept, second])
    groups = upload(client, tsv.getvalue().encode()).location
    url = confirm_groups(client, groups)
    response = client.get(url, headers=OWNER)
    assert counts(response.text) == {"Checked items": "4", "Valid": "3", "Missing": "1", "Invalid sourcing": "0"}
    assert "CHILD-REQUIRES-SOURCING" in response.text
    assert not any(item in response.text for item in ("IGNORED-DOC", "HSBT456401R0001", "IGNORED-HSBT-CHILD"))
