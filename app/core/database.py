"""SQLite úložiště sourcingu a auditu změn."""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Callable, Generic, Iterable, Iterator, TypeVar

from .item_normalization import normalize_item
from .sourcing_lookup import ALLOWED_SOURCING, SourcingRecord

_SCHEMA_VERSION = 3
_APPLICATION_ID = 0x424F4D53
_V1_PRICE_FIELDS = ("unit_cost", "cost_currency", "cost_unit")
ITEM_SORT_COLUMNS = {
    "item": "item_key",
    "description": "fold_text(description)",
    "type": "fold_text(type)",
    "sourcing": "fold_text(sourcing)",
    "material_type": "fold_text(material_type)",
}
_T = TypeVar("_T")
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
    updated_at TEXT NOT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1)),
    deleted_at TEXT,
    deleted_by TEXT CHECK (
        (is_deleted = 0 AND deleted_at IS NULL AND deleted_by IS NULL) OR
        (is_deleted = 1 AND deleted_at IS NOT NULL AND deleted_by IS NOT NULL)
    )
)
"""
_AUDIT_SCHEMA = """
CREATE TABLE item_audit (
    id INTEGER PRIMARY KEY,
    item_key TEXT NOT NULL REFERENCES items (item_key),
    operation TEXT NOT NULL CHECK (operation IN ('insert', 'update', 'delete', 'reactivate')),
    changed_at TEXT NOT NULL,
    actor TEXT,
    source TEXT,
    before_json TEXT,
    after_json TEXT NOT NULL,
    CHECK ((operation = 'insert' AND before_json IS NULL) OR
           (operation IN ('update', 'delete', 'reactivate') AND before_json IS NOT NULL))
)
"""


class DatabaseSchemaError(ValueError):
    """Soubor nemá podporované schéma BOM Split."""


class ItemBatchWriteError(ValueError):
    """Zápis konkrétní položky selhal a dávka se vrací zpět."""

    def __init__(self, item_key: str, message: str) -> None:
        self.item_key = item_key
        super().__init__(message)


class ImportSnapshotChanged(ValueError):
    """A relevant database row changed after the import preview."""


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
    is_deleted: bool = False
    deleted_at: str | None = None
    deleted_by: str | None = None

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


class ItemInactiveError(ValueError):
    """Odstraněnou položku lze obnovit pouze výslovnou reaktivací."""


@dataclass(frozen=True)
class ItemStateChange:
    item: str
    expected_updated_at: str


@dataclass(frozen=True)
class SourcingWrite:
    data: ItemData
    expected_updated_at: str | None


class SourcingWriteConflict(ValueError):
    def __init__(self, item_key: str) -> None:
        self.item_key = item_key
        super().__init__(item_key)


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
    deleted: bool = False


@dataclass(frozen=True)
class ItemBatchResult:
    inserted: int
    updated: int
    unchanged: int
    conflicts: tuple[ItemConflict, ...] = ()


@dataclass(frozen=True)
class DatabasePage(Generic[_T]):
    rows: tuple[_T, ...]
    total: int
    number: int
    pages: int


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
                      row["created_at"], row["updated_at"], bool(row["is_deleted"]), row["deleted_at"], row["deleted_by"])


def _as_audit(row: sqlite3.Row) -> ItemAuditEntry:
    return ItemAuditEntry(
        row["item_key"], row["operation"], row["changed_at"], row["actor"], row["source"],
        ItemData(**json.loads(row["before_json"])) if row["before_json"] is not None else None,
        ItemData(**json.loads(row["after_json"])),
    )


def _item_search(text: str, *, exact: bool) -> tuple[str, tuple[str, ...]]:
    key = normalize_item(text)
    if exact:
        return "(item_key = ? OR fold_text(description) = ?)", (key, text.casefold())
    return (
        "((? <> '' AND instr(fold_text(item_key), ?) > 0) OR instr(fold_text(description), ?) > 0)",
        (key, key.casefold(), text.casefold()),
    )


def _page(
    db: sqlite3.Connection, table: str, order: str, filters: list[str], values: list[str],
    number: int, limit: int, convert: Callable[[sqlite3.Row], _T],
) -> DatabasePage[_T]:
    # Tabulku a řazení vybírá kód. Veškeré hodnoty filtrů se předávají jako parametry.
    if number < 1 or not 1 <= limit <= 100:
        raise ValueError("Invalid page number or size.")
    where = f" WHERE {' AND '.join(filters)}" if filters else ""
    db.execute("BEGIN")
    total = db.execute(f"SELECT COUNT(*) FROM {table}{where}", values).fetchone()[0]
    pages = max(1, (total + limit - 1) // limit)
    number = min(number, pages)
    result = db.execute(
        f"SELECT * FROM {table}{where} ORDER BY {order} LIMIT ? OFFSET ?",
        (*values, limit, (number - 1) * limit),
    )
    return DatabasePage(tuple(convert(row) for row in result), total, number, pages)


def _enable_text_search(db: sqlite3.Connection) -> None:
    db.create_function("fold_text", 1, lambda value: (value or "").casefold(), deterministic=True)


def _validate_schema(db: sqlite3.Connection, version: int) -> None:
    price_fields = _V1_PRICE_FIELDS if version == 1 else ()
    items = db.execute("PRAGMA table_xinfo(items)").fetchall()
    audit = db.execute("PRAGMA table_xinfo(item_audit)").fetchall()
    tables = db.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT GLOB 'sqlite_*'"
    )
    if (
        {row["name"] for row in tables} != {"items", "item_audit"}
        or tuple(row["name"] for row in items) != ("item_key", *_DATA_FIELDS, *price_fields, "created_at", "updated_at",
                                                 *(("is_deleted", "deleted_at", "deleted_by") if version >= 3 else ()))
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
    _validate_schema(db, 2)
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise DatabaseSchemaError("Databáze obsahuje porušenou vazbu v auditní historii.")


def _migrate_v2(db: sqlite3.Connection) -> None:
    """Zachová původní řádky, ID auditu i přesné JSON snímky v jedné transakci."""
    _validate_schema(db, 2)
    if db.execute("PRAGMA quick_check").fetchall()[0][0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
        raise DatabaseSchemaError("Databáze neprošla kontrolou integrity.")
    objects = db.execute("SELECT type, name FROM sqlite_schema WHERE tbl_name = 'item_audit' AND type IN ('index', 'trigger')")
    if any(row["type"] != "index" or row["name"] != "item_audit_item" for row in objects):
        raise DatabaseSchemaError("Audit používá vlastní index nebo trigger; migrace vyžaduje samostatné posouzení.")
    index = db.execute("PRAGMA index_info(item_audit_item)").fetchall()
    if index and [row["name"] for row in index] != ["item_key", "id"]:
        raise DatabaseSchemaError("Auditní index neodpovídá známému schématu v2.")
    db.execute("ALTER TABLE items ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0, 1))")
    db.execute("ALTER TABLE items ADD COLUMN deleted_at TEXT")
    db.execute("""ALTER TABLE items ADD COLUMN deleted_by TEXT CHECK (
        (is_deleted = 0 AND deleted_at IS NULL AND deleted_by IS NULL) OR
        (is_deleted = 1 AND deleted_at IS NOT NULL AND deleted_by IS NOT NULL))""")
    db.execute(_AUDIT_SCHEMA.replace("CREATE TABLE item_audit", "CREATE TABLE item_audit_v3"))
    db.execute("INSERT INTO item_audit_v3 SELECT * FROM item_audit")
    db.execute("DROP TABLE item_audit")
    db.execute("ALTER TABLE item_audit_v3 RENAME TO item_audit")
    db.execute("CREATE INDEX item_audit_item ON item_audit (item_key, id)")
    db.execute("CREATE INDEX items_state_key ON items (is_deleted, item_key)")
    _validate_schema(db, 3)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise DatabaseSchemaError("Migrace porušila vazbu auditní historie.")
    db.execute("PRAGMA user_version = 3")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


class ItemDatabase:
    """Přistupuje k databázovému souboru na explicitně zadané cestě."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()

    @contextmanager
    def _connection(self, *, write: bool = False, initialize: bool = False, allow_v2: bool = False) -> Iterator[sqlite3.Connection]:
        mode = "rwc" if initialize else "rw" if write else "ro"
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                # Zámek pokryje i čtení předchozí hodnoty pro audit.
                db.execute("BEGIN IMMEDIATE")
            allowed = {(_APPLICATION_ID, _SCHEMA_VERSION)}
            if allow_v2:
                allowed.add((_APPLICATION_ID, 2))
            if not initialize and self._schema_identity(db) not in allowed:
                raise DatabaseSchemaError("Databáze BOM Split není inicializovaná nebo má nepodporované schéma.")
            yield db

    @staticmethod
    def _schema_identity(db: sqlite3.Connection) -> tuple[int, int]:
        return db.execute("PRAGMA application_id").fetchone()[0], db.execute("PRAGMA user_version").fetchone()[0]

    def initialize(self) -> None:
        """Vytvoří schéma v3. Existující v2 vyžaduje explicitní migraci."""
        with self._connection(write=True, initialize=True) as db:
            self._initialize_schema(db, migrate_v1=True)

    def _initialize_schema(self, db: sqlite3.Connection, *, migrate_v1: bool) -> None:
        identity = self._schema_identity(db)
        if identity == (_APPLICATION_ID, _SCHEMA_VERSION):
            _validate_schema(db, _SCHEMA_VERSION)
            return
        if identity == (_APPLICATION_ID, 1):
            if not migrate_v1:
                raise DatabaseSchemaError("Import vyžaduje schéma v3. Nejprve proveďte samostatnou migraci databáze v1.")
            _migrate_v1(db)
            _migrate_v2(db)
            return
        if identity == (_APPLICATION_ID, 2):
            raise DatabaseSchemaError("Databáze v2 vyžaduje explicitní migraci v2 → v3 se zálohou.")
        if identity != (0, 0) or db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name NOT GLOB 'sqlite_*' LIMIT 1"
        ).fetchone():
            raise DatabaseSchemaError("Existující soubor nemá podporované schéma BOM Split.")
        db.execute(_ITEM_SCHEMA)
        db.execute(_AUDIT_SCHEMA)
        db.execute("CREATE INDEX item_audit_item ON item_audit (item_key, id)")
        db.execute("CREATE INDEX items_state_key ON items (is_deleted, item_key)")
        # SQLite nepodporuje parametr u těchto PRAGMA. Obě hodnoty jsou pevné konstanty schématu.
        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    @staticmethod
    def _find(db: sqlite3.Connection, item_key: str) -> sqlite3.Row | None:
        return db.execute("SELECT * FROM items WHERE item_key = ?", (item_key,)).fetchone()

    def get(self, item: str, *, include_deleted: bool = False) -> StoredItem | None:
        with self._connection() as db:
            row = self._find(db, _item_key(item))
            return _as_stored(row) if row is not None and (include_deleted or not row["is_deleted"]) else None

    def check_schema(self, *, allow_v2: bool = False) -> None:
        """Ověří schéma bez zápisu; v2 je povoleno pouze pro zálohovací nástroj."""
        with self._connection(allow_v2=allow_v2) as db:
            _validate_schema(db, self._schema_identity(db)[1])

    def migrate_v2(self) -> None:
        """Explicitní transakční migrace; soubor musí již existovat."""
        with self._connection(write=True, allow_v2=True) as db:
            if self._schema_identity(db)[1] == 3:
                _validate_schema(db, 3)
                return
            _migrate_v2(db)

    def search(self, query: str, *, limit: int = 50, offset: int = 0) -> tuple[StoredItem, ...]:
        """Vyhledá doslovnou část Item nebo popisu bez rozlišení velikosti písmen."""
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Limit musí být od 1 do 100 a offset nesmí být záporný.")
        text = query.strip()
        if not text:
            return ()
        condition, values = _item_search(text, exact=False)
        with self._connection() as db:
            _enable_text_search(db)
            rows = db.execute(
                f"SELECT * FROM items WHERE is_deleted = 0 AND {condition} ORDER BY item_key LIMIT ? OFFSET ?",
                (*values, limit, offset),
            )
            return tuple(_as_stored(row) for row in rows)

    def item_page(
        self, *, query: str = "", exact: bool = False, sourcing: str = "", material_type: str = "",
        sort: str = "item", descending: bool = False, page: int = 1, limit: int = 50,
        deleted: bool = False,
    ) -> DatabasePage[StoredItem]:
        filters: list[str] = ["is_deleted = ?"]
        values: list[str] = [str(int(deleted))]
        if query.strip():
            condition, search_values = _item_search(query if exact else query.strip(), exact=exact)
            filters.append(condition)
            values.extend(search_values)
        if sourcing:
            filters.append("sourcing = ?")
            values.append(sourcing)
        if material_type:
            filters.append("fold_text(material_type) = ?")
            values.append(material_type.casefold())
        if sort not in ITEM_SORT_COLUMNS:
            raise ValueError("Unknown sorting column.")
        direction = "DESC" if descending else "ASC"
        order = f"{ITEM_SORT_COLUMNS[sort]} {direction}, item_key"
        with self._connection() as db:
            _enable_text_search(db)
            return _page(db, "items", order, filters, values, page, limit, _as_stored)

    def audit_page(
        self, *, item: str = "", actor: str = "", operation: str = "",
        since: date | None = None, until: date | None = None, page: int = 1, limit: int = 50,
    ) -> DatabasePage[ItemAuditEntry]:
        filters: list[str] = []
        values: list[str] = []
        key = normalize_item(item).casefold()
        if key:
            filters.append("instr(fold_text(item_key), ?) > 0")
            values.append(key)
        if actor:
            filters.append("instr(fold_text(actor), ?) > 0")
            values.append(actor.casefold())
        if operation:
            filters.append("operation = ?")
            values.append(operation)
        if since is not None:
            filters.append("changed_at >= ?")
            values.append(since.isoformat())
        if until is not None:
            filters.append("changed_at <= ?")
            values.append(datetime.combine(until, time.max, tzinfo=UTC).isoformat())
        with self._connection() as db:
            _enable_text_search(db)
            return _page(db, "item_audit", "changed_at DESC, id DESC", filters, values, page, limit, _as_audit)

    def read_sourcing_records(self) -> tuple[SourcingRecord, ...]:
        """Přečte aktivní sourcing v3 v jedné transakci bez inicializace nebo migrace."""
        return tuple(item.to_sourcing_record() for item in self.read_sourcing_items())

    def read_sourcing_items(self) -> tuple[StoredItem, ...]:
        """Přečte sourcing i verze záznamů ve stejném snímku databáze."""
        with self._connection() as db:
            db.execute("BEGIN")
            _validate_schema(db, _SCHEMA_VERSION)
            rows = db.execute("SELECT * FROM items WHERE is_deleted = 0 ORDER BY item_key")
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
            if row["updated_at"] != expected_updated_at or row["is_deleted"]:
                raise ItemVersionConflict(expected_updated_at, _as_stored(row))
            values = {field: row[field] for field in _DATA_FIELDS}
            values.update(sourcing=sourcing, material_type=material_type)
            return self._store_change(db, key, values, row, actor, source, sourcing_only=True)

    @staticmethod
    def _import_values(items: Iterable[ItemData]) -> dict[str, dict[str, str | None]]:
        prepared: dict[str, dict[str, str | None]] = {}
        for item in items:
            key = _item_key(item.item)
            if key in prepared:
                raise ValueError(f"Duplicitní Item {key!r} v dávce.")
            prepared[key] = _encode(item)
        return prepared

    def _import_snapshot(self, rows: dict[str, sqlite3.Row | None]) -> str:
        state = [(key, tuple(row) if row is not None else None) for key, row in sorted(rows.items())]
        return sha256(json.dumps((str(self.path), state), ensure_ascii=True).encode("ascii")).hexdigest()

    @staticmethod
    def _plan_import(
        prepared: dict[str, dict[str, str | None]], rows: dict[str, sqlite3.Row | None], *, update_existing: bool,
    ) -> tuple[list[tuple[str, dict[str, str | None], sqlite3.Row | None]], tuple[ItemConflict, ...], int]:
        changes: list[tuple[str, dict[str, str | None], sqlite3.Row | None]] = []
        conflicts: list[ItemConflict] = []
        unchanged = 0
        for key, values in prepared.items():
            row = rows[key]
            if row is not None and row["is_deleted"]:
                conflicts.append(ItemConflict(key, _as_stored(row).data, ItemData(**values), deleted=True))
            elif row is not None and all(row[field] == values[field] for field in _DATA_FIELDS):
                unchanged += 1
            elif row is not None and not update_existing:
                conflicts.append(ItemConflict(key, _as_stored(row).data, ItemData(**values)))
            else:
                changes.append((key, values, row))
        return changes, tuple(conflicts), unchanged

    def preview_import(self, items: Iterable[ItemData]) -> tuple[ItemBatchResult, str]:
        prepared = self._import_values(items)
        with self._connection() as db:
            db.execute("BEGIN")
            rows = {key: self._find(db, key) for key in prepared}
            changes, conflicts, unchanged = self._plan_import(prepared, rows, update_existing=False)
            return ItemBatchResult(len(changes), 0, unchanged, conflicts), self._import_snapshot(rows)

    def import_batch(
        self, items: Iterable[ItemData], *, actor: str, source: str, update_existing: bool = False,
        expected_snapshot: str | None = None,
    ) -> ItemBatchResult:
        """Zpracuje celou dávku pod jedním zámkem a v jedné transakci."""
        if _optional_text(actor) is None or _optional_text(source) is None:
            raise ValueError("Dávkový import vyžaduje autora a zdroj.")
        if expected_snapshot is not None and update_existing:
            raise ValueError("A confirmed preview cannot update existing records.")
        prepared = self._import_values(items)

        with self._connection(write=True, initialize=expected_snapshot is None) as db:
            if expected_snapshot is None:
                self._initialize_schema(db, migrate_v1=False)
            rows = {key: self._find(db, key) for key in prepared}
            if expected_snapshot is not None and self._import_snapshot(rows) != expected_snapshot:
                raise ImportSnapshotChanged()
            changes, conflicts, unchanged = self._plan_import(prepared, rows, update_existing=update_existing)

            if conflicts:
                return ItemBatchResult(0, 0, unchanged, conflicts)
            for key, values, row in changes:
                try:
                    self._store_change(db, key, values, row, actor, source)
                except sqlite3.Error as error:
                    raise ItemBatchWriteError(key, str(error)) from error
            inserted = sum(row is None for _, _, row in changes)
            return ItemBatchResult(inserted, len(changes) - inserted, unchanged)

    def write_sourcing_batch(
        self, changes: Iterable[SourcingWrite], *, actor: str, source: str,
    ) -> tuple[StoredItem, ...]:
        """Check all versions under the write lock and write the batch with its audit."""
        prepared: dict[str, SourcingWrite] = {}
        for change in changes:
            key = _item_key(change.data.item)
            if key in prepared:
                raise ValueError(f"Duplicate Item {key!r}.")
            prepared[key] = change
        with self._connection(write=True) as db:
            rows = {key: self._find(db, key) for key in prepared}
            for key, change in prepared.items():
                row = rows[key]
                if (row is not None and row["is_deleted"]) or (row["updated_at"] if row is not None else None) != change.expected_updated_at:
                    raise SourcingWriteConflict(key)
            stored = []
            for key, change in prepared.items():
                row = rows[key]
                values = _encode(change.data)
                if row is not None:
                    values = {field: row[field] for field in _DATA_FIELDS}
                    values.update(sourcing=change.data.sourcing, material_type=change.data.material_type)
                try:
                    stored.append(self._store_change(db, key, values, row, actor, source, sourcing_only=True))
                except sqlite3.Error as error:
                    raise ItemBatchWriteError(key, str(error)) from error
            return tuple(stored)

    def _store_change(
        self, db: sqlite3.Connection, key: str, values: dict[str, str | None], row: sqlite3.Row | None,
        actor: str | None, source: str | None, *, sourcing_only: bool = False,
    ) -> StoredItem:
        if row is not None and row["is_deleted"]:
            raise ItemInactiveError("Deleted Item requires explicit reactivation.")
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
        operation: str | None = None,
    ) -> None:
        db.execute(
            """
            INSERT INTO item_audit (item_key, operation, changed_at, actor, source, before_json, after_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key, operation or ("insert" if before is None else "update"), timestamp, _optional_text(actor),
                _optional_text(source), None if before is None else json.dumps(before), json.dumps(after),
            ),
        )

    @staticmethod
    def _state_selection(changes: Iterable[ItemStateChange]) -> dict[str, str]:
        selection: dict[str, str] = {}
        for change in changes:
            key = _item_key(change.item)
            if key in selection or not isinstance(change.expected_updated_at, str) or not change.expected_updated_at:
                raise ValueError("Invalid or duplicate Item selection.")
            selection[key] = change.expected_updated_at
        if not 1 <= len(selection) <= 100:
            raise ValueError("Select between 1 and 100 items.")
        return selection

    def _state_rows(self, db: sqlite3.Connection, selection: dict[str, str], deleted: bool) -> tuple[StoredItem, ...]:
        rows = []
        for key, version in selection.items():
            row = self._find(db, key)
            if row is None:
                raise KeyError(key)
            stored = _as_stored(row)
            if stored.updated_at != version or stored.is_deleted == deleted:
                raise ItemVersionConflict(version, stored)
            rows.append(stored)
        return tuple(rows)

    def preview_state(self, changes: Iterable[ItemStateChange], *, deleted: bool) -> tuple[StoredItem, ...]:
        selection = self._state_selection(changes)
        with self._connection() as db:
            db.execute("BEGIN")
            return self._state_rows(db, selection, deleted)

    def change_state(self, changes: Iterable[ItemStateChange], *, deleted: bool, actor: str, source: str) -> tuple[StoredItem, ...]:
        """Všechny verze ověří pod write lockem; stav i audit celé dávky jsou atomické."""
        if type(deleted) is not bool or not _optional_text(actor) or not _optional_text(source):
            raise ValueError("State change requires a state and audit identity.")
        selection = self._state_selection(changes)
        with self._connection(write=True) as db:
            rows = self._state_rows(db, selection, deleted)
            result = []
            for row in rows:
                timestamp = max(datetime.fromisoformat(_now()), datetime.fromisoformat(row.updated_at) + timedelta(microseconds=1)).isoformat(timespec="microseconds")
                db.execute("UPDATE items SET is_deleted=?, deleted_at=?, deleted_by=?, updated_at=? WHERE item_key=?",
                           (int(deleted), timestamp if deleted else None, actor if deleted else None, timestamp, row.item_key))
                # Stavová operace nesmí čistit ani znovu validovat historická data.
                # I neplatný legacy sourcing musí jít vyřadit a později výslovně obnovit.
                values = asdict(row.data)
                self._audit(db, row.item_key, timestamp, actor, source, values, values,
                            operation="delete" if deleted else "reactivate")
                result.append(_as_stored(self._find(db, row.item_key)))
            return tuple(result)

    def history(self, item: str) -> tuple[ItemAuditEntry, ...]:
        with self._connection() as db:
            rows = db.execute("SELECT * FROM item_audit WHERE item_key = ? ORDER BY id", (_item_key(item),))
            return tuple(_as_audit(row) for row in rows)
