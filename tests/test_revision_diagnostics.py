"""Souhrnná diagnostika používá pouze syntetické TSV, XLSX a SQLite."""

import re
from contextlib import closing
from types import SimpleNamespace
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from openpyxl import load_workbook

from app.core import revision_export
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from app.core.revision_xlsx import _sheet_members
from app.web import revision_storage
from portal_simulation import EDITOR, create_portal
from revision_web_fixtures import build_revision_fixture
from test_portal_integration import user
from test_revision_input import HEADERS, bom_row, make_tsv, make_workbook
from test_revision_export import _database
from test_revision_web import _fill_missing, _post, _upload


def rows():
    return (bom_row(1, '00001'), bom_row(2, '00007'), bom_row(2, '00008'))


def edit(path, changes):
    with closing(load_workbook(path)) as book:
        for sheet, cell, value in changes:
            book[sheet][cell] = value
        book.save(path)


def test_collects_all_independent_cells_without_using_partial_hierarchy(tmp_path):
    oracle = make_tsv(tmp_path, rows())
    book = make_workbook(tmp_path, 'multiple', 'A00', rows(), costs={'00007':'1'})
    edit(book, [('BOMs','O3','broken'), ('BOMs','R4','broken'), ('BOMs_Split','O3','broken'),
                ('Sourcing','G3','broken'), ('Sourcing','F4','=1+1')])
    before = book.read_bytes(), oracle.read_bytes()
    result = validate_revision_inputs(oracle, [book])
    assert result.batch is None
    assert {(i.sheet,i.cell) for i in result.issues} == {
        ('BOMs','O3'),('BOMs','R4'),('BOMs_Split','O3'),('Sourcing','G3'),('Sourcing','F4'),
    }
    assert len(result.issues) == 5
    assert all(i.workbook == book.name and i.row and i.item for i in result.issues)
    assert not {'unmatched_occurrence','missing_historical_root'} & {i.code for i in result.issues}
    assert {'Historical hierarchy and CostScope roots','Comparison of retained occurrences'} <= {i.parameter for i in result.skipped}
    assert before == (book.read_bytes(), oracle.read_bytes())


def test_combines_tsv_errors_multiple_workbooks_and_blocks_all_output(tmp_path):
    current = list(rows())
    bad = list(current[1]);bad[14]='bad';bad[17]='bad';current[1]=tuple(bad)
    oracle = make_tsv(tmp_path, current)
    first = make_workbook(tmp_path, 'first', 'A00', rows())
    edit(first, [('BOMs_Split','R3','bad')])
    second = tmp_path/'BOM_Sourcing_Split_unreadable_rev.A00.xlsx'
    second.write_bytes(b'not a zip')
    output = tmp_path/'never-published'
    result = export_bom_revision(oracle, [first,second], tmp_path/'unused.sqlite3', output)
    assert {(i.source or i.workbook,i.cell) for i in result.issues} == {
        (oracle.name,'O3'),(oracle.name,'R3'),(first.name,'R3'),(second.name,None),
    }
    assert not output.exists() and not list(tmp_path.glob('.bom-revision-*'))
    assert result.skipped


def test_invalid_filename_does_not_hide_independent_cell_error(tmp_path):
    oracle = make_tsv(tmp_path, rows())
    book = make_workbook(tmp_path, 'renamed', 'A00', rows())
    edit(book, [('BOMs_Split','R3','bad')])
    renamed = book.rename(tmp_path/'renamed.xlsx')
    result = validate_revision_inputs(oracle, [renamed])
    assert {i.code for i in result.issues} == {'invalid_filename','invalid_value'}


def test_missing_sheet_does_not_hide_other_sheet_or_current_root_error(tmp_path):
    book = make_workbook(tmp_path, 'missing', 'A00', rows())
    with closing(load_workbook(book)) as data:
        del data['Buy America'];data['Sourcing']['F1']='Wrong';data['BOMs_Split']['R3']='bad';data.save(book)
    oracle = make_tsv(tmp_path, [bom_row(1,'OTHER')])
    result = validate_revision_inputs(oracle, [book])
    assert {i.code for i in result.issues} == {'missing_sheet','invalid_header','invalid_value','missing_current_root'}
    assert len(result.issues)==4


def test_shared_tsv_conflict_is_reported_only_once(tmp_path):
    historical = rows()
    current = (*historical, bom_row(2,'00007',revision='Z'))
    oracle = make_tsv(tmp_path,current)
    books = [make_workbook(tmp_path,name,'A00',historical) for name in ['left','right']]
    result = validate_revision_inputs(oracle,books)
    assert len(result.issues)==1 and result.issues[0].code=='ambiguous_revision'
    assert result.issues[0].source==oracle.name


def test_unsafe_archive_is_not_passed_to_openpyxl(tmp_path,monkeypatch):
    oracle = make_tsv(tmp_path,rows())
    book = make_workbook(tmp_path,'unsafe','A00',rows())
    with ZipFile(book,'a') as archive:archive.writestr('xl/vbaProject.bin',b'synthetic active content')
    def forbidden(*args,**kwargs):raise AssertionError('Unsafe archive reached openpyxl')
    monkeypatch.setattr('app.core.revision_xlsx.load_workbook',forbidden)
    result = validate_revision_inputs(oracle,[book])
    assert [i.code for i in result.issues]==['unsafe_workbook']
    assert any(i.parameter=='Workbook contents' for i in result.skipped)


def test_collects_multiple_invalid_xml_numbers_but_still_checks_other_sheets(tmp_path):
    oracle = make_tsv(tmp_path,rows())
    book = make_workbook(tmp_path,'numeric','A00',rows())
    edit(book,[('Sourcing','F1','Wrong')])
    with ZipFile(book) as archive:
        members={name:archive.read(name) for name in archive.namelist()}
        sheet=_sheet_members(archive)['BOMs']
    namespace='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    document=ET.fromstring(members[sheet])
    for cell in document.iter(namespace+'c'):
        if cell.get('r') in {'O3','R4'}:
            address=cell.get('r')
            cell.clear();cell.attrib.update(r=address,t='n')
            ET.SubElement(cell,namespace+'v').text='NaN'
    members[sheet]=ET.tostring(document)
    with ZipFile(book,'w') as archive:
        for name,content in members.items():archive.writestr(name,content)
    result=validate_revision_inputs(oracle,[book])
    assert {(i.sheet,i.cell) for i in result.issues}=={('BOMs','O3'),('BOMs','R4'),('Sourcing','F1')}


def test_core_publication_failure_logs_type_codes_phase_and_never_retries(tmp_path,monkeypatch,caplog):
    oracle=make_tsv(tmp_path,rows());book=make_workbook(tmp_path,'publish','A00',rows());database=_database(tmp_path,rows())
    calls=[]
    def fail(*args):
        calls.append(args)
        error=PermissionError(13,'Synthetic private path must not appear in UI')
        error.winerror=32
        raise error
    monkeypatch.setattr(revision_export,'_publish_directory',fail)
    result=export_bom_revision(oracle,[book],database.path,tmp_path/'out')
    assert len(calls)==1 and [i.code for i in result.issues]==['publication_failed']
    record,=[r for r in caplog.records if hasattr(r,'revision_phase')]
    assert (record.revision_phase,record.revision_exception_type,record.revision_errno,record.revision_winerror)==('core.batch_publication','PermissionError',13,32)
    assert 'private path' not in result.issues[0].reason and not (tmp_path/'out').exists()


def test_web_summary_counts_precise_locations_and_skipped_checks(tmp_path):
    fixture=build_revision_fixture(tmp_path/'web')
    first,second=fixture.history[:2]
    edit(first,[('BOMs','O3','bad'),('Sourcing','F1','Wrong')])
    edit(second,[('BOMs_Split','R3','bad')])
    app=create_portal(fixture.database.path,fixture.uploads);client=user(app,EDITOR)
    location,_,_=_upload(client,SimpleNamespace(oracle=fixture.oracle,history=(first,second)))
    response=client.get(location)
    counts=dict(re.findall(r'<dt>(Files checked|Errors found|Affected files)</dt><dd>(\d+)</dd>',response.text))
    assert counts=={'Files checked':'3','Errors found':'3','Affected files':'2'}
    assert response.status_code==422 and 'O3' in response.text and 'R3' in response.text and 'F1' in response.text
    assert 'Skipped checks' in response.text and response.text.count('data-bom-home')==1
    assert str(tmp_path) not in response.text and not list(fixture.uploads.rglob('result'))


def test_web_publication_failure_is_logged_and_never_exposes_system_details(tmp_path,monkeypatch,caplog):
    fixture=build_revision_fixture(tmp_path/'web');_fill_missing(fixture)
    client=user(create_portal(fixture.database.path,fixture.uploads),EDITOR)
    location,token,_=_upload(client,fixture)
    calls=[]
    def fail(*args):
        calls.append(args)
        error=PermissionError(13,'Private system details');error.winerror=32;raise error
    monkeypatch.setattr(revision_storage,'_publish_directory',fail)
    response=_post(client,location,token)
    assert response.status_code==422 and len(calls)==1
    assert 'could not be published' in response.text and 'Private system' not in response.text
    assert str(tmp_path) not in response.text and not list(fixture.uploads.rglob('result'))
    assert any(getattr(r,'revision_phase',None)=='web.batch_publication' for r in caplog.records)
    assert 'Final batch publication was skipped' not in response.text


def test_history_reports_all_unsupported_formulas_with_other_sheet_errors(tmp_path):
    oracle = make_tsv(tmp_path, rows())
    book = make_workbook(tmp_path, 'history', 'A03', rows(), history=('Revision_A01', 'Revision_A02'))
    edit(book, [('Revision_A01', 'B1', '=Sourcing!D2'), ('Revision_A01', 'C1', '=Sourcing!D3'),
                ('Revision_A02', 'B1', '=Sourcing!D2'), ('Sourcing', 'F1', 'Wrong')])
    result = validate_revision_inputs(oracle, [book])
    assert result.batch is None
    assert {(i.code, i.sheet, i.cell) for i in result.issues} == {
        ('invalid_header', 'Sourcing', 'F1'), ('unsupported_history', 'Revision_A01', 'B1'),
        ('unsupported_history', 'Revision_A01', 'C1'), ('unsupported_history', 'Revision_A02', 'B1'),
    }
    assert all(i.row == 1 for i in result.issues)


def test_unavailable_upload_does_not_hide_other_workbook_errors(tmp_path):
    fixture = build_revision_fixture(tmp_path/'web')
    first, second = fixture.history[:2]
    edit(second, [('BOMs_Split', 'R3', 'bad')])
    client = user(create_portal(fixture.database.path, fixture.uploads), EDITOR)
    location, _, _ = _upload(client, fixture, history=(first, second))
    uploaded, = fixture.uploads.rglob(first.name)
    uploaded.unlink()
    response = client.get(location)
    assert response.status_code == 422
    assert first.name in response.text and 'changed or is no longer available' in response.text
    assert second.name in response.text and 'R3' in response.text and 'Extended Quantity is missing or invalid' in response.text
    assert not list(fixture.uploads.rglob('result'))


def test_price_errors_and_independent_metadata_conflicts_are_reported_together(tmp_path):
    historical = rows()
    book = make_workbook(tmp_path, 'costs', 'A00', historical)
    database = _database(tmp_path, historical)
    oracle = make_tsv(tmp_path, [
        (*bom_row(1, '00001'), '', ''),
        (*bom_row(2, '00007', cost='5'), 'USD', 'EA'),
        (*bom_row(2, '00007', cost='6'), 'EUR', 'BOX'),
        (*bom_row(2, '00008', cost='8'), 'USD', 'EA'),
        (*bom_row(2, '00008', cost='bad'), 'CHF', 'PALLET'),
    ], headers=(*HEADERS, 'Cost Currency', 'Price Unit'))
    output = tmp_path/'out'
    result = export_bom_revision(oracle, [book], database.path, output)
    assert {(i.code, i.item, i.cell) for i in result.issues} == {
        ('conflicting_price', '00007', None), ('invalid_price', '00008', 'S6'),
        ('workbook_export', '00007', 'V4'), ('workbook_export', '00007', 'W4'),
    }
    assert result.skipped and not output.exists()


def test_invalid_headings_do_not_hide_values_in_other_columns(tmp_path):
    oracle = make_tsv(tmp_path, rows())
    book = make_workbook(tmp_path, 'headings', 'A00', rows(), costs={'00007': '1'})
    edit(book, [('BOMs_Split', 'D1', 'Wrong'), ('BOMs_Split', 'R3', 'bad'),
                ('Sourcing', 'F1', 'Wrong'), ('Sourcing', 'G3', 'bad')])
    result = validate_revision_inputs(oracle, [book])
    assert {(i.code, i.sheet, i.cell) for i in result.issues} == {
        ('invalid_header', 'BOMs_Split', 'D1'), ('invalid_value', 'BOMs_Split', 'R3'),
        ('invalid_header', 'Sourcing', 'F1'), ('invalid_value', 'Sourcing', 'G3'),
    }
    assert len(result.issues) == 4
