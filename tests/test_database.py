import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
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
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        names = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name").fetchall()
        assert names == [("item_audit",), ("items",)]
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


def test_insert_round_trips_raw_item_and_exact_decimal(database: ItemDatabase) -> None:
    database.initialize()
    cost = Decimal("123456789012345678901234567890.0000000001234500")
    data = ItemData(
        " \t-  --0007", "Syntetický popis", "Part", "Noble parts", "Metal",
        "  Text upozornění  ", cost, "USD", "EA",
    )
    stored = database.insert(data, actor="tester", source="synthetic.tsv")
    assert stored.item_key == "0007"
    assert stored.data == data
    assert database.get("--0007") == stored
    assert database.get("7") is None
    assert stored.data.unit_cost.as_tuple() == cost.as_tuple()
    assert stored.created_at == stored.updated_at
    assert datetime.fromisoformat(stored.created_at).utcoffset() == timedelta(0)
    with closing(sqlite3.connect(database.path)) as db:
        assert db.execute("SELECT unit_cost, typeof(unit_cost) FROM items").fetchone() == (str(cost), "text")
    audit, = database.history("0007")
    assert audit.operation == "insert"
    assert audit.before is None
    assert audit.after == data
    assert audit.after.unit_cost.as_tuple() == cost.as_tuple()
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
    first = database.insert(ItemData("0007", sourcing="Noble part", unit_cost=Decimal("3.500")))
    replacement = replace(first.data, sourcing="Noble parts", unit_cost=Decimal("0.00"), special_alert="  ")
    updated = database.update(replacement, actor="operator", source="manual")
    assert updated.created_at == first.created_at
    assert updated.updated_at >= first.updated_at
    assert updated.data.special_alert is None
    assert updated.data.unit_cost == 0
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
    before = database.insert(ItemData("0007", unit_cost=Decimal("1.234")))
    previous_audit = database.history("0007")
    with closing(sqlite3.connect(database.path)) as db, db:
        db.execute("""
            CREATE TRIGGER reject_audit BEFORE INSERT ON item_audit
            BEGIN SELECT RAISE(ABORT, 'synthetic audit failure'); END
        """)
    data = ItemData("NEW" if operation == "insert" else "0007", unit_cost=Decimal("2.567"))
    write = database.insert if operation == "insert" else database.update

    with pytest.raises(sqlite3.IntegrityError, match="synthetic audit failure"):
        write(data)

    assert database.get("NEW") is None
    assert database.get("0007") == before
    assert database.history("0007") == previous_audit


def test_missing_values_are_distinct_from_zero_and_invalid_values_are_rejected(database: ItemDatabase) -> None:
    database.initialize()
    empty = database.insert(ItemData("001", description="", material_type="\t", sourcing=" "))
    zero = database.insert(ItemData("002", unit_cost=Decimal("0")))
    assert empty.data == ItemData("001")
    assert zero.data.unit_cost == 0
    with pytest.raises(ValueError, match="Item"):
        database.insert(ItemData(" - \t"))
    with pytest.raises(ValueError, match="Decimal"):
        database.insert(ItemData("003", unit_cost=Decimal("NaN")))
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
        db.execute("PRAGMA user_version = 2")
    with pytest.raises(DatabaseSchemaError):
        foreign.initialize()
    with pytest.raises(DatabaseSchemaError):
        foreign.get("0007")
