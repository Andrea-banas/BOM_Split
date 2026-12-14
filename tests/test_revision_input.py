import csv
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from app.core.bom_export import _split_headers
from app.core.combined_export import export_bom_with_cost
from app.core.excel_formatting import excel_numeric_value
from app.core.excel_numeric_xml import ExcelNumericValues
from app.core.item_normalization import normalize_item
from app.core.revision_input import RevisionInputLimits, validate_revision_inputs
from app.core.sourcing_lookup import SourcingRecord

HEADERS = (
    "Level", "Item", "Description", "Revision", "Type", "Column F", "Item Seq", "Column H", "Column I",
    "Column J", "Column K", "Column L", "Column M", "Column N", "Quantity", "Column P", "Column Q",
    "Extended Quantity", "Unit Cost", "Extended Quantity", "",
)
SUMMARY = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")
CATEGORIES = ("Buy America", "Assembly in America", "Noble part", "Buy Secheron USA", "Assemble + Buy Secheron")


def bom_row(level, item, *, revision="C", seq="0010", quantity="1.00", extended="2.000", cost=""):
    values = [""] * len(HEADERS)
    values[:5] = [str(level), item, "Synthetic description", revision, "Part"]
    values[6], values[14], values[17], values[18] = seq, quantity, extended, cost
    return tuple(values)


def make_tsv(tmp_path, rows, *, headers=HEADERS):
    path = tmp_path / "synthetic-oracle.tsv"
    with path.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def make_workbook(
    tmp_path, stem, revision, original, *, retained=None, costs=None, history=(), split_headers=None,
    raw_headers=HEADERS, numeric_raw=False, exact_split=False,
):
    retained = original if retained is None else retained
    path = tmp_path / f"BOM_Sourcing_Split_{stem}_rev.{revision}.xlsx"
    with closing(Workbook()) as workbook:
        workbook.remove(workbook.active)
        for name in CATEGORIES:
            workbook.create_sheet(name).append(SUMMARY)
        sourcing = workbook.create_sheet("Sourcing")
        sourcing.append(SUMMARY if costs is None else (*SUMMARY, "Unit cost", "Total cost"))
        numeric = ExcelNumericValues()
        seen = set()
        for row in retained:
            item = normalize_item(row[1])
            if item in seen:
                continue
            seen.add(item)
            sourcing.append((item, row[2], row[4], 1, "Synthetic material", "Buy America"))
            if costs is not None and item in costs:
                number = sourcing.max_row
                numeric.write(sourcing.cell(number, 7), Decimal(costs[item]))
                sourcing.cell(number, 8, f'=IF(G{number}="","",G{number}*D{number})')
        raw = workbook.create_sheet("BOMs")
        raw.append(raw_headers)
        for row in original:
            raw.append(row)
            if numeric_raw:
                for column in (15, 18):
                    numeric.write(raw.cell(raw.max_row, column), Decimal(row[column - 1]))
        split = workbook.create_sheet("BOMs_Split")
        split.append(split_headers if split_headers is not None else _split_headers(raw_headers))
        for row in retained:
            values = list(row)
            values[1] = normalize_item(values[1])
            split.append(values)
            for column in (15, 18):
                value = Decimal(values[column - 1])
                numeric.write(split.cell(split.max_row, column), value if exact_split else excel_numeric_value(value))
        for name in history:
            sheet = workbook.create_sheet(name)
            sheet.append(("Previous result", '=1+1'))
            sheet["B1"].number_format = "0.00"
        numeric.save(workbook, path)
    return path


def simple_rows():
    return (bom_row(1, "00001"), bom_row(2, " --00007", extended="1.12345678901234567"))


def test_current_export_round_trip_uses_original_decimals_and_does_not_change_files(tmp_path):
    rows = (bom_row(1, "00001", cost="0"), bom_row(2, " --00007", extended="1.12345678901234567", cost="76.84941"))
    tsv = make_tsv(tmp_path, rows)
    [result] = export_bom_with_cost(tsv, "00001", tuple(
        SourcingRecord(item, sourcing="Buy America", material_type="Synthetic material") for item in ("00001", "00007")
    ), tmp_path / "output")
    previous = result.path
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (tsv, previous)}
    validation = validate_revision_inputs(tsv, [previous])
    assert validation.is_valid and validation.issues == ()
    [book] = validation.batch.workbooks
    assert validation.batch.oracle_path == tsv
    assert (book.roots, book.revision, book.next_revision) == (("00001",), "A00", "A01")
    assert book.output_name == "BOM_Sourcing_Split_00001_rev.A01.xlsx"
    assert book.next_sheet == "Revision_A01"
    root, child = book.occurrences
    assert root.unit_cost == Decimal("0")
    assert (child.item, child.item_key, child.assembly) == (" --00007", "00007", "00001")
    assert child.ancestors == ("00001",) and (child.bom_row, child.split_row) == (3, 3)
    assert child.extended_quantity == Decimal("1.12345678901234567")
    assert child.unit_cost == Decimal("76.84941")
    assert (child.description, child.oracle_revision, child.type, child.item_seq) == (
        "Synthetic description", "C", "Part", "0010",
    )
    assert (child.sourcing, child.material_type) == ("Buy America", "Synthetic material")
    assert before == {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (tsv, previous)}
    assert list(previous.parent.glob("*.xlsx")) == [previous]


def test_three_independent_workbooks_with_two_roots_and_preserved_history(tmp_path):
    rows = (bom_row(1, "00020"), bom_row(2, "00007"), bom_row(1, "00010"), bom_row(2, "00007"))
    tsv = make_tsv(tmp_path, rows)
    sheets = ("Revision_A00", "Revision_A02")
    books = [make_workbook(tmp_path, f"Synthetic_{number}", revision, rows, history=sheets)
             for number, revision in enumerate(("A00", "C00", "C09"))]
    validation = validate_revision_inputs(tsv, iter(books))
    assert validation.is_valid
    loaded = validation.batch.workbooks
    assert [entry.next_revision for entry in loaded] == ["A01", "C01", "C10"]
    assert all(entry.roots == ("00020", "00010") and entry.history_sheets == sheets for entry in loaded)
    assert [entry.output_name for entry in loaded] == [
        "BOM_Sourcing_Split_Synthetic_0_rev.A01.xlsx", "BOM_Sourcing_Split_Synthetic_1_rev.C01.xlsx",
        "BOM_Sourcing_Split_Synthetic_2_rev.C10.xlsx",
    ]
    assert all([row.assembly for row in entry.occurrences if row.item_key == "00007"] == ["00020", "00010"]
               for entry in loaded)
    assert all(row.unit_cost is None for entry in loaded for row in entry.occurrences)


def test_a98_increments_and_a99_invalidates_entire_batch(tmp_path):
    tsv = make_tsv(tmp_path, simple_rows())
    good = make_workbook(tmp_path, "older", "A98", simple_rows())
    blocked = make_workbook(tmp_path, "limit", "A99", simple_rows())
    validation = validate_revision_inputs(tsv, [good])
    assert validation.batch.workbooks[0].next_revision == "A99"
    combined = validate_revision_inputs(tsv, [good, blocked])
    assert not combined.is_valid and combined.batch is None
    [issue] = combined.issues
    assert (issue.workbook, issue.code) == (blocked.name, "revision_limit")


def test_old_profile_duplicate_headers_exact_numeric_and_missing_root_row_in_split(tmp_path):
    first, child = simple_rows()
    rows = (first, child, bom_row(2, "00007", seq="0020", extended="0"))
    tsv = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "older", "C00", rows, retained=rows[1:], split_headers=HEADERS, numeric_raw=True)
    validated = validate_revision_inputs(tsv, [previous])
    assert validated.is_valid, validated.issues
    [book] = validated.batch.workbooks
    assert book.roots == ("00001",)
    assert [(row.assembly, row.item_key, row.item_seq, row.extended_quantity, row.split_row) for row in book.occurrences] == [
        ("00001", "00007", "0010", Decimal("1.12345678901234567"), 2),
        ("00001", "00007", "0020", Decimal("0"), 3),
    ]


def test_historical_zero_cost_differs_from_missing_and_raw_cost_is_available(tmp_path):
    rows = (bom_row(1, "00001"), bom_row(2, "00007", cost="2.507"), bom_row(2, "00008"))
    tsv = make_tsv(tmp_path, rows)
    file = make_workbook(tmp_path, "costed", "A01", rows, costs={"00001": "0", "00007": "88.45095000000001"})
    [book] = validate_revision_inputs(tsv, [file]).batch.workbooks
    assert [row.unit_cost for row in book.occurrences] == [Decimal(0), Decimal("88.45095000000001"), None]
    legacy = make_workbook(tmp_path, "legacy", "A01", rows)
    [book] = validate_revision_inputs(tsv, [legacy]).batch.workbooks
    assert [row.unit_cost for row in book.occurrences] == [None, Decimal("2.507"), None]


def test_legacy_integer_item_preserves_leading_zero_mask(tmp_path):
    rows = (bom_row(1, "00001"), bom_row(2, "00007"))
    tsv = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "legacy-mask", "A00", rows)
    with closing(load_workbook(previous)) as book:
        for sheet_name, column in (("BOMs", "B"), ("BOMs_Split", "B"), ("Sourcing", "A")):
            for row, item in ((2, 1), (3, 7)):
                cell = book[sheet_name][f"{column}{row}"]
                cell.value = item
                cell.number_format = "00000"
        book.save(previous)
    result = validate_revision_inputs(tsv, [previous])
    assert result.is_valid, result.issues
    [book] = result.batch.workbooks
    assert book.roots == ("00001",) and book.occurrences[1].item_key == "00007"
    assert book.occurrences[1].sourcing == "Buy America"


def test_reports_current_missing_and_duplicate_normalized_root(tmp_path):
    roots = (bom_row(1, "00001"), bom_row(1, "00002"))
    previous = make_workbook(tmp_path, "synthetic", "A00", roots)
    tsv = make_tsv(tmp_path, (bom_row(1, "00001"), bom_row(1, " --00001")))
    validation = validate_revision_inputs(tsv, [previous])
    assert not validation.is_valid
    assert [(issue.code, issue.workbook, issue.assembly, issue.row) for issue in validation.issues] == [
        ("duplicate_current_root", previous.name, "00001", 2), ("missing_current_root", previous.name, "00002", None),
    ]


@pytest.mark.parametrize("same_root", [False, True])
def test_ambiguous_occurrence_never_picks_candidate_by_order(tmp_path, same_root):
    first, child = simple_rows()
    rows = (first, child, child) if same_root else (first, child, bom_row(1, "00002"), child)
    tsv = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "ambiguous", "A00", rows, retained=(child,))
    validation = validate_revision_inputs(tsv, [previous])
    assert validation.batch is None
    [issue] = validation.issues
    assert (issue.code, issue.workbook, issue.sheet, issue.row, issue.item) == (
        "ambiguous_occurrence", previous.name, "BOMs_Split", 2, "00007",
    )
    assert "řádky 3 a " in issue.reason
    assert issue.assembly == ("00001" if same_root else None)


def test_exact_split_values_are_not_reduced_to_current_excel_precision_for_matching(tmp_path):
    root = bom_row(1, "00001")
    exact = bom_row(2, "00007", extended="1.12345678901234567")
    other = bom_row(2, "00007", extended="1.12345678901234568")
    tsv = make_tsv(tmp_path, (root, exact, other))
    previous = make_workbook(tmp_path, "exact", "A00", (root, exact, other), retained=(exact,), exact_split=True)
    result = validate_revision_inputs(tsv, [previous])
    assert result.is_valid, result.issues
    [occurrence] = result.batch.workbooks[0].occurrences
    assert occurrence.bom_row == 3 and occurrence.extended_quantity == Decimal("1.12345678901234567")


def test_distinct_historical_revisions_block_even_with_unambiguous_occurrences(tmp_path):
    root, child = simple_rows()
    rows = (root, child, bom_row(2, "00007", seq="0040", revision="D"))
    tsv = make_tsv(tmp_path, (root, child))
    previous = make_workbook(tmp_path, "ambiguous-revision", "C00", rows)
    [issue] = validate_revision_inputs(tsv, [previous]).issues
    assert (issue.code, issue.assembly, issue.item, issue.sheet, issue.row) == (
        "ambiguous_revision", "00001", "00007", "BOMs", 4,
    )


def test_normalized_name_collision_existing_report_and_future_sheet_collision(tmp_path):
    rows = simple_rows()
    tsv = make_tsv(tmp_path, rows)
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    first = make_workbook(tmp_path, "Collision", "A00", rows)
    second = make_workbook(second_dir, "collision", "A00", rows)
    history = make_workbook(tmp_path, "History", "A00", rows, history=("revision_a01",))
    result = validate_revision_inputs(tsv, [first, second, history], existing_output_names=["REVISION_REPORT.xlsx"])
    assert result.batch is None
    assert [(issue.code, issue.workbook) for issue in result.issues] == [
        ("sheet_collision", history.name), ("output_collision", None), ("output_collision", second.name),
    ]


def test_corrupt_workbook_and_bad_oracle_are_rejected_without_partial_data(tmp_path):
    rows = simple_rows()
    tsv = make_tsv(tmp_path, rows)
    valid = make_workbook(tmp_path, "valid", "A00", rows)
    invalid = tmp_path / "BOM_Sourcing_Split_corrupt_rev.A00.xlsx"
    invalid.write_bytes(b"not a ZIP")
    result = validate_revision_inputs(tsv, [valid, invalid])
    assert result.batch is None and result.issues[0].code == "invalid_xlsx"
    tsv.write_bytes(b"short\theader\n")
    result = validate_revision_inputs(tsv, [valid, invalid])
    assert result.batch is None
    assert [issue.code for issue in result.issues] == ["invalid_tsv", "invalid_xlsx"]
    assert result.issues[0].source == tsv.name and result.issues[0].row == 1


@pytest.mark.parametrize("limits", [RevisionInputLimits(tsv_bytes=10), RevisionInputLimits(xlsx_bytes=10),
                                     RevisionInputLimits(unpacked_bytes=1024), RevisionInputLimits(sheet_cells=30)])
def test_size_and_archive_limits_return_structured_issues(tmp_path, limits):
    tsv = make_tsv(tmp_path, simple_rows())
    xlsx = make_workbook(tmp_path, "limits", "A00", simple_rows())
    result = validate_revision_inputs(tsv, [xlsx], limits=limits)
    assert result.batch is None
    assert {issue.code for issue in result.issues} <= {"xlsx_limit", "tsv_limit"}


def test_archive_rejects_unsafe_member_without_extracting(tmp_path):
    tsv = make_tsv(tmp_path, simple_rows())
    xlsx = make_workbook(tmp_path, "unsafe", "A00", simple_rows())
    with ZipFile(xlsx, "a") as archive:
        archive.writestr("../synthetic.txt", "Synthetic test")
    result = validate_revision_inputs(tsv, [xlsx])
    assert result.batch is None and result.issues[0].code == "unsafe_archive"
    assert not (tmp_path.parent / "synthetic.txt").exists()


def test_rejects_formula_in_data_and_missing_required_revision_column(tmp_path):
    rows = simple_rows()
    tsv = make_tsv(tmp_path, rows)
    formula_child = (*rows[1][:3], "=1+1", *rows[1][4:])
    formula_file = make_workbook(tmp_path, "formula", "A00", (rows[0], formula_child))
    after_edit = formula_file.read_bytes()
    without_revision = (*HEADERS[:3], "Unknown Revision", *HEADERS[4:])
    no_column = make_workbook(tmp_path, "missing-column", "A00", rows, raw_headers=without_revision)
    result = validate_revision_inputs(tsv, [formula_file, no_column])
    assert result.batch is None
    assert [(issue.code, issue.sheet, issue.row) for issue in result.issues] == [
        ("formula_in_data", "BOMs", 3), ("formula_in_data", "BOMs_Split", 3),
        ("invalid_column", "BOMs", 1), ("invalid_column", "BOMs_Split", 1),
    ]
    assert formula_file.read_bytes() == after_edit

@pytest.mark.parametrize(("revision", "suffix", "expected"), [
    ("A00", "", "A01"), ("A00", " (1)", "A01"), ("A00", " (2)", "A01"), ("C01", " (15)", "C02"),
])
def test_browser_download_suffix_does_not_change_revision_or_output_name(tmp_path, revision, suffix, expected):
    rows = simple_rows()
    oracle = make_tsv(tmp_path, rows)
    original = make_workbook(tmp_path, "Name", revision, rows)
    downloaded = original.rename(original.with_name(f"{original.stem}{suffix}.xlsx"))
    validation = validate_revision_inputs(oracle, [downloaded])
    assert validation.is_valid, validation.issues
    [book] = validation.batch.workbooks
    assert (book.revision, book.next_revision, book.output_name) == (
        revision, expected, f"BOM_Sourcing_Split_Name_rev.{expected}.xlsx",
    )


@pytest.mark.parametrize("suffix", [" (0)", " (01)", " (file)", " (1) (2)", " (1)..", " [2]"])
def test_unrecognized_download_suffix_stays_invalid(tmp_path, suffix):
    rows = simple_rows()
    oracle = make_tsv(tmp_path, rows)
    original = make_workbook(tmp_path, "Name", "A00", rows)
    downloaded = original.rename(original.with_name(f"{original.stem}{suffix}.xlsx"))
    assert [issue.code for issue in validate_revision_inputs(oracle, [downloaded]).issues] == ["invalid_filename"]


def test_download_copy_and_original_have_same_canonical_output_and_collide(tmp_path):
    rows = simple_rows()
    oracle = make_tsv(tmp_path, rows)
    original = make_workbook(tmp_path, "Name", "A00", rows)
    duplicate = original.with_name(f"{original.stem} (2).xlsx")
    duplicate.write_bytes(original.read_bytes())
    validation = validate_revision_inputs(oracle, [original, duplicate])
    assert validation.batch is None
    assert [(issue.code, issue.workbook) for issue in validation.issues] == [("output_collision", duplicate.name)]

@pytest.mark.parametrize("heading", ["Blank_48", "Unnamed_48"])
def test_accepts_legacy_placeholder_only_for_original_empty_av(tmp_path, heading):
    headers = (*HEADERS[:19], *(f"Column {index}" for index in range(19, 47)), "")
    rows = tuple((*row, *("" for _ in range(27))) for row in simple_rows())
    oracle = make_tsv(tmp_path, rows, headers=headers)
    split = (*_split_headers(headers)[:47], heading)
    previous = make_workbook(tmp_path, "legacy", "A00", rows, raw_headers=headers, split_headers=split)
    before = previous.read_bytes()
    validation = validate_revision_inputs(oracle, [previous])
    assert validation.is_valid, validation.issues
    assert previous.read_bytes() == before


@pytest.mark.parametrize(("original", "position", "expected"), [("Owner", 47, "Owner"), ("", 46, "Column 46")])
def test_placeholder_does_not_hide_a_named_or_misplaced_column(tmp_path, original, position, expected):
    headers = (*HEADERS[:19], *(f"Column {index}" for index in range(19, 47)), original)
    rows = tuple((*row, *("" for _ in range(27))) for row in simple_rows())
    oracle = make_tsv(tmp_path, rows, headers=headers)
    split = list(_split_headers(headers))
    split[position] = "Unnamed_48"
    previous = make_workbook(tmp_path, "incompatible", "A00", rows, raw_headers=headers, split_headers=tuple(split))
    [issue] = validate_revision_inputs(oracle, [previous]).issues
    assert (issue.sheet, issue.cell, issue.found, issue.expected) == (
        "BOMs_Split", "AV1" if position == 47 else "AU1", "Unnamed_48", expected,
    )


@pytest.mark.parametrize(("filename", "expected"), [
    ("BOM_Sourcing_Split_DEMO_FULL_BOM_SPLIT_rev.A00.xlsx",
     "BOM_Sourcing_Split_DEMO_FULL_BOM_SPLIT_rev.A01.xlsx"),
    ("BOM_Sourcing_Split_DEMO_BOM_SPLIT_00001_rev.C09 (15).xlsx",
     "BOM_Sourcing_Split_DEMO_BOM_SPLIT_00001_rev.C10.xlsx"),
    ("bom_sourcing_split_sestava_REV.a08.XLSX", "bom_sourcing_split_sestava_REV.a09.XLSX"),
    ("BOM_Sourcing_Split_Část 07_rev.A00.xlsx", "BOM_Sourcing_Split_Část 07_rev.A01.xlsx"),
])
def test_legacy_revision_names_remain_accepted_without_project_metadata(tmp_path, filename, expected):
    rows = (bom_row(1, "00001"),)
    oracle = make_tsv(tmp_path, rows)
    previous = make_workbook(tmp_path, "legacy", "A00", rows).rename(tmp_path / filename)
    result = validate_revision_inputs(oracle, [previous])
    assert result.batch is not None, result.issues
    workbook, = result.batch.workbooks
    assert workbook.project is None and workbook.output_name == expected
