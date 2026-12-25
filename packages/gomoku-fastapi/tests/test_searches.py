"""How many searches run at once, and what a request gets that finds no place."""

import os
import threading

import anyio
import httpx2 as httpx
import pytest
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


def test_a_search_that_fails_gives_its_place_back():
    slots = SearchSlots(ApiSettings(max_parallel_searches=1, max_time_limit_s=0.1))

    async def run() -> int:
        with pytest.raises(ZeroDivisionError):
            await slots.run(lambda: 1 // 0)
        return await slots.run(lambda: 7)

    assert anyio.run(run) == 7


def test_one_place_per_core_unless_set(monkeypatch):
    monkeypatch.setattr(os, "process_cpu_count", lambda: 3)
    assert SearchSlots(ApiSettings()).places == 3
    assert SearchSlots(ApiSettings(max_parallel_searches=50)).places == 50
