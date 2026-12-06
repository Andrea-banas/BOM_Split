import re
import sqlite3
from contextlib import closing
from time import perf_counter

import pytest

from app.core.database import ItemData

from test_oracle_upload import TOKEN, new_group_page
from test_web_sourcing_validation import OWNER, confirm_groups, repair, seed, workflow

CATALOG = "/bom-split/sourcing"
AUDIT = f"{CATALOG}/audit"
ADD = f"{CATALOG}/add"
EDIT = f"{CATALOG}/edit"


def open_page(client, path=CATALOG, **filters):
    return client.get(path, query_string=filters, headers=OWNER)


def save(client, path, *, key=None, **fields):
    form = {"sourcing": "Buy America", "material_type": "Metal", "csrf_token": TOKEN, **fields}
    return client.post(path, query_string={"item": key} if key else None, data=form, headers=OWNER)


def row_items(html):
    return re.findall(r'<th class="bom-split__sourcing-item" scope="row">([^<]*)</th>', html)


def test_catalog_search_filters_and_sorting(workflow):
    app_for, db = workflow
    db.import_batch([
        ItemData(" --00007", "Čerpadlo %_", "zeta", "Buy America", "Metal"),
        ItemData("00070", "Synthetic valve", "alpha", "Buy America", "Plastic"),
        ItemData("FASTENER", "Čerpadlo bracket", "beta", "Noble parts", "Metal"),
    ], actor="seed", source="QA")
    client = app_for().test_client()
    page = open_page(client)
    assert page.status_code == 200 and page.cache_control.no_store and "3 items found" in page.text
    assert 'aria-sort="ascending"' in page.text
    assert row_items(open_page(client, q="0007").text) == [" --00007", "00070"]
    assert row_items(open_page(client, q=" --00007", match="exact").text) == [" --00007"]
    assert row_items(open_page(client, q="čerpadlo %_", match="exact").text) == [" --00007"]
    assert row_items(open_page(client, q="ČERPADLO", sourcing="Noble parts", material="mETAL").text) == ["FASTENER"]
    assert row_items(open_page(client, q="%_").text) == [" --00007"]
    assert row_items(open_page(client, sort="type", direction="desc").text) == [" --00007", "FASTENER", "00070"]
    assert "No matching items" in open_page(client, q="unmatched").text
    assert open_page(client, q="' OR 1=1 --").status_code == 200
    assert row_items(open_page(client, q="' OR 1=1 --").text) == []
    assert open_page(client, sort="sourcing; DROP TABLE items").status_code == 400
    assert open_page(client, page="-1").status_code == 400


def test_add_edit_and_audit_use_original_metadata_and_identity(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    assert "Add item" in open_page(client, ADD).text
    created = save(client, ADD, item=" --00007", description="<original>", type="Part", actor="forged")
    assert created.status_code == 303
    assert "&lt;original&gt;" in client.get(created.location, headers=OWNER).text
    original = db.get("00007")
    assert original.data.item == " --00007"
    assert save(client, ADD, item="00007").status_code == 409
    edit_page = open_page(client, EDIT, item="00007")
    assert 'name="description"' not in edit_page.text and 'name="version"' in edit_page.text
    assert open_page(client, EDIT, item="MISSING").status_code == 404
    assert save(
        client, EDIT, key="00007", version=original.updated_at, item="REPLACEMENT", description="Changed", type="Changed",
        sourcing="Assemble America", material_type="Wood", actor="forged", source="forged",
    ).status_code == 303
    updated = db.get("00007")
    assert (updated.data.item, updated.data.description, updated.data.type) == (" --00007", "<original>", "Part")
    assert (updated.data.sourcing, updated.data.material_type) == ("Assemble America", "Wood")
    assert db.get("REPLACEMENT") is None
    created_audit, updated_audit = db.history("00007")
    assert created_audit.actor == updated_audit.actor == "user-a"
    assert created_audit.source == updated_audit.source == "BOM Split sourcing database"
    assert (updated_audit.before, updated_audit.after) == (original.data, updated.data)
    assert save(client, EDIT, key="00007", version=updated.updated_at, sourcing="Assemble America",
                material_type="Wood").status_code == 303
    assert db.history("00007") == (created_audit, updated_audit)
    audit = open_page(client, AUDIT, item=" --00007", actor="USER-A", action="update")
    assert audit.status_code == 200 and audit.cache_control.no_store
    assert "1 event found" in audit.text and "Date &amp; time (UTC)" in audit.text
    assert "<td>Sourcing</td><td>Buy America</td><td>Assemble America</td>" in audit.text
    assert "<td>Material type</td><td>Metal</td><td>Wood</td>" in audit.text
    assert "&lt;original&gt;" not in audit.text and "forged" not in audit.text
    assert client.post(AUDIT, headers=OWNER).status_code == 405


@pytest.mark.parametrize("fields", [dict(item="   ---"), dict(item="NEW", sourcing="unknown"),
                                    dict(item="NEW", material_type="  ")])
def test_invalid_add_does_not_write(workflow, fields):
    app_for, db = workflow
    before = db.path.read_bytes()
    assert save(app_for().test_client(), ADD, **fields).status_code == 400
    assert db.path.read_bytes() == before


def test_stale_edit_renders_current_values_and_keeps_draft(workflow):
    app_for, db = workflow
    before = seed(db, "00007")
    client = app_for().test_client()
    assert save(client, EDIT, key="00007", version=before.updated_at, material_type="Concurrent value").status_code == 303
    conflict = save(client, EDIT, key="00007", version=before.updated_at, material_type="Unsaved browser value")
    assert conflict.status_code == 409
    assert "Current material type</dt><dd>Concurrent value" in conflict.text
    assert 'value="Unsaved browser value"' in conflict.text and "Save item" not in conflict.text
    assert "Reload current values" in conflict.text
    assert 'value="Concurrent value"' in open_page(client, EDIT, item="00007").text
    assert save(client, EDIT, key="00007", version="").status_code == 400
    assert len(db.history("00007")) == 2


@pytest.mark.parametrize("filesystem_read_only", [False, True])
def test_read_only_and_unauthorized_requests_do_not_write(workflow, monkeypatch, filesystem_read_only):
    app_for, db = workflow
    row = seed(db, "00007")
    if filesystem_read_only:
        monkeypatch.setattr("app.web.sourcing_routes.sourcing_database_is_writable", lambda _: False)
    client = app_for(permission=filesystem_read_only).test_client()
    before = db.path.read_bytes()
    catalog = open_page(client)
    assert catalog.status_code == 200 and "Read-only" in catalog.text
    assert "Add item" not in catalog.text and "Edit 00007" not in catalog.text
    assert open_page(client, AUDIT).status_code == 200
    for path in (CATALOG, AUDIT, ADD, EDIT):
        assert client.get(path, headers={"Synthetic-Actor": "no-rights"}).status_code == 403
    assert open_page(client, ADD).status_code == 403
    assert open_page(client, EDIT, item="00007").status_code == 403
    assert save(client, ADD, item="NEW").status_code == 403
    assert save(client, EDIT, key="00007", version=row.updated_at).status_code == 403
    assert db.path.read_bytes() == before


def test_csrf_and_audit_failure_leave_no_changes(workflow):
    app_for, db = workflow
    row = seed(db, "00007")
    client = app_for().test_client()
    assert save(client, ADD, item="NEW", csrf_token="fake").status_code == 403
    assert save(client, EDIT, key="00007", version=row.updated_at, csrf_token="fake").status_code == 403
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("CREATE TRIGGER qa_block_audit BEFORE INSERT ON item_audit "
                     "BEGIN SELECT RAISE(ABORT, 'private trigger sentinel'); END")
    denied = save(client, EDIT, key="00007", version=row.updated_at)
    assert denied.status_code == 503 and "private trigger sentinel" not in denied.text
    assert db.get("00007") == row and len(db.history("00007")) == 1


def test_audit_shows_validation_and_catalog_changes_in_utc_order(workflow):
    app_for, db = workflow
    db.insert(ItemData("0007", sourcing="Buy America", material_type="Metal"),
              actor="importer", source=r"C:\synthetic-internal\catalog.xlsx [Example sheet]")
    db.insert(ItemData("0004", sourcing="Buy America", material_type="Metal"),
              actor="importer", source="/synthetic-private/unix.xlsx [Example sheet]")
    client = app_for().test_client()
    _, groups = new_group_page(client)
    validation = confirm_groups(client, groups)
    assert repair(client, validation, "COMPONENT", sourcing="Noble part").status_code == 303
    created = db.get("COMPONENT")
    assert save(client, EDIT, key="COMPONENT", version=created.updated_at, sourcing="Assemble America").status_code == 303
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("UPDATE item_audit SET changed_at = ? WHERE item_key = ? AND operation = ?",
                     ("2025-01-03T23:59:59.999999+00:00", "COMPONENT", "insert"))
        conn.execute("UPDATE item_audit SET changed_at = ? WHERE item_key = ? AND operation = ?",
                     ("2025-01-04T00:00:00.000000+00:00", "COMPONENT", "update"))
    full = open_page(client, AUDIT)
    assert full.text.index("BOM Split sourcing database") < full.text.index("BOM Split sourcing validation")
    assert "catalog.xlsx [Example sheet]" in full.text and "synthetic-internal" not in full.text
    assert "unix.xlsx [Example sheet]" in full.text and "synthetic-private" not in full.text
    day = open_page(client, AUDIT, item="COMPONENT", from_date="2025-01-03", to_date="2025-01-03")
    assert "1 event found" in day.text and "BOM Split sourcing validation" in day.text
    assert "BOM Split sourcing database" not in day.text
    assert "0 events found" in open_page(client, AUDIT, actor="other").text
    assert open_page(client, AUDIT, from_date="2025-01-04", to_date="2025-01-03").status_code == 400


def test_paginates_and_measures_search_of_twenty_thousand_synthetic_items(workflow):
    app_for, db = workflow
    db.import_batch((
        ItemData(f"0{index:05d}", f"Synthetic item {index:05d}", sourcing="Buy America", material_type="Metal")
        for index in range(20_000)
    ), actor="benchmark", source="test fixture")
    client = app_for().test_client()
    first = open_page(client, direction="desc")
    second = open_page(client, direction="desc", page="2")
    assert first.status_code == second.status_code == 200
    assert "20000 items found" in first.text and "Page 1 of 400" in first.text
    assert row_items(first.text) == [f"0{index:05d}" for index in range(19999, 19949, -1)]
    assert row_items(second.text) == [f"0{index:05d}" for index in range(19949, 19899, -1)]
    assert "Next page" in first.text and "Previous page" in second.text
    elapsed = {}
    for name, filters, count in (
        ("partial", dict(q="Synthetic item 123", material="metal", sourcing="Buy America"), "100 items found"),
        ("exact", dict(q="012345", match="exact"), "1 item found"),
    ):
        start = perf_counter()
        result = open_page(client, **filters)
        elapsed[name] = (perf_counter() - start) * 1000
        assert result.status_code == 200 and count in result.text
    print(f"20,000 synthetic items: partial + two filters {elapsed['partial']:.1f} ms; exact {elapsed['exact']:.1f} ms")
    audit = open_page(client, AUDIT, actor="benchmark", page="2")
    assert audit.status_code == 200 and "20000 events found" in audit.text and "Page 2 of 400" in audit.text

def test_sourcing_and_audit_errors_identify_the_invalid_values(workflow):
    app_for, db = workflow
    client = app_for().test_client()
    edit = save(client, ADD, item="DEMO", sourcing="<unknown>", material_type="")
    assert edit.status_code == 400
    assert "Item: DEMO" in edit.text and "Found: &lt;unknown&gt;" in edit.text
    assert "Buy America" in edit.text and "Enter the material type and save again" in edit.text
    assert db.get("DEMO") is None
    rejected = open_page(client, AUDIT, from_date="2026-03-01", to_date="2026-01-01")
    assert rejected.status_code == 400
    assert "2026-03-01 to 2026-01-01" in rejected.text and "Swap the dates" in rejected.text
