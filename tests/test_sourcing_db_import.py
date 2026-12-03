import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.core.database import DatabaseSchemaError, ItemData, ItemDatabase
from app.core.sourcing_db_import import import_sourcing_to_database

PROJECT = Path(__file__).resolve().parents[1]
SHEET = "Sourcing test"
HEADERS = ("Item", "Description", "Type", "Sourcing", "Material type", "Special alert")


def write_workbook(path: Path, *rows: tuple[str | None, ...]) -> Path:
    book = Workbook()
    try:
        sheet = book.create_sheet(SHEET)
        sheet.append(HEADERS)
        for row in rows:
            sheet.append(row)
        book.save(path)
    finally:
        book.close()
    return path


def test_import_preserves_original_item_and_is_idempotent(tmp_path: Path) -> None:
    xlsx = write_workbook(
        tmp_path / "synthetic.xlsx",
        (" - 0007", "Popis", "Part", "Noble parts", "Metal", "Upozornění"),
        (),
        ("7", None, None, "Buy America", "Plastic", None),
    )
    before = xlsx.read_bytes()
    database = ItemDatabase(tmp_path / "sourcing.sqlite3")

    first = import_sourcing_to_database(xlsx, database, actor="tester", sheet_name=SHEET)
    assert (first.loaded, first.inserted, first.updated, first.unchanged, first.conflict_count, first.invalid_count) == (
        2, 2, 0, 0, 0, 0,
    )
    record = database.get("0007")
    assert record is not None
    assert record.data == ItemData(" - 0007", "Popis", "Part", "Noble parts", "Metal", "Upozornění")
    other = database.get("7")
    assert other is not None
    assert other.data == ItemData("7", sourcing="Buy America", material_type="Plastic")
    history = database.history("0007")
    assert len(history) == 1
    assert (history[0].actor, history[0].source) == ("tester", f"{xlsx.resolve()} [{SHEET}]")

    repeated = import_sourcing_to_database(xlsx, database, actor="other", sheet_name=SHEET)
    assert (repeated.inserted, repeated.updated, repeated.unchanged) == (0, 0, 2)
    assert database.get("0007") == record and database.history("0007") == history
    assert xlsx.read_bytes() == before


def test_validates_all_rows_before_creating_database(tmp_path: Path) -> None:
    xlsx = write_workbook(
        tmp_path / "invalid.xlsx",
        ("0007", None, None, "Buy America", "Metal"),
        (),
        (" -0007", None, None, "Unknown", " "),
        ("NEW", None, None, None, "Plastic"),
        (None, "Řádek bez položky"),
        ("FORMULA", "=VLOOKUP(A7,H7:I7,2,FALSE)", None, "Buy America", "Metal"),
    )
    database = ItemDatabase(tmp_path / "sourcing.sqlite3")
    result = import_sourcing_to_database(xlsx, database, actor="tester", sheet_name=SHEET, update_existing=True)

    assert result.loaded == result.invalid_count == 5
    assert (result.inserted, result.updated) == (0, 0)
    assert not database.path.exists()
    errors = {row.row_number: " ".join(row.problems) for row in result.invalid_rows}
    assert tuple(errors) == (2, 4, 5, 6, 7)
    assert "na řádcích 2, 4" in errors[2] and "na řádcích 2, 4" in errors[4]
    assert "nepovolený Sourcing" in errors[4] and "chybí Material type" in errors[4]
    assert "chybí Sourcing" in errors[5]
    assert "bez použitelného Item" in errors[6]
    assert "B7: Vzorec nemá uložený" in errors[7]


def test_conflict_blocks_whole_batch_until_explicit_update(tmp_path: Path) -> None:
    database = ItemDatabase(tmp_path / "sourcing.sqlite3")
    database.initialize()
    original = database.insert(ItemData("0007", description="Ruční hodnota", sourcing="Buy America", material_type="Metal"))
    xlsx = write_workbook(
        tmp_path / "update.xlsx",
        ("NEW", None, None, "Assemble America", "Plastic"),
        ("0007", "Hodnota z XLSX", None, "Noble parts", "Metal"),
    )

    result = import_sourcing_to_database(xlsx, database, actor="tester", sheet_name=SHEET)
    assert (result.loaded, result.inserted, result.updated, result.conflict_count) == (2, 0, 0, 1)
    entry, = result.conflicts
    assert entry.row_number == 3 and entry.conflict.item_key == "0007"
    assert entry.conflict.existing == original.data
    assert entry.conflict.incoming.description == "Hodnota z XLSX"
    assert database.get("NEW") is None
    assert database.get("0007") == original and len(database.history("0007")) == 1

    updated = import_sourcing_to_database(xlsx, database, actor="tester", sheet_name=SHEET, update_existing=True)
    assert (updated.inserted, updated.updated, updated.conflict_count) == (1, 1, 0)
    assert database.get("NEW") is not None
    _, audit = database.history("0007")
    assert audit.before == original.data and audit.after == entry.conflict.incoming
    assert (audit.operation, audit.actor, audit.source) == ("update", "tester", f"{xlsx.resolve()} [{SHEET}]")


def test_database_failure_rolls_back_earlier_change_and_its_audit(tmp_path: Path) -> None:
    database = ItemDatabase(tmp_path / "sourcing.sqlite3")
    database.initialize()
    original = database.insert(ItemData("0007", sourcing="Buy America", material_type="Metal"))
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_second_item BEFORE INSERT ON item_audit
            WHEN NEW.item_key = 'FAIL'
            BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END
        """)
    xlsx = write_workbook(
        tmp_path / "rollback.xlsx",
        ("0007", None, None, "Assemble America", "Metal"),
        ("FAIL", None, None, "Buy America", "Plastic"),
    )
    with pytest.raises(ValueError, match=r"Řádek Excelu 3, Item 'FAIL'.*synthetic write failure"):
        import_sourcing_to_database(xlsx, database, actor="tester", sheet_name=SHEET, update_existing=True)
    assert database.get("FAIL") is None
    assert database.get("0007") == original and len(database.history("0007")) == 1


def test_import_does_not_run_migration_on_existing_v1_database(tmp_path: Path) -> None:
    database = ItemDatabase(tmp_path / "legacy.sqlite3")
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("PRAGMA application_id = 0x424F4D53")
        db.execute("PRAGMA user_version = 1")
    before = database.path.read_bytes()
    xlsx = write_workbook(tmp_path / "valid.xlsx", ("0007", None, None, "Buy America", "Metal"))
    with pytest.raises(DatabaseSchemaError, match="samostatnou migraci"):
        import_sourcing_to_database(xlsx, database, actor="tester", sheet_name=SHEET)
    assert database.path.read_bytes() == before


def test_cli_requires_explicit_update_and_reports_excel_row(tmp_path: Path) -> None:
    xlsx = write_workbook(tmp_path / "source with spaces.xlsx", ("0007", None, None, "Noble part", "Metal"))
    database = ItemDatabase(tmp_path / "destination with spaces.sqlite3")
    database.initialize()
    database.insert(ItemData("0007", sourcing="Buy America", material_type="Metal"))
    command = [
        sys.executable, "-X", "utf8", "-m", "scripts.import_sourcing_db", str(xlsx), str(database.path),
        "--author", "CLI tester", "--sheet", SHEET,
    ]
    rejected = subprocess.run(command, cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=15)
    assert rejected.returncode == 1 and "Konflikty: 1" in rejected.stdout
    assert "Řádek Excelu 2, Item '0007'" in rejected.stderr and "Traceback" not in rejected.stderr
    accepted = subprocess.run(
        [*command, "--update-existing"], cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=15,
    )
    assert accepted.returncode == 0 and "Aktualizováno: 1" in accepted.stdout
    assert database.history("0007")[-1].actor == "CLI tester"
