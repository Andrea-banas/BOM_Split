import csv
from contextlib import closing
from io import BytesIO, StringIO
from zipfile import ZipFile

import pytest
from openpyxl import load_workbook

from app.core.bom_import import _decode
from app.core.cost_scope import COST_SCOPE_PROPERTY
from app.core.item_normalization import normalize_item
from app.core.project_metadata import read_project_metadata
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from test_oracle_upload import edit, upload
from test_web_excel_export import prepare, priced_tsv, seed_complete
from test_web_sourcing_validation import OWNER, counts, seed, submit, workflow


def tsv_rows(*parts):
    reader = csv.reader(StringIO(priced_tsv().decode("utf-16")), delimiter="\t")
    header = next(reader)
    sample = next(reader)
    header[3] = "Revision"
    sample[3] = "A01"
    header[5] = "Item Seq"
    result = StringIO(newline="")
    writer = csv.writer(result, delimiter="\t")
    writer.writerow(header)
    for sequence, (level, item, kind) in enumerate(parts, 1):
        row = sample.copy()
        row[0], row[1], row[4] = str(level), item, kind
        row[5] = str(sequence)
        row[14], row[17], row[18] = "0.15", "0.15", "2.50"
        if kind == "S-Drawing-Doc":
            row[17] = "0"
        writer.writerow(row)
    return result.getvalue().encode()


def full(client, content, filename="synthetic.tsv"):
    uploaded = upload(client, content, filename)
    assert uploaded.status_code == 303
    reader = csv.reader(StringIO(_decode(content)), delimiter="\t")
    next(reader)
    items = tuple(dict.fromkeys(normalize_item(row[1]) for row in reader if row[0] == "1"))
    return uploaded.location, confirm_full(client, uploaded.location, 0, items=items)


def confirm_full(client, url, version, *, items=("0007", "0004"), **fields):
    return edit(client, url + "?mode=full", "confirm_full", version, item=list(items), **fields)


def test_project_fields_are_prefilled_and_invalid_submission_does_not_confirm(workflow):
    app_for, _ = workflow
    client = app_for().test_client()
    content = tsv_rows((1, "0007", "S-SA"), (1, "0004", "S-SA"))
    url = upload(client, content, "TEST_PROJ_D07_fullBOM.tsv").location
    preview = client.get(url + "?mode=full", headers=OWNER)
    assert 'name="project_id" value="TEST_PROJ"' in preview.text
    assert 'name="oracle_revision" value="D07"' in preview.text
    rejected = confirm_full(client, url, 0, project_id="../other", oracle_revision="D07")
    assert rejected.status_code == 400
    assert 'name="project_id" value="../other"' in rejected.text
    accepted = confirm_full(client, url, 0, project_id="TEST_PROJ", oracle_revision="d07")
    assert accepted.status_code == 303


def download(client, validation, version):
    result = submit(client, validation, "continue", group_version=str(version))
    assert result.status_code == 303, result.text
    page = client.get(result.location, headers=OWNER)
    assert page.status_code == 200 and page.cache_control.no_store
    response = client.get(result.location + "/download/1", headers=OWNER, buffered=True)
    assert response.status_code == 200
    name = response.headers["Content-Disposition"].split("filename=", 1)[1]
    return name, response.data


@pytest.mark.parametrize("roots", [("0007",), ("0007", "0004", "0005")])
def test_full_matches_one_manual_group_and_keeps_cost(workflow, roots):
    app_for, db = workflow
    seed_complete(db)
    client = app_for().test_client()
    content = priced_tsv() if len(roots) > 1 else tsv_rows((1, "0007", "S-SA"), (2, "COMPONENT", "Part"))
    groups, confirmed = full(client, content, "LONG_" * 25 + ".tsv")
    assert confirmed.status_code == 303 and confirmed.location.endswith("/validation")
    options = client.get(groups, headers=OWNER)
    assert "Full BOM Split" in options.text and "Split by groups" in options.text
    validation = client.get(confirmed.location, headers=OWNER)
    assert "Validation passed" in validation.text and "Back to Full BOM Split" in validation.text
    name, data = download(client, confirmed.location, 1)
    assert name == "DEMO_FULL_BOM_SPLIT_rev.C00.xlsx"
    _, manual_validation, version = prepare(client, content, (roots,))
    manual_name, manual_data = download(client, manual_validation, version)
    assert "_FULL_" not in manual_name
    with closing(load_workbook(BytesIO(data))) as exported, closing(load_workbook(BytesIO(manual_data))) as manual:
        assert exported.sheetnames == manual.sheetnames == [
            "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
            "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
        ]
        for sheet in exported:
            assert list(sheet.values) == list(manual[sheet.title].values)
        assert exported["Sourcing"]["G2"].value == 2.5
        assert exported["Sourcing"]["H2"].data_type == "f"


def test_full_keeps_root_boundaries_aggregates_and_can_be_revised(workflow, tmp_path):
    app_for, db = workflow
    seed(db, "ROOT-A", sourcing="Assemble Secheron")
    seed(db, "NOBLE", sourcing="Noble part")
    for item in ("ROOT-B", "ROOT-C", "SHARED"):
        seed(db, item)
    parts = (
        (1, "ROOT-A", "S-SA"), (2, "SHARED", "Part"), (2, "NOBLE", "Part"),
        (3, "SHARED", "Part"), (2, "DOC", "S-Drawing-Doc"),
        (2, "HSBT456401R0001", "Part"), (3, "BLOCKED", "Part"),
        (1, "ROOT-B", "S-SA"), (2, "SHARED", "Part"),
        (1, "ROOT-C", "S-SA"), (2, "SHARED", "Part"),
    )
    content = tsv_rows(*parts)
    client = app_for().test_client()
    _, confirmed = full(client, content, "unrelated-name.tsv")
    name, data = download(client, confirmed.location, 1)
    with closing(load_workbook(BytesIO(data))) as book:
        assert [row[1] for row in list(book["BOMs"].values)[1:]] == [row[1] for row in parts]
        assert [row[1] for row in list(book["BOMs_Split"].values)[1:]] == [
            "ROOT-A", "NOBLE", "ROOT-B", "SHARED", "ROOT-C", "SHARED",
        ]
        shared, = [row for row in list(book["Sourcing"].values)[1:] if row[0] == "SHARED"]
        assert shared[3] == 0.3 and shared[6] == 2.5 and shared[7].startswith("=")
    previous = tmp_path / name
    previous.write_bytes(data)
    oracle = tmp_path / "DEMO_D07_fullBOM.tsv"
    reordered_roots = ("ROOT-C", "ROOT-A", "ROOT-B")
    reordered = tsv_rows(*parts[-2:], *parts[:-2])
    oracle.write_bytes(reordered)
    validated = validate_revision_inputs(oracle, [previous])
    assert validated.batch is not None, validated.issues
    assert validated.batch.workbooks[0].roots == ("ROOT-A", "ROOT-B", "ROOT-C")
    revised = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision-out")
    assert not revised.issues, revised.issues
    first = revised.workbooks[0].path
    assert first.name == "DEMO_FULL_BOM_SPLIT_rev.C01.xlsx"
    with ZipFile(first) as archive:
        metadata = read_project_metadata(archive)
        assert metadata is not None
        assert (metadata.project_id, metadata.workbook_revision, metadata.oracle_revision) == ("DEMO", "C01", "D07")
        assert metadata.export_mode == "full_bom" and metadata.included_roots == reordered_roots
    second = export_bom_revision(oracle, [first], db.path, tmp_path / "revision-out-2")
    assert not second.issues, second.issues
    assert second.workbooks[0].path.name == "DEMO_FULL_BOM_SPLIT_rev.C02.xlsx"
    with closing(load_workbook(second.workbooks[0].path)) as book:
        assert book.sheetnames[-2:] == ["Revision_C01", "Revision_C02"]
    wrong = oracle.with_name("OTHER_D07_fullBOM.tsv")
    wrong.write_bytes(content)
    rejected = validate_revision_inputs(wrong, [first])
    assert not rejected.is_valid and {issue.code for issue in rejected.issues} == {"oracle_project"}
    misnamed = tmp_path / "OTHER_FULL_BOM_SPLIT_rev.C01.xlsx"
    misnamed.write_bytes(first.read_bytes())
    rejected = validate_revision_inputs(oracle, [misnamed])
    assert not rejected.is_valid and {issue.code for issue in rejected.issues} == {"project_metadata"}
    without_scope = tmp_path / "DEMO_FULL_BOM_SPLIT_rev.C01.xlsx"
    with closing(load_workbook(first)) as book:
        del book.custom_doc_props[COST_SCOPE_PROPERTY]
        book.save(without_scope)
    rejected = validate_revision_inputs(oracle, [without_scope])
    assert not rejected.is_valid and {issue.code for issue in rejected.issues} == {"project_metadata"}


@pytest.mark.parametrize("parts, message", [
    (((1, "ROOT", "S-SA"), (1, "---ROOT", "S-SA"), (1, "OTHER", "S-SA")), "missing or ambiguous"),
    (((0, "CONTEXT", "Part"), (1, "ROOT", "S-SA")), "outside a Level 1 assembly"),
    (((2, "ORPHAN", "Part"), (1, "ROOT", "S-SA")), "outside a Level 1 assembly"),
    (((1, "ROOT", "S-SA"), (0, "BOUNDARY", "Part"), (2, "ORPHAN", "Part")),
     "outside a Level 1 assembly"),
])
def test_full_rejects_ambiguous_or_uncovered_rows_but_keeps_manual_mode(workflow, parts, message):
    app_for, _ = workflow
    client = app_for().test_client()
    groups, response = full(client, tsv_rows(*parts))
    assert response.status_code == 400
    assert message in response.text
    assert f'href="{groups}">Back to Split Options</a>' in response.text
    assert "Split by groups" in client.get(groups, headers=OWNER).text
    assert client.get(groups.replace("/groups", "/validation"), headers=OWNER).location == groups


def test_full_validates_sourcing_and_guards_mode_changes(workflow):
    app_for, db = workflow
    client = app_for(permission=False).test_client()
    seed(db, "0004", material_type=None)
    content = tsv_rows((1, "0007", "S-SA"), (1, "0004", "S-SA"))
    groups = upload(client, content).location
    assert confirm_full(client, groups, 0, token="invalid").status_code == 403
    assert confirm_full(client, groups, 0, actor="user-b").status_code == 404
    assert confirm_full(client, groups, 0, actor="forbidden").status_code == 403
    assert edit(client, groups, "assign", 0, target="1", item="0004").status_code == 303
    assert confirm_full(client, groups, 0).status_code == 409
    confirmed = confirm_full(client, groups, 1)
    assert confirmed.status_code == 303
    page = client.get(confirmed.location, headers=OWNER)
    assert counts(page.text) == {"Checked items": "2", "Valid": "0", "Missing": "1", "Invalid sourcing": "1"}
    assert submit(client, confirmed.location, "continue", group_version="2").status_code == 409
    assert submit(client, confirmed.location, "repair", group_version="2", item="0007").status_code == 403
    assert edit(client, groups, "confirm", 2).status_code == 303
    page = client.get(confirmed.location, headers=OWNER)
    assert counts(page.text) == {"Checked items": "1", "Valid": "0", "Missing": "0", "Invalid sourcing": "1"}
    assert "Back to Groups" in page.text


def test_switching_split_modes_preserves_group_assignments(workflow):
    app_for, db = workflow
    seed(db, "0004")
    seed(db, "0007")
    client = app_for().test_client()
    options_url = upload(client, tsv_rows((1, "0007", "S-SA"), (1, "0004", "S-SA"))).location
    group_url = options_url + "?mode=groups"
    assert edit(client, group_url, "assign", 0, target="2", item="0004").location == group_url
    editor = client.get(group_url, headers=OWNER)
    assert f'href="{options_url}">Change split mode</a>' in editor.text
    options = client.get(options_url, headers=OWNER)
    assert 'data-assembly-board' not in options.text
    full_response = confirm_full(client, options_url, 1)
    assert full_response.status_code == 303 and full_response.location.endswith("/validation")
    full_validation = client.get(full_response.location, headers=OWNER)
    assert counts(full_validation.text).get("Checked items") == "2"
    assert f'href="{options_url}?mode=full">Back to Full BOM Split</a>' in full_validation.text
    editor = client.get(group_url, headers=OWNER)
    assert 'data-assembly-item="0004" data-source="2"' in editor.text
    grouped = edit(client, group_url, "confirm", 2)
    assert grouped.status_code == 303 and grouped.location == full_response.location
    grouped_validation = client.get(grouped.location, headers=OWNER)
    assert counts(grouped_validation.text).get("Checked items") == "1"
    assert f'href="{group_url}">Back to Groups</a>' in grouped_validation.text


def test_full_bom_selection_requires_explicit_confirmation(workflow):
    app_for, _ = workflow
    client = app_for().test_client()
    options_url = upload(client, tsv_rows(
        (1, "0007", "S-SA"), (2, "COMPONENT", "Part"), (1, "0004", "S-SA"),
    )).location
    preview_url = options_url + "?mode=full"
    group_url = options_url + "?mode=groups"
    options = client.get(options_url, headers=OWNER)
    assert f'href="{preview_url}">Full BOM Split</a>' in options.text
    assert f'href="{group_url}">Split by groups</a>' in options.text

    preview = client.get(preview_url, headers=OWNER)
    assert preview.status_code == 200
    assert 'data-assembly-count>2<' in preview.text and 'data-assembly-count>0<' in preview.text
    assert 'data-assembly-item="0007" data-source="included"' in preview.text
    assert 'data-assembly-item="0004" data-source="included"' in preview.text
    assert 'data-assembly-item="COMPONENT"' not in preview.text
    assert f'href="{options_url}">Back to Split Options</a>' in preview.text
    assert "data-transfer-form" not in preview.text
    assert edit(client, preview_url, "full", 0, token="invalid").status_code == 403
    assert edit(client, preview_url, "full", 0).status_code == 400
    assert edit(client, preview_url, "confirm_full", 0).status_code == 400
    assert client.get(options_url.replace("/groups", "/validation"), headers=OWNER).location == options_url
    assert confirm_full(client, options_url, 0).status_code == 303
    assert edit(client, group_url, "assign", 1, target="2", item="0004").status_code == 303
