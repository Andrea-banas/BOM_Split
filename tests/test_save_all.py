import json
import sqlite3
from contextlib import closing

import pytest

from app.core.database import ItemData, ItemDatabase, SourcingWrite
from app.web import upload_storage
from portal_simulation import EDITOR, READER
from revision_web_fixtures import MISSING
from test_full_bom import full, tsv_rows
from test_oracle_upload import TOKEN
from test_portal_integration import user
from test_revision_web import _upload, revision_fixture
from test_web_sourcing_validation import OWNER, counts, seed, workflow


def change(item, *, version="", sourcing="Buy America", material="Metal", metadata=""):
    return dict(item=item, item_version=version, sourcing=sourcing, material_type=material, metadata_line=metadata)


def save(client, url, rows, *, token=TOKEN, version="1", actor=OWNER):
    return client.post(url, headers={**actor, "X-BOM-Row-Save": "1"}, data={
        "action": "save_all", "csrf_token": token, "version": version, "changes": json.dumps(rows),
    })


def validation(client):
    content = tsv_rows(*((1, item, "S-SA") for item in ("0007", "0004", "0005")))
    _, response = full(client, content)
    assert response.status_code == 303
    return response.location


@pytest.mark.parametrize("existing", [(), ("0007",), ("0007", "0004")])
def test_save_all_can_insert_update_mix_and_save_only_ready_items(workflow, existing):
    app_for, db = workflow
    versions = {item: seed(db, item, material_type=None).updated_at for item in existing}
    client = app_for().test_client()
    url = validation(client)
    response = save(client, url, [change(item, version=versions.get(item, "")) for item in ("0007", "0004")])
    assert response.status_code == 200 and response.headers["X-BOM-Sourcing-Response"] == "saved"
    assert counts(response.text) == {"Checked items": "3", "Valid": "2", "Missing": "1", "Invalid sourcing": "0"}
    assert db.get("0005") is None
    for item in ("0007", "0004"):
        changed = db.history(item)[-1]
        assert changed.operation == ("update" if item in existing else "insert")
        assert changed.actor == "user-a" and changed.source == "BOM Split sourcing validation"
        assert changed.after.material_type == "Metal"
        if item in existing:
            assert changed.before.description == changed.after.description == "Original DB description"
    final = save(client, url, [change("0005")])
    assert final.status_code == 200 and 'data-sourcing-valid="true"' in final.text
    assert "Validation passed" in final.text


@pytest.mark.parametrize(("invalid", "status", "reason"), [
    (change("0004", material=" "), 400, "Material type is missing"),
    (change("0004", sourcing="Unrecognized"), 400, "Sourcing is missing or unsupported"),
    (change("0004", material=None), 400, "the sourcing form is incomplete or invalid"),
    (change("---0007"), 400, "duplicate entry"),
    (change("OUTSIDE"), 409, "no longer in the current validation"),
])
def test_save_all_rejects_bad_rows_without_writing_any(workflow, invalid, status, reason):
    app_for, db = workflow
    client = app_for().test_client()
    response = save(client, validation(client), [change("0007"), invalid])
    assert response.status_code == status and reason in response.text
    assert response.headers["X-BOM-Sourcing-Response"] == "rejected"
    assert db.read_sourcing_items() == ()


def test_save_all_rolls_back_items_and_audit_when_last_write_fails(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("""CREATE TRIGGER stop_sourcing_audit BEFORE INSERT ON item_audit
                        WHEN NEW.item_key = '0004' BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
    response = save(client, validation(client), [change("0007"), change("0004")])
    assert response.status_code == 503 and "Item 0004 could not be saved" in response.text
    assert db.read_sourcing_items() == () and db.history("0007") == ()


def test_save_all_checks_versions_inside_the_write_transaction(workflow, monkeypatch):
    app_for, db = workflow
    version = seed(db, "0004", material_type=None).updated_at
    client = app_for().test_client()
    url = validation(client)
    original = ItemDatabase.write_sourcing_batch

    def concurrent_write(database, changes, **audit):
        database.update_sourcing("0004", sourcing="Noble part", material_type="Peer",
                                 expected_updated_at=version, actor="peer", source="test")
        return original(database, changes, **audit)

    monkeypatch.setattr(ItemDatabase, "write_sourcing_batch", concurrent_write)
    response = save(client, url, [change("0007"), change("0004", version=version)])
    assert response.status_code == 409 and "Conflict for Item 0004" in response.text
    assert db.get("0007") is None and db.history("0007") == ()
    assert db.get("0004").data.material_type == "Peer"
    assert db.history("0004")[-1].actor == "peer"


def test_identical_batch_value_preserves_version_and_audit(workflow):
    _, db = workflow
    original = seed(db, "0004", material_type="Metal")
    saved, = db.write_sourcing_batch(
        [SourcingWrite(ItemData("0004", sourcing="Buy America", material_type="Metal"), original.updated_at)],
        actor="editor", source="test",
    )
    assert saved == original and len(db.history("0004")) == 1


def test_save_all_validates_the_oracle_metadata_choice(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    _, confirmed = full(client, tsv_rows((1, "0007", "S-SA"), (2, "SHARED", "Part"),
                                        (1, "0004", "S-SA"), (2, "SHARED", "S-SA")))
    for metadata in ("", "2"):
        response = save(client, confirmed.location, [change("0007"), change("SHARED", metadata=metadata)])
        assert response.status_code == 400 and "Description and Type pair" in response.text
        assert db.read_sourcing_items() == ()
    response = save(client, confirmed.location, [change("0007"), change("SHARED", metadata="5")])
    assert response.status_code == 200 and db.get("SHARED").data.type == "S-SA"


def test_save_all_checks_csrf_owner_permission_expiration_and_form_version(workflow, monkeypatch):
    app_for, db = workflow
    client = app_for().test_client()
    url = validation(client)
    batch = [change("0007")]
    assert save(client, url, batch, token="invalid").status_code == 403
    assert save(client, url, batch, actor={"Synthetic-Actor": "user-b"}).status_code == 404
    assert save(app_for(permission=False).test_client(), url, batch).status_code == 403
    assert save(client, url, batch, version="0").status_code == 409
    now = upload_storage.time()
    monkeypatch.setattr(upload_storage, "time", lambda: now + 3601)
    assert save(client, url, batch).status_code == 404
    assert db.read_sourcing_items() == ()


def test_revision_uses_same_save_all_workflow_and_audit(revision_fixture):
    app, fixture = revision_fixture
    client = user(app, EDITOR)
    url, token, _ = _upload(client, fixture)
    version = url.split("/")[-2]
    reader = user(app, READER)
    own_url, own_token, _ = _upload(reader, fixture)
    assert save(reader, own_url, [change(MISSING)], version=own_url.split("/")[-2],
                token=own_token, actor={}).status_code == 403
    response = save(client, url, [change(MISSING)], token=token, version=version, actor={})
    assert response.status_code == 200 and 'data-sourcing-valid="true"' in response.text
    audit = fixture.database.history(MISSING)[-1]
    assert audit.actor == EDITOR and audit.source == "BOM Revision sourcing validation"
