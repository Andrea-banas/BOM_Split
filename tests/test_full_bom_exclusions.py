"""Syntetické ověření potvrzeného rozsahu Full BOM, sourcingu a COST."""

import csv
import os
import re
from contextlib import closing
from decimal import Decimal
from io import BytesIO, StringIO
from pathlib import Path

import pytest
from openpyxl import load_workbook
from werkzeug.datastructures import MultiDict

from app.core.bom_import import import_bom
from app.core.bom_selection import AssemblyGroup, select_assembly_groups
from app.core.cost_lookup import UnitCostLookupError, lookup_unit_costs
from app.core.revision_export import export_bom_revision
from app.core.revision_input import validate_revision_inputs
from app.web.assembly_groups import GroupDraft
from test_full_bom import confirm_full, download
from test_oracle_upload import TOKEN, edit, upload
from test_web_sourcing_validation import OWNER, counts, seed, submit, workflow


def part(level, item, *, quantity="0.15", cost="2.50", currency="USD", unit="EA", description=None):
    return level, item, quantity, cost, currency, unit, description or f"Synthetic {item}"


def synthetic_tsv(*parts):
    headers = [f"Column {number + 1}" for number in range(21)]
    for index, name in ((0, "Level"), (1, "Item"), (2, "Description"), (3, "Revision"),
                        (4, "Type"), (5, "Item Seq"), (14, "Quantity"),
                        (17, "Extended Quantity"), (18, "Unit Cost"),
                        (19, "Currency"), (20, "Price Unit")):
        headers[index] = name
    stream = StringIO(newline="")
    writer = csv.writer(stream, delimiter="\t")
    writer.writerow(headers)
    for sequence, (level, item, quantity, cost, currency, unit, description) in enumerate(parts, 1):
        row = [""] * len(headers)
        row[0:6] = str(level), item, description, "A", "S-SA" if level == 1 else "Part", str(sequence)
        row[14], row[17], row[18], row[19], row[20] = quantity, quantity, cost, currency, unit
        writer.writerow(row)
    return stream.getvalue().encode("utf-16")


def start(client, content, items=("KEEP",)):
    url = upload(client, content).location
    confirmed = confirm_full(client, url, 0, items=items)
    assert confirmed.status_code == 303, confirmed.text
    return url, confirmed.location


def sourcing(data):
    with closing(load_workbook(BytesIO(data))) as book:
        return {row[0]: row for row in list(book["Sourcing"].values)[1:]}


def test_excluded_occurrences_are_removed_before_sourcing_and_aggregation(workflow, tmp_path):
    app_for, db = workflow
    for item in ("000001", "000002", "SHARED"):
        seed(db, item)
    original_db = db.path.read_bytes()
    parts = (part(1, "OUT"), part(2, "SHARED", quantity="99", cost="999", description="Excluded"),
             part(4, "MISSING"), part(1, "000001"), part(2, "SHARED", quantity="0.1"),
             part(1, "000002"), part(4, "SHARED", quantity="0.2"))
    client = app_for().test_client()
    url, validation = start(client, synthetic_tsv(*parts), ("000002", "000001"))
    page = client.get(validation, headers=OWNER)
    assert counts(page.text) == {"Checked items": "3", "Valid": "3", "Missing": "0", "Invalid sourcing": "0"}
    _, data = download(client, validation, 1)
    with closing(load_workbook(BytesIO(data))) as book:
        assert book.sheetnames == ["Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
                                   "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split"]
        raw = list(book["BOMs"].values)[1:]
        split = list(book["BOMs_Split"].values)[1:]
        assert [row[1] for row in raw] == ["000001", "SHARED", "000002", "SHARED"]
        assert [row[0] for row in raw] == ["1", "2", "1", "4"]
        assert [row[17] for row in raw] == ["0.15", "0.1", "0.15", "0.2"]
        assert [row[1] for row in split] == [row[1] for row in raw]
        assert book["BOMs_Split"]["B2"].data_type == "s"
    shared = sourcing(data)["SHARED"]
    assert shared[3] == 0.3 and shared[6] == 2.5
    assert shared[7].startswith('=IF(G') and '*D' in shared[7]
    stored = next((tmp_path / "uploads").glob("*/*/groups.json"))
    draft = GroupDraft.read(stored.parent)
    assert draft.full_bom.root_items == ("000001", "000002")
    assert db.path.read_bytes() == original_db
    # Původní nahraný soubor se výběrem ani exportem nemění.
    assert (stored.parent / "oracle.tsv").read_bytes() == synthetic_tsv(*parts)


def test_last_confirmation_survives_reload_and_restores_both_lists(workflow, tmp_path):
    app_for, db = workflow
    seed(db, "KEEP")
    client = app_for().test_client()
    url, validation = start(client, synthetic_tsv(part(1, "OUT"), part(1, "KEEP")))
    assert f'href="{url}?mode=full">Back to Full BOM Split</a>' in client.get(validation, headers=OWNER).text
    # Nová instance aplikace čte potvrzení ze soukromého souboru, nikoli z prohlížeče.
    restored = app_for().test_client().get(url + "?mode=full", headers=OWNER)
    included = re.search(r'data-destination="included">(.*?)</section>', restored.text, re.S).group(1)
    excluded = re.search(r'data-destination="excluded">(.*?)</section>', restored.text, re.S).group(1)
    assert 'data-assembly-item="KEEP"' in included and 'data-assembly-item="OUT"' not in included
    assert 'value="OUT" data-full-item disabled' in excluded
    assert 'name="version" value="1"' in restored.text
    assert 'name="action" value="confirm_full"' in restored.text


def test_full_ui_explains_ambiguous_roots_before_submission(workflow):
    app_for, _ = workflow
    client = app_for().test_client()
    url = upload(client, synthetic_tsv(part(1, " - 000007"), part(2, "CHILD"),
                                     part(1, "KEEP"), part(1, "---000007"))).location
    page = client.get(url + "?mode=full", headers=OWNER)
    assert page.status_code == 200
    assert "Ambiguous root assemblies" in page.text
    assert "Exclude every occurrence" in page.text and "TSV rows 2, 5" in page.text
    assert page.text.count('<span class="bom-split__status">Ambiguous</span>') == 2
    assert 'data-full-continue disabled' in page.text
    assert 'data-full-ambiguity-blocker hidden' not in page.text
    # Každý fyzický výskyt má vlastní původní pozici i při shodě Item.
    assert re.findall(r'data-assembly-order="(\d+)"', page.text) == ["0", "2", "3"]
    assert re.findall(r'data-source-row="(\d+)"', page.text) == ["2", "4", "5"]
    assert confirm_full(client, url, 0, items=("000007",)).status_code == 400


def test_full_ui_allows_only_unique_roots_after_excluding_all_ambiguous_occurrences(workflow):
    app_for, _ = workflow
    client = app_for().test_client()
    url, _ = start(client, synthetic_tsv(part(1, "DUP"), part(1, "KEEP"), part(1, "--DUP")))
    page = client.get(url + "?mode=full", headers=OWNER)
    assert 'data-full-continue disabled' not in page.text
    assert 'data-full-ambiguity-blocker hidden' in page.text
    excluded = re.search(r'data-destination="excluded">(.*?)</section>', page.text, re.S).group(1)
    assert excluded.count('value="DUP" data-full-item disabled') == 2
    assert excluded.count('data-full-ambiguous') == 2
    # Skupinový režim dál označuje stejné nejednoznačné kořeny jako nevolitelné.
    grouped = client.get(url + "?mode=groups", headers=OWNER)
    assert 'data-assembly-item="DUP"' not in grouped.text
    assert 'data-assembly-item="KEEP"' in grouped.text


@pytest.mark.parametrize("items", [(), ("UNKNOWN",), ("KEEP", "KEEP"), ("KEEP", "--KEEP"), ("",), ("DUP",)])
def test_server_rejects_empty_unknown_duplicate_and_ambiguous_selection(workflow, items):
    app_for, _ = workflow
    client = app_for().test_client()
    url = upload(client, synthetic_tsv(part(1, "KEEP"), part(1, "DUP"), part(1, "--DUP"))).location
    response = confirm_full(client, url, 0, items=items)
    assert response.status_code == 400
    assert client.get(url.replace("/groups", "/validation"), headers=OWNER).location == url
    # Nejednoznačné výskyty lze všechny vyřadit; platný kořen zůstane jednoznačný.
    assert confirm_full(client, url, 0, items=("KEEP",)).status_code == 303


@pytest.mark.parametrize("suffix,action", [("", "full"), ("?mode=groups", "full"),
                                          ("?mode=full", "full"), ("", "confirm_full")])
def test_old_post_cannot_bypass_explicit_full_selection(workflow, suffix, action):
    app_for, db = workflow
    seed(db, "KEEP")
    client = app_for().test_client()
    url, validation = start(client, synthetic_tsv(part(1, "KEEP"), part(1, "MISSING")))
    assert edit(client, url + suffix, action, 1, item=["KEEP", "MISSING"]).status_code == 400
    assert counts(client.get(validation, headers=OWNER).text)["Checked items"] == "1"


def test_stale_selection_validation_and_exports_are_rejected(workflow):
    app_for, db = workflow
    for item in ("KEEP", "OTHER"):
        seed(db, item)
    client = app_for().test_client()
    url, validation = start(client, synthetic_tsv(part(1, "KEEP"), part(1, "OTHER")))
    first_export = submit(client, validation, "continue", group_version="1")
    assert first_export.status_code == 303
    assert confirm_full(client, url, 1, items=("OTHER",)).status_code == 303
    assert confirm_full(client, url, 1, items=("KEEP",)).status_code == 409
    assert submit(client, validation, "continue", group_version="1").status_code == 409
    assert client.get(first_export.location + "/download/1", headers=OWNER).status_code == 404
    # Stejné potvrzení je idempotentní, nezneplatní znovu výběr ani jeho verzi.
    assert confirm_full(client, url, 2, items=("OTHER",)).status_code == 303
    assert 'name="version" value="2"' in client.get(validation, headers=OWNER).text


@pytest.mark.parametrize("field", ["version", "action"])
def test_duplicate_control_fields_do_not_bypass_version_or_action(workflow, field):
    app_for, _ = workflow
    client = app_for().test_client()
    url = upload(client, synthetic_tsv(part(1, "KEEP"))).location
    form = MultiDict([("csrf_token", TOKEN), ("version", "0"), ("action", "confirm_full"), ("item", "KEEP")])
    form.add(field, "0" if field == "version" else "full")
    response = client.post(url + "?mode=full", data=form, headers=OWNER)
    assert response.status_code == (409 if field == "version" else 400)
    assert client.get(url.replace("/groups", "/validation"), headers=OWNER).location == url


@pytest.mark.parametrize("excluded", [dict(cost="999"), dict(cost="not-a-price"),
                                      dict(currency="EUR"), dict(unit="BOX")])
def test_excluded_prices_and_price_metadata_never_affect_cost(workflow, excluded):
    app_for, db = workflow
    for item in ("KEEP", "SHARED"):
        seed(db, item)
    client = app_for().test_client()
    _, validation = start(client, synthetic_tsv(part(1, "OUT"), part(2, "SHARED", **excluded),
                                              part(1, "KEEP"), part(2, "SHARED")))
    _, data = download(client, validation, 1)
    assert sourcing(data)["SHARED"][6] == 2.5


@pytest.mark.parametrize("price,expected", [("", None), ("0", 0), ("0.000", 0)])
def test_blank_price_is_not_borrowed_and_explicit_zero_stays_valid(workflow, price, expected):
    app_for, db = workflow
    for item in ("KEEP", "SHARED"):
        seed(db, item)
    client = app_for().test_client()
    _, validation = start(client, synthetic_tsv(part(1, "KEEP"), part(2, "SHARED", cost=price),
                                              part(1, "OUT"), part(2, "SHARED", cost="9")))
    _, data = download(client, validation, 1)
    row = sourcing(data)["SHARED"]
    assert row[6] == expected
    assert (row[7] is None) == (expected is None)


@pytest.mark.parametrize("values,reason", [(dict(cost="3.5"), "Conflicting Unit Cost"),
                                         (dict(cost="invalid"), "Invalid Unit Cost"),
                                         (dict(currency="EUR"), "conflicting currency"),
                                         (dict(unit="BOX"), "conflicting price unit")])
def test_included_price_conflicts_block_publication_with_original_locations(workflow, tmp_path, values, reason):
    app_for, db = workflow
    for item in ("KEEP", "SHARED"):
        seed(db, item)
    client = app_for().test_client()
    _, validation = start(client, synthetic_tsv(part(1, "OUT"), part(2, "SHARED", cost="123"),
                                              part(1, "KEEP", description="Synthetic\nmultiline"),
                                              part(2, "SHARED"), part(3, "SHARED", **values)))
    failed = submit(client, validation, "continue", group_version="1")
    assert failed.status_code == 422 and reason in failed.text
    assert ("S7" if "cost" in values else "T7" if "currency" in values else "U7") in failed.text
    assert not list(tmp_path.rglob("*.xlsx"))


def test_scoped_lookup_preserves_decimal_precision_and_fails_closed(tmp_path):
    path = tmp_path / "synthetic.tsv"
    path.write_bytes(synthetic_tsv(part(1, "KEEP", quantity="1.123456789012345678901", cost="0.123456789012345678901"),
                                 part(1, "OUT", cost="999")))
    imported = import_bom(path)
    selected, = select_assembly_groups(imported, (AssemblyGroup(1, ("KEEP",)),))
    assert selected.bom.rows[0] is imported.rows[0]
    assert selected.bom.rows[0].extended_quantity == Decimal("1.123456789012345678901")
    assert lookup_unit_costs(path, ("KEEP",), source_lines={path: frozenset({2})}).prices["KEEP"] == Decimal("0.123456789012345678901")
    assert lookup_unit_costs(path, ("KEEP",), source_lines={path: frozenset()}).prices["KEEP"] is None
    with pytest.raises(UnitCostLookupError):
        lookup_unit_costs(path, ("KEEP",), source_lines={})


def extended(path):
    return Path("\\\\?\\" + str(path.resolve())) if os.name == "nt" else path


def test_output_remains_revision_compatible_with_long_xlsx_paths(workflow, tmp_path):
    app_for, db = workflow
    item = "SYNTHETIC-ROOT-WITH-A-COMPLETE-LONG-IDENTIFIER-00000001"
    seed(db, item)
    content = synthetic_tsv(part(1, item), part(1, "OUT"))
    client = app_for().test_client()
    _, validation = start(client, content, (item,))
    name, data = download(client, validation, 1)
    assert name == "DEMO_FULL_BOM_SPLIT_rev.C00.xlsx"
    long = extended(tmp_path / ("synthetic-long-directory-" + "a" * 90) / ("synthetic-review-" + "b" * 90))
    long.mkdir(parents=True)
    previous = long / name
    previous.write_bytes(data)
    oracle = long / "DEMO_D07_fullBOM.tsv"
    oracle.write_bytes(content)
    accepted = validate_revision_inputs(oracle, [previous])
    assert accepted.batch is not None, accepted.issues
    assert accepted.batch.workbooks[0].roots == (item,)
    before = previous.read_bytes()
    revised = export_bom_revision(oracle, [previous], db.path, long / "output")
    assert not revised.issues, revised.issues
    assert previous.read_bytes() == before
    assert revised.workbooks[0].path.name == "DEMO_FULL_BOM_SPLIT_rev.C01.xlsx"
    assert len(str(previous)) > 260 and len(str(revised.workbooks[0].path)) > 260


@pytest.mark.parametrize("included_price", ["2.5", ""])
def test_revision_retains_legacy_whole_tsv_cost_scope_and_exposes_limitation(workflow, tmp_path, included_price):
    from cost_scope_fixtures import without_legacy_metadata
    app_for, db = workflow
    for item in ("KEEP", "SHARED"):
        seed(db, item)
    content = synthetic_tsv(part(1, "KEEP"), part(2, "SHARED", cost=included_price),
                            part(1, "OUT"), part(2, "SHARED", cost="9"))
    client = app_for().test_client()
    _, validation = start(client, content)
    _, data = download(client, validation, 1)
    # Legacy sešit nemá ani jeden z nových manifestů a používá původní název.
    previous = tmp_path / "BOM_Sourcing_Split_synthetic_FULL_rev.A00.xlsx"
    previous.write_bytes(without_legacy_metadata(data))
    oracle = tmp_path / "synthetic_current.tsv"
    oracle.write_bytes(content)
    result = export_bom_revision(oracle, [previous], db.path, tmp_path / "revision")
    if included_price:
        assert any(issue.code == "conflicting_price" and issue.item == "SHARED" for issue in result.issues)
        assert not result.workbooks
    else:
        assert not result.issues, result.issues
        assert sourcing(data)["SHARED"][6] is None
        with closing(load_workbook(result.workbooks[0].path)) as book:
            shared, = [row for row in list(book["Sourcing"].values)[1:] if row[0] == "SHARED"]
            assert shared[6] == 9
