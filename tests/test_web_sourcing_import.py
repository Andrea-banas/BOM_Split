import re
import sqlite3
from contextlib import closing
from io import BytesIO
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

from app.core.database import ItemData
from app.web import upload_storage
from portal_simulation import EDITOR, PREFIX, SECOND_EDITOR, create_portal
from test_full_bom import full, tsv_rows
from test_oracle_upload import TOKEN
from test_portal_integration import csrf, user
from test_web_sourcing_validation import OWNER, workflow

URL = "/bom-split/sourcing/import"
HEADERS = ("Material type", "Description", "Item", "Sourcing", "Special alert")


def row(item, material="Metal", sourcing="Buy America", alert=None):
    return material, None, item, sourcing, alert


def workbook(*rows, other=None, headers=HEADERS, distant_cell=False):
    with closing(Workbook()) as book:
        sheet = book.active
        sheet.title = "Materials"
        sheet.append(headers)
        for values in rows:
            sheet.append(values)
        if distant_cell:
            sheet["A200001"] = "Out of bounds"
        if other is not None:
            second = book.create_sheet("Other list")
            second.append(headers)
            for values in other:
                second.append(values)
        if len(rows) and isinstance(rows[0][2], int):
            sheet["C2"].number_format = "0000"
        content = BytesIO()
        book.save(content)
        return content.getvalue()


def upload(client, payload, *, token=TOKEN, filename="synthetic catalog.xlsx"):
    return client.post(URL, headers=OWNER, data={
        "csrf_token": token, "sourcing_xlsx": (BytesIO(payload), filename),
    })


def submit(client, location, action, actor=OWNER, **fields):
    return client.post(location, headers=actor, data={"csrf_token": TOKEN, "action": action, **fields})


def preview(client, content, sheet="Materials"):
    response = upload(client, content)
    assert response.status_code == 303, response.text
    result = client.get(response.location, headers=OWNER)
    if 'name="sheet"' in result.text:
        result = submit(client, response.location, "preview", sheet=sheet)
    assert result.status_code == 200 and result.cache_control.no_store
    token, = re.findall(r'name="preview_id" value="([^"]*)"', result.text)
    return response.location, result.text, token


def test_only_suitable_sheet_is_automatically_previewed_without_database_writes(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    content = BytesIO(workbook(row('00007')))
    from openpyxl import load_workbook
    with closing(load_workbook(content)) as book:
        book.create_sheet('Notes').append(['Unrelated sheet'])
        content = BytesIO()
        book.save(content)
    before = db.path.read_bytes()
    loaded = upload(client, content.getvalue())
    page = client.get(loaded.location, headers=OWNER)
    assert page.status_code == 200 and counts(page.text)['New items'] == '1'
    assert '00007' in page.text and 'name="sheet"' not in page.text and 'value="preview"' not in page.text
    assert 'value="import"' in page.text and 'Back to BOM Split' not in page.text
    assert db.path.read_bytes() == before
    token, = re.findall(r'name="preview_id" value="([^"]+)"', page.text)
    assert submit(client, loaded.location, 'import', preview_id=token).status_code == 200
    assert db.get('00007').data.item == '00007'


def test_multiple_suitable_sheets_wait_for_explicit_choice(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    loaded = upload(client, workbook(row('LEFT'), other=[row('RIGHT')]))
    page = client.get(loaded.location, headers=OWNER)
    assert 'name="sheet"' in page.text and 'value="preview"' in page.text
    assert 'Loaded items' not in page.text
    assert submit(client, loaded.location, 'import', preview_id='forged').status_code == 400
    assert db.read_sourcing_items() == ()


def test_single_sheet_reload_revalidates_conflict_and_rejects_old_import_token(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    location, _, token = preview(client, workbook(row('NEW')))
    db.insert(ItemData('NEW', sourcing='Buy Secheron', material_type='Other'))
    stale = submit(client, location, 'import', preview_id=token)
    assert stale.status_code == 409 and 'Reload' in stale.text
    assert 'name="preview_id" value=""' in stale.text
    page = client.get(location, headers=OWNER)
    assert counts(page.text)['Conflicts'] == '1'
    assert 'value="preview"' not in page.text
    assert submit(client, location, 'import', preview_id=token).status_code == 409
    assert len(db.history('NEW')) == 1


def counts(text):
    return dict(re.findall(r"<dt>([^<]+)</dt><dd>(\d+)</dd>", text))


def test_preview_is_read_only_then_imports_multiple_and_preserves_audit_and_zeroes(workflow, tmp_path):
    app_for, db = workflow
    db.insert(ItemData("0009", sourcing="Buy America", material_type="Metal"), actor="seed")
    client = app_for().test_client()
    before = db.path.read_bytes()
    location, html, token = preview(client, workbook(row(7, alert="Review"), row("0008"), row("0009")))
    assert counts(html) == {"Loaded items": "3", "New items": "2", "Matching items": "1",
                            "Conflicts": "0", "Invalid items": "0"}
    assert db.path.read_bytes() == before and not db.history("0007")
    result = submit(client, location, "import", preview_id=token, actor_name="forged")
    assert result.status_code == 200 and "2 items added" in result.text
    assert db.get("0007").data.item == "0007" and db.get("0007").data.special_alert == "Review"
    assert db.get("0008").data.item == "0008" and len(db.history("0009")) == 1
    for item in ("0007", "0008"):
        audit, = db.history(item)
        assert audit.actor == "user-a" and audit.source == "Excel import: synthetic catalog.xlsx [Materials]"
    assert not list(tmp_path.rglob("source.xlsx"))
    assert submit(client, location, "import", preview_id=token).status_code == 404
    _, confirmed = full(client, tsv_rows((1, "0007", "S-SA"), (1, "0008", "S-SA")))
    assert "Validation passed" in client.get(confirmed.location, headers=OWNER).text


def test_preview_checks_each_row_and_disables_invalid_batch(workflow):
    app_for, db = workflow
    db.insert(ItemData("0009", sourcing="Buy America", material_type="Metal"))
    client = app_for().test_client()
    bad = workbook(row("NEW"), row("0009", material="Different"), row("DUP"), row("--DUP"),
                   row("MISSING", material=None), row("FORMULA", sourcing='="Buy America"'), row(None))
    location, html, token = preview(client, bad)
    assert counts(html) == {"Loaded items": "7", "New items": "1", "Matching items": "0",
                            "Conflicts": "1", "Invalid items": "5"}
    assert ("Duplicate Item" in html and "Enter a Material type" in html and "Replace this formula" in html
            and "Enter an Item" in html and "Database: Metal" in html)
    assert token == ""
    assert submit(client, location, "import", preview_id="forged").status_code == 409
    assert db.get("NEW") is None


def test_selects_relevant_sheet_and_disallows_old_preview(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    location, _, old = preview(client, workbook(row("LEFT"), other=[row("RIGHT")]))
    page = client.get(location, headers=OWNER)
    assert "Materials" in page.text and "Other list" in page.text
    selected = submit(client, location, "preview", sheet="Other list")
    current, = re.findall(r'name="preview_id" value="([^"]+)"', selected.text)
    assert old != current and submit(client, location, "import", preview_id=old).status_code == 409
    assert submit(client, location, "import", preview_id=current).status_code == 200
    assert db.get("LEFT") is None and db.get("RIGHT") is not None
    assert db.history("RIGHT")[0].source.endswith("[Other list]")


@pytest.mark.parametrize(("contents", "message"), [
    (lambda: b"bad zip", "valid, unencrypted XLSX"),
    (lambda: workbook(row("ROOT"), headers=("Material type", "Description", "Item")), "Missing columns: Sourcing"),
    (lambda: workbook(row("ROOT"), distant_cell=True), "archive or worksheet limits"),
    (lambda: workbook(row("ROOT"), headers=("Material type", "Item", "Item", "Sourcing")), "Duplicate column: Item"),
])
def test_rejects_bad_workbook_before_staging(workflow, tmp_path, contents, message):
    app_for, db = workflow
    result = upload(app_for().test_client(), contents())
    assert result.status_code == 400 and message in result.text
    assert str(tmp_path) not in result.text and not list(tmp_path.rglob("source.xlsx"))
    assert db.read_sourcing_items() == ()


@pytest.mark.parametrize("member", ["../outside.xml", "xl/vbaProject.bin", "xl/externallinks/externalLink1.xml"])
def test_insecure_parts_are_rejected(workflow, member):
    app_for, _ = workflow
    contents = BytesIO(workbook(row("ROOT")))
    with ZipFile(contents, "a") as archive:
        archive.writestr(member, "<data/>")
    assert upload(app_for().test_client(), contents.getvalue()).status_code == 400


def test_modified_file_or_relevant_database_row_requires_new_preview(workflow, tmp_path):
    app_for, db = workflow
    client = app_for().test_client()
    content = workbook(row("FIRST"), row("SECOND"))
    location, _, token = preview(client, content)
    db.insert(ItemData("SECOND", sourcing="Buy America", material_type="Metal"), actor="peer")
    stale = submit(client, location, "import", preview_id=token)
    assert stale.status_code == 409 and "Sourcing changed after preview" in stale.text
    assert db.get("FIRST") is None and len(db.history("SECOND")) == 1
    ready = submit(client, location, "preview", sheet="Materials")
    new_token, = re.findall(r'name="preview_id" value="([^"]+)"', ready.text)
    source, = tmp_path.rglob("source.xlsx")
    source.write_bytes(workbook(row("OTHER")))
    tampered = submit(client, location, "import", preview_id=new_token)
    assert tampered.status_code == 400 and "workbook changed" in tampered.text
    assert db.get("OTHER") is None and db.get("FIRST") is None


def test_import_rolls_back_on_audit_failure(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    location, _, token = preview(client, workbook(row("FIRST"), row("SECOND")))
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("""CREATE TRIGGER stop_import BEFORE INSERT ON item_audit
                        WHEN NEW.item_key = 'SECOND' BEGIN SELECT RAISE(ABORT, 'internal marker'); END""")
    failed = submit(client, location, "import", preview_id=token)
    assert failed.status_code == 503 and "Item SECOND could not be saved" in failed.text
    assert "internal marker" not in failed.text
    assert db.read_sourcing_items() == () and db.history("FIRST") == ()


def test_guards_permission_csrf_ownership_read_only_and_expiration(workflow, tmp_path, monkeypatch):
    app_for, db = workflow
    client = app_for().test_client()
    content = workbook(row("ROOT"))
    assert app_for(permission=False).test_client().get(URL, headers=OWNER).status_code == 403
    assert upload(client, content, token="invalid").status_code == 403
    location, _, token = preview(client, content)
    assert submit(client, location, "import", actor={"Synthetic-Actor": "user-b"}, preview_id=token).status_code == 403
    assert submit(client, location, "import", preview_id=token, csrf_token="invalid").status_code == 403
    with monkeypatch.context() as scoped:
        scoped.setattr("app.web.sourcing_import_routes.sourcing_database_is_writable", lambda _: False)
        assert submit(client, location, "import", preview_id=token).status_code == 403
    elapsed = upload_storage.time()
    monkeypatch.setattr(upload_storage, "time", lambda: elapsed + 3601)
    assert submit(client, location, "import", preview_id=token).status_code == 404
    assert not list(tmp_path.rglob("source.xlsx")) and not db.read_sourcing_items()


def test_cancels_and_cleans_orphan_and_expired_imports(workflow, tmp_path, monkeypatch):
    app_for, db = workflow
    app = app_for()
    client = app.test_client()
    location, _, _ = preview(client, workbook(row("ROOT")))
    assert submit(client, location, "cancel").status_code == 303
    assert not list(tmp_path.rglob("source.xlsx"))
    location, _, _ = preview(client, workbook(row("ROOT")))
    elapsed = upload_storage.time()
    monkeypatch.setattr(upload_storage, "time", lambda: elapsed + 3601)
    result = app.test_cli_runner().invoke(args=["bom_split", "cleanup-uploads"])
    assert result.exit_code == 0 and not list(tmp_path.rglob("source.xlsx"))
    assert client.get(location, headers=OWNER).status_code == 404 and not db.read_sourcing_items()


def test_second_authorized_editor_cannot_access_another_editors_import(workflow, tmp_path):
    _, db = workflow
    directory = tmp_path / "portal-uploads"
    directory.mkdir()
    app = create_portal(db.path, directory)
    owner, peer = (user(app, actor) for actor in (EDITOR, SECOND_EDITOR))
    url = f"{PREFIX}/sourcing/import"
    owner_token, peer_token = (csrf(client.get(url)) for client in (owner, peer))
    loaded = owner.post(url, data={
        "csrf_token": owner_token, "sourcing_xlsx": (BytesIO(workbook(row("ROOT"))), "source.xlsx"),
    })
    assert loaded.status_code == 303
    assert peer.get(loaded.location).status_code == 404
    assert peer.post(loaded.location, data={"csrf_token": peer_token, "action": "cancel"}).status_code == 404
    assert owner.get(loaded.location).status_code == 200 and not db.read_sourcing_items()
