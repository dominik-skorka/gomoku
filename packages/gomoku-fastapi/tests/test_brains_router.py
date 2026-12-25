"""``GET /v1/brains`` lists registered brains and their settings schemas;
``GET /v1/brains/{name}/settings`` returns the settings a brain plays with."""

import pytest
from gomoku_fastapi.build import engine_info, package_version
from gomoku_fastapi.deps import reset_settings_cache


class TestListBrains:
    def test_returns_all_built_in_brains(self, client):
        response = client.get("/v1/brains")
        assert response.status_code == 200
        names = {b["name"] for b in response.json()["brains"]}
        # The built-in registry must include all six brains.  Tests don't
        # need to lock in ordering because the endpoint sorts by name.
        assert {"random", "minimax", "negamax", "alphabeta", "threat", "mcts"} <= names

    def test_settings_schema_is_valid_json_schema(self, client):
        """Each brain entry must include a JSON Schema that a UI can use to
        render a form.  We don't validate the whole schema spec here —
        just check the basic shape so a regression in pydantic's
        ``model_json_schema`` would be caught."""
        response = client.get("/v1/brains")
        for entry in response.json()["brains"]:
            schema = entry["settings_schema"]
            assert isinstance(schema, dict)
            # Pydantic-generated schemas always have one of these top-level keys.
            assert "type" in schema or "properties" in schema or "$ref" in schema

    def test_alphabeta_schema_includes_depth(self, client):
        """Spot-check: a known brain knob should appear in the schema —
        otherwise a UI rendering this would silently miss settings."""
        response = client.get("/v1/brains")
        ab = next(b for b in response.json()["brains"] if b["name"] == "alphabeta")
        assert "depth" in ab["settings_schema"]["properties"]

    def test_response_sorted_by_name(self, client):
        """Stable ordering matters for clients that diff the list — they
        shouldn't see spurious changes when the dict iteration order
        of ``BRAINS`` shifts."""
        response = client.get("/v1/brains")
        names = [b["name"] for b in response.json()["brains"]]
        assert names == sorted(names)


class TestBrainSettings:
    def test_built_in_brain_has_its_defaults(self, client):
        response = client.get("/v1/brains/negamax/settings")
        assert response.status_code == 200
        body = response.json()
        del body["engine"]  # TestEngine
        assert body == {
            "name": "negamax",
            "type": "negamax",
            "settings": {"depth": 3, "evaluator": "pattern", "move_generator": "radius", "time_limit_s": 10.0},
        }

    def test_alias_values_win_over_defaults(self, client, tmp_path):
        (tmp_path / "gomoku.toml").write_text('[brains.alphabeta]\ntype = "alphabeta"\ndepth = 2\nvcf_depth = 20\n')
        reset_settings_cache()
        body = client.get("/v1/brains/alphabeta/settings").json()
        assert body["type"] == "alphabeta"
        assert body["settings"]["depth"] == 2
        assert body["settings"]["vcf_depth"] == 20
        # What the alias leaves out is the brain's default.
        assert body["settings"]["lmr"] is False

    def test_named_alias_resolves_to_its_type(self, client, tmp_path):
        (tmp_path / "gomoku.toml").write_text('[brains.fast_ab]\ntype = "alphabeta"\ndepth = 1\n')
        reset_settings_cache()
        body = client.get("/v1/brains/fast_ab/settings").json()
        assert body["name"] == "fast_ab"
        assert body["type"] == "alphabeta"
        assert body["settings"]["depth"] == 1

    def test_server_time_cap_is_applied(self, client, monkeypatch):
        monkeypatch.setenv("GOMOKU_API__MAX_TIME_LIMIT_S", "3")
        reset_settings_cache()
        settings = client.get("/v1/brains/alphabeta/settings").json()["settings"]
        # 0 means unlimited for alpha-beta, so the server's cap replaces it.
        assert settings["time_limit_s"] == 3.0
        threat = client.get("/v1/brains/threat/settings").json()["settings"]
        assert threat["pns_time_s"] == 3.0
        assert threat["time_limit_s"] == 3.0

    def test_keys_match_the_settings_schema(self, client):
        schema = next(b for b in client.get("/v1/brains").json()["brains"] if b["name"] == "threat")["settings_schema"]
        settings = client.get("/v1/brains/threat/settings").json()["settings"]
        assert set(settings) == set(schema["properties"])

    def test_unknown_brain_is_404(self, client):
        response = client.get("/v1/brains/nope/settings")
        assert response.status_code == 404
        assert response.json()["detail"]["error"] == "unknown_brain"


class TestEngine:
    @pytest.fixture(autouse=True)
    def _read_the_build_again(self, monkeypatch):
        monkeypatch.delenv("GOMOKU_BUILD_REVISION", raising=False)
        monkeypatch.delenv("GOMOKU_BUILD_REVISION_FILE", raising=False)
        engine_info.cache_clear()
        yield
        engine_info.cache_clear()

    def test_every_brain_and_alias_names_the_engine(self, client, tmp_path, monkeypatch):
        (tmp_path / "gomoku.toml").write_text('[brains.quick]\ntype = "alphabeta"\ndepth = 1\n')
        reset_settings_cache()
        monkeypatch.setenv("GOMOKU_BUILD_REVISION", "0123abc")
        names = [b["name"] for b in client.get("/v1/brains").json()["brains"]]
        for name in [*names, "quick"]:
            engine = client.get(f"/v1/brains/{name}/settings").json()["engine"]
            assert engine == {"name": "gomoku", "version": package_version(), "revision": "0123abc"}

    @pytest.mark.parametrize(
        ("variable", "file", "revision"),
        [
            ("0123abc", "4567def\n", "0123abc"),
            ("", "4567def\n", "4567def"),
            (None, "4567def-dirty", "4567def-dirty"),
            (None, "", "unknown"),
            (None, None, "unknown"),
        ],
    )
    def test_the_commit_comes_from_the_variable_or_the_file(
        self, client, tmp_path, monkeypatch, variable, file, revision
    ):
        path = tmp_path / "REVISION"
        monkeypatch.setenv("GOMOKU_BUILD_REVISION_FILE", str(path))
        if file is not None:
            path.write_text(file)
        if variable is not None:
            monkeypatch.setenv("GOMOKU_BUILD_REVISION", variable)
        assert client.get("/v1/brains/random/settings").json()["engine"]["revision"] == revision

    def test_without_variables_the_commit_is_unknown(self, client):
        assert client.get("/v1/brains/random/settings").json()["engine"]["revision"] == "unknown"


class TestCheckSettings:
    """``POST /v1/brains/{name}/settings`` (#258)."""

    TOML = """
[api]
max_time_limit_s = 2.0
[brains.quick]
type = "alphabeta"
depth = 1
defence_policy = "constrained"
[brains.threat]
type = "threat"
[brains.threat.fallback]
depth = 2
[brains.broken]
type = "alphabeta"
depth = 99
"""

    @pytest.fixture(autouse=True)
    def _toml(self, client, tmp_path):
        (tmp_path / "gomoku.toml").write_text(self.TOML)
        reset_settings_cache()

    @staticmethod
    def _check(client, name, overrides):
        return client.post(f"/v1/brains/{name}/settings", json={"brain_overrides": overrides})

    @pytest.mark.parametrize(
        ("name", "overrides"),
        [
            ("random", None),
            ("minimax", {"depth": 1}),
            ("negamax", {"depth": 1}),
            ("alphabeta", {"depth": 1}),
            ("mcts", {"iterations": 10}),
            ("quick", {"time_limit_s": 30}),
            ("threat", {"depth": 1, "fallback": None}),
            ("threat", {"depth": 1, "fallback": {"depth": 1, "time_limit_s": 30}}),
        ],
    )
    def test_says_what_a_move_would_report(self, client, name, overrides):
        response = self._check(client, name, overrides)
        assert response.status_code == 200, response.text
        checked = response.json()
        move = {"board": {"size": 9}, "side_to_move": 1, "brain": name, "brain_overrides": overrides}
        played = client.post("/v1/move", json=move).json()
        assert checked == {
            "name": name,
            "type": played["brain"],
            "settings": played["settings"],
            "engine": played["engine"],
        }
        # What a move reports, a saved game holds and asks about later.
        assert self._check(client, name, checked["settings"]).json() == checked

    @pytest.mark.parametrize(
        ("name", "overrides", "fields"),
        [
            ("alphabeta", {"gone": 1, "depth": 99}, ["depth", "gone"]),
            ("quick", {"type": "threat"}, ["type"]),
            ("quick", {"evaluator": "x", "move_generator": "x"}, ["evaluator", "move_generator"]),
            ("threat", {"fallback": {"depth": None}}, ["fallback.depth"]),
            ("threat", {"threats": {"own": {"gone": True}}}, ["threats.own.gone"]),
            (
                "threat",
                {"defence_policy": "fixed", "fallback": {"top_candidates": 9}},
                ["defence_policy", "fallback.top_candidates"],
            ),
        ],
    )
    def test_names_every_setting_that_does_not_fit(self, client, name, overrides, fields):
        response = self._check(client, name, overrides)
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["error"] == "invalid_brain_overrides"
        assert sorted(detail.pop("fields")) == fields
        # A move with them is refused in the same words, without the list.
        move = {"board": {"size": 9}, "side_to_move": 1, "brain": name, "brain_overrides": overrides}
        assert client.post("/v1/move", json=move).json()["detail"] == detail

    def test_what_it_cannot_answer(self, client):
        assert self._check(client, "nope", {}).status_code == 404
        broken = self._check(client, "broken", {"depth": 1})
        assert broken.status_code == 422
        assert broken.json()["detail"]["error"] == "brain_resolution_failed"
        assert "fields" not in broken.json()["detail"]
        assert client.post("/v1/brains/quick/settings", json={"depth": 1}).status_code == 422

    def test_builds_no_brain(self, client, monkeypatch):
        def fail(*_args, **_kwargs):
            raise AssertionError("no brain is needed to check settings")

        monkeypatch.setattr("gomoku_brain.alphabeta.AlphaBetaBrain.__init__", fail)
        assert self._check(client, "quick", {"depth": 2}).status_code == 200
