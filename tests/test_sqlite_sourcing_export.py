import csv
import sqlite3
import subprocess
import sys
from contextlib import closing
from copy import copy
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from app.core.database import ItemDatabase
from app.core.sourcing_db_import import import_sourcing_to_database

PROJECT = Path(__file__).resolve().parents[1]
SHEETS = (
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
    "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
)


@pytest.fixture
def inputs(tmp_path: Path) -> tuple[Path, Path, ItemDatabase]:
    tsv = tmp_path / "synthetic Oracle.tsv"
    xlsx = tmp_path / "synthetic sourcing.xlsx"
    database = ItemDatabase(tmp_path / "synthetic sourcing.sqlite3")
    headers = [f"Column {column}" for column in range(1, 49)]
    headers[17:19] = ["Extended Quantity", "Extended Quantity"]
    headers[29] = "Unit Cost"
    headers[47] = ""
    with tsv.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(headers)
        for level, item, extended, price, kind in (
            (1, " --0007", "3.25", "2.50", "Part"),
            (2, "ZERO", "2", "0", "Part"),
            (2, "NO-COST", "3", "", "Part"),
            (2, "NOBLE", "4", "1.25", "Part"),
            (2, "USA", "5", "2", "Part"),
            (2, "ASSEMBLY", "6", "3", "Part"),
            (3, "ASSEMBLY-CHILD", "7", "4", "Part"),
            (2, "DOC", "0.000", "", "S-Drawing-Doc"),
            (2, " -HSBT456401R0001", "3", "5", "Part"),
            (3, "HSBT-CHILD", "3", "6", "Part"),
            (1, "0008", "1", "1", "Part"),
        ):
            row = [""] * 48
            row[:5] = [str(level), item, "Oracle", "", kind]
            row[14], row[17], row[18], row[29] = "1.00", extended, "99", price
            writer.writerow(row)
    book = Workbook()
    try:
        sheet = book.active
        sheet.append(("Item", "Description", "Type", "Sourcing", "Material type", "Special alert"))
        for item, sourcing in (
            ("0007", "Buy America"), ("ZERO", "Assemble America"), ("NO-COST", "Buy America"),
            ("NOBLE", "Noble parts"), ("USA", "Buy Secheron USA"), ("ASSEMBLY", "Assemble Secheron"),
            ("ASSEMBLY-CHILD", "Buy America"), ("0008", "Buy America"),
        ):
            sheet.append((item, "Database", "Synthetic", sourcing, "Metal", "Alert"))
        book.save(xlsx)
    finally:
        book.close()
    result = import_sourcing_to_database(xlsx, database, actor="tester")
    assert result.inserted == 8
    return tsv, xlsx, database


def export(tsv: Path, source: Path, output: Path, *, sqlite: bool = True,
           groups: str = "0007") -> subprocess.CompletedProcess[str]:
    source_args = ["--sqlite", str(source)] if sqlite else [str(source)]
    return subprocess.run(
        [
            sys.executable, "-X", "utf8", "-m", "scripts.export_bom_with_cost", str(tsv),
            *source_args, f"--groups={groups}", "--output", str(output),
        ],
        cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=30,
    )


def test_xlsx_and_read_only_sqlite_exports_have_identical_contents_and_styles(
    inputs: tuple[Path, Path, ItemDatabase], tmp_path: Path,
) -> None:
    tsv, xlsx, database = inputs
    sources = (tsv, xlsx, database.path)
    before = tuple(path.read_bytes() for path in sources)
    audit = database.history("0007")
    run_xlsx = export(tsv, xlsx, tmp_path / "from Excel", sqlite=False)
    run_db = export(tsv, database.path, tmp_path / "from SQLite")
    assert run_xlsx.returncode == run_db.returncode == 0, (run_xlsx.stderr, run_db.stderr)
    name = "BOM_Sourcing_Split_0007_rev.A00.xlsx"
    assert [path.name for path in (tmp_path / "from SQLite").iterdir()] == [name]
    reference = load_workbook(tmp_path / "from Excel" / name)
    result = load_workbook(tmp_path / "from SQLite" / name)
    try:
        assert tuple(reference.sheetnames) == tuple(result.sheetnames) == SHEETS
        for name in SHEETS:
            left, right = reference[name], result[name]
            assert left.dimensions == right.dimensions
            assert left.freeze_panes == right.freeze_panes == "A2"
            assert left.auto_filter.ref == right.auto_filter.ref
            assert {key: obj.width for key, obj in left.column_dimensions.items()} == {
                key: obj.width for key, obj in right.column_dimensions.items()
            }
            for left_row, right_row in zip(left.iter_rows(), right.iter_rows(), strict=True):
                for a, b in zip(left_row, right_row, strict=True):
                    assert (a.value, a.data_type, a.number_format) == (b.value, b.data_type, b.number_format)
                    for attr in ("font", "alignment", "fill", "border"):
                        assert copy(getattr(a, attr)) == copy(getattr(b, attr))
        sourcing = result["Sourcing"]
        assert (sourcing["A2"].value, sourcing["A2"].data_type) == ("0007", "s")
        assert sourcing["G2"].value == 2.5
        assert sourcing["G3"].value == 0
        assert sourcing["H3"].value == '=IF(G3="","",G3*D3)'
        assert sourcing["G4"].value is None and sourcing["H4"].value is None
        assert result["BOMs"]["B2"].value == " --0007"
    finally:
        reference.close()
        result.close()
    assert tuple(path.read_bytes() for path in sources) == before
    assert database.history("0007") == audit


@pytest.mark.parametrize("case", ["missing", "invalid", "combined"])
def test_reports_all_used_sourcing_errors_and_leaves_batch_unpublished(
    inputs: tuple[Path, Path, ItemDatabase], tmp_path: Path, case: str,
) -> None:
    tsv, _, database = inputs
    # Syntetická napodobenina dat vložených mimo validující API.
    with closing(sqlite3.connect(database.path)) as db, db:
        if case in ("missing", "combined"):
            db.execute("DELETE FROM items WHERE item_key IN (?, ?)", ("NO-COST", "USA"))
        if case in ("invalid", "combined"):
            db.execute("UPDATE items SET sourcing = ? WHERE item_key = ?", ("Invalid", "ZERO"))
            db.execute("UPDATE items SET material_type = NULL WHERE item_key = ?", ("NOBLE",))
            db.execute("UPDATE items SET sourcing = NULL WHERE item_key = ?", ("0008",))
            db.execute("UPDATE items SET sourcing = ? WHERE item_key = ?", ("Invalid", "ASSEMBLY-CHILD"))
        if case == "invalid":
            db.execute("UPDATE items SET material_type = ? WHERE item_key = ?", (b"binary", "NO-COST"))
    before = database.path.read_bytes()
    output = tmp_path / "output"
    result = export(tsv, database.path, output, groups="0007\n0008")

    assert result.returncode == 1
    assert "Skupina 1" in result.stderr and "Traceback" not in result.stderr
    if case in ("missing", "combined"):
        assert "Item 'NO-COST' (řádky TSV 4)" in result.stderr
        assert "Item 'USA' (řádky TSV 6)" in result.stderr
    if case in ("invalid", "combined"):
        assert "Item 'ZERO': nepovolený Sourcing" in result.stderr
        assert "Item 'NOBLE': chybí Material type" in result.stderr
        assert "Skupina 2" in result.stderr and "Item '0008': chybí Sourcing" in result.stderr
        # Tato položka je před lookupem stále v BOM, i když ji později hierarchie skryje.
        assert "Item 'ASSEMBLY-CHILD': nepovolený Sourcing" in result.stderr
    if case == "invalid":
        assert "Item 'NO-COST': Material type musí být text" in result.stderr
    assert not output.exists()
    assert database.path.read_bytes() == before


def test_conflicting_oracle_price_blocks_sqlite_export(
    inputs: tuple[Path, Path, ItemDatabase], tmp_path: Path,
) -> None:
    tsv, _, database = inputs
    with tsv.open("a", encoding="utf-16", newline="") as stream:
        row = [""] * 48
        row[0], row[1], row[14], row[17], row[29] = "2", "0007", "1", "1", "9"
        csv.writer(stream, delimiter="\t").writerow(row)
    before = tsv.read_bytes()
    output = tmp_path / "output"
    result = export(tsv, database.path, output)
    assert result.returncode == 1
    assert "Item '0007' má konfliktní Unit Cost" in result.stderr
    assert not output.exists() and tsv.read_bytes() == before


def test_existing_final_output_is_protected(inputs: tuple[Path, Path, ItemDatabase], tmp_path: Path) -> None:
    tsv, _, database = inputs
    output = tmp_path / "output"
    output.mkdir()
    target = output / "BOM_Sourcing_Split_0007_rev.A00.xlsx"
    target.write_bytes(b"existing output")
    result = export(tsv, database.path, output)
    assert result.returncode == 1 and "Výstupní soubor již existuje" in result.stderr
    assert target.read_bytes() == b"existing output"
    assert list(output.iterdir()) == [target]


@pytest.mark.parametrize("case", ["missing", "corrupt", "v1", "v3"])
def test_refuses_unusable_database_without_creating_or_migrating_it(
    inputs: tuple[Path, Path, ItemDatabase], tmp_path: Path, case: str,
) -> None:
    tsv, _, database = inputs
    if case == "missing":
        path = tmp_path / "missing.sqlite3"
    elif case == "corrupt":
        path = tmp_path / "corrupt.sqlite3"
        path.write_bytes(b"invalid sqlite file")
    else:
        path = database.path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA user_version = 1" if case == "v1" else "PRAGMA user_version = 3")
    before = path.read_bytes() if path.exists() else None
    output = tmp_path / "output"

    result = export(tsv, path, output)
    assert result.returncode == 1 and path.name in result.stderr
    assert "Sourcingová SQLite" in result.stderr and "Traceback" not in result.stderr
    assert not output.exists()
    assert (path.read_bytes() if path.exists() else None) == before
