"""GitHub Actions entry point for the manual paired mode of match.yml."""

import hashlib
import io
import json
import os
import subprocess
import sys
import zipfile
from dataclasses import asdict
from pathlib import Path
from typing import Any

from gomoku_cli import match, review
from gomoku_cli.paired import Comparison, Payload, aggregate, digest, number, validate_batch


def api(path: str) -> bytes:
    return subprocess.check_output(["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/{path}"])


def pages(path: str, key: str) -> list[Payload]:
    items = []
    for page in range(1, 10):
        data = json.loads(api(f"{path}?per_page=100&page={page}"))
        items.extend(data[key])
        if len(items) >= data["total_count"]:
            return items
    raise ValueError("Too many results")


def unpack(info: Payload) -> Payload:
    if info["expired"] or info["size_in_bytes"] > 32_000_000:
        raise ValueError("Expired or oversized checkpoint")
    archive = api(f"artifacts/{int(info['id'])}/zip")
    if info["digest"] != "sha256:" + hashlib.sha256(archive).hexdigest():
        raise ValueError("Artifact digest mismatch")
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        if z.namelist() != ["checkpoint.json"] or z.getinfo("checkpoint.json").file_size > 64_000_000:
            raise ValueError("Unexpected checkpoint format")
        return json.loads(z.read("checkpoint.json"))


def recover(config: Comparison, manifest: Payload, run_id: int, *, current: bool = False) -> Payload:
    """Only import immutable outputs from successful jobs of this exact workflow revision."""
    path = f"runs/{run_id}"
    run = json.loads(api(path))
    if (
        run["event"] != "workflow_dispatch"
        or run["path"] != ".github/workflows/match.yml"
        or run["head_repository"]["full_name"] != os.environ["GITHUB_REPOSITORY"]
        or run["head_sha"] != manifest["harness"]
        or run["head_branch"] != os.environ["GITHUB_REF_NAME"]
        or run["run_attempt"] != 1
        or (not current and run["status"] != "completed")
    ):
        raise ValueError("Incompatible source run")
    successful = {j["name"] for j in pages(path + "/jobs", "jobs") if j["conclusion"] == "success"}
    expected = config.batches()
    prefix = f"paired-{run_id}-1-"
    outputs = {}
    for info in pages(path + "/artifacts", "artifacts"):
        if not info["name"].startswith(prefix):
            continue
        key = info["name"][len(prefix) :]
        if key in outputs or key not in {"plan", *expected}:
            raise ValueError("Duplicate or unknown checkpoint")
        if f"paired-{key}" not in successful:
            continue
        payload = unpack(info)
        if payload["run"] != run_id or payload["attempt"] != 1 or payload["key"] != key:
            raise ValueError("Incorrect producer")
        outputs[key] = payload
    if "plan" not in outputs:
        raise ValueError("Missing successful plan")
    plan = outputs.pop("plan")
    if digest(plan["manifest"]) != digest(manifest):
        raise ValueError("Different comparison manifest")
    if set(plan["reviews"]) != set(config.brains) or any(
        item["verdict"]["status"] not in ("PASS", "WARN") for item in plan["reviews"].values()
    ):
        raise ValueError("Missing or failed review")
    for key in expected:
        if f"paired-{key}" in successful and key not in outputs:
            raise ValueError("Successful batch lost its artifact")
    batches = plan["batches"]
    for key, batch in outputs.items():
        if key in batches:
            raise ValueError("Duplicate batch")
        batches[key] = batch
    for key, batch in batches.items():
        if batch["key"] != key or key not in expected:
            raise ValueError("Invalid batch")
        validate_batch(batch, manifest, expected[key][1])
    return plan


def write_json(filename: str, data: Any) -> None:
    Path(filename).write_text(json.dumps(data, allow_nan=False))


def emit(variable: str, line: str) -> None:
    with Path(os.environ[variable]).open("a") as out:
        print(line, file=out)


def pending(config: Comparison, batches: Payload, first_smoke: bool) -> list[str]:
    return [
        key for key, (_, ids) in config.batches().items() if key not in batches and (not first_smoke or ids.start == 0)
    ]


def prepare(config: Comparison, inputs: dict[str, str], run_id: int) -> None:
    manifest = config.manifest()
    source = inputs.get("resume")
    if source:
        previous = recover(config, manifest, number(source, 1, 10**19 - 1))
        reviews = previous["reviews"]
        batches = previous["batches"]
    else:
        reviews = {}
        batches = {}
        for brain in config.brains:
            a, b = config.specs(brain)
            games = review.run_review(a, b, games=6, jobs=1, seed=config.seed)
            path = Path(f"review-{brain}.json")
            review.save_review(path, a, b, games)
            reviews[brain] = json.loads(path.read_text())
            verdict = reviews[brain]["verdict"]["status"]
            emit("GITHUB_STEP_SUMMARY", f"{brain} review **{verdict}**")
            if verdict == "FAIL":
                raise ValueError("Blunder gate failed")
    keys = pending(config, batches, inputs["mode"] == "smoke" and not source)
    write_json(
        "checkpoint.json",
        {
            "key": "plan",
            "run": run_id,
            "attempt": 1,
            "manifest": manifest,
            "reviews": reviews,
            "batches": batches,
            "source": source,
            "scheduled": keys,
        },
    )
    emit("GITHUB_OUTPUT", f"keys={json.dumps(keys)}")
    emit("GITHUB_STEP_SUMMARY", f"Reused {len(batches)} batches. Scheduled {len(keys)}.")


def play(config: Comparison, manifest: Payload, key: str, run_id: int) -> None:
    brain, ids = config.batches()[key]
    openings = [[tuple(cell) for cell in moves] for moves in manifest["openings"]]
    runtime = []

    def record_workers(a: match.Engine, b: match.Engine) -> None:
        for i, worker in enumerate((a, b)):
            if not worker.runtime or worker.runtime["settings"] != manifest["settings"][brain][i]:
                raise ValueError("Worker settings changed")
            runtime.append(worker.runtime)

    # Partial games are diagnostic evidence only. Recovery reads checkpoint.json.
    with Path("partial.jsonl").open("w") as stream:

        def save_game(record: match.GameRecord) -> None:
            print(json.dumps(asdict(record)), file=stream, flush=True)

        games = match.play_schedule(*config.specs(brain), openings, ids, on_workers=record_workers, on_game=save_game)
    raw = [asdict(game) for game in games]
    payload = {
        "key": key,
        "run": run_id,
        "attempt": 1,
        "manifest": digest(manifest),
        "checksum": digest(raw),
        "runtime": runtime,
        "image": os.getenv("ImageVersion"),  # noqa: SIM112 - GitHub runner variable
        "games": raw,
    }
    validate_batch(json.loads(json.dumps(payload)), manifest, ids)
    write_json("checkpoint.json", payload)


def main() -> None:
    inputs = json.loads(os.environ["MATCH_INPUTS"])
    config = Comparison.parse(inputs)
    os.environ["GOMOKU_MATCH_PYTHON"] = config.python
    run_id = int(os.environ["GITHUB_RUN_ID"])
    if os.environ["GITHUB_RUN_ATTEMPT"] != "1":
        raise ValueError("Use a new dispatch with the source run ID")
    stage = sys.argv[1]
    if stage == "prepare":
        prepare(config, inputs, run_id)
        return
    plan = json.loads(Path("plan/checkpoint.json").read_text())
    manifest = plan["manifest"]
    if stage == "play":
        play(config, manifest, os.environ["BATCH_KEY"], run_id)
        return
    plan = recover(config, manifest, run_id, current=True)
    batches = plan["batches"]
    missing = pending(config, batches, False)
    emit("GITHUB_STEP_SUMMARY", f"Validated {len(batches)} of {len(config.batches())} batches.")
    if missing:
        emit("GITHUB_STEP_SUMMARY", f"Missing {missing}. Resume from {run_id}.")
        if inputs["mode"] == "smoke" and not inputs.get("resume") and set(plan["scheduled"]) == set(batches):
            return
        raise ValueError("Incomplete comparison")
    results = aggregate(config, manifest, batches)
    write_json("combined.json", {"plan": plan, "results": results})
    for brain, result in results.items():
        emit(
            "GITHUB_STEP_SUMMARY",
            f"### {brain}\n\n```json\n"
            + json.dumps({k: v for k, v in result.items() if k != "games"}, indent=2)
            + "\n```",
        )


if __name__ == "__main__":
    main()
