import csv
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO, StringIO
from threading import Event
from time import time
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core import combined_export
from app.core.database import ItemData
from app.web import upload_storage, workbook_exports

from test_oracle_upload import edit, oracle_tsv, upload
from test_web_sourcing_validation import OWNER, seed, submit, workflow


def priced_tsv(*, conflict=False):
    headers, root, child, second, third = csv.reader(StringIO(oracle_tsv(
        items=(" - 0007", "COMPONENT", "0004", "0005"),
    ).decode()), delimiter="\t")
    root[18], child[18], second[18] = "2.50", "0", ""
    third[18] = "0.55973"
    rows = [headers, root, child, second, third]
    if conflict:
        extra = third.copy()
        extra[0], extra[18] = "2", "1.25"
        rows.append(extra)
    stream = StringIO(newline="")
    csv.writer(stream, delimiter="\t").writerows(rows)
    return stream.getvalue().encode("utf-16")


def prepare(client, content, groups):
    response = upload(client, content)
    assert response.status_code == 303
    url = response.location
    for version, roots in enumerate(groups):
        assert edit(client, url, "assign", version, target=str(version + 1), item=list(roots)).status_code == 303
    confirmed = edit(client, url, "confirm", len(groups))
    assert confirmed.status_code == 303
    return url, confirmed.location, str(len(groups) + 1)


def seed_complete(db):
    for item in ("0007", "COMPONENT", "0004", "0005"):
        seed(db, item)


@pytest.mark.parametrize("groups", [(('0007', '0004'),), (('0007', '0004'), ('0007',), ('0005',))])
def test_workbooks_and_zip_are_downloadable_with_oracle_costs(workflow, tmp_path, groups):
    app_for, db = workflow
    seed_complete(db)
    before = db.path.read_bytes()
    client = app_for().test_client()
    content = priced_tsv()
    groups_url, validation, version = prepare(client, content, groups)
    export = submit(client, validation, "continue", group_version=version)
    assert export.status_code == 303
    page = client.get(export.location, headers=OWNER)
    assert page.status_code == 200 and page.cache_control.no_store
    assert "Export completed" in page.text and groups_url in page.text and "New BOM Split" in page.text
    assert page.text.count("Download XLSX") == len(groups)
    assert page.text.count("Rev. C00") == len(groups)
    downloads = {}
    for index, roots in enumerate(groups, start=1):
        name = f"DEMO_BOM_SPLIT_{'_'.join(roots)}_rev.C00.xlsx"
        assert name in page.text
        response = client.get(f"{export.location}/download/{index}", headers=OWNER, buffered=True)
        assert response.status_code == 200 and response.cache_control.no_store
        assert response.mimetype == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        assert response.headers["Content-Disposition"] == f"attachment; filename={name}"
        assert response.content_length == len(response.data)
        downloads[name] = response.data
    first = next(iter(downloads.values()))
    with closing(load_workbook(BytesIO(first))) as workbook:
        sheet = workbook["Sourcing"]
        assert [sheet[f"A{i}"].value for i in range(2, 5)] == ["0007", "COMPONENT", "0004"]
        assert sheet["A2"].data_type == "s"
        assert [sheet[f"D{i}"].value for i in range(2, 5)] == [3, 3, 3]
        assert [sheet[f"G{i}"].value for i in range(2, 5)] == [2.5, 0, None]
        assert sheet["H2"].value == '=IF(G2="","",G2*D2)'
        assert sheet["H3"].value == '=IF(G3="","",G3*D3)' and sheet["H4"].value is None
        assert workbook["BOMs"]["B2"].value == " - 0007"
        assert workbook["BOMs_Split"]["B2"].value == "0007"
    bundle = client.get(f"{export.location}/download-all", headers=OWNER, buffered=True)
    if len(groups) > 1:
        assert "Download all (ZIP)" in page.text and bundle.status_code == 200
        assert bundle.mimetype == "application/zip"
        assert bundle.headers["Content-Disposition"] == "attachment; filename=DEMO_BOM_SPLIT_rev.C00.zip"
        with ZipFile(BytesIO(bundle.data)) as archive:
            assert archive.namelist() == list(downloads)
            assert {name: archive.read(name) for name in archive.namelist()} == downloads
    else:
        assert "Download all (ZIP)" not in page.text and bundle.status_code == 404
    assert db.path.read_bytes() == before
    original, = list((tmp_path / "uploads").glob("*/*/oracle.tsv"))
    assert original.read_bytes() == content


def test_cost_conflict_in_last_group_blocks_entire_batch(workflow, tmp_path):
    app_for, db = workflow
    seed_complete(db)
    client = app_for().test_client()
    _, validation, version = prepare(client, priced_tsv(conflict=True), (("0007",), ("0004",), ("0005",)))
    response = submit(client, validation, "continue", group_version=version)
    assert response.status_code == 422
    for part in ("synthetic.tsv", "Item: 0005", "0.55973 (S5)", "1.25 (S6)",
                 "One distinct Unit Cost", "export consistent prices"):
        assert part in response.text
    assert "Export completed" not in response.text and str(tmp_path) not in response.text
    assert not list(tmp_path.rglob("*.xlsx")) and not list(tmp_path.rglob(".export-*"))


def test_sourcing_read_once_for_validation_and_export(workflow, monkeypatch, tmp_path):
    app_for, db = workflow
    seed_complete(db)
    client = app_for().test_client()
    _, validation, version = prepare(client, priced_tsv(), (("0007",),))
    assert "Validation passed" in client.get(validation, headers=OWNER).text
    original = workbook_exports.export_bom_with_cost

    def change_after_validation(*args):
        db.update(ItemData("COMPONENT"))
        return original(*args)

    monkeypatch.setattr(workbook_exports, "export_bom_with_cost", change_after_validation)
    export = submit(client, validation, "continue", group_version=version)
    assert export.status_code == 303
    response = client.get(f"{export.location}/download/1", headers=OWNER, buffered=True)
    with closing(load_workbook(BytesIO(response.data))) as workbook:
        assert workbook["Sourcing"]["F3"].value == "Buy America"
    assert len(list(tmp_path.rglob("*.xlsx"))) == 1
    no_longer_valid = submit(client, validation, "continue", group_version=version)
    assert no_longer_valid.status_code == 409 and "Resolve all sourcing issues" in no_longer_valid.text
    assert "Material type is missing" in no_longer_valid.text
    assert len(list(tmp_path.rglob("*.xlsx"))) == 1


def test_download_access_version_and_expiration(workflow, monkeypatch, tmp_path):
    app_for, db = workflow
    seed_complete(db)
    app = app_for(permission=False)
    app.config["BOM_SPLIT_UPLOAD_TTL_SECONDS"] = 60
    now = time()
    monkeypatch.setattr(upload_storage, "time", lambda: now)
    client = app.test_client()
    groups, validation, version = prepare(client, priced_tsv(), (("0007",), ("0004",)))
    assert submit(client, validation, "continue", token="invalid", group_version=version).status_code == 403
    assert submit(client, validation, "continue", group_version="0").status_code == 409
    export = submit(client, validation, "continue", group_version=version)
    assert export.status_code == 303
    targets = (export.location, f"{export.location}/download/1", f"{export.location}/download-all")
    for target in targets:
        assert client.get(target, headers={"Synthetic-Actor": "user-b"}).status_code == 404
        assert client.get(target).status_code == 403
    assert client.get(f"{export.location}/download/999", headers=OWNER).status_code == 404
    assert client.get(f"{export.location}/download/0", headers=OWNER).status_code == 404

    # Změna a potvrzení stejného výběru musí zneplatnit i jeho starou adresu.
    assert edit(client, groups, "new", version).status_code == 303
    for target in targets:
        assert client.get(target, headers=OWNER).status_code == 404
    assert edit(client, groups, "confirm", int(version) + 1).status_code == 303
    new = submit(client, validation, "continue", group_version=str(int(version) + 2))
    assert new.status_code == 303 and new.location != export.location
    assert client.get(targets[1], headers=OWNER).status_code == 404
    now += 61
    assert client.get(f"{new.location}/download/1", headers=OWNER).status_code == 404
    assert not list(tmp_path.rglob("*.xlsx")) and not list(tmp_path.rglob("*.zip"))


def test_concurrent_continue_generates_once_and_reuses_completed_batch(workflow, monkeypatch):
    app_for, db = workflow
    seed_complete(db)
    app = app_for()
    client = app.test_client()
    _, validation, version = prepare(client, priced_tsv(), (("0007",),))
    entered, finish = Event(), Event()
    original = workbook_exports.export_bom_with_cost
    calls = []

    def pause(*args):
        calls.append(args[0])
        entered.set()
        assert finish.wait(10)
        return original(*args)

    monkeypatch.setattr(workbook_exports, "export_bom_with_cost", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(lambda: submit(app.test_client(), validation, "continue", group_version=version))
        try:
            assert entered.wait(10)
            blocked = submit(client, validation, "continue", group_version=version)
            assert blocked.status_code == 409 and "busy" in blocked.text
        finally:
            finish.set()
        first = pending.result(timeout=10)
    repeated = submit(client, validation, "continue", group_version=version)
    assert first.status_code == repeated.status_code == 303
    assert first.location == repeated.location and len(calls) == 1


@pytest.mark.parametrize("failure_at", [2, 3])
def test_cost_writer_failure_removes_staging_and_allows_retry(workflow, monkeypatch, tmp_path, failure_at):
    app_for, db = workflow
    seed_complete(db)
    client = app_for().test_client()
    _, validation, version = prepare(client, priced_tsv(), (("0007",), ("0004",), ("0005",)))
    cost_writer = combined_export.export_cost_workbook
    written = []

    def fail_late(path, oracle):
        written.append(path)
        if len(written) == failure_at:
            raise OSError("private canary path")
        return cost_writer(path, oracle)

    monkeypatch.setattr(combined_export, "export_cost_workbook", fail_late)
    response = submit(client, validation, "continue", group_version=version)
    assert len(written) == failure_at and response.status_code == 503
    assert "No workbooks were published" in response.text
    assert "private canary path" not in response.text and "Export completed" not in response.text
    assert not list(tmp_path.rglob("*.xlsx")) and not list(tmp_path.rglob(".export-*"))
    retried = submit(client, validation, "continue", group_version=version)
    assert retried.status_code == 303 and len(list(tmp_path.rglob("*.xlsx"))) == 3
