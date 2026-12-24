"""``POST /v1/move`` — stateless brain query.

The tests use the ``random`` brain by default because it has zero
configuration and runs in microseconds — every assertion is about the
*API surface*, not the brain's tactical strength.  A separate
end-to-end smoke test uses ``alphabeta`` with ``depth=1`` so we cover
the thread-pool path with a brain that actually evaluates positions.
"""

import pytest
from gomoku.board import Board
from gomoku.models import Move, Stone
from gomoku_brain import register_brain, unregister_brain
from gomoku_brain.random import RandomBrain
from gomoku_fastapi.deps import build_brain_with_settings, get_settings, reset_settings_cache
from pydantic import BaseModel, ConfigDict, Field


def _empty_board_payload(size: int = 9) -> dict:
    """A minimal-but-valid ``MoveRequest`` JSON dict on an empty board."""
    return {
        "board": Board(size=size).model_dump(mode="json"),
        "side_to_move": int(Stone.BLACK),
        "brain": "random",
    }


class TestPostMoveHappyPath:
    def test_random_brain_returns_a_legal_move(self, client):
        response = client.post("/v1/move", json=_empty_board_payload())
        assert response.status_code == 200
        body = response.json()
        # The response must echo which brain was used (post-alias resolution).
        assert body["brain"] == "random"
        # On a blank board ``get_candidate_moves`` returns the centre cell
        # only, so the random brain has no choice — pinning the move
        # keeps the test deterministic.
        assert body["move"] == Move(row=4, col=4).model_dump(mode="json")

    def test_alphabeta_with_overrides_runs_via_thread_pool(self, client):
        """End-to-end check that the ``anyio.to_thread.run_sync`` path
        works for a brain that does real CPU work.  ``depth=1`` is fast
        enough to keep the test under a second but still exercises the
        full search pipeline."""
        payload = _empty_board_payload()
        payload["brain"] = "alphabeta"
        payload["brain_overrides"] = {"depth": 1}
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 200
        body = response.json()
        assert body["brain"] == "alphabeta"
        # On the empty board the only candidate is the centre.
        assert body["move"] == Move(row=4, col=4).model_dump(mode="json")

    def test_advances_an_existing_position(self, client):
        """Make sure the API doesn't ignore the input board — pre-place
        a stone and confirm the brain plays somewhere different."""
        b = Board(size=9).place_stone(Move(row=4, col=4), Stone.BLACK)
        payload = {
            "board": b.model_dump(mode="json"),
            "side_to_move": int(Stone.WHITE),
            "brain": "random",
        }
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 200
        move = response.json()["move"]
        # The picked cell must not be the one we already occupied.
        assert (move["row"], move["col"]) != (4, 4)


class TestPostMoveValidation:
    def test_rejects_unknown_brain_with_404(self, client):
        payload = _empty_board_payload()
        payload["brain"] = "no_such_brain"
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 404
        detail = response.json()["detail"]
        assert detail["error"] == "unknown_brain"
        # The error must include the list of available brains so a
        # client doesn't have to make a second call to ``GET /v1/brains``.
        assert "alphabeta" in detail["available"]

    def test_rejects_empty_side_to_move(self, client):
        payload = _empty_board_payload()
        payload["side_to_move"] = int(Stone.EMPTY)
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == "invalid_side_to_move"

    def test_rejects_full_board(self, client):
        # Manually mark every cell occupied so ``Board.is_full()`` returns
        # True without forcing us to play an actual full game.
        full_grid = [[int(Stone.BLACK)] * 9 for _ in range(9)]
        payload = {
            "board": {
                "size": 9,
                "grid": full_grid,
                "occupied": [[r, c] for r in range(9) for c in range(9)],
            },
            "side_to_move": int(Stone.WHITE),
            "brain": "random",
        }
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == "board_full"

    def test_rejects_invalid_brain_overrides_with_422(self, client):
        # ``depth=999`` violates ``AlphaBetaBrainSettings`` (1..10).  This
        # must surface as a 422 — *not* a 500 from a pydantic
        # ValidationError leaking through.
        payload = _empty_board_payload()
        payload["brain"] = "alphabeta"
        payload["brain_overrides"] = {"depth": 999}
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 422
        assert response.json()["detail"]["error"] == "invalid_brain_overrides"

    def test_rejects_extra_fields_in_request(self, client):
        """``MoveRequest`` is ``extra='forbid'`` — typoed knobs must fail
        loudly rather than be silently dropped."""
        payload = _empty_board_payload()
        payload["depth"] = 4  # belongs in ``brain_overrides``, not the top level
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 422


class TestBrainAliasResolution:
    """When a TOML alias is configured, ``brain="<alias>"`` should
    resolve through it.  We synthesise a settings file in the temp
    CWD (the conftest fixture chdirs there) so the walk-up picks it
    up automatically."""

    def test_alias_with_overrides_resolves_to_underlying_type(self, client, tmp_path):
        # Write the alias to the CWD (set by the conftest fixture).
        (tmp_path / "gomoku.toml").write_text('[brains.fast_ab]\ntype = "alphabeta"\ndepth = 1\n')
        # Reset cache so the next request picks up the new TOML.
        from gomoku_fastapi.deps import reset_settings_cache

        reset_settings_cache()
        payload = _empty_board_payload()
        payload["brain"] = "fast_ab"
        response = client.post("/v1/move", json=payload)
        assert response.status_code == 200
        # The response echoes the *underlying* brain type, not the alias.
        assert response.json()["brain"] == "alphabeta"


class TestWhatWasPlayed:
    """``settings`` and ``engine`` of the reply (#257)."""

    TOML = """
[api]
max_time_limit_s = {cap}
[brains.quick]
type = "alphabeta"
depth = 1
defence_policy = "constrained"
[brains.threat]
type = "threat"
[brains.threat.fallback]
depth = 2
defence_policy = "constrained"
"""

    @staticmethod
    def _configure(tmp_path, text: str) -> None:
        (tmp_path / "gomoku.toml").write_text(text)
        reset_settings_cache()

    @staticmethod
    def _played(client, brain: str, overrides: dict | None = None) -> dict:
        response = client.post("/v1/move", json=_empty_board_payload() | {"brain": brain, "brain_overrides": overrides})
        assert response.status_code == 200, response.text
        return response.json()

    @pytest.mark.parametrize("name", ["alphabeta", "mcts", "minimax", "negamax", "random", "threat", "quick"])
    @pytest.mark.parametrize("cap", [0, 2])
    def test_without_overrides_it_is_what_the_settings_endpoint_says(self, client, tmp_path, name, cap):
        self._configure(tmp_path, self.TOML.format(cap=cap))
        overrides = {"iterations": 10} if name == "mcts" else None
        reply = self._played(client, name, overrides)
        configured = client.get(f"/v1/brains/{name}/settings").json()
        expected = configured["settings"] | (overrides or {})
        if name == "threat":
            # The settings endpoint shows only what the fallback table gives.
            assert reply["settings"]["fallback"].items() >= expected.pop("fallback").items()
            del reply["settings"]["fallback"]
        assert reply["settings"] == expected
        assert reply["engine"] == configured["engine"]

    def test_a_setting_of_a_plug_in_without_a_json_form_does_not_fail_the_move(self, client):
        class Table:
            def __str__(self) -> str:
                return "a table"

        class Settings(BaseModel):
            model_config = ConfigDict(arbitrary_types_allowed=True)
            table: Table = Field(default_factory=Table)

        class Plugin(RandomBrain):
            def __init__(self, **_settings: object) -> None:
                super().__init__()

        register_brain("plugin", Plugin, Settings)
        try:
            assert self._played(client, "plugin")["settings"] == {"table": "a table"}
        finally:
            unregister_brain("plugin")

    def test_overrides_as_the_search_used_them(self, client, tmp_path):
        self._configure(tmp_path, self.TOML.format(cap=2))
        settings = self._played(client, "quick", {"time_limit_s": 30, "lmr": True})["settings"]
        assert settings["time_limit_s"] == 2, "capped"
        assert settings["lmr"] is True, "from the request"
        assert settings["depth"] == 1, "from the alias"
        assert "defence_policy" not in settings, "the server's own"

    def test_a_group_given_in_part_is_filled_in(self, client, tmp_path):
        self._configure(tmp_path, self.TOML.format(cap=2))
        settings = self._played(client, "threat", {"fallback": {"vcf_depth": 6, "time_limit_s": 30}})["settings"]
        fallback = settings["fallback"]
        assert (fallback["vcf_depth"], fallback["time_limit_s"]) == (6, 2)
        assert fallback["depth"] == 4, "the default, not the alias's 2"
        assert "defence_policy" not in fallback, "the server's own"
        # What was shown, sent back, is played again.
        assert self._played(client, "threat", settings)["settings"] == settings

    @pytest.mark.parametrize("cap", [0, 2])
    @pytest.mark.parametrize("overrides", [{"depth": 3}, {"depth": 3, "fallback": None}])
    def test_a_fallback_that_follows_the_depth_is_written_out(self, client, tmp_path, cap, overrides):
        self._configure(tmp_path, f"[api]\nmax_time_limit_s = {cap}\n")
        overrides = overrides | {"time_limit_s": 1}
        brain, settings = build_brain_with_settings("threat", overrides, get_settings())
        used = brain._fallback.settings.model_dump(mode="json")
        assert settings["fallback"]["depth"] == 3
        assert settings["fallback"] == {k: used[k] for k in settings["fallback"]}
        assert used.keys() - settings["fallback"].keys() == {
            "defence_policy",
            "opening_book",
            "top_candidates",
        }
        assert self._played(client, "threat", overrides)["settings"] == settings
