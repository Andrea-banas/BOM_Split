"""SQLite úložiště sourcingu a auditu změn."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Iterable, Iterator

from .item_normalization import normalize_item
from .sourcing_lookup import ALLOWED_SOURCING, SourcingRecord

_SCHEMA_VERSION = 2
_APPLICATION_ID = 0x424F4D53
_V1_PRICE_FIELDS = ("unit_cost", "cost_currency", "cost_unit")
_ITEM_SCHEMA = """
CREATE TABLE items (
    item_key TEXT PRIMARY KEY NOT NULL CHECK (item_key <> ''),
    item TEXT NOT NULL,
    description TEXT,
    type TEXT,
    sourcing TEXT,
    material_type TEXT,
    special_alert TEXT,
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


class ItemBatchWriteError(ValueError):
    """Zápis konkrétní položky selhal a dávka se vrací zpět."""

    def __init__(self, item_key: str, message: str) -> None:
        self.item_key = item_key
        super().__init__(message)


@dataclass(frozen=True)
class ItemData:
    item: str
    description: str | None = None
    type: str | None = None
    sourcing: str | None = None
    material_type: str | None = None
    special_alert: str | None = None


@dataclass(frozen=True)
class StoredItem:
    item_key: str
    data: ItemData
    created_at: str
    updated_at: str

    def to_sourcing_record(self) -> SourcingRecord:
        data = self.data
        return SourcingRecord(
            data.item, data.description or "", data.type or "", data.sourcing, data.material_type,
            data.special_alert or "",
        )


class ItemVersionConflict(ValueError):
    """Položka byla změněna po načtení upravované verze."""

    def __init__(self, expected_updated_at: str, current: StoredItem) -> None:
        self.item_key = current.item_key
        self.expected_updated_at = expected_updated_at
        self.current = current
        super().__init__(f"Item {self.item_key!r} má novější verzi. Načtěte jeho aktuální stav.")


@dataclass(frozen=True)
class ItemAuditEntry:
    item_key: str
    operation: str
    changed_at: str
    actor: str | None
    source: str | None
    before: ItemData | None
    after: ItemData


@dataclass(frozen=True)
class ItemConflict:
    item_key: str
    existing: ItemData
    incoming: ItemData


@dataclass(frozen=True)
class ItemBatchResult:
    inserted: int
    updated: int
    unchanged: int
    conflicts: tuple[ItemConflict, ...] = ()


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
        if field != "item":
            values[field] = _optional_text(values[field])
    sourcing = values["sourcing"]
    if sourcing is not None and sourcing not in ALLOWED_SOURCING:
        raise ValueError(f"Nepovolená hodnota Sourcing: {sourcing!r}.")
    return values


def _as_stored(row: sqlite3.Row) -> StoredItem:
    return StoredItem(row["item_key"], ItemData(**{field: row[field] for field in _DATA_FIELDS}),
                      row["created_at"], row["updated_at"])


def _validate_schema(db: sqlite3.Connection, version: int) -> None:
    price_fields = _V1_PRICE_FIELDS if version == 1 else ()
    items = db.execute("PRAGMA table_xinfo(items)").fetchall()
    audit = db.execute("PRAGMA table_xinfo(item_audit)").fetchall()
    tables = db.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
    )
    if (
        {row["name"] for row in tables} != {"items", "item_audit"}
        or tuple(row["name"] for row in items) != ("item_key", *_DATA_FIELDS, *price_fields, "created_at", "updated_at")
        or tuple(row["name"] for row in audit) != (
            "id", "item_key", "operation", "changed_at", "actor", "source", "before_json", "after_json"
        )
        or [row["name"] for row in items if row["pk"]] != ["item_key"]
        or [row["name"] for row in audit if row["pk"]] != ["id"]
        or [(row["table"], row["from"], row["to"]) for row in db.execute("PRAGMA foreign_key_list(item_audit)")]
        != [("items", "item_key", "item_key")]
    ):
        raise DatabaseSchemaError(f"Tabulky neodpovídají schématu BOM Split v{version}.")


def _scrub_v1_snapshot(snapshot: str, audit_id: int) -> str:
    try:
        values = json.loads(snapshot)
    except (TypeError, ValueError):
        raise DatabaseSchemaError(f"Auditní záznam {audit_id} neobsahuje platný snímek v1.") from None
    if not isinstance(values, dict) or values.keys() != set((*_DATA_FIELDS, *_V1_PRICE_FIELDS)):
        raise DatabaseSchemaError(f"Auditní záznam {audit_id} neodpovídá formátu v1.")
    sourcing = {field: values[field] for field in _DATA_FIELDS}
    if not isinstance(sourcing["item"], str) or any(
        value is not None and not isinstance(value, str) for value in sourcing.values()
    ):
        raise DatabaseSchemaError(f"Auditní záznam {audit_id} obsahuje neplatné sourcingové údaje.")
    return json.dumps(sourcing)


def _migrate_v1(db: sqlite3.Connection) -> None:
    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise DatabaseSchemaError("Migrace vyžaduje SQLite 3.35 nebo novější.")
    _validate_schema(db, 1)
    db.execute("PRAGMA secure_delete = ON")
    # Snímky čistíme i u událostí, které v minulosti měnily pouze cenu.
    snapshots = "SELECT id, before_json, after_json FROM item_audit"
    batch = db.execute(f"{snapshots} ORDER BY id LIMIT 1000").fetchall()
    while batch:
        for row in batch:
            audit_id = row["id"]
            before = _scrub_v1_snapshot(row["before_json"], audit_id) if row["before_json"] is not None else None
            after = _scrub_v1_snapshot(row["after_json"], audit_id)
            db.execute("UPDATE item_audit SET before_json = ?, after_json = ? WHERE id = ?", (before, after, audit_id))
        batch = db.execute(f"{snapshots} WHERE id > ? ORDER BY id LIMIT 1000", (batch[-1]["id"],)).fetchall()
    for column in _V1_PRICE_FIELDS:
        # Identifikátory jsou pevnou součástí migrace a SQLite je nepřijímá jako parametry.
        db.execute(f"ALTER TABLE items DROP COLUMN {column}")
    _validate_schema(db, _SCHEMA_VERSION)
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise DatabaseSchemaError("Databáze obsahuje porušenou vazbu v auditní historii.")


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
        """Vytvoří schéma v2 nebo v jedné transakci migruje známé schéma v1."""
        with self._connection(write=True, initialize=True) as db:
            self._initialize_schema(db, migrate_v1=True)

    def _initialize_schema(self, db: sqlite3.Connection, *, migrate_v1: bool) -> None:
        identity = self._schema_identity(db)
        if identity == (_APPLICATION_ID, _SCHEMA_VERSION):
            _validate_schema(db, _SCHEMA_VERSION)
            return
        if identity == (_APPLICATION_ID, 1):
            if not migrate_v1:
                raise DatabaseSchemaError("Import vyžaduje schéma v2. Nejprve proveďte samostatnou migraci databáze v1.")
            _migrate_v1(db)
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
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

    def check_schema(self) -> None:
        """Ověří existující schéma v2 bez zápisu."""
        with self._connection() as db:
            _validate_schema(db, _SCHEMA_VERSION)

    def search(self, query: str, *, limit: int = 50, offset: int = 0) -> tuple[StoredItem, ...]:
        """Vyhledá doslovnou část Item nebo popisu bez rozlišení velikosti písmen."""
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Limit musí být od 1 do 100 a offset nesmí být záporný.")
        text = query.strip()
        if not text:
            return ()
        item = normalize_item(text).casefold()
        with self._connection() as db:
            db.create_function("fold_text", 1, str.casefold, deterministic=True)
            rows = db.execute(
                """
                SELECT * FROM items
                WHERE (? <> '' AND instr(fold_text(item_key), ?) > 0)
                    OR instr(fold_text(COALESCE(description, '')), ?) > 0
                ORDER BY item_key LIMIT ? OFFSET ?
                """,
                (item, item, text.casefold(), limit, offset),
            )
            return tuple(_as_stored(row) for row in rows)

    def read_sourcing_records(self) -> tuple[SourcingRecord, ...]:
        """Přečte sourcing v2 v jedné transakci bez inicializace nebo migrace."""
        return tuple(item.to_sourcing_record() for item in self.read_sourcing_items())

    def read_sourcing_items(self) -> tuple[StoredItem, ...]:
        """Přečte sourcing i verze záznamů ve stejném snímku databáze."""
        with self._connection() as db:
            db.execute("BEGIN")
            _validate_schema(db, _SCHEMA_VERSION)
            rows = db.execute("SELECT * FROM items ORDER BY item_key")
            records: list[StoredItem] = []
            for row in rows:
                if not isinstance(row["item"], str) or normalize_item(row["item"]) != row["item_key"]:
                    raise DatabaseSchemaError(f"Položka {row['item_key']!r} má neplatný normalizovaný klíč.")
                records.append(_as_stored(row))
            return tuple(records)

    def insert(self, data: ItemData, *, actor: str | None = None, source: str | None = None) -> StoredItem:
        """Vloží položku a auditní záznam v jedné transakci."""
        key, values = _item_key(data.item), _encode(data)
        with self._connection(write=True) as db:
            return self._store_change(db, key, values, None, actor, source)

    def update(self, data: ItemData, *, actor: str | None = None, source: str | None = None) -> StoredItem:
        """Nahradí údaje existující položky a zaznamená skutečnou změnu."""
        key, values = _item_key(data.item), _encode(data)
        with self._connection(write=True) as db:
            row = self._find(db, key)
            if row is None:
                raise KeyError(key)
            return self._store_change(db, key, values, row, actor, source)

    def update_sourcing(
        self, item: str, *, sourcing: str, material_type: str, expected_updated_at: str, actor: str, source: str,
    ) -> StoredItem:
        """Zapíše sourcing pro očekávanou verzi v jedné transakci."""
        key = _item_key(item)
        with self._connection(write=True) as db:
            row = self._find(db, key)
            if row is None:
                raise KeyError(key)
            if row["updated_at"] != expected_updated_at:
                raise ItemVersionConflict(expected_updated_at, _as_stored(row))
            values = {field: row[field] for field in _DATA_FIELDS}
            values.update(sourcing=sourcing, material_type=material_type)
            return self._store_change(db, key, values, row, actor, source, sourcing_only=True)

    def import_batch(
        self, items: Iterable[ItemData], *, actor: str, source: str, update_existing: bool = False,
    ) -> ItemBatchResult:
        """Zpracuje celou dávku pod jedním zámkem a v jedné transakci."""
        if _optional_text(actor) is None or _optional_text(source) is None:
            raise ValueError("Dávkový import vyžaduje autora a zdroj.")
        prepared: dict[str, dict[str, str | None]] = {}
        for item in items:
            key = _item_key(item.item)
            if key in prepared:
                raise ValueError(f"Duplicitní Item {key!r} v dávce.")
            prepared[key] = _encode(item)

        with self._connection(write=True, initialize=True) as db:
            self._initialize_schema(db, migrate_v1=False)
            changes: list[tuple[str, dict[str, str | None], sqlite3.Row | None]] = []
            conflicts: list[ItemConflict] = []
            unchanged = 0
            for key, values in prepared.items():
                row = self._find(db, key)
                if row is not None and all(row[field] == values[field] for field in _DATA_FIELDS):
                    unchanged += 1
                elif row is not None and not update_existing:
                    conflicts.append(ItemConflict(key, _as_stored(row).data, ItemData(**values)))
                else:
                    changes.append((key, values, row))

            if conflicts:
                return ItemBatchResult(0, 0, unchanged, tuple(conflicts))
            for key, values, row in changes:
                try:
                    self._store_change(db, key, values, row, actor, source)
                except sqlite3.Error as error:
                    raise ItemBatchWriteError(key, str(error)) from error
            inserted = sum(row is None for _, _, row in changes)
            return ItemBatchResult(inserted, len(changes) - inserted, unchanged)

    def _store_change(
        self, db: sqlite3.Connection, key: str, values: dict[str, str | None], row: sqlite3.Row | None,
        actor: str | None, source: str | None, *, sourcing_only: bool = False,
    ) -> StoredItem:
        before = {field: row[field] for field in _DATA_FIELDS} if row is not None else None
        if row is not None and before == values:
            return _as_stored(row)
        timestamp = _now()
        if row is not None:
            previous = datetime.fromisoformat(row["updated_at"])
            if datetime.fromisoformat(timestamp) <= previous:
                # Token verze se musí změnit i ve stejném taktu systémových hodin.
                timestamp = (previous + timedelta(microseconds=1)).isoformat(timespec="microseconds")
        if row is None:
            db.execute(
                """
                INSERT INTO items (
                    item_key, item, description, type, sourcing, material_type, special_alert, created_at, updated_at
                ) VALUES (
                    :item_key, :item, :description, :type, :sourcing, :material_type, :special_alert, :timestamp, :timestamp
                )
                """,
                dict(values, item_key=key, timestamp=timestamp),
            )
        elif sourcing_only:
            db.execute(
                """
                UPDATE items SET sourcing = :sourcing, material_type = :material_type, updated_at = :timestamp
                WHERE item_key = :item_key
                """,
                dict(values, item_key=key, timestamp=timestamp),
            )
        else:
            db.execute(
                """
                UPDATE items SET item = :item, description = :description, type = :type,
                    sourcing = :sourcing, material_type = :material_type, special_alert = :special_alert,
                    updated_at = :timestamp
                WHERE item_key = :item_key
                """,
                dict(values, item_key=key, timestamp=timestamp),
            )
        self._audit(db, key, timestamp, actor, source, before, values)
        created_at = timestamp if row is None else row["created_at"]
        return StoredItem(key, ItemData(**values), created_at, timestamp)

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
                    ItemData(**json.loads(row["before_json"])) if row["before_json"] is not None else None,
                    ItemData(**json.loads(row["after_json"])),
                )
                for row in rows
            )
