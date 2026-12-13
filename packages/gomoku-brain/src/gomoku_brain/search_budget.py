"""Cooperative wall-clock limits for one move and its nested searches."""

from collections.abc import Callable
from dataclasses import dataclass
from math import inf
from time import monotonic


class SearchTimeout(Exception):
    """Unwind incomplete search without returning a score or a disproof."""


@dataclass(frozen=True, slots=True)
class SearchBudget:
    """Absolute monotonic deadline. A stage can only shorten its parent's time."""

    deadline: float = inf
    clock: Callable[[], float] = monotonic

    @classmethod
    def start(cls, seconds: float, clock: Callable[[], float] = monotonic) -> SearchBudget:
        # Only the configured move limit uses zero to mean unlimited.
        return cls(clock() + seconds if seconds else inf, clock)

    def child(self, seconds: float) -> SearchBudget:
        return SearchBudget(min(self.deadline, self.clock() + seconds), self.clock)

    def remaining(self) -> float:
        return max(0.0, self.deadline - self.clock())

    def expired(self) -> bool:
        return self.deadline != inf and self.clock() >= self.deadline

    def checkpoint(self) -> None:
        if self.expired():
            raise SearchTimeout


UNLIMITED = SearchBudget()
