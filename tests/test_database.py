import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core.database import DatabaseSchemaError, ItemData, ItemDatabase


@pytest.fixture
def database(tmp_path: Path) -> ItemDatabase:
    directory = tmp_path / "persistent data #1"
    directory.mkdir()
    return ItemDatabase(directory / "catalog.sqlite3")


def test_initialize_creates_versioned_schema(database: ItemDatabase) -> None:
    assert not database.path.exists()
    database.initialize()

    with closing(sqlite3.connect(database.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        names = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name").fetchall()
        assert names == [("item_audit",), ("items",)]
        assert [row[1] for row in db.execute("PRAGMA table_info(items)")] == [
            "item_key", "item", "description", "type", "sourcing", "material_type", "special_alert",
            "created_at", "updated_at", "is_deleted", "deleted_at", "deleted_by",
        ]
    assert database.get("MISSING") is None


def test_initialization_is_idempotent_and_preserves_audit(database: ItemDatabase) -> None:
    database.initialize()
    stored = database.insert(ItemData("0007", sourcing="Noble parts"))
    audit = database.history("0007")
    reopened = ItemDatabase(database.path)
    reopened.initialize()
    reopened.initialize()
    assert reopened.get("0007") == stored
    assert reopened.history("0007") == audit


def test_insert_round_trips_raw_item_and_sourcing_fields(database: ItemDatabase) -> None:
    database.initialize()
    data = ItemData(
        " \t-  --0007", "Syntetický popis", "Part", "Noble parts", "Metal",
        "  Text upozornění  ",
    )
    stored = database.insert(data, actor="tester", source="synthetic.tsv")
    assert stored.item_key == "0007"
    assert stored.data == data
    assert database.get("--0007") == stored
    assert database.get("7") is None
    assert stored.created_at == stored.updated_at
    assert datetime.fromisoformat(stored.created_at).utcoffset() == timedelta(0)
    audit, = database.history("0007")
    assert audit.operation == "insert"
    assert audit.before is None
    assert audit.after == data
    assert (audit.actor, audit.source) == ("tester", "synthetic.tsv")


def test_normalized_item_is_unique_and_sql_like_text_is_literal(database: ItemDatabase) -> None:
    database.initialize()
    database.insert(ItemData("0007"))
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        database.insert(ItemData(" - 0007"))
    assert len(database.history("0007")) == 1
    other = ItemData("X'); DROP TABLE items; --", description="Další 'popis'")
    assert database.get(database.insert(other).item_key).data == other
    assert database.get("0007") is not None


def test_update_audits_before_and_after_without_changing_creation_time(database: ItemDatabase) -> None:
    database.initialize()
    first = database.insert(ItemData("0007", sourcing="Noble part", material_type="Metal"))
    replacement = replace(first.data, sourcing="Noble parts", material_type=None, special_alert="  ")
    updated = database.update(replacement, actor="operator", source="manual")
    assert updated.created_at == first.created_at
    assert updated.updated_at >= first.updated_at
    assert updated.data.special_alert is None
    assert updated.data.material_type is None
    assert database.get("0007") == updated
    first_entry, last_entry = database.history(" -0007")
    assert first_entry.operation == "insert"
    assert last_entry.operation == "update"
    assert last_entry.before == first.data
    assert last_entry.after == updated.data
    assert (last_entry.changed_at, last_entry.actor, last_entry.source) == (updated.updated_at, "operator", "manual")
    assert database.update(updated.data) == updated
    assert database.history("0007") == (first_entry, last_entry)


@pytest.mark.parametrize("operation", ["insert", "update"])
def test_write_rolls_back_if_audit_insert_fails(database: ItemDatabase, operation: str) -> None:
    database.initialize()
    before = database.insert(ItemData("0007", sourcing="Buy America"))
    previous_audit = database.history("0007")
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_audit BEFORE INSERT ON item_audit
            BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END
        """)
    data = ItemData("NEW" if operation == "insert" else "0007", sourcing="Assemble America")
    write = database.insert if operation == "insert" else database.update

    with pytest.raises(sqlite3.IntegrityError, match="synthetic audit failure"):
        write(data)

    assert database.get("NEW") is None
    assert database.get("0007") == before
    assert database.history("0007") == previous_audit


def test_missing_values_are_allowed_and_invalid_sourcing_is_rejected(database: ItemDatabase) -> None:
    database.initialize()
    empty = database.insert(ItemData("001", description="", material_type="\t", sourcing=" "))
    assert empty.data == ItemData("001")
    with pytest.raises(ValueError, match="Item"):
        database.insert(ItemData(" - \t"))
    with pytest.raises(ValueError, match="Sourcing"):
        database.insert(ItemData("003", sourcing="Invalid"))
    assert database.get("003") is None


def test_initialize_rejects_foreign_or_newer_schema_without_modifying_it(database: ItemDatabase) -> None:
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
    before = database.path.read_bytes()
    with pytest.raises(DatabaseSchemaError):
        database.initialize()
    assert database.path.read_bytes() == before

    foreign = ItemDatabase(database.path.with_name("newer.sqlite3"))
    foreign.initialize()
    with closing(sqlite3.connect(foreign.path)) as db, db:
        db.execute("PRAGMA user_version = 4")
    with pytest.raises(DatabaseSchemaError):
        foreign.initialize()
    with pytest.raises(DatabaseSchemaError):
        foreign.get("0007")


@pytest.fixture
def legacy(database: ItemDatabase) -> ItemDatabase:
    created = "2026-01-01T10:00:00+00:00"
    updated = "2026-01-02T10:00:00+00:00"
    first = {
        "item": " - 0007", "description": "Syntetický popis", "type": "Part", "sourcing": "Noble part",
        "material_type": "Metal", "special_alert": "Syntetické upozornění",
        "unit_cost": "101.234567890123456", "cost_currency": "EUR", "cost_unit": "EA",
    }
    second = dict(first, sourcing="Noble parts", unit_cost="202.234567890123456")
    third = dict(second, unit_cost="303.234567890123456")
    with closing(sqlite3.connect(database.path)) as db, db:
        db.executescript("""
            CREATE TABLE items (
                item_key TEXT PRIMARY KEY NOT NULL CHECK (item_key <> ''),
                item TEXT NOT NULL, description TEXT, type TEXT, sourcing TEXT,
                material_type TEXT, special_alert TEXT,
                unit_cost TEXT CHECK (unit_cost IS NULL OR typeof(unit_cost) = 'text'),
                cost_currency TEXT, cost_unit TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE item_audit (
                id INTEGER PRIMARY KEY,
                item_key TEXT NOT NULL REFERENCES items (item_key),
                operation TEXT NOT NULL CHECK (operation IN ('insert', 'update')),
                changed_at TEXT NOT NULL, actor TEXT, source TEXT,
                before_json TEXT, after_json TEXT NOT NULL,
                CHECK ((operation = 'insert' AND before_json IS NULL) OR
                       (operation = 'update' AND before_json IS NOT NULL))
            );
            CREATE INDEX item_audit_item ON item_audit (item_key, id);
            PRAGMA application_id = 0x424F4D53;
            PRAGMA user_version = 1;
        """)
        db.execute(
            "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("0007", *third.values(), created, updated),
        )
        db.executemany("INSERT INTO item_audit VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (
            (2, "0007", "insert", created, "importer", "source.xlsx", None, json.dumps(first)),
            (5, "0007", "update", updated, "operator", "manual", json.dumps(first), json.dumps(second)),
            (9, "0007", "update", updated, "importer", "source.tsv", json.dumps(second), json.dumps(third)),
        ))
    return database


def test_v1_migration_removes_prices_preserving_items_and_audit_history(legacy: ItemDatabase) -> None:
    with pytest.raises(DatabaseSchemaError):
        legacy.get("0007")
    legacy.initialize()
    stored = legacy.get(" --0007")
    assert stored is not None
    assert stored.item_key == "0007"
    assert stored.data == ItemData(
        " - 0007", "Syntetický popis", "Part", "Noble parts", "Metal", "Syntetické upozornění",
    )
    assert stored.created_at == "2026-01-01T10:00:00+00:00"
    assert stored.updated_at == "2026-01-02T10:00:00+00:00"
    assert legacy.get("7") is None
    history = legacy.history("0007")
    assert [(entry.operation, entry.actor, entry.source) for entry in history] == [
        ("insert", "importer", "source.xlsx"), ("update", "operator", "manual"), ("update", "importer", "source.tsv"),
    ]
    assert history[0].before is None
    assert history[0].after == history[1].before == replace(stored.data, sourcing="Noble part")
    assert history[1].after == history[2].before == history[2].after == stored.data
    assert tuple(entry.changed_at for entry in history) == (stored.created_at, stored.updated_at, stored.updated_at)
    with closing(sqlite3.connect(legacy.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        price_fields = {"unit_cost", "cost_currency", "cost_unit"}
        assert not price_fields.intersection(row[1] for row in db.execute("PRAGMA table_info(items)"))
        raw_audit = db.execute("SELECT id, before_json, after_json FROM item_audit ORDER BY id").fetchall()
        assert [row[0] for row in raw_audit] == [2, 5, 9]
        for _, before, after in raw_audit:
            for snapshot in (before, after):
                if snapshot is not None:
                    assert not price_fields.intersection(json.loads(snapshot))
                    assert ".234567890123456" not in snapshot
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    legacy.initialize()
    assert legacy.get("0007") == stored and legacy.history("0007") == history
    assert legacy.update(replace(stored.data, material_type="Other")).data.material_type == "Other"
    assert len(legacy.history("0007")) == 4


def test_v1_migration_rolls_back_columns_and_audit_if_drop_fails(legacy: ItemDatabase) -> None:
    with closing(sqlite3.connect(legacy.path)) as db, db:
        db.execute("CREATE INDEX prevent_drop ON items(cost_unit)")
        before = db.execute("SELECT * FROM item_audit ORDER BY id").fetchall()
    with pytest.raises(sqlite3.OperationalError, match="prevent_drop"):
        legacy.initialize()
    with closing(sqlite3.connect(legacy.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT unit_cost, cost_currency, cost_unit FROM items").fetchone() == (
            "303.234567890123456", "EUR", "EA",
        )
        assert db.execute("SELECT * FROM item_audit ORDER BY id").fetchall() == before


def test_v1_identity_does_not_override_an_unknown_table_layout(legacy: ItemDatabase) -> None:
    with closing(sqlite3.connect(legacy.path)) as db, db:
        db.execute("ALTER TABLE items ADD COLUMN unexpected TEXT")
    before = legacy.path.read_bytes()
    with pytest.raises(DatabaseSchemaError, match="schématu BOM Split v1"):
        legacy.initialize()
    assert legacy.path.read_bytes() == before
