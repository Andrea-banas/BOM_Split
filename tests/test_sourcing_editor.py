import csv
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app.core import database as storage
from app.core.bom_export import BomExportSourcingError, export_bom_workbooks
from app.core.database import ItemData, ItemDatabase, ItemVersionConflict
from app.core.sourcing_editor import DuplicateSourcingItemError, SourcingEditor, SourcingEditValidationError
from scripts.export_bom_with_cost import main as export_main


@pytest.fixture
def database(tmp_path: Path) -> ItemDatabase:
    db = ItemDatabase(tmp_path / "synthetic.sqlite3")
    db.initialize()
    return db


def test_add_exact_and_partial_search_preserve_identity_and_audit(database: ItemDatabase) -> None:
    editor = SourcingEditor(database)
    original = ItemData(" - 0007-A", "Příruba 100%", "Oracle Part", "Noble parts", "Metal", "Alert")
    added = editor.add(original, actor="Alice", source="manual")
    distinct = editor.add(ItemData("0007-B", "Příruba", sourcing="Buy America", material_type="Metal"),
                          actor="Alice", source="manual")
    assert editor.get("  --0007-A") == added
    assert editor.get("7-A") is None
    assert editor.get("0007-a") is None
    assert (added.item_key, added.data.item) == ("0007-A", " - 0007-A")
    assert editor.search("--0007") == (added, distinct)
    assert editor.search("PŘÍRUBA", limit=1, offset=1) == (distinct,)
    assert editor.search("%") == (added,)
    assert editor.search("' OR 1=1 --") == ()
    assert editor.search("   ") == ()
    audit, = editor.history(" -0007-A")
    assert (audit.operation, audit.actor, audit.source, audit.before, audit.after) == (
        "insert", "Alice", "manual", None, original,
    )


def test_add_rejects_normalized_duplicates(database: ItemDatabase) -> None:
    editor = SourcingEditor(database)
    original = editor.add(ItemData("0007", sourcing="Buy America", material_type="Metal"),
                          actor="Alice", source="manual")
    with pytest.raises(DuplicateSourcingItemError) as caught:
        editor.add(ItemData(" --0007", sourcing="Noble part", material_type="Other"), actor="Bob", source="manual")
    assert caught.value.item_key == "0007"
    assert editor.get("0007") == original
    assert len(editor.history("0007")) == 1


def test_edit_changes_only_sourcing_fields_and_skips_identical_save(database: ItemDatabase) -> None:
    editor = SourcingEditor(database)
    original = editor.add(ItemData(" --0007", "Popis", "Part", "Buy America", "Metal", "Alert"),
                          actor="Alice", source="manual")
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_other_fields BEFORE UPDATE OF item, description, type, special_alert ON items
            BEGIN SELECT RAISE(ABORT, 'unexpected update'); END
        """)
    updated = editor.update_sourcing(
        "0007", sourcing="Noble part", material_type="Plastic", expected_updated_at=original.updated_at,
        actor="Bob", source="manual edit",
    )
    assert updated.data == ItemData(" --0007", "Popis", "Part", "Noble part", "Plastic", "Alert")
    assert updated.created_at == original.created_at and updated.updated_at > original.updated_at
    assert editor.update_sourcing(
        "-0007", sourcing="Noble part", material_type="Plastic", expected_updated_at=updated.updated_at,
        actor="Bob", source="manual edit",
    ) == updated
    _, audit = editor.history("0007")
    assert (audit.actor, audit.source, audit.changed_at) == ("Bob", "manual edit", updated.updated_at)
    assert (audit.before, audit.after) == (original.data, updated.data)


def test_manual_validation_requires_sourcing_material_actor_source_and_version(database: ItemDatabase) -> None:
    editor = SourcingEditor(database)
    with pytest.raises(SourcingEditValidationError) as caught:
        editor.add(ItemData("0007", sourcing="Unsupported", material_type=" "), actor="", source="\t")
    assert len(caught.value.problems) == 4
    assert "nepovolený Sourcing" in str(caught.value)
    assert editor.get("0007") is None
    with pytest.raises(SourcingEditValidationError, match="chybí Sourcing"):
        editor.add(ItemData("0007", material_type="Metal"), actor="Alice", source="manual")

    original = database.insert(ItemData("0007"))
    with pytest.raises(SourcingEditValidationError, match="Material type"):
        editor.update_sourcing(
            "0007", sourcing="Buy America", material_type="", expected_updated_at=original.updated_at,
            actor="Alice", source="manual",
        )
    with pytest.raises(SourcingEditValidationError, match="updated_at"):
        editor.update_sourcing(
            "0007", sourcing="Buy America", material_type="Metal", expected_updated_at="",
            actor="Alice", source="manual",
        )
    assert editor.get("0007") == original


def test_stale_editor_cannot_overwrite_newer_change_even_with_same_clock_tick(
    database: ItemDatabase, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(storage, "_now", lambda: "2026-01-01T10:00:00.000000+00:00")
    first = SourcingEditor(database)
    second = SourcingEditor(ItemDatabase(database.path))
    added = first.add(ItemData("0007", sourcing="Buy America", material_type="Metal"), actor="Alice", source="manual")
    stale = second.get("0007")
    assert stale == added
    winner = first.update_sourcing(
        "0007", sourcing="Noble part", material_type="Metal", expected_updated_at=added.updated_at,
        actor="Alice", source="manual",
    )
    with pytest.raises(ItemVersionConflict) as caught:
        second.update_sourcing(
            "0007", sourcing="Noble parts", material_type="Other", expected_updated_at=stale.updated_at,
            actor="Bob", source="manual",
        )
    assert caught.value.item_key == "0007"
    assert caught.value.expected_updated_at == added.updated_at
    assert caught.value.current == winner == second.get("0007")
    assert winner.updated_at > added.updated_at and len(second.history("0007")) == 2


def test_audit_failure_rolls_back_editor_write(database: ItemDatabase) -> None:
    editor = SourcingEditor(database)
    original = editor.add(ItemData("0007", sourcing="Buy America", material_type="Metal"), actor="Alice", source="manual")
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_editor_audit BEFORE INSERT ON item_audit
            BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="synthetic audit failure"):
        editor.update_sourcing(
            "0007", sourcing="Noble part", material_type="Metal", expected_updated_at=original.updated_at,
            actor="Alice", source="manual",
        )
    assert editor.get("0007") == original and len(editor.history("0007")) == 1


def test_complete_missing_item_from_diagnostic_then_export_cost(database: ItemDatabase, tmp_path: Path) -> None:
    editor = SourcingEditor(database)
    editor.add(ItemData("ROOT", sourcing="Buy America", material_type="Metal"), actor="Alice", source="manual")
    tsv = tmp_path / "synthetic.tsv"
    output = tmp_path / "output"
    with tsv.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow((*[f"Column {col}" for col in range(1, 19)], "Unit Cost"))
        for level, item, description, item_type, cost in (
            ("1", "ROOT", "Kořen", "Assembly", "2.50"),
            ("2", " -0007", "Popis z Oracle", "Oracle type", "0"),
        ):
            writer.writerow((level, item, description, "", item_type, *("",) * 9, "1", "", "", "3", cost))
    with pytest.raises(BomExportSourcingError) as caught:
        export_bom_workbooks(tsv, "ROOT", database.read_sourcing_records(), output, summarize_sourcing_errors=True)
    assert not output.exists()
    diagnostic, = caught.value.diagnostics
    stored = editor.add_from_diagnostic(
        diagnostic, sourcing="Noble parts", material_type="Metal", actor="Bob", source="diagnostic",
    )
    assert stored.item_key == "0007"
    assert stored.data == ItemData(" -0007", "Popis z Oracle", "Oracle type", "Noble parts", "Metal")
    assert editor.history("0007")[0].source == "diagnostic"

    assert export_main([str(tsv), "--sqlite", str(database.path), "--groups=ROOT", "--output", str(output)]) == 0
    result, = output.iterdir()
    book = load_workbook(result, read_only=True)
    try:
        assert len(book.sheetnames) == 8
        sheet = book["Sourcing"]
        assert (sheet["A3"].value, sheet["A3"].data_type, sheet["G3"].value) == ("0007", "s", 0)
        assert sheet["H3"].value == '=IF(G3="","",G3*D3)'
    finally:
        book.close()
