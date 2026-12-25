"""Cooperative wall-clock limits for one move and its nested searches."""

from collections.abc import Callable
from dataclasses import dataclass
from math import inf
from threading import Event
from time import monotonic


class SearchTimeout(Exception):
    """Unwind incomplete search without returning a score or a disproof."""


@dataclass(frozen=True, slots=True)
class SearchBudget:
    """Absolute monotonic deadline. A stage can only shorten its parent's time."""

    deadline: float = inf
    clock: Callable[[], float] = monotonic
    stops: tuple[Event, ...] = ()

    @classmethod
    def start(cls, seconds: float, clock: Callable[[], float] = monotonic) -> SearchBudget:
        # Only the configured move limit uses zero to mean unlimited.
        return cls(clock() + seconds if seconds else inf, clock)

    def child(self, seconds: float) -> SearchBudget:
        return SearchBudget(min(self.deadline, self.clock() + seconds), self.clock, self.stops)

    def with_stop(self, stop: Event | None) -> SearchBudget:
        """A worker may stop earlier without cancelling its siblings or parent."""
        if stop is None:
            return self
        return SearchBudget(self.deadline, self.clock, (*self.stops, stop))

    def remaining(self) -> float:
        if self.stops and any(event.is_set() for event in self.stops):
            return 0.0
        return max(0.0, self.deadline - self.clock())

    def expired(self) -> bool:
        if self.deadline != inf and self.clock() >= self.deadline:
            return True
        if not self.stops:
            return False
        if len(self.stops) == 1:
            return self.stops[0].is_set()
        return any(event.is_set() for event in self.stops)

    def checkpoint(self) -> None:
        if self.expired():
            raise SearchTimeout


UNLIMITED = SearchBudget()


def deepen[T](search: Callable[[int, SearchBudget], T], depth: int, budget: SearchBudget) -> T:
    """The result of ``search`` at *depth*, or at the last depth finished within *budget*.

    ``search(depth, budget)`` raises :class:`SearchTimeout` when the budget is
    spent.  Depth 1 gets no deadline, so there is always a result.  Without a
    deadline only *depth* itself is searched.
    """
    if budget.deadline == inf and not budget.stops:
        return search(depth, budget)
    result = search(1, UNLIMITED)
    for d in range(2, depth + 1):
        try:
            result = search(d, budget)
        except SearchTimeout:
            break
    return result
