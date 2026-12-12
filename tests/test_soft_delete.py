"""Syntetické regresní testy soft delete, migrace a explicitní reaktivace."""

import json
import sqlite3
from html import unescape
from urllib.parse import parse_qs, urlencode, urlsplit
from contextlib import closing
from dataclasses import replace

import pytest
from werkzeug.datastructures import MultiDict

from app.core.database import (
    DatabaseSchemaError, ItemData, ItemDatabase, ItemInactiveError, ItemStateChange, ItemVersionConflict,
    ImportSnapshotChanged, SourcingWrite, SourcingWriteConflict,
)
from scripts.migrate_sourcing_db import main as migrate
from test_web_sourcing_validation import OWNER, seed, workflow
from test_oracle_upload import TOKEN

CATALOG = '/bom-split/sourcing'
STATE = CATALOG + '/state'


def selection(*items):
    return tuple(ItemStateChange(i.item_key, i.updated_at) for i in items)


def change(db, *items, deleted=True):
    return db.change_state(selection(*items), deleted=deleted, actor='synthetic-editor', source='synthetic state test')


def post(client, *items, action='delete', headers=OWNER, target=STATE, **fields):
    data = MultiDict([('csrf_token', TOKEN), ('action', action)])
    for item in items:
        data.add('selection', json.dumps({'item': item.item_key, 'version': item.updated_at}))
    for key, value in fields.items():
        data.setlist(key, value if isinstance(value, list) else [value])
    return client.post(target, data=data, headers=headers)


def test_delete_excludes_active_sources_and_preserves_every_original_value(workflow):
    _, db = workflow
    original = seed(db, '000007')
    other = seed(db, 'SHARED')
    before_audit = db.history('000007')
    deleted, = change(db, original)
    assert deleted.is_deleted and deleted.data == original.data and deleted.created_at == original.created_at
    assert deleted.deleted_by == 'synthetic-editor' and deleted.deleted_at == deleted.updated_at
    assert deleted.updated_at > original.updated_at
    assert db.get('000007') is None and db.get('7') is None
    assert db.get('000007', include_deleted=True) == deleted
    assert db.get('SHARED') == other
    assert [r.item for r in db.read_sourcing_records()] == ['SHARED']
    assert not db.search('000007') and db.item_page().total == 1
    assert db.item_page(deleted=True).rows == (deleted,)
    history = db.history('000007')
    assert history[:-1] == before_audit
    assert (history[-1].operation, history[-1].before, history[-1].after) == ('delete', original.data, original.data)
    assert history[-1].actor == deleted.deleted_by and history[-1].changed_at == deleted.deleted_at
    with pytest.raises(ItemInactiveError):
        db.update(original.data)
    with pytest.raises(sqlite3.IntegrityError):
        db.insert(original.data)


def test_reactivation_is_explicit_versioned_and_keeps_history(workflow):
    _, db = workflow
    original = seed(db, '000007')
    deleted, = change(db, original)
    with pytest.raises(ItemVersionConflict):
        change(db, original, deleted=False)
    restored, = change(db, deleted, deleted=False)
    assert not restored.is_deleted and restored.deleted_at is None and restored.deleted_by is None
    assert restored.data == original.data and restored.created_at == original.created_at
    assert restored.updated_at > deleted.updated_at
    assert db.get('000007') == restored
    assert [h.operation for h in db.history('000007')] == ['insert', 'delete', 'reactivate']
    with pytest.raises(ItemVersionConflict):
        change(db, deleted, deleted=False)


def test_state_changes_preserve_invalid_legacy_values_and_whitespace(workflow):
    _, db = workflow
    original = seed(db, '000007')
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("UPDATE items SET sourcing='Unknown legacy', material_type='', description='  ', special_alert='' WHERE item_key=?", (original.item_key,))
    legacy = db.get('000007')
    deleted, = change(db, legacy)
    assert deleted.data == legacy.data and db.get('000007') is None
    audit = db.history('000007')[-1]
    assert audit.before == audit.after == legacy.data
    restored, = change(db, deleted, deleted=False)
    assert restored.data == legacy.data and restored.data.sourcing == 'Unknown legacy'


@pytest.mark.parametrize('operation', ['delete', 'reactivate'])
def test_state_batch_rolls_back_every_row_and_audit_on_failure(workflow, operation):
    _, db = workflow
    rows = (seed(db, '000007'), seed(db, '000008'))
    if operation == 'reactivate': rows = change(db, *rows)
    before = [db.history(i.item_key) for i in rows]
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("""CREATE TRIGGER reject_state BEFORE INSERT ON item_audit
            WHEN NEW.item_key='000008' BEGIN SELECT RAISE(ABORT,'synthetic failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='synthetic failure'):
        change(db, *rows, deleted=operation == 'delete')
    assert tuple(db.get(i.item_key, include_deleted=True) for i in rows) == rows
    assert [db.history(i.item_key) for i in rows] == before


@pytest.mark.parametrize('invalid', ['stale', 'unknown', 'duplicate', 'empty', 'wrong_state'])
def test_whole_batch_is_rejected_if_any_selection_is_invalid(workflow, invalid):
    _, db = workflow
    first, second = seed(db, '000007'), seed(db, '000008')
    rows = selection(first, second)
    if invalid == 'stale':
        db.update(replace(second.data, description='Concurrent change'))
    elif invalid == 'unknown': rows = (*rows, ItemStateChange('MISSING', first.updated_at))
    elif invalid == 'duplicate': rows = (*rows, rows[0])
    elif invalid == 'empty': rows = ()
    else: change(db, second)
    before = db.get('000007')
    with pytest.raises((ValueError, KeyError)):
        db.change_state(rows, deleted=True, actor='editor', source='synthetic')
    assert db.get('000007') == before and len(db.history('000007')) == 1


@pytest.mark.parametrize('overwrite', [False, True])
@pytest.mark.parametrize('different', [False, True])
def test_bulk_import_cannot_restore_deleted_even_with_overwrite(workflow, overwrite, different):
    _, db = workflow
    original = seed(db, '000007')
    deleted, = change(db, original)
    data = replace(original.data, material_type='Changed') if different else original.data
    before = db.path.read_bytes()
    plan, snapshot = db.preview_import((data, ItemData('NEW')))
    assert plan.conflicts[0].deleted and plan.conflicts[0].item_key == original.item_key
    result = db.import_batch((data, ItemData('NEW')), actor='importer', source='synthetic.xlsx', update_existing=overwrite)
    assert result.conflicts and result.inserted == result.updated == 0
    assert db.get('NEW') is None and db.get('000007', include_deleted=True) == deleted
    assert db.path.read_bytes() == before


def test_delete_invalidates_import_preview_and_sourcing_repair(workflow):
    _, db = workflow
    original = seed(db, '000007')
    _, snapshot = db.preview_import((original.data, ItemData('NEW')))
    deleted, = change(db, original)
    with pytest.raises(ImportSnapshotChanged):
        db.import_batch((original.data, ItemData('NEW')), actor='importer', source='synthetic', expected_snapshot=snapshot)
    with pytest.raises(SourcingWriteConflict):
        db.write_sourcing_batch((SourcingWrite(original.data, None),), actor='editor', source='synthetic')
    assert db.get('NEW') is None and db.get('000007', include_deleted=True) == deleted


def test_web_import_requires_explicit_catalog_reactivation_and_new_preview(workflow):
    from test_web_sourcing_import import preview, workbook, row, submit
    app_for, db = workflow
    original = db.insert(ItemData('000007', sourcing='Buy America', material_type='Metal'))
    deleted, = change(db, original)
    client = app_for().test_client()
    content = workbook(row('000007'), row('NEW'))
    location, html, token = preview(client, content)
    assert token == '' and 'Deleted item.' in html and 'Reactivate it explicitly' in html
    assert submit(client, location, 'import', preview_id='forged').status_code == 409
    assert db.get('NEW') is None
    assert post(client, deleted, action='reactivate').status_code == 200
    location, _, token = preview(client, content)
    assert token and submit(client, location, 'import', preview_id=token).status_code == 200
    assert db.get('NEW') is not None
    assert [a.operation for a in db.history('000007')] == ['insert', 'delete', 'reactivate']


def test_bom_sourcing_checks_ignore_deleted_noble_parts_until_reactivated(workflow):
    from test_full_bom import full, tsv_rows
    from test_web_sourcing_validation import counts
    app_for, db = workflow
    seed(db, 'ROOT', sourcing='Assemble Secheron')
    noble = seed(db, '000007', sourcing='Noble part')
    deleted, = change(db, noble)
    client = app_for().test_client()
    _, confirmed = full(client, tsv_rows((1, 'ROOT', 'S-SA'), (2, '000007', 'Part')))
    page = client.get(confirmed.location, headers=OWNER)
    assert counts(page.text)['Missing'] == '1'
    change(db, deleted, deleted=False)
    assert counts(client.get(confirmed.location, headers=OWNER).text)['Missing'] == '0'


@pytest.mark.parametrize('target', [STATE, CATALOG])
def test_batch_with_fifty_rows_is_supported_as_multipart(workflow, target):
    app_for, db = workflow
    rows = tuple(seed(db, f'SYNTHETIC-{i:03}') for i in range(50))
    data = MultiDict([('csrf_token', TOKEN), ('action', 'delete')])
    for row in rows:data.add('selection', json.dumps({'item':row.item_key, 'version':row.updated_at}))
    result = app_for().test_client().post(target, data=data, headers=OWNER, content_type='multipart/form-data')
    assert result.status_code == 200 and db.item_page().total == 0 and db.item_page(deleted=True).total == 50


def test_catalog_performs_direct_operation_and_keeps_catalog_with_feedback(workflow):
    app_for, db = workflow
    rows = seed(db, '000007'), seed(db, '<SYNTHETIC>')
    client = app_for().test_client()
    page = client.get(CATALOG, headers=OWNER)
    assert b'data-catalog-all' in page.data and b'Delete selected' in page.data
    assert b'sourcing_catalog.js' in page.data
    assert b'Back to BOM Split' not in page.data and b'data-bom-home' in page.data
    assert b'data-catalog-submit disabled' in page.data and b'bom-split__action--danger' in page.data
    result = post(client, *rows, target=CATALOG, actor='forged')
    assert result.status_code == 200 and db.item_page().total == 0
    assert b'2 items deleted.' in result.data and b'Filter database' in result.data
    assert b'Confirm delete' not in result.data and b'name="step"' not in result.data
    assert all(db.history(i.item_key)[-1].actor == 'user-a' for i in rows)
    deleted = client.get(CATALOG+'?status=deleted', headers=OWNER)
    assert b'Reactivate selected' in deleted.data and b'000007' in deleted.data
    assert b'Add item' not in deleted.data and b'Import Excel' not in deleted.data
    assert b'&lt;SYNTHETIC&gt;' in deleted.data
    assert client.get(CATALOG+'/edit?item=000007', headers=OWNER).status_code == 409
    current = db.get('000007', include_deleted=True)
    restored = post(client, current, action='reactivate', target=CATALOG+'?status=deleted')
    assert restored.status_code == 200 and b'1 item reactivated.' in restored.data
    assert b'Reactivate selected' in restored.data and b'Add item' not in restored.data
    audit = client.get(CATALOG+'/audit?action=reactivate', headers=OWNER)
    assert b'<td>Status</td><td>Deleted</td><td>Active</td>' in audit.data
    assert db.get('000007') is not None


@pytest.mark.parametrize('target', [STATE, CATALOG])
@pytest.mark.parametrize('fault', ['csrf', 'reader', 'anonymous', 'duplicate', 'stale', 'action', 'bad_json', 'duplicate_json', 'empty', 'legacy_form'])
def test_state_endpoint_preserves_authorization_csrf_and_concurrency(workflow, fault, target):
    app_for, db = workflow
    original = seed(db, '000007')
    client = app_for(permission=fault != 'reader').test_client()
    headers = {} if fault == 'anonymous' else OWNER
    fields = {}
    items = (original,)
    if fault == 'csrf': fields['csrf_token'] = 'wrong'
    if fault == 'duplicate': items = (original, original)
    if fault == 'stale': db.update(replace(original.data, description='Concurrent'))
    if fault == 'action': fields['action'] = ['delete', 'reactivate']
    if fault == 'bad_json': fields['selection'] = '[1,2]'
    if fault == 'duplicate_json': fields['selection'] = '{"item":"000007","item":"OTHER","version":"x"}'
    if fault == 'empty': items = ()
    if fault == 'legacy_form': fields['step'] = 'preview'
    before = db.path.read_bytes()
    result = post(client, *items, target=target, headers=headers, **fields)
    assert result.status_code == {'csrf':403, 'reader':403, 'anonymous':403, 'duplicate':400, 'stale':409,
                                  'action':400, 'bad_json':400, 'duplicate_json':400, 'empty':400, 'legacy_form':400}[fault]
    assert db.path.read_bytes() == before


def test_catalog_keeps_all_filters_and_clamps_only_unavailable_page(workflow):
    import re
    app_for, db = workflow
    for number in range(52): seed(db, f'SYNTH-{number:04}')
    client = app_for().test_client()
    args = dict(q='SYNTH-', match='partial', sourcing='Buy America', material='Synthetic',
                sort='description', direction='desc', status='active', page='2')
    target = CATALOG+'?'+urlencode(args)
    first, second = db.item_page(page=2).rows
    response = post(client, first, target=target)
    assert response.status_code == 200 and b'Page 2 of 2' in response.data
    assert b'1 item deleted.' in response.data and db.item_page().total == 51
    def context(html):
        action, = re.findall(r'action="([^"]+)" data-catalog-selection', html)
        return parse_qs(urlsplit(unescape(action)).query)
    assert context(response.text) == {key:[value] for key,value in args.items()}
    response = post(client, second, target=target)
    assert response.status_code == 200 and b'Page 2 of' not in response.data
    assert context(response.text) == {key:[value] for key,value in (args | {'page':'1'}).items()}
    assert client.get(STATE, headers=OWNER).status_code == 405


@pytest.mark.parametrize('query', ['page=bad', 'status=unknown', 'sort=unknown', 'direction=sideways'])
def test_invalid_catalog_context_cannot_change_state(workflow, query):
    app_for, db = workflow
    original = seed(db, '000007')
    before = db.path.read_bytes()
    assert post(app_for().test_client(), original, target=CATALOG+'?'+query).status_code == 400
    assert db.path.read_bytes() == before


@pytest.fixture
def v2(tmp_path):
    path = tmp_path/'legacy-v2.sqlite3'
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript('''
            CREATE TABLE items(item_key TEXT PRIMARY KEY NOT NULL, item TEXT NOT NULL, description TEXT,
                type TEXT, sourcing TEXT, material_type TEXT, special_alert TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            CREATE TABLE item_audit(id INTEGER PRIMARY KEY, item_key TEXT NOT NULL REFERENCES items(item_key),
                operation TEXT NOT NULL CHECK(operation IN ('insert','update')), changed_at TEXT NOT NULL,
                actor TEXT, source TEXT, before_json TEXT, after_json TEXT NOT NULL,
                CHECK((operation='insert' AND before_json IS NULL) OR (operation='update' AND before_json IS NOT NULL)));
            CREATE INDEX item_audit_item ON item_audit(item_key,id);
            PRAGMA application_id=0x424F4D53; PRAGMA user_version=2;
        ''')
        values = ItemData(' --000007', 'Syntetický popis', 'Part', 'Noble part', 'Metal', 'Preserve')
        timestamp = '2026-01-01T10:00:00+00:00'
        db.execute('INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?)', ('000007',*values.__dict__.values(),timestamp,timestamp))
        db.execute('INSERT INTO item_audit VALUES (?,?,?,?,?,?,?,?)',
                   (7,'000007','insert',timestamp,'synthetic-importer','synthetic.xlsx',None,json.dumps(values.__dict__,indent=2)))
    return ItemDatabase(path)


def test_v2_migration_preserves_exact_rows_audit_and_requires_explicit_call(v2):
    with closing(sqlite3.connect(v2.path)) as db:
        before = db.execute('SELECT * FROM items').fetchall(), db.execute('SELECT * FROM item_audit').fetchall()
    raw = v2.path.read_bytes()
    with pytest.raises(DatabaseSchemaError): v2.initialize()
    with pytest.raises(DatabaseSchemaError): v2.check_schema()
    assert v2.path.read_bytes() == raw
    v2.migrate_v2();v2.check_schema();v2.migrate_v2()
    with closing(sqlite3.connect(v2.path)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (3,)
        assert db.execute('SELECT item_key,item,description,type,sourcing,material_type,special_alert,created_at,updated_at FROM items').fetchall() == before[0]
        assert db.execute('SELECT * FROM item_audit').fetchall() == before[1]
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
    assert v2.get('000007').data.item == ' --000007'
    change(v2, v2.get('000007'))
    assert v2.history('000007')[-1].operation == 'delete'


def test_migration_cli_requires_confirmation_and_preserves_verified_backup(v2, tmp_path):
    backup = tmp_path/'backup.sqlite3'
    with pytest.raises(SystemExit): migrate([str(v2.path),'--backup',str(backup)])
    assert not backup.exists()
    assert migrate([str(v2.path),'--backup',str(backup),'--confirm-v3']) == 0
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (2,)
        assert db.execute('SELECT id FROM item_audit').fetchall() == [(7,)]
    before = backup.read_bytes()
    assert migrate([str(v2.path),'--backup',str(backup),'--confirm-v3']) == 1
    assert backup.read_bytes() == before


def test_migration_rolls_back_ddl_and_history_if_final_validation_fails(v2, monkeypatch):
    from app.core import database as module
    original = module._validate_schema
    def fail(db, version):
        original(db, version)
        if version == 3: raise DatabaseSchemaError('synthetic migration failure')
    monkeypatch.setattr(module, '_validate_schema', fail)
    before = v2.path.read_bytes()
    with pytest.raises(DatabaseSchemaError): v2.migrate_v2()
    assert v2.path.read_bytes() == before


def test_migration_rejects_custom_audit_objects_without_loss(v2):
    with closing(sqlite3.connect(v2.path)) as db, db:
        db.execute('CREATE INDEX synthetic_extra ON item_audit(actor)')
    before = v2.path.read_bytes()
    with pytest.raises(DatabaseSchemaError): v2.migrate_v2()
    assert v2.path.read_bytes() == before


def test_two_simultaneous_state_changes_do_not_overwrite_each_other(workflow):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    _, db = workflow
    original = seed(db, '000007')
    barrier = Barrier(2)
    def writer():
        barrier.wait(timeout=5)
        try:
            change(db, original)
            return 'saved'
        except ItemVersionConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: writer(), range(2))) == ['conflict', 'saved']
    assert [a.operation for a in db.history('000007')] == ['insert', 'delete']


def test_migration_backup_includes_committed_wal(v2, tmp_path):
    with closing(sqlite3.connect(v2.path)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute("UPDATE items SET description='Synthetic committed WAL'")
        writer.commit()
        backup = tmp_path/'wal-backup.sqlite3'
        assert migrate([str(v2.path),'--backup',str(backup),'--confirm-v3']) == 0
        with closing(sqlite3.connect(backup)) as saved:
            assert saved.execute('PRAGMA user_version').fetchone() == (2,)
            assert saved.execute('SELECT description FROM items').fetchone() == ('Synthetic committed WAL',)
    assert v2.get('000007').data.description == 'Synthetic committed WAL'


def test_migration_never_creates_a_missing_database(tmp_path):
    database = ItemDatabase(tmp_path/'missing.sqlite3')
    with pytest.raises(sqlite3.OperationalError): database.migrate_v2()
    assert not database.path.exists()
