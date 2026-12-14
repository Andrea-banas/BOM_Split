"""Načtení jednotkových cen požadovaných položek z Oracle TSV."""

import csv
from dataclasses import dataclass, field
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import MappingProxyType
from typing import Callable, Container, Iterable, Iterator, Mapping

from openpyxl.utils import get_column_letter

from .bom_import import BomImportError, _decode, _parse_quantity, _read_record
from .item_normalization import normalize_item

CostRowScope = Mapping[Path, frozenset[int]]


class UnitCostLookupError(ValueError):
    """Zdroj jednotkových cen nelze jednoznačně zpracovat."""


def included_cost_lines(path: Path, scope: CostRowScope | None) -> frozenset[int] | None:
    """Rozsah patří fyzickým řádkům zdroje, nikdy pouze kódům Item."""
    if scope is None:
        return None
    try:
        return scope[path]
    except KeyError:
        raise UnitCostLookupError(f"{path.name}: chybí rozsah řádků pro ocenění.") from None


@dataclass(frozen=True)
class UnitCostCandidate:
    price: Decimal
    sources: tuple[Path, ...]
    locations: tuple[str, ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class UnitCostConflict:
    item: str
    candidates: tuple[UnitCostCandidate, ...]


@dataclass(frozen=True)
class InvalidUnitCost:
    item: str
    source: Path
    line_number: int
    value: str
    cell: str | None = field(default=None, compare=False)


class UnitCostValidationError(UnitCostLookupError):
    """Souhrn neplatných hodnot a konfliktů pro požadovaná Item."""

    def __init__(
        self,
        conflicts: tuple[UnitCostConflict, ...] = (),
        invalid_prices: tuple[InvalidUnitCost, ...] = (),
    ) -> None:
        self.conflicts = conflicts
        self.invalid_prices = invalid_prices
        lines: list[str] = []
        for conflict in conflicts:
            details = ", ".join(
                f"{candidate.price} ({', '.join(path.name for path in candidate.sources)})"
                for candidate in conflict.candidates
            )
            lines.append(f"Item {conflict.item!r} má konfliktní Unit Cost: {details}.")
        for invalid in invalid_prices:
            lines.append(
                f"Item {invalid.item!r} má neplatnou Unit Cost {invalid.value!r} "
                f"({invalid.source}, řádek {invalid.line_number})."
            )
        super().__init__("\n".join(lines))


class UnitCostConflictError(UnitCostValidationError):
    """Alespoň jedna položka má více různých platných cen."""


@dataclass(frozen=True)
class UnitCostLookupResult:
    prices: Mapping[str, Decimal | None]

    @property
    def missing_items(self) -> tuple[str, ...]:
        return tuple(item for item, price in self.prices.items() if price is None)


def find_unit_cost_column(headers: tuple[str, ...]) -> int:
    """Vrátí index jediného sloupce Unit Cost odděleného od Item."""
    columns = [index for index, name in enumerate(headers) if name.strip() == "Unit Cost"]
    if len(headers) < 2 or columns == [1]:
        raise UnitCostLookupError("chybí samostatný fyzický sloupec B pro Item.")
    if len(columns) != 1:
        raise UnitCostLookupError("hlavička musí obsahovat právě jeden sloupec Unit Cost.")
    return columns[0]


def _read_cost_cells(
    path: Path, requested: Container[str], lines: frozenset[int] | None = None,
) -> Iterator[tuple[str, int, str, str]]:
    try:
        with StringIO(_decode(path.read_bytes()), newline="") as stream:
            reader = csv.reader(stream, delimiter="\t", strict=True)
            header_record = _read_record(reader)
            headers = header_record[1] if header_record is not None else ()
            column = find_unit_cost_column(headers)
            label = get_column_letter(column + 1) if column < 16384 else f"column {column + 1}, row "
            while (record := _read_record(reader)) is not None:
                line_number, cells = record
                if lines is not None and line_number not in lines:
                    continue
                if len(cells) < 2:
                    continue
                item = normalize_item(cells[1])
                if item in requested and column < len(cells):
                    yield item, line_number, cells[column], f"{label}{line_number}"
    except (BomImportError, UnitCostLookupError) as error:
        raise UnitCostLookupError(f"{path.name}: {error}") from error


def lookup_unit_costs(
    tsv_paths: str | Path | Iterable[str | Path], requested_items: Iterable[str],
    *, source_lines: CostRowScope | None = None,
    diagnostic: Callable[[InvalidUnitCost | UnitCostConflict], None] | None = None,
) -> UnitCostLookupResult:
    """Vrátí ceny podle normalizovaných Item a odmítne neplatné nebo konfliktní vstupy."""
    candidates: dict[str, dict[Decimal, dict[Path, str]]] = {
        normalize_item(item): {} for item in requested_items
    }
    if not candidates:
        return UnitCostLookupResult(MappingProxyType({}))

    paths = (tsv_paths,) if isinstance(tsv_paths, (str, Path)) else tsv_paths
    invalid: list[InvalidUnitCost] = []
    for source in paths:
        path = Path(source)
        for item, line_number, value, cell in _read_cost_cells(path, candidates, included_cost_lines(path, source_lines)):
            if not value.strip():
                continue
            try:
                price = _parse_quantity(value, "Unit Cost", line_number)
            except BomImportError:
                issue = InvalidUnitCost(item, path, line_number, value, cell)
                if diagnostic is not None:
                    diagnostic(issue)
                invalid.append(issue)
                continue
            # Decimal sjednotí číselně shodné ceny, například 0 a 0.000.
            candidates[item].setdefault(price, {}).setdefault(path, cell)

    conflicts = []
    for item, prices in candidates.items():
        if len(prices) <= 1:
            continue
        issue = UnitCostConflict(item, tuple(
            UnitCostCandidate(price, tuple(sources), tuple(sources.values())) for price, sources in prices.items()
        ))
        if diagnostic is not None:
            diagnostic(issue)
        conflicts.append(issue)
    if conflicts:
        raise UnitCostConflictError(tuple(conflicts), tuple(invalid))
    if invalid:
        raise UnitCostValidationError(invalid_prices=tuple(invalid))
    prices = {item: next(iter(options), None) for item, options in candidates.items()}
    return UnitCostLookupResult(MappingProxyType(prices))
