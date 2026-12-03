"""SQLite úložiště sourcingu, jednotkových cen a auditu změn."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterator, Mapping

from .item_normalization import normalize_item
from .sourcing_lookup import _ALLOWED_SOURCING

_SCHEMA_VERSION = 1
_APPLICATION_ID = 0x424F4D53
_ITEM_SCHEMA = """
CREATE TABLE items (
    item_key TEXT PRIMARY KEY NOT NULL CHECK (item_key <> ''),
    item TEXT NOT NULL,
    description TEXT,
    type TEXT,
    sourcing TEXT,
    material_type TEXT,
    special_alert TEXT,
    unit_cost TEXT CHECK (unit_cost IS NULL OR typeof(unit_cost) = 'text'),
    cost_currency TEXT,
    cost_unit TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""
_AUDIT_SCHEMA = """
CREATE TABLE item_audit (
    id INTEGER PRIMARY KEY,
    item_key TEXT NOT NULL REFERENCES items (item_key),
    operation TEXT NOT NULL CHECK (operation IN ('insert', 'update')),
    changed_at TEXT NOT NULL,
    actor TEXT,
    source TEXT,
    before_json TEXT,
    after_json TEXT NOT NULL,
    CHECK ((operation = 'insert' AND before_json IS NULL) OR
           (operation = 'update' AND before_json IS NOT NULL))
)
"""


class DatabaseSchemaError(ValueError):
    """Soubor nemá podporované schéma BOM Split."""


@dataclass(frozen=True)
class ItemData:
    item: str
    description: str | None = None
    type: str | None = None
    sourcing: str | None = None
    material_type: str | None = None
    special_alert: str | None = None
    unit_cost: Decimal | None = None
    cost_currency: str | None = None
    cost_unit: str | None = None


@dataclass(frozen=True)
class StoredItem:
    item_key: str
    data: ItemData
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class ItemAuditEntry:
    item_key: str
    operation: str
    changed_at: str
    actor: str | None
    source: str | None
    before: ItemData | None
    after: ItemData


_DATA_FIELDS = tuple(field.name for field in fields(ItemData))


def _item_key(item: str) -> str:
    key = normalize_item(item)
    if not key:
        raise ValueError("Item musí obsahovat identifikátor.")
    return key


def _optional_text(value: str | None) -> str | None:
    if value is not None and not isinstance(value, str):
        raise TypeError("Volitelné textové hodnoty musí být text nebo None.")
    return value if value and value.strip() else None


def _encode(data: ItemData) -> dict[str, str | None]:
    values = asdict(data)
    for field in _DATA_FIELDS:
        if field not in ("item", "unit_cost"):
            values[field] = _optional_text(values[field])
    sourcing = values["sourcing"]
    if sourcing is not None and sourcing not in _ALLOWED_SOURCING:
        raise ValueError(f"Nepovolená hodnota Sourcing: {sourcing!r}.")
    if data.unit_cost is not None:
        if not isinstance(data.unit_cost, Decimal) or not data.unit_cost.is_finite():
            raise ValueError("Unit Cost musí být konečný Decimal nebo None.")
        values["unit_cost"] = str(data.unit_cost)
    return values


def _decode(values: Mapping[str, str | None]) -> ItemData:
    fields = dict(values)
    value = fields.pop("unit_cost")
    return ItemData(**fields, unit_cost=Decimal(value) if value is not None else None)


def _as_stored(row: sqlite3.Row) -> StoredItem:
    return StoredItem(row["item_key"], _decode({field: row[field] for field in _DATA_FIELDS}),
                      row["created_at"], row["updated_at"])


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


class ItemDatabase:
    """Přistupuje k databázovému souboru na explicitně zadané cestě."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()

    @contextmanager
    def _connection(self, *, write: bool = False, initialize: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if initialize else "rw" if write else "ro"
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                # Zámek pokryje i čtení předchozí hodnoty pro audit.
                db.execute("BEGIN IMMEDIATE")
            if not initialize and self._schema_identity(db) != (_APPLICATION_ID, _SCHEMA_VERSION):
                raise DatabaseSchemaError("Databáze BOM Split není inicializovaná nebo má nepodporované schéma.")
            yield db

    @staticmethod
    def _schema_identity(db: sqlite3.Connection) -> tuple[int, int]:
        return db.execute("PRAGMA application_id").fetchone()[0], db.execute("PRAGMA user_version").fetchone()[0]

    def initialize(self) -> None:
        """Vytvoří schéma v1 nebo ponechá existující databázi v1 beze změny."""
        with self._connection(write=True, initialize=True) as db:
            identity = self._schema_identity(db)
            if identity == (_APPLICATION_ID, _SCHEMA_VERSION):
                return
            if identity != (0, 0) or db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
            ).fetchone():
                raise DatabaseSchemaError("Existující soubor nemá podporované schéma BOM Split.")
            db.execute(_ITEM_SCHEMA)
            db.execute(_AUDIT_SCHEMA)
            db.execute("CREATE INDEX item_audit_item ON item_audit (item_key, id)")
            # SQLite nepodporuje parametr u těchto PRAGMA. Obě hodnoty jsou pevné konstanty schématu.
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @staticmethod
    def _find(db: sqlite3.Connection, item_key: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM items WHERE item_key = ?", (item_key,)).fetchone()

    def get(self, item: str) -> StoredItem | None:
        with self._connection() as db:
            row = self._find(db, _item_key(item))
            return _as_stored(row) if row is not None else None

    def insert(self, data: ItemData, *, actor: str | None = None, source: str | None = None) -> StoredItem:
        """Vloží položku a auditní záznam v jedné transakci."""
        key, values = _item_key(data.item), _encode(data)
        with self._connection(write=True) as db:
            timestamp = _now()
            db.execute(
                """
                INSERT INTO items (
                    item_key, item, description, type, sourcing, material_type, special_alert,
                    unit_cost, cost_currency, cost_unit, created_at, updated_at
                ) VALUES (
                    :item_key, :item, :description, :type, :sourcing, :material_type, :special_alert,
                    :unit_cost, :cost_currency, :cost_unit, :timestamp, :timestamp
                )
                """,
                dict(values, item_key=key, timestamp=timestamp),
            )
            self._audit(db, key, timestamp, actor, source, None, values)
        return StoredItem(key, _decode(values), timestamp, timestamp)

    def update(self, data: ItemData, *, actor: str | None = None, source: str | None = None) -> StoredItem:
        """Nahradí údaje existující položky a zaznamená skutečnou změnu."""
        key, values = _item_key(data.item), _encode(data)
        with self._connection(write=True) as db:
            row = self._find(db, key)
            if row is None:
                raise KeyError(key)
            before = {field: row[field] for field in _DATA_FIELDS}
            if before == values:
                return _as_stored(row)
            timestamp = _now()
            db.execute(
                """
                UPDATE items SET item = :item, description = :description, type = :type,
                    sourcing = :sourcing, material_type = :material_type, special_alert = :special_alert,
                    unit_cost = :unit_cost, cost_currency = :cost_currency, cost_unit = :cost_unit,
                    updated_at = :timestamp
                WHERE item_key = :item_key
                """,
                dict(values, item_key=key, timestamp=timestamp),
            )
            self._audit(db, key, timestamp, actor, source, before, values)
        return StoredItem(key, _decode(values), row["created_at"], timestamp)

    @staticmethod
    def _audit(
        db: sqlite3.Connection, key: str, timestamp: str, actor: str | None, source: str | None,
        before: dict[str, str | None] | None, after: dict[str, str | None],
    ) -> None:
        db.execute(
            """
            INSERT INTO item_audit (item_key, operation, changed_at, actor, source, before_json, after_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key, "insert" if before is None else "update", timestamp, _optional_text(actor),
                _optional_text(source), None if before is None else json.dumps(before), json.dumps(after),
            ),
        )

    def history(self, item: str) -> tuple[ItemAuditEntry, ...]:
        with self._connection() as db:
            rows = db.execute("SELECT * FROM item_audit WHERE item_key = ? ORDER BY id", (_item_key(item),))
            return tuple(
                ItemAuditEntry(
                    row["item_key"], row["operation"], row["changed_at"], row["actor"], row["source"],
                    _decode(json.loads(row["before_json"])) if row["before_json"] is not None else None,
                    _decode(json.loads(row["after_json"])),
                )
                for row in rows
            )
