"""Omezený sběr záznamů při validaci jedné revizní dávky."""

from typing import Callable, Generic, Iterable, TypeVar

MAX_REVISION_DIAGNOSTICS = 1000
T = TypeVar("T")


class DiagnosticLimitReached(Exception):
    """Další záznam už se nevejde do zbývajícího rozpočtu."""


class DiagnosticList(list[T], Generic[T]):
    def __init__(self, limit: int | Callable[[], int]) -> None:
        super().__init__()
        self._limit = limit

    @property
    def limit(self) -> int:
        return self._limit() if callable(self._limit) else self._limit

    def append(self, value: T) -> None:
        if len(self) >= self.limit:
            raise DiagnosticLimitReached
        super().append(value)

    def extend(self, values: Iterable[T]) -> None:
        for value in values:
            self.append(value)
