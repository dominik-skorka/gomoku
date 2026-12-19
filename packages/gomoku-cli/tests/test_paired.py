"""Contracts for the resumable manual strength workflow."""

import hashlib
import io
import json
import zipfile
from dataclasses import asdict, replace
from pathlib import Path

import pytest
from gomoku_cli import match
from gomoku_cli import paired_actions as actions
from gomoku_cli.paired import Comparison, aggregate, digest, validate_batch

INPUTS = {
    "mode": "alphabeta",
    "python": "3.14.10t",
    "base": "a" * 40,
    "seed": "1",
    "batch": "1",
    "paired_games": "4",
    "threads_a": "1",
    "threads_b": "4",
}
CONFIG = Comparison.parse(INPUTS)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("mode", "random"),
        ("paired_games", "3"),
        ("batch", "0"),
        ("base", "origin/master"),
        ("threads_a", "65"),
        ("threads_b", "1,depth=8"),
        ("seed", "-1"),
        ("python", "3.13"),
    ],
)
def test_invalid_dispatch(field, bad):
    with pytest.raises(ValueError):
        Comparison.parse({**INPUTS, field: bad})


def test_global_pair_ids():
    c = Comparison.parse({**INPUTS, "paired_games": "300", "batch": "15", "mode": "both"})
    assert len(c.batches()) == 20
    for name in c.brains:
        assert [i for b, ids in c.batches().values() if b == name for i in ids] == list(range(150))
    assert replace(c, games=298).batches()["threat-135"][1] == range(135, 149)
    smoke = Comparison.parse({**INPUTS, "mode": "smoke"})
    assert actions.pending(smoke, {}, True) == ["alphabeta-0", "threat-0"]


def fixture():
    openings = []
    batches = {}
    for i in range(2):
        moves = [[i, j] for j in range(4)]
        moves = [cell for j, stone in enumerate(moves) for cell in (stone, [8, j])] + [[i, 4]]
        openings.append(moves[:7])
        games = [
            asdict(match.GameRecord(i, black, "a" if black else "b", "five in a row", moves, [1.0], [2.0]))
            for black in (True, False)
        ]
        key = f"alphabeta-{i}"
        batches[key] = {"key": key, "run": 3, "attempt": 1, "games": games, "checksum": digest(games)}
    manifest = {"openings": openings, "harness": "a" * 40}
    for b in batches.values():
        b["manifest"] = digest(manifest)
    return manifest, batches


def test_pooled_score_and_strict_boundary(monkeypatch):
    manifest, batches = fixture()
    games = [match.GameRecord(**g) for batch in batches.values() for g in batch["games"]]
    summary = match.summarize(games)
    result = aggregate(CONFIG, manifest, batches)["alphabeta"]
    assert result["summary_a"] == asdict(summary)
    assert result["elo_b_minus_a"] == 0 and result["summary_a"]["pairs"] == 2
    for high, passed in [(20, False), (19.999, True)]:
        monkeypatch.setattr(match, "summarize", lambda _, h=high: replace(summary, elo_high=h, elo_low=-8))
        r = aggregate(CONFIG, manifest, batches)["alphabeta"]
        assert (r["lower"], r["upper"], r["non_inferior"]) == (-high, 8, passed)
    with pytest.raises(ValueError):
        aggregate(CONFIG, manifest, {})


@pytest.mark.parametrize(
    ("key", "value"), [("winner", "b"), ("opening", 2), ("moves", []), ("a_ms", [-1]), ("a_is_black", False)]
)
def test_bad_record_even_with_valid_checksum(key, value):
    manifest, batches = fixture()
    batch = batches["alphabeta-0"]
    batch["games"][0][key] = value
    batch["checksum"] = digest(batch["games"])
    with pytest.raises(ValueError):
        validate_batch(batch, manifest, range(1))


@pytest.fixture
def source(monkeypatch):
    manifest, batches = fixture()
    plan = {
        "key": "plan",
        "run": 3,
        "attempt": 1,
        "manifest": manifest,
        "reviews": {"alphabeta": {"verdict": {"status": "PASS"}}},
        "batches": {},
    }
    run = {
        "event": "workflow_dispatch",
        "path": ".github/workflows/match.yml",
        "head_repository": {"full_name": "a/b"},
        "head_sha": manifest["harness"],
        "head_branch": "master",
        "run_attempt": 1,
        "status": "completed",
    }
    jobs = []
    artifacts = []
    blobs = {}
    for i, item in enumerate([plan, *batches.values()]):
        jobs.append({"name": "paired-" + item["key"], "conclusion": "success" if i < 2 else "failure"})
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("checkpoint.json", json.dumps(item))
        blob = buf.getvalue()
        blobs[f"artifacts/{i}/zip"] = blob
        artifacts.append(
            {
                "id": i,
                "size_in_bytes": len(blob),
                "expired": False,
                "name": "paired-3-1-" + item["key"],
                "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
            }
        )
    monkeypatch.setenv("GITHUB_REPOSITORY", "a/b")
    monkeypatch.setenv("GITHUB_REF_NAME", "master")
    monkeypatch.setattr(actions, "api", lambda path: json.dumps(run).encode() if path == "runs/3" else blobs[path])
    monkeypatch.setattr(actions, "pages", lambda path, key: jobs if key == "jobs" else artifacts)
    return manifest, batches, run, artifacts


def test_resume_preserves_completed_batch(source):
    manifest, batches, _, _ = source
    recovered = actions.recover(CONFIG, manifest, 3)["batches"]
    assert actions.pending(CONFIG, recovered, False) == ["alphabeta-1"]
    assert digest(recovered["alphabeta-0"]) == digest(batches["alphabeta-0"])
    recovered["alphabeta-1"] = batches["alphabeta-1"]
    assert aggregate(CONFIG, manifest, recovered) == aggregate(CONFIG, manifest, batches)


@pytest.mark.parametrize("case", ["duplicate", "missing", "expired", "digest", "manifest", "fork", "attempt"])
def test_fail_closed(source, case):
    manifest, _, run, artifacts = source
    if case == "duplicate":
        artifacts.append(artifacts[1])
    elif case == "missing":
        artifacts.pop(1)
    elif case == "expired":
        artifacts[1]["expired"] = True
    elif case == "digest":
        artifacts[1]["digest"] = "bad"
    elif case == "manifest":
        manifest["other"] = 1
    elif case == "fork":
        run["head_repository"]["full_name"] = "fork/b"
    else:
        run["run_attempt"] = 2
    with pytest.raises(ValueError):
        actions.recover(CONFIG, manifest, 3)


def test_workflow_contract():
    workflow = (Path(__file__).resolve().parents[3] / ".github/workflows/match.yml").read_text()
    for part in (
        "default: legacy",
        "github.event.label.name == 'match'",
        "--fail-if-weaker",
        "fail-fast: false",
        "max-parallel: 4",
        "retention-days: 14",
        "actions: read",
        "needs: [prepare, batch]",
    ):
        assert part in workflow


def test_resume_native_manifest_with_json_games(source):
    manifest, batches, _, _ = source
    manifest["openings"] = [[tuple(cell) for cell in line] for line in manifest["openings"]]
    restored = actions.recover(CONFIG, manifest, 3)
    assert restored["batches"]["alphabeta-0"] == batches["alphabeta-0"]


def test_free_threaded_build_with_gil_fails_both_modes(monkeypatch):
    import sys
    import sysconfig

    from gomoku_cli.match_worker import _runtime

    monkeypatch.setattr(sysconfig, "get_config_var", lambda name: 1)
    monkeypatch.setattr(sys, "_is_gil_enabled", lambda: True)
    version = ".".join(map(str, sys.version_info[:3]))
    for expected in [version, version + "t"]:
        with pytest.raises(ValueError, match="GIL"):
            _runtime(expected, {})


def test_failed_batch_keeps_only_diagnostics(tmp_path, monkeypatch):
    manifest, batches = fixture()
    monkeypatch.chdir(tmp_path)

    def invalid(*args, on_game, **kwargs):
        games = [match.GameRecord(**g) for g in batches["alphabeta-0"]["games"]]
        games[0].reason = "illegal move"
        on_game(games[0])
        return games

    monkeypatch.setattr(match, "play_schedule", invalid)
    with pytest.raises(ValueError, match="outcome"):
        actions.play(CONFIG, manifest, "alphabeta-0", 3)
    assert "illegal move" in Path("partial.jsonl").read_text()
    assert not Path("checkpoint.json").exists()


def test_play_deadline_precedes_batch_timeout():
    workflow = (Path(__file__).resolve().parents[3] / ".github/workflows/match.yml").read_text()
    batch = workflow.split("\n  batch:\n")[1].split("\n  aggregate:\n")[0]
    job, steps = batch.split("    steps:\n")
    assert "    timeout-minutes: 300\n" in job
    play, checkpoint, diagnostic = steps.split("      - uses: actions/upload-artifact@v4")
    play = play.split("      - ")[-1]
    assert "gomoku_cli.paired_actions play" in play
    assert "        timeout-minutes: 285\n" in play
    assert "continue-on-error" not in play
    assert "path: checkpoint.json" in checkpoint and "if:" not in checkpoint
    assert "if: failure()" in diagnostic and "path: partial.jsonl" in diagnostic
    for upload in (checkpoint, diagnostic):
        assert "retention-days: 14" in upload


def test_resume_ignores_timeout_diagnostic(source):
    manifest, batches, _, artifacts = source
    # The interrupted job supplied a diagnostic in place of its checkpoint.
    artifacts[-1] = {"name": "diagnostic-3-1-alphabeta-1"}
    recovered = actions.recover(CONFIG, manifest, 3)["batches"]
    assert recovered == {"alphabeta-0": batches["alphabeta-0"]}
    assert actions.pending(CONFIG, recovered, False) == ["alphabeta-1"]


def test_play_flushes_before_batch_completion(tmp_path, monkeypatch):
    manifest, batches = fixture()
    monkeypatch.chdir(tmp_path)
    expected = batches["alphabeta-0"]["games"]

    def complete(*args, on_game, **kwargs):
        games = [match.GameRecord(**g) for g in expected]
        for i, game in enumerate(games):
            on_game(game)
            lines = Path("partial.jsonl").read_text().splitlines()
            assert [json.loads(line) for line in lines] == expected[: i + 1]
            assert not Path("checkpoint.json").exists()
        return games

    monkeypatch.setattr(match, "play_schedule", complete)
    actions.play(CONFIG, manifest, "alphabeta-0", 3)
    checkpoint = json.loads(Path("checkpoint.json").read_text())
    assert checkpoint["games"] == expected
    validate_batch(checkpoint, manifest, range(1))
