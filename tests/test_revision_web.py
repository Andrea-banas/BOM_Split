import io
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from threading import Barrier, Event
from time import time
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core.database import ItemData
from app.core.project_metadata import ProjectMetadata, read_project_metadata, write_project_metadata
from app.web import revision_routes, revision_storage, upload_storage
from portal_simulation import DENIED, EDITOR, PREFIX, READER, SECOND_EDITOR, create_portal, synthetic_tsv
from revision_web_fixtures import MISSING, build_revision_fixture
from test_portal_integration import confirmed, create_xlsx, csrf, user
from test_revision_input import bom_row, make_tsv, make_workbook

UPLOAD = f"{PREFIX}/revision/upload"


@pytest.fixture
def revision_fixture(tmp_path):
    fixture = build_revision_fixture(tmp_path / "fixture")
    portal = create_portal(fixture.database.path, fixture.uploads)
    portal.config["TESTING"] = True
    return portal, fixture


def _send(client, fixture, form, *, history=None, oracle_name=None, token=None):
    [attempt] = re.findall(r'name="attempt" value="([^"]+)"', form.text)
    return client.post(UPLOAD, data={
        "csrf_token": token or csrf(form), "attempt": attempt,
        "oracle_tsv": (io.BytesIO(fixture.oracle.read_bytes()), oracle_name or fixture.oracle.name),
        "previous_xlsx": [(io.BytesIO(path.read_bytes()), path.name)
                          for path in (fixture.history if history is None else history)],
    })


def _upload(client, fixture, history=None, theme="light"):
    form = client.get(f"{UPLOAD}?theme={theme}")
    assert form.status_code == 200 and f'data-theme="{theme}"' in form.text
    assert "Synthetic TPS portal" in form.text and "Current Oracle TSV" in form.text
    created = _send(client, fixture, form, history=history)
    assert created.status_code == 303
    return created.location, csrf(form), form


def _post(client, validation, token, action="continue", **values):
    return client.post(validation, data={
        "csrf_token": token, "version": validation.split("/")[-2], "action": action, **values,
    })


def _repair(client, validation, token, expected=""):
    return client.post(validation, data={
        "csrf_token": token, "version": validation.split("/")[-2], "action": "repair", "item": MISSING,
        "item_version": expected, "sourcing": "Buy America", "material_type": "Synthetic metal",
        "author": "untrusted",
    }, headers={"X-BOM-Row-Save": "1"})


def _fill_missing(fixture):
    fixture.database.insert(ItemData(MISSING, sourcing="Buy America", material_type="Synthetic metal"), actor="fixture")


def test_revision_project_override_survives_validation_and_export(tmp_path, revision_fixture):
    portal, fixture = revision_fixture
    _fill_missing(fixture)
    client = user(portal, EDITOR)
    other = user(portal, SECOND_EDITOR)
    oracle_rows = [bom_row(1, "001001")]
    oracle = make_tsv(tmp_path, oracle_rows)
    previous = make_workbook(tmp_path, "project", "C00", oracle_rows)
    canonical = tmp_path / "DEMO_BOM_SPLIT_001001_rev.C00.xlsx"
    with closing(load_workbook(previous)) as book:
        write_project_metadata(book, ProjectMetadata("DEMO", "C00", "C00", "groups", ("001001",)))
        book.save(canonical)
    incoming = replace(fixture, oracle=oracle, history=(canonical,))
    form = client.get(UPLOAD)
    created = _send(client, incoming, form, oracle_name="unknown.tsv")
    assert created.status_code == 303
    validation, token = created.location, csrf(form)
    page = client.get(validation)
    assert page.status_code == 422 and "Apply project details" in page.text
    assert _post(client, validation, "invalid", "project", project_id="DEMO", oracle_revision="D07").status_code == 403
    assert _post(other, validation, csrf(other.get(UPLOAD)), "project", project_id="DEMO", oracle_revision="D07").status_code == 404
    assert _post(client, validation, token, "project", project_id=["DEMO", "OTHER"], oracle_revision="D07").status_code == 400
    assert _post(client, validation, token, "project", project_id="OTHER", oracle_revision="D07").location == validation
    assert _post(client, validation, token).status_code == 422
    assert _post(client, validation, token, "project", project_id="DEMO", oracle_revision="d07").location == validation
    assert 'name="oracle_revision" value="D07"' in client.get(validation).text
    result = _post(client, validation, token)
    assert result.status_code == 303
    response = client.get(result.location + "/workbook/1", buffered=True)
    assert response.status_code == 200 and "DEMO_BOM_SPLIT_001001_rev.C01.xlsx" in response.headers["Content-Disposition"]
    with ZipFile(io.BytesIO(response.data)) as archive:
        assert read_project_metadata(archive) == ProjectMetadata("DEMO", "C01", "D07", "groups", ("001001",))


def test_revision_upload_repair_export_download_with_three_workbooks_six_roots_and_legacy_no_cost(revision_fixture):
    portal, fixture = revision_fixture
    editor, reader, denied = (user(portal, actor) for actor in (EDITOR, READER, DENIED))
    validation, token, form = _upload(editor, fixture, theme="dark")
    assert _send(editor, fixture, form).location == validation
    assert _send(editor, fixture, form, history=fixture.history[:1]).status_code == 400
    valid = editor.get(validation)
    for book in fixture.history:
        assert book.name in valid.text
    for item in ("001001", "001002", "001003", "001004", "001005", "001006"):
        assert item in valid.text
    for entry in ("A00 → A01", "C03 → C04", "A08 → A09"):
        assert entry in valid.text
    assert "Back to Groups" not in valid.text and "Sourcing issues" in valid.text
    assert valid.cache_control.no_store and valid.headers["Referrer-Policy"] == "no-referrer"
    assert reader.get(validation).status_code == 404 and denied.get(validation).status_code == 403
    assert _post(editor, validation, token).status_code == 409
    assert editor.get(validation.replace("/validation", "/results")).status_code == 404

    saved = _repair(editor, validation, token)
    assert saved.status_code == 200 and saved.headers["X-BOM-Sourcing-Response"] == "saved"
    assert 'data-sourcing-valid="true"' in saved.text and "Validation passed" in saved.text
    audit, = fixture.database.history(MISSING)
    assert audit.actor == EDITOR and audit.source == "BOM Revision sourcing validation"
    assert audit.after.description == "Synthetic description" and audit.after.type == "Part"
    assert EDITOR in editor.get(f"{PREFIX}/sourcing/audit?item={MISSING}").text
    before = {path: path.read_bytes() for path in (fixture.oracle, *fixture.history, fixture.database.path)}
    result = _post(editor, validation, token)
    assert result.status_code == 303 and result.location.endswith("/results")
    assert _post(editor, validation, token).location == result.location
    page = editor.get(result.location)
    assert "3 updated workbooks" in page.text and "10 changes" in page.text
    assert "The New Revision cell is blank" in page.text
    zip_address = f"{result.location}/zip"
    assert reader.get(zip_address).status_code == 404 and denied.get(zip_address).status_code == 403
    assert editor.get(f"{result.location}/workbook/0").status_code == 404
    assert editor.get(f"{result.location}/workbook/4").status_code == 404
    archive_response = editor.get(zip_address, buffered=True)
    assert archive_response.mimetype == "application/zip" and archive_response.cache_control.no_store
    with ZipFile(io.BytesIO(archive_response.data)) as archive:
        assert archive.namelist() == [
            "BOM_Sourcing_Split_Demo_1_rev.A01.xlsx", "BOM_Sourcing_Split_Demo_2_rev.C04.xlsx",
            "BOM_Sourcing_Split_Demo_3_rev.A09.xlsx", "Revision_Report.xlsx",
        ]
        for number, (name, sheet) in enumerate(zip(archive.namelist(), ("A01", "C04", "A09")), 1):
            response = editor.get(f"{result.location}/workbook/{number}", buffered=True)
            assert response.data == archive.read(name) and f'filename={name}' in response.headers["Content-Disposition"]
            with closing(load_workbook(io.BytesIO(response.data))) as workbook:
                assert len(workbook.sheetnames) == 9 and workbook.sheetnames[-1] == f"Revision_{sheet}"
        report_response = editor.get(f"{result.location}/report", buffered=True)
        assert report_response.data == archive.read("Revision_Report.xlsx")
        with closing(load_workbook(io.BytesIO(report_response.data))) as workbook:
            assert workbook.active.max_row == 11
            [row] = [row for row in workbook.active.iter_rows(min_row=2) if row[3].value == "DEMO-CLEAR"]
            assert row[2].value == "Revision change" and row[5].value is None and row[5].font.bold
            assert row[5].font.color.rgb == "FFFF0000"
    assert before == {path: path.read_bytes() for path in before}


def test_read_only_can_validate_and_export_but_cannot_repair(revision_fixture):
    portal, fixture = revision_fixture
    reader = user(portal, READER)
    validation, token, _ = _upload(reader, fixture, history=(fixture.history[0],))
    page = reader.get(validation)
    assert 'data-sourcing-editable="false"' in page.text and "Editing requires sourcing permission" in page.text
    assert "data-sourcing-form" not in page.text
    blocked = _repair(reader, validation, token)
    assert blocked.status_code == 403 and fixture.database.get(MISSING) is None
    assert _post(reader, validation, token).status_code == 409
    _fill_missing(fixture)
    result = _post(reader, validation, token)
    assert result.status_code == 303
    with ZipFile(io.BytesIO(reader.get(f"{result.location}/zip", buffered=True).data)) as archive:
        assert len(archive.namelist()) == 2


def test_invalid_input_and_unsafe_names_never_publish_and_removal_requires_owner_and_csrf(revision_fixture):
    portal, fixture = revision_fixture
    editor, peer = user(portal, EDITOR), user(portal, SECOND_EDITOR)
    form = editor.get(UPLOAD)
    assert _send(editor, fixture, form, token="wrong").status_code == 403
    assert _send(editor, fixture, form, oracle_name="../escaped.tsv").status_code == 400
    assert _send(editor, fixture, form, oracle_name="CON.tsv").status_code == 400
    invalid = fixture.oracle.with_name("BOM_Sourcing_Split_Invalid_rev.A00.xlsx")
    invalid.write_bytes(b"synthetic invalid workbook")
    portal.config["BOM_SPLIT_REVISION_MAX_WORKBOOKS"] = 1
    assert _send(editor, fixture, form).status_code == 413
    validation, token, _ = _upload(editor, fixture, history=(invalid,))
    rejected = editor.get(validation)
    assert rejected.status_code == 422 and invalid.name in rejected.text and "damaged" in rejected.text
    assert str(fixture.uploads) not in rejected.text
    assert _post(editor, validation, token).status_code == 422
    assert editor.get(validation.replace("/validation", "/results/zip")).status_code == 404
    cancel = validation.replace("/validation", "/cancel")
    assert editor.post(cancel, data={"csrf_token": "wrong"}).status_code == 403
    assert peer.post(cancel, data={"csrf_token": csrf(peer.get(UPLOAD))}).status_code == 404
    assert editor.post(cancel, data={"csrf_token": token}).status_code == 303
    assert editor.get(validation).status_code == 404


@pytest.mark.parametrize("config", [
    "BOM_SPLIT_REVISION_MAX_BYTES", "BOM_SPLIT_REVISION_XLSX_MAX_BYTES", "BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES",
])
def test_revision_limits_include_combined_upload_and_unpacked_sizes(revision_fixture, config):
    portal, fixture = revision_fixture
    portal.config[config] = 100
    editor = user(portal, EDITOR)
    result = _send(editor, fixture, editor.get(UPLOAD))
    if config == "BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES":
        assert result.status_code == 303
        result = editor.get(result.location)
    assert result.status_code == 413 and "limit" in result.text
    assert not list(fixture.uploads.rglob("manifest.json"))


def test_changed_upload_and_unsupported_history_return_sanitized_errors(revision_fixture):
    portal, fixture = revision_fixture
    editor = user(portal, EDITOR)
    _fill_missing(fixture)
    validation, token, _ = _upload(editor, fixture, history=(fixture.history[0],))
    work, = fixture.uploads.rglob(fixture.history[0].name)
    with work.open("ab") as stream:
        stream.write(b"synthetic mutation")
    altered = _post(editor, validation, token)
    assert altered.status_code == 422 and "changed or is no longer available" in altered.text
    assert str(work.parent) not in altered.text
    assert not list(fixture.uploads.rglob("manifest.json"))

    rows = (bom_row(1, "001001", extended="1"),)
    unsafe = make_workbook(fixture.oracle.parent, "Unsafe", "A03", rows, history=("Revision_A01",))
    with closing(load_workbook(unsafe)) as book:
        book["Revision_A01"]["B1"] = "=Sourcing!D2"
        book.save(unsafe)
    second, token, _ = _upload(editor, fixture, history=(unsafe,))
    assert _post(editor, second, token).status_code == 422
    result = _post(editor, second, token)
    assert "Revision_A01" in result.text and "formula cannot be safely preserved" in result.text
    assert str(fixture.uploads) not in result.text
    assert editor.get(second.replace("/validation", "/results")).status_code == 404


def test_duplicate_continue_is_serialized_and_expired_download_lease_blocks_cleanup(revision_fixture, monkeypatch):
    portal, fixture = revision_fixture
    portal.config["BOM_SPLIT_UPLOAD_TTL_SECONDS"] = 60
    now = time()
    monkeypatch.setattr(upload_storage, "time", lambda: now)
    monkeypatch.setattr(revision_storage, "time", lambda: now)
    _fill_missing(fixture)
    editor, second_session = user(portal, EDITOR), user(portal, EDITOR)
    validation, token, _ = _upload(editor, fixture, history=(fixture.history[0],))
    second_token = csrf(second_session.get(UPLOAD))
    started, release = Event(), Event()
    generate = revision_routes.generate_revision

    def wait_for_second(*args):
        started.set()
        assert release.wait(10)
        return generate(*args)

    monkeypatch.setattr(revision_routes, "generate_revision", wait_for_second)
    with ThreadPoolExecutor() as pool:
        in_progress = pool.submit(_post, editor, validation, token)
        try:
            assert started.wait(10)
            other = _post(second_session, validation, second_token)
            assert other.status_code == 409 and "busy" in other.text
            assert second_session.get(validation.replace("/validation", "/results")).status_code == 409
        finally:
            release.set()
        exported = in_progress.result(timeout=15)
    assert exported.status_code == 303
    assert _post(second_session, validation, second_token).location == exported.location
    assert len(list(fixture.uploads.rglob("manifest.json"))) == 1

    download = editor.get(f"{exported.location}/zip", buffered=False)
    try:
        assert download.status_code == 200
        now += 61
        cleanup = portal.test_cli_runner().invoke(args=["bom_split", "cleanup-uploads"])
        assert cleanup.exit_code == 0 and "removed: 0" in cleanup.output
    finally:
        download.close()
    cleanup = portal.test_cli_runner().invoke(args=["bom_split", "cleanup-uploads"])
    assert cleanup.exit_code == 0 and "removed: 1" in cleanup.output
    assert editor.get(exported.location).status_code == 404
    assert not list(fixture.uploads.rglob("*.xlsx"))


def test_zero_changes_and_different_owners_can_publish_concurrently(tmp_path, monkeypatch):
    rows = (bom_row(1, "001001"),)
    fixture = build_revision_fixture(tmp_path / "fixture")
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "same", "C09", rows)
    fixture = replace(fixture, oracle=oracle)
    portal = create_portal(fixture.database.path, fixture.uploads)
    a, b = user(portal, EDITOR), user(portal, SECOND_EDITOR)
    left, token_a, _ = _upload(a, fixture, history=(previous,))
    right, token_b, _ = _upload(b, fixture, history=(previous,))
    while left.split("/")[-2][:2] == right.split("/")[-2][:2]:
        right, token_b, _ = _upload(b, fixture, history=(previous,))
    barrier = Barrier(2, timeout=10)
    export = revision_storage.export_bom_revision

    def together(*args, **kwargs):
        barrier.wait()
        return export(*args, **kwargs)

    monkeypatch.setattr(revision_storage, "export_bom_revision", together)
    with ThreadPoolExecutor() as pool:
        jobs = (pool.submit(_post, a, left, token_a), pool.submit(_post, b, right, token_b))
        first, second = [job.result(timeout=20) for job in jobs]
    assert first.status_code == second.status_code == 303
    assert a.get(second.location).status_code == 404 and b.get(first.location).status_code == 404
    assert "0 changes" in a.get(first.location).text
    report = a.get(f"{first.location}/report", buffered=True)
    with closing(load_workbook(io.BytesIO(report.data))) as workbook:
        assert workbook.active.max_row == 1 and workbook.active.auto_filter.ref == "A1:K1"

def test_read_only_storage_and_zip_failure_leave_no_new_outputs(revision_fixture, monkeypatch):
    portal, fixture = revision_fixture
    editor = user(portal, EDITOR)
    validation, token, _ = _upload(editor, fixture, history=(fixture.history[0],))
    monkeypatch.setattr(revision_routes, "sourcing_database_is_writable", lambda _: False)
    blocked = _repair(editor, validation, token)
    assert blocked.status_code == 503
    assert "The sourcing database is read-only." in blocked.text
    assert fixture.database.get(MISSING) is None
    _fill_missing(fixture)
    native_zip = revision_storage.ZipFile

    def fail_write(path, mode="r"):
        if mode == "x":
            raise OSError("Private synthetic path")
        return native_zip(path, mode)

    monkeypatch.setattr(revision_storage, "ZipFile", fail_write)
    refused = _post(editor, validation, token)
    assert refused.status_code == 503 and "No new files were published" in refused.text
    assert "Private synthetic path" not in refused.text
    assert editor.get(validation.replace("/validation", "/results/report")).status_code == 404
    assert not list(fixture.uploads.rglob("manifest.json"))
    assert not list(fixture.uploads.rglob(".revision-*"))

def test_invalid_existing_sourcing_is_repaired_with_optimistic_version_and_keeps_metadata(revision_fixture):
    portal, fixture = revision_fixture
    existing = fixture.database.insert(ItemData(
        MISSING, description="Existing catalog description", type="Existing type",
        sourcing="Buy America", material_type=None,
    ), actor="fixture")
    editor = user(portal, EDITOR)
    validation, token, _ = _upload(editor, fixture, history=(fixture.history[0],))
    page = editor.get(validation)
    assert 'data-sourcing-issue="invalid"' in page.text and "Material type is missing" in page.text
    stale = _repair(editor, validation, token, expected="stale-version")
    assert stale.status_code == 409 and stale.headers["X-BOM-Sourcing-Response"] == "rejected"
    assert fixture.database.get(MISSING).data.material_type is None
    saved = _repair(editor, validation, token, expected=existing.updated_at)
    assert saved.status_code == 200 and saved.headers["X-BOM-Sourcing-Response"] == "saved"
    assert "Validation passed" in saved.text
    repaired = fixture.database.get(MISSING).data
    assert (repaired.description, repaired.type, repaired.material_type) == (
        "Existing catalog description", "Existing type", "Synthetic metal",
    )
    assert fixture.database.history(MISSING)[-1].actor == EDITOR

def test_browser_download_suffix_survives_upload_and_publishes_canonical_name(revision_fixture):
    portal, fixture = revision_fixture
    _fill_missing(fixture)
    editor = user(portal, EDITOR)
    original = fixture.history[0]
    download = original.with_name(f"{original.stem} (2).xlsx")
    download.write_bytes(original.read_bytes())
    validation, token, _ = _upload(editor, fixture, history=(download,))
    assert download.name in editor.get(validation).text
    result = _post(editor, validation, token)
    assert result.status_code == 303
    with ZipFile(io.BytesIO(editor.get(f"{result.location}/zip", buffered=True).data)) as archive:
        assert archive.namelist() == ["BOM_Sourcing_Split_Demo_1_rev.A01.xlsx", "Revision_Report.xlsx"]

def test_bom_home_navigation_uses_prefixed_dashboard_across_workflows(tmp_path):
    fixture = build_revision_fixture(tmp_path / "fixture")
    _fill_missing(fixture)
    portal = create_portal(fixture.database.path, fixture.uploads)
    editor = user(portal, EDITOR)
    marker = f'href="{PREFIX}/" data-bom-home'
    landing = editor.get(f"{PREFIX}/")
    assert marker not in landing.text
    for heading in ("New BOM Split", "BOM Revision", "Sourcing Database"):
        assert heading in landing.text

    assert marker in editor.get(f"{PREFIX}/new/upload").text
    token = csrf(editor.get(f"{PREFIX}/new/upload"))
    fixture.database.insert(ItemData("00001", sourcing="Buy America", material_type="Synthetic"), actor="fixture")
    fixture.database.insert(ItemData("00002", sourcing="Buy America", material_type="Synthetic"), actor="fixture")
    new_validation = confirmed(editor, synthetic_tsv(), token)
    new_result = create_xlsx(editor, new_validation, token)
    assert new_result.status_code == 303
    revision, revision_token, _ = _upload(editor, fixture, history=fixture.history[:1])
    assert marker in editor.get(revision).text
    revision_result = _post(editor, revision, revision_token)
    assert revision_result.status_code == 303
    pages = (
        new_validation.replace("/validation", "/groups"), new_validation, new_result.location,
        UPLOAD, revision_result.location,
        f"{PREFIX}/sourcing", f"{PREFIX}/sourcing/add", f"{PREFIX}/sourcing/audit",
    )
    for address in pages:
        page = editor.get(address)
        assert page.status_code == 200 and page.text.count(marker) == 1
        assert 'aria-label="BOM Split navigation"' in page.text
        assert f'src="{PREFIX}/bom-split-assets/workflow_navigation.js"' in page.text
    assert "Back to Groups" in editor.get(new_validation).text and "Continue" in editor.get(new_validation).text

def test_revision_header_diagnostic_displays_cell_values_and_action(revision_fixture):
    portal, fixture = revision_fixture
    editor = user(portal, EDITOR)
    past = fixture.history[0]
    with closing(load_workbook(past)) as book:
        book["BOMs_Split"]["C1"] = "Wrong <heading>"
        book.save(past)
    validation, _, _ = _upload(editor, fixture, history=(past,))
    response = editor.get(validation)
    assert response.status_code == 422
    for part in (past.name, "BOMs_Split", "C1", "Wrong &lt;heading&gt;", "Description",
                 "does not match the corresponding column", "Upload the original BOM Split workbook"):
        assert part in response.text
    assert str(fixture.uploads) not in response.text and "Wrong <heading>" not in response.text
