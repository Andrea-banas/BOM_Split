import io
import re
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from shutil import copy2, copytree, ignore_patterns
from threading import Barrier
from time import perf_counter, time
from uuid import UUID

import pytest
from flask import Flask
from openpyxl import load_workbook

from app.core.database import ItemData, ItemDatabase
from app.web import upload_storage, workbook_exports
from app.web.bom_split import create_blueprint
from scripts.backup_sourcing_db import backup_sourcing_database

from portal_simulation import DENIED, EDITOR, PREFIX, READER, SECOND_EDITOR, create_portal, synthetic_tsv


def csrf(response):
    tokens = set(re.findall(r'name="csrf_token" value="([^"]+)"', response.text))
    token, = tokens
    return token


def user(app, actor):
    client = app.test_client()
    with client.session_transaction() as session:
        session["qa_actor"] = actor
    return client


@pytest.fixture
def simulation(tmp_path):
    database = ItemDatabase(tmp_path / "sourcing.sqlite3")
    database.initialize()
    for item in ("00001", "00002"):
        database.insert(ItemData(item, sourcing="Buy America", material_type="Synthetic metal"), actor="fixture")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    portal = create_portal(database.path, uploads)
    portal.config["TESTING"] = True
    return portal, database, uploads


def upload(client, payload, token):
    return client.post(f"{PREFIX}/new/upload", data={
        "csrf_token": token, "oracle_tsv": (io.BytesIO(payload), "synthetic.tsv"),
    })


def confirmed(client, payload, token):
    created = upload(client, payload, token)
    assert created.status_code == 303
    groups = created.location
    group_page = client.get(groups + "?mode=groups")
    assert group_page.status_code == 200 and 'bom-split-assets/groups.js' in group_page.text
    assert '· 1 root assembly<' in group_page.text
    chosen = client.post(groups, data={
        "csrf_token": token, "version": "0", "action": "assign", "target": "1", "item": "00001",
    })
    assert chosen.status_code == 303
    confirmed = client.post(groups, data={
        "csrf_token": token, "version": "1", "action": "confirm", "project_id": "DEMO", "oracle_revision": "A00",
    })
    assert confirmed.status_code == 303 and confirmed.location.endswith("/validation")
    valid = client.get(confirmed.location)
    assert valid.status_code == 200 and "Validation passed" in valid.text
    return confirmed.location


def create_xlsx(client, validation, token):
    return client.post(validation, data={"csrf_token": token, "version": "2", "action": "continue"})


def test_host_identity_prefix_template_theme_csrf_and_parallel_export(simulation, monkeypatch):
    portal, database, uploads = simulation
    editor, reader, denied = (user(portal, actor) for actor in (EDITOR, READER, DENIED))
    ids = iter([UUID("10000000-0000-4000-8000-000000000001"), UUID("20000000-0000-4000-8000-000000000002")])
    monkeypatch.setattr(upload_storage, "uuid4", lambda: next(ids))
    home = editor.get(f"{PREFIX}/?theme=dark")
    assert home.status_code == 200 and 'data-theme="dark"' in home.text
    assert 'id="qa-portal-header"' in home.text and 'id="qa-portal-content"' in home.text
    assert f'href="{PREFIX}/bom-split-assets/bom_split.css"' in home.text
    assert "script-src 'self'" in home.headers["Content-Security-Policy"]
    assert editor.get("/assets/portal.js").status_code == 200
    assert editor.get("/bom-split/").status_code == 404
    for path in (f"{PREFIX}/", f"{PREFIX}/sourcing", f"{PREFIX}/bom-split-assets/groups.js"):
        assert denied.get(path, headers={"X-User": EDITOR}).status_code == 403
    assert "Read-only" in reader.get(f"{PREFIX}/sourcing").text
    assert reader.get(f"{PREFIX}/sourcing/audit").status_code == 200
    assert reader.get(f"{PREFIX}/sourcing/add").status_code == 403
    editor_token, reader_token = (csrf(client.get(f"{PREFIX}/new/upload")) for client in (editor, reader))
    assert editor_token != reader_token
    assert upload(reader, synthetic_tsv(), editor_token).status_code == 403
    assert reader.post(f"{PREFIX}/sourcing/add", data={
        "csrf_token": reader_token, "item": "FORGED", "sourcing": "Buy America", "material_type": "Metal",
        "actor": EDITOR,
    }, headers={"X-User": EDITOR}).status_code == 403

    large, small = synthetic_tsv(children=1500), synthetic_tsv(children=5)
    before = database.path.read_bytes()
    start = perf_counter()
    routes = (confirmed(editor, large, editor_token), confirmed(reader, small, reader_token))
    validation_seconds = perf_counter() - start
    assert editor.get(routes[1]).status_code == 404 and reader.get(routes[0]).status_code == 404
    assert {file.read_bytes() for file in uploads.rglob("oracle.tsv")} == {large, small}
    barrier = Barrier(2, timeout=10)
    original = workbook_exports.export_bom_with_cost

    def arrive_together(*args):
        barrier.wait()
        return original(*args)

    monkeypatch.setattr(workbook_exports, "export_bom_with_cost", arrive_together)
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(create_xlsx, editor, routes[0], editor_token)
        second = pool.submit(create_xlsx, reader, routes[1], reader_token)
        exports = (first.result(timeout=30), second.result(timeout=30))
    export_seconds = perf_counter() - start
    for index, (owner, other, children) in enumerate(((editor, reader, 1500), (reader, editor, 5))):
        response = exports[index]
        assert response.status_code == 303
        assert "Export completed" in owner.get(response.location).text
        address = f"{response.location}/download/1"
        assert other.get(address).status_code == 404 and denied.get(address).status_code == 403
        result = owner.get(address, buffered=True)
        assert result.status_code == 200 and result.cache_control.no_store
        with closing(load_workbook(io.BytesIO(result.data), read_only=True)) as book:
            assert len(book.sheetnames) == 8
            data = list(book["Sourcing"].values)
            assert data[1][0] == "00001" and data[1][6] == 2.5
            assert data[2][0] == "00002" and data[2][3] == children * 1.25
            assert data[2][6:] == (0, '=IF(G3="","",G3*D3)')
    assert database.path.read_bytes() == before
    print(f"Portal 1,501 + 6 rows: upload/groups/validation {validation_seconds:.2f}s; parallel export {export_seconds:.2f}s")


def test_two_portal_editors_share_versioned_audit_without_accepting_forged_author(simulation):
    portal, database, _ = simulation
    a, b = user(portal, EDITOR), user(portal, SECOND_EDITOR)
    address = f"{PREFIX}/sourcing/edit?item=00003"
    token_a = csrf(a.get(f"{PREFIX}/sourcing/add"))
    created = a.post(f"{PREFIX}/sourcing/add", data={
        "csrf_token": token_a, "item": " --00003", "description": "Synthetic original",
        "type": "Part", "sourcing": "Buy America", "material_type": "Metal", "actor": "forged",
    })
    assert created.status_code == 303
    token_b = csrf(b.get(address))
    version = database.get("00003").updated_at
    barrier = Barrier(2, timeout=10)

    def save(client, token, material):
        barrier.wait()
        return client.post(address, data={
            "csrf_token": token, "sourcing": "Noble part", "material_type": material,
            "version": version, "author": "forged",
        })

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(save, a, token_a, "First edit")
        right = pool.submit(save, b, token_b, "Second edit")
        responses = (left.result(timeout=10), right.result(timeout=10))
    assert sorted(result.status_code for result in responses) == [303, 409]
    winner = EDITOR if responses[0].status_code == 303 else SECOND_EDITOR
    history = database.history("00003")
    assert len(history) == 2 and history[0].actor == EDITOR and history[1].actor == winner
    assert history[1].after.description == "Synthetic original"
    audit = user(portal, READER).get(f"{PREFIX}/sourcing/audit?item=00003&action=update")
    assert audit.status_code == 200 and winner in audit.text and "1 event found" in audit.text
    assert "forged" not in audit.text


def test_expiration_waits_for_stream_and_cleanup_later_removes_upload(simulation, monkeypatch):
    portal, _, uploads = simulation
    portal.config["BOM_SPLIT_UPLOAD_TTL_SECONDS"] = 60
    now = time()
    monkeypatch.setattr(upload_storage, "time", lambda: now)
    monkeypatch.setattr(workbook_exports, "time", lambda: now)
    editor = user(portal, EDITOR)
    token = csrf(editor.get(f"{PREFIX}/new/upload"))
    result = create_xlsx(editor, confirmed(editor, synthetic_tsv(), token), token)
    assert result.status_code == 303
    active = editor.get(f"{result.location}/download/1", buffered=False)
    try:
        assert active.status_code == 200
        now += 61
        cleanup = portal.test_cli_runner().invoke(args=["bom_split", "cleanup-uploads"])
        assert cleanup.exit_code == 0 and "removed: 0" in cleanup.output
        assert len(list(uploads.rglob("oracle.tsv"))) == 1
    finally:
        active.close()
    cleanup = portal.test_cli_runner().invoke(args=["bom_split", "cleanup-uploads"])
    assert cleanup.exit_code == 0 and "removed: 1" in cleanup.output
    assert not list(uploads.rglob("oracle.tsv")) and not list(uploads.rglob("*.xlsx"))


def test_rejects_database_in_portal_static_and_upload_storage_overlapping_static(tmp_path):
    assets = tmp_path / "public"
    assets.mkdir()
    database = ItemDatabase(assets / "synthetic.sqlite3")
    database.initialize()
    portal = Flask(__name__, static_folder=assets)
    portal.config.update(BOM_SPLIT_DATABASE_PATH=database.path, BOM_SPLIT_UPLOAD_DIR=tmp_path)
    portal.register_blueprint(create_blueprint(
        resolve_identity=lambda: EDITOR, has_permission=lambda _: True,
        issue_csrf_token=lambda: "synthetic-token", validate_csrf_token=lambda _: True,
    ))
    client = portal.test_client()
    assert client.get("/bom-split/sourcing").status_code == 503
    assert b"outside public static directories" in client.get("/bom-split/").data
    assert client.get("/bom-split/new/upload").status_code == 503


def test_vendor_package_can_coexist_with_portal_named_app(tmp_path):
    origin = Path(__file__).resolve().parents[1] / "app"
    vendor = tmp_path / "bom_split_module"
    vendor.mkdir()
    copy2(origin / "__init__.py", vendor)
    for package in ("core", "web"):
        copytree(origin / package, vendor / package, ignore=ignore_patterns("__pycache__"))
    (tmp_path / "app.py").write_text("kind = 'host'\n", encoding="utf-8")
    run = subprocess.run([sys.executable, "-B", "-c", """
import app
from flask import Flask
from bom_split_module.web.bom_split import create_blueprint
assert app.kind == 'host'
host = Flask('app', static_folder=None)
host.register_blueprint(create_blueprint(resolve_identity=lambda: 'qa', has_permission=lambda _: True))
assert host.test_client().get('/bom-split/').status_code == 200
"""], cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert run.returncode == 0, run.stderr


def test_backup_and_restore_candidate_preserve_live_wal_items_and_audit(simulation, tmp_path):
    _, live, _ = simulation
    archive = tmp_path / "backup.sqlite3"
    candidate = tmp_path / "restored.sqlite3"
    with closing(sqlite3.connect(live.path)) as keeper:
        assert keeper.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
        keeper.execute("BEGIN")
        keeper.execute("SELECT COUNT(*) FROM items").fetchone()
        original_main_file = live.path.read_bytes()
        item = live.get("00001")
        live.update_sourcing("00001", sourcing="Noble parts", material_type="Backup value",
                             expected_updated_at=item.updated_at, actor="snapshot-user", source="QA")
        assert live.path.with_name(live.path.name + "-wal").is_file()
        assert live.path.read_bytes() == original_main_file
        expected = live.history("00001")
        backup_sourcing_database(live.path, archive)
        live.update(ItemData("00001", sourcing="Buy Secheron", material_type="After backup"))
        backup_sourcing_database(archive, candidate)
        restored = ItemDatabase(candidate)
        assert restored.get("00001").data == expected[-1].after
        assert restored.history("00001") == expected
        assert live.get("00001").data.material_type == "After backup"
    reached = archive.read_bytes()
    with pytest.raises(FileExistsError):
        backup_sourcing_database(live.path, archive)
    assert archive.read_bytes() == reached
