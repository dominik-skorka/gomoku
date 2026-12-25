"""How many searches run at once.

A search keeps a core busy for seconds, so more of them than cores only make
every one slower, and its moves weaker.  ``POST /v1/move`` and
``POST /v1/games/{id}/think`` share the places of one app.
"""

import os
from collections.abc import Callable

import anyio
import anyio.to_thread
from fastapi import HTTPException, status
from gomoku.settings import ApiSettings

RETRY_AFTER_S = 5


class SearchSlots:
    """The places for searches; a request waits for one, but not for ever."""

    def __init__(self, settings: ApiSettings) -> None:
        self.places = settings.max_parallel_searches or os.process_cpu_count() or 1
        self._free = anyio.CapacityLimiter(self.places)
        # By then every search that runs now has ended.  0 is "no time limit" there.
        self._wait_s = settings.max_time_limit_s or None

    async def run[T](self, search: Callable[[], T]) -> T:
        """``search()`` in a worker thread, in a place of its own.

        The place stays taken until the search ends, also when the client
        has gone.  Raises a 429 when no place gets free in time: not a 503,
        after which a proxy would take the whole server for broken.
        """
        place = object()
        with anyio.move_on_after(self._wait_s) as waiting:
            await self._free.acquire_on_behalf_of(place)
        if waiting.cancelled_caught:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"error": "server_busy", "message": "too many searches are running, try again"},
                headers={"Retry-After": str(RETRY_AFTER_S)},
            )
        try:
            # A limiter of its own: AnyIO's default one would allow 40 threads.
            return await anyio.to_thread.run_sync(search, limiter=anyio.CapacityLimiter(1))
        finally:
            self._free.release_on_behalf_of(place)


__all__ = ["RETRY_AFTER_S", "SearchSlots"]
