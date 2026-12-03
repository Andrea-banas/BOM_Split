"""Aplikační rozhraní pro ruční správu sourcingu."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from .database import ItemAuditEntry, ItemData, ItemDatabase, StoredItem
from .item_normalization import normalize_item
from .sourcing_lookup import validate_sourcing_fields

if TYPE_CHECKING:
    from .bom_export import SourcingItemDiagnostic


class SourcingEditValidationError(ValueError):
    def __init__(self, problems: tuple[str, ...]) -> None:
        self.problems = problems
        super().__init__(" ".join(problems))


class DuplicateSourcingItemError(ValueError):
    def __init__(self, item_key: str) -> None:
        self.item_key = item_key
        super().__init__(f"Item {item_key!r} již existuje.")


def _validate_manual_change(
    sourcing: str | None, material_type: str | None, actor: str, source: str,
) -> None:
    problems = list(validate_sourcing_fields(sourcing, material_type))
    for label, value in (("Autor", actor), ("Zdroj", source)):
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{label} ruční změny je povinný.")
    if problems:
        raise SourcingEditValidationError(tuple(problems))


class SourcingEditor:
    """Správa sourcingu nad existující databází v2."""

    def __init__(self, database: ItemDatabase) -> None:
        self._database = database

    def get(self, item: str) -> StoredItem | None:
        return self._database.get(item)

    def search(self, query: str, *, limit: int = 50, offset: int = 0) -> tuple[StoredItem, ...]:
        return self._database.search(query, limit=limit, offset=offset)

    def add(self, data: ItemData, *, actor: str, source: str) -> StoredItem:
        _validate_manual_change(data.sourcing, data.material_type, actor, source)
        try:
            return self._database.insert(data, actor=actor, source=source)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
                raise
            raise DuplicateSourcingItemError(normalize_item(data.item)) from error

    def update_sourcing(
        self, item: str, *, sourcing: str, material_type: str, expected_updated_at: str, actor: str, source: str,
    ) -> StoredItem:
        _validate_manual_change(sourcing, material_type, actor, source)
        if not isinstance(expected_updated_at, str) or not expected_updated_at.strip():
            raise SourcingEditValidationError(("Chybí očekávaná verze položky (updated_at).",))
        return self._database.update_sourcing(
            item, sourcing=sourcing, material_type=material_type, expected_updated_at=expected_updated_at,
            actor=actor, source=source,
        )

    def add_from_diagnostic(
        self, diagnostic: SourcingItemDiagnostic, *, sourcing: str, material_type: str, actor: str, source: str,
    ) -> StoredItem:
        """Doplní chybějící Item s údaji prvního výskytu z Oracle."""
        if not any(reason.code == "missing_record" for reason in diagnostic.reasons):
            raise SourcingEditValidationError(("Diagnostika neoznačuje chybějící sourcingový záznam.",))
        data = ItemData(
            diagnostic.item, diagnostic.description, diagnostic.type, sourcing=sourcing, material_type=material_type,
        )
        return self.add(data, actor=actor, source=source)

    def history(self, item: str) -> tuple[ItemAuditEntry, ...]:
        return self._database.history(item)
