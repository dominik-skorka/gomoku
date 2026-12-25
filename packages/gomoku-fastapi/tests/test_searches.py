"""How many searches run at once, and what a request gets that finds no place."""

import os
import threading
import time

import anyio
import anyio.to_thread
import httpx2 as httpx
import pytest
from fastapi import HTTPException
from gomoku.board import Board
from gomoku.models import Move
from gomoku.settings import ApiSettings
from gomoku_brain.random import RandomBrain
from gomoku_fastapi.deps import reset_settings_cache
from gomoku_fastapi.main import create_app
from gomoku_fastapi.searches import SearchSlots

MOVE = {"board": {"size": 9}, "side_to_move": 1, "brain": "random"}


class HeldBrain:
    """``random``, but every search waits for :attr:`go` and is counted."""

    def __init__(self) -> None:
        self.go = threading.Event()
        self.lock = threading.Lock()
        self.running = self.most = 0

    def choose_move(self, _brain: RandomBrain, board: Board, _stone: object, _session: object) -> Move:
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        self.go.wait(10)
        with self.lock:
            self.running -= 1
        return Move(row=board.size // 2, col=board.size // 2)


@pytest.fixture
def held(monkeypatch):
    brain = HeldBrain()
    monkeypatch.setattr(RandomBrain, "choose_move", lambda *args: brain.choose_move(*args))
    yield brain
    brain.go.set()


def _client(monkeypatch, places: int, wait_s: float) -> httpx.AsyncClient:
    monkeypatch.setenv("GOMOKU_API__MAX_PARALLEL_SEARCHES", str(places))
    monkeypatch.setenv("GOMOKU_API__MAX_TIME_LIMIT_S", str(wait_s))
    reset_settings_cache()
    return httpx.AsyncClient(transport=httpx.ASGITransport(create_app()), base_url="http://test")


async def _until_running(held: HeldBrain, count: int) -> None:
    with anyio.fail_after(10):
        while held.running < count:
            await anyio.sleep(0.005)


def test_a_request_without_a_place_gets_429_and_healthz_still_answers(held, monkeypatch):
    async def run() -> None:
        async with _client(monkeypatch, places=2, wait_s=0.1) as client, anyio.create_task_group() as group:
            replies: list[int] = []

            async def move() -> None:
                replies.append((await client.post("/v1/move", json=MOVE)).status_code)

            group.start_soon(move)
            group.start_soon(move)
            await _until_running(held, 2)

            refused = await client.post("/v1/move", json=MOVE)
            assert refused.status_code == 429
            assert refused.json()["detail"]["error"] == "server_busy"
            assert int(refused.headers["Retry-After"]) > 0
            with anyio.fail_after(1):
                assert (await client.get("/healthz")).status_code == 200

            held.go.set()
            while len(replies) < 2:
                await anyio.sleep(0.005)
            assert replies == [200, 200]
            # The places are free again.
            assert (await client.post("/v1/move", json=MOVE)).status_code == 200

    anyio.run(run)
    assert held.most == 2


def test_a_waiting_request_is_answered_when_a_place_gets_free(held, monkeypatch):
    async def run() -> list[int]:
        replies: list[int] = []
        async with _client(monkeypatch, places=1, wait_s=10) as client:

            async def move() -> None:
                replies.append((await client.post("/v1/move", json=MOVE)).status_code)

            async with anyio.create_task_group() as group:
                for _ in range(4):
                    group.start_soon(move)
                await _until_running(held, 1)
                held.go.set()
        return replies

    assert anyio.run(run) == [200] * 4
    assert held.most == 1


def test_games_share_the_places(held, monkeypatch):
    async def run() -> None:
        async with _client(monkeypatch, places=1, wait_s=0.1) as client, anyio.create_task_group() as group:
            game = (await client.post("/v1/games", json={"board_size": 9, "black": {"brain": "random"}})).json()
            group.start_soon(lambda: client.post("/v1/move", json=MOVE))
            await _until_running(held, 1)
            refused = await client.post(f"/v1/games/{game['game_id']}/think", json={})
            assert refused.status_code == 429
            held.go.set()

    anyio.run(run)


def test_a_game_waiting_for_itself_takes_no_place(held, monkeypatch):
    async def run() -> None:
        async with _client(monkeypatch, places=2, wait_s=10) as client, anyio.create_task_group() as group:
            game = (await client.post("/v1/games", json={"board_size": 9, "black": {"brain": "random"}})).json()
            for _ in range(3):
                group.start_soon(lambda: client.post(f"/v1/games/{game['game_id']}/think", json={}))
            await _until_running(held, 1)
            group.start_soon(lambda: client.post("/v1/move", json=MOVE))
            await _until_running(held, 2)
            held.go.set()

    anyio.run(run)


def test_waiting_for_its_own_game_ends_with_429(held, monkeypatch):
    async def run() -> None:
        async with _client(monkeypatch, places=2, wait_s=0.1) as client, anyio.create_task_group() as group:
            game = (await client.post("/v1/games", json={"board_size": 9, "black": {"brain": "random"}})).json()
            think = f"/v1/games/{game['game_id']}/think"
            group.start_soon(lambda: client.post(think, json={}))
            await _until_running(held, 1)
            refused = await client.post(think, json={})
            assert refused.status_code == 429
            assert refused.json()["detail"]["error"] == "server_busy"
            held.go.set()

    anyio.run(run)


class FakeRequest:
    """As much of a request as :class:`SearchSlots` uses."""

    def __init__(self, gone: bool = False) -> None:
        self.gone = gone

    async def receive(self) -> dict[str, str]:
        if not self.gone:
            await anyio.sleep_forever()
        return {"type": "http.disconnect"}


def _slots(places: int = 1, limit_s: float = 0.1) -> SearchSlots:
    return SearchSlots(ApiSettings(max_parallel_searches=places, max_time_limit_s=limit_s))


def test_a_search_that_fails_gives_its_place_back():
    async def run() -> int:
        slots = _slots()
        with pytest.raises(ZeroDivisionError):
            await slots.run(lambda: 1 // 0, FakeRequest())
        return await slots.run(lambda: 7, FakeRequest())

    assert anyio.run(run) == 7


def test_waiting_outlasts_a_search_that_ends_a_little_late():
    async def run() -> int:
        slots = _slots(limit_s=0.1)
        started = threading.Event()

        def late() -> None:
            started.set()
            time.sleep(0.3)

        async with anyio.create_task_group() as group:
            group.start_soon(slots.run, late, FakeRequest())
            while not started.is_set():
                await anyio.sleep(0.005)
            return await slots.run(lambda: 7, FakeRequest())

    assert anyio.run(run) == 7


@pytest.mark.parametrize("places", [1, 2], ids=["for a place", "for its own game"])
def test_a_client_that_leaves_while_waiting_loses_its_turn(places):
    async def run() -> None:
        slots = _slots(places, limit_s=5)
        turn = anyio.Lock()
        go, running = threading.Event(), threading.Event()
        async with anyio.create_task_group() as group:
            group.start_soon(slots.run, lambda: (running.set(), go.wait(10)), FakeRequest(), turn)
            while not running.is_set():
                await anyio.sleep(0.005)
            with pytest.raises(HTTPException) as refused:
                await slots.run(lambda: pytest.fail("searched"), FakeRequest(gone=True), turn if places > 1 else None)
            assert refused.value.status_code == 499
            go.set()
        assert await slots.run(lambda: 7, FakeRequest(), turn) == 7

    anyio.run(run)


def test_a_cancelled_request_keeps_its_place_until_the_search_ends():
    async def run() -> None:
        slots = _slots()
        go, running = threading.Event(), threading.Event()
        ended: list[bool] = []

        def search() -> None:
            running.set()
            go.wait(10)
            ended.append(True)

        async with anyio.create_task_group() as group:
            scope = anyio.CancelScope()

            async def cancelled() -> None:
                with scope:
                    await slots.run(search, FakeRequest())

            group.start_soon(cancelled)
            while not running.is_set():
                await anyio.sleep(0.005)
            scope.cancel()
            group.start_soon(anyio.to_thread.run_sync, lambda: (time.sleep(0.1), go.set()))
            assert await slots.run(lambda: list(ended), FakeRequest()) == [True]

    anyio.run(run)


def test_more_places_than_anyio_has_threads(held, monkeypatch):
    async def run() -> None:
        async with _client(monkeypatch, places=45, wait_s=10) as client, anyio.create_task_group() as group:
            for _ in range(45):
                group.start_soon(lambda: client.post("/v1/move", json=MOVE))
            await _until_running(held, 45)
            held.go.set()

    anyio.run(run)


def test_one_place_per_core_unless_set(monkeypatch):
    monkeypatch.setattr(os, "process_cpu_count", lambda: 3)
    assert SearchSlots(ApiSettings()).places == 3
    assert SearchSlots(ApiSettings(max_parallel_searches=50)).places == 50
