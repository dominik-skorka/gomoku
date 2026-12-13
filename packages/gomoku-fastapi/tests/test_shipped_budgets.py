"""Check the shipped profiles through both engine and API resolution."""

import tomllib
from pathlib import Path

import pytest
from gomoku.settings import ApiSettings, BrainSettings, GomokuSettings
from gomoku_brain import get_brain_from_settings, resolve_brain
from gomoku_fastapi.deps import build_brain, effective_brain_settings


@pytest.fixture
def shipped():
    with (Path(__file__).resolve().parents[3] / "gomoku.toml").open("rb") as stream:
        return tomllib.load(stream)


def _settings(data):
    # Avoid merging deleted test keys back from the working directory or environment.
    return GomokuSettings.model_construct(
        brains=BrainSettings(**data["brains"]), api=ApiSettings(**data.get("api", {}))
    )


@pytest.mark.parametrize("name", ["alphabeta", "alphabeta_depth_6"])
def test_shipped_alphabeta_limits(shipped, name):
    settings = _settings(shipped)
    assert settings.api.max_time_limit_s == 10
    assert resolve_brain(name, settings.brains)[1]["time_limit_s"] == 120
    assert get_brain_from_settings(name, settings.brains).settings.time_limit_s == 120
    assert effective_brain_settings(name, settings)[1]["time_limit_s"] == 10
    assert build_brain(name, None, settings).settings.time_limit_s == 10


@pytest.mark.parametrize(
    ("remove_depth", "remove_table", "expected_depth"),
    [(False, False, 5), (True, False, 5), (False, True, 5), (True, True, 4)],
)
def test_shipped_threat_budgets_and_depth(shipped, remove_depth, remove_table, expected_depth):
    alias = shipped["brains"]["threat"]
    if remove_depth:
        del alias["depth"]
    if remove_table:
        del alias["fallback"]
    settings = _settings(shipped)
    _, cli = resolve_brain("threat", settings.brains)
    _, api = effective_brain_settings("threat", settings)
    assert cli["pns_time_s"] == api["pns_time_s"] == 5
    assert api["fallback"]["time_limit_s"] == 10
    if not remove_table:
        assert cli["fallback"]["depth"] == api["fallback"]["depth"] == 5
        assert cli["fallback"]["time_limit_s"] == 0
    local = get_brain_from_settings("threat", settings.brains)
    server = build_brain("threat", None, settings)
    assert local._fallback.settings.depth == server._fallback.settings.depth == expected_depth
    assert local._fallback.settings.time_limit_s == 0
    assert server._fallback.settings.time_limit_s == 10
    assert local.settings.pns_time_s == server.settings.pns_time_s == 5


def test_explicit_fallback_depth_wins_when_depths_differ(shipped):
    shipped["brains"]["threat"]["depth"] = 7
    settings = _settings(shipped)
    assert get_brain_from_settings("threat", settings.brains)._fallback.settings.depth == 5
    assert build_brain("threat", None, settings)._fallback.settings.depth == 5
