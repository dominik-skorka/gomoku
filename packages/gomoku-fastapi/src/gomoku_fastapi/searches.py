"""How many searches run at once.

A search keeps a core busy for seconds, so more of them than cores only make
every one slower, and its moves weaker.  ``POST /v1/move`` and
``POST /v1/games/{id}/think`` share the places of one app.
"""

import os
from collections.abc import Callable

import anyio
import anyio.to_thread
from fastapi import HTTPException, Request, status
from gomoku.settings import ApiSettings

RETRY_AFTER_S = 5
# A search ends a little after its time limit, and only then its place is free.
_MARGIN_S = 1.0
# Nobody reads this answer; proxies log an abandoned request with this number.
_CLIENT_GONE = 499


class SearchSlots:
    """The places for searches; a request waits for one, but not for ever."""

    def __init__(self, settings: ApiSettings) -> None:
        self.places = settings.max_parallel_searches or os.process_cpu_count() or 1
        self._free = anyio.CapacityLimiter(self.places)
        # By then the searches that run now have ended.  0 is "no time limit" there.
        self._wait_s = settings.max_time_limit_s + _MARGIN_S if settings.max_time_limit_s else None

    async def run[T](self, search: Callable[[], T], request: Request) -> T:
        """``search()`` for *request* in a worker thread, in a place of its own.

        *search* must not wait for anything but the search itself.  The place
        stays taken until it ends, also when the client goes away meanwhile;
        a client that goes away while it waits loses its turn.  Raises a 429
        when no place gets free in time: not a 503, after which a proxy would
        take the whole server for broken.
        """
        place = object()
        try:
            try:
                self._free.acquire_on_behalf_of_nowait(place)
            except anyio.WouldBlock:
                await self._wait_for(place, request)
            # A limiter of its own: AnyIO's default one would allow 40 threads.
            return await anyio.to_thread.run_sync(search, limiter=anyio.CapacityLimiter(1))
        finally:
            if place in self._free.statistics().borrowers:
                self._free.release_on_behalf_of(place)

    async def _wait_for(self, place: object, request: Request) -> None:
        """Take *place* once one is free, or raise the reason why not."""
        gone = False

        async def watch() -> None:
            # ``request.is_disconnected()`` sees nothing behind a middleware.
            nonlocal gone
            while (await request.receive())["type"] != "http.disconnect":
                pass
            gone = True
            waiting.cancel()

        async with anyio.create_task_group() as group:
            with anyio.move_on_after(self._wait_s) as waiting:
                group.start_soon(watch)
                await self._free.acquire_on_behalf_of(place)
            group.cancel_scope.cancel()
        if place in self._free.statistics().borrowers:
            return
        if gone:
            raise HTTPException(_CLIENT_GONE, detail={"error": "client_gone"})
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"error": "server_busy", "message": "too many searches are running, try again"},
            headers={"Retry-After": str(RETRY_AFTER_S)},
        )


__all__ = ["RETRY_AFTER_S", "SearchSlots"]
