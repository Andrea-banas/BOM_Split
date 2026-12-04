"""Agregace řádků BOMs_Split do sourcingových kategorií."""

import re
from dataclasses import dataclass, replace
from decimal import MAX_EMAX, MIN_EMIN, Context, Decimal, getcontext, localcontext
from typing import Iterable

from .bom_split import BomSplitResult

_ITEM_PREFIX = re.compile(r"^[\s-]+")
_CATEGORY_BY_SOURCING = {
    "Buy America": "Buy America",
    "Assemble America": "Assembly in America",
    "Noble part": "Noble part",
    "Noble parts": "Noble part",
    "Buy Secheron USA": "Buy Secheron USA",
    "Buy Secheron": "Assemble + Buy Secheron",
    "Assemble Secheron": "Assemble + Buy Secheron",
}
_CATEGORY_ORDER = tuple(dict.fromkeys(_CATEGORY_BY_SOURCING.values()))
_ZERO = Decimal(0)


class BomAggregationError(ValueError):
    """Řádky BOM nelze konzistentně agregovat."""


@dataclass(frozen=True)
class AggregatedItem:
    item: str
    description: str
    type: str
    total: Decimal
    material_type: str
    sourcing: str


@dataclass(frozen=True)
class SourcingCategory:
    name: str
    items: tuple[AggregatedItem, ...]


@dataclass(frozen=True)
class BomAggregationResult:
    sourcing_items: tuple[AggregatedItem, ...]
    categories: tuple[SourcingCategory, ...]


def quantity_precision(values: Iterable[Decimal]) -> int:
    """Počet číslic pro přesný součet, včetně rezervy na přenos."""
    highest: int | None = None
    lowest = count = 0
    for value in values:
        adjusted = value.adjusted()
        highest = adjusted if highest is None else max(highest, adjusted)
        lowest = min(lowest, int(value.as_tuple().exponent))
        count += 1
    return max(1, highest - lowest + 1 + len(str(count))) if highest is not None else 0


def quantity_context(quantities: tuple[Decimal, ...]) -> Context:
    context = getcontext().copy()
    if quantities:
        context.prec = quantity_precision(quantities)
        context.Emax = MAX_EMAX
        context.Emin = MIN_EMIN
    return context


def aggregate_bom(split: BomSplitResult) -> BomAggregationResult:
    """Sečte množství z R a vrátí souhrn i pět kategorií v pevném pořadí."""
    rows = split.kept_rows
    quantities = tuple(entry.row.extended_quantity for entry in rows)
    with localcontext(quantity_context(quantities)):
        items_by_key: dict[tuple[str, str, str], AggregatedItem] = {}
        first_lines: dict[tuple[str, str, str], int] = {}
        for entry in rows:
            row = entry.row
            if entry.sourcing not in _CATEGORY_BY_SOURCING:
                raise BomAggregationError(f"Řádek TSV {row.line_number}: neznámý Sourcing {entry.sourcing!r}.")
            item = _ITEM_PREFIX.sub("", row.item)
            description, item_type = row.values[2], row.values[4]
            key = (item, description, item_type)
            previous = items_by_key.get(key)
            if previous is None:
                items_by_key[key] = AggregatedItem(
                    item, description, item_type, row.extended_quantity, entry.material_type, entry.sourcing
                )
                first_lines[key] = row.line_number
                continue
            if (previous.sourcing, previous.material_type) != (entry.sourcing, entry.material_type):
                raise BomAggregationError(
                    f"Konfliktní Sourcing nebo Material type pro {key!r} "
                    f"(řádky TSV {first_lines[key]} a {row.line_number})."
                )
            # Přepsání hodnoty stejného klíče zachová pořadí prvního výskytu.
            items_by_key[key] = replace(previous, total=previous.total + row.extended_quantity)

        sourcing_items = tuple(items_by_key.values())
        category_items: dict[str, list[AggregatedItem]] = {name: [] for name in _CATEGORY_ORDER}
        for item in sourcing_items:
            category_items[_CATEGORY_BY_SOURCING[item.sourcing]].append(item)
        categories = tuple(SourcingCategory(name, tuple(items)) for name, items in category_items.items())

        expected = sum(quantities, _ZERO)
        if (
            sum((item.total for item in sourcing_items), _ZERO) != expected
            or sum((item.total for category in categories for item in category.items), _ZERO) != expected
        ):
            raise BomAggregationError("Součty množství v BOM, souhrnu a kategoriích se neshodují.")

    return BomAggregationResult(sourcing_items, categories)
