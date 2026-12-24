"""``compose.yaml`` names the commit of gomoku-rs twice: to build it and to tell it."""

import re
from pathlib import Path

COMPOSE = Path(__file__).parents[3] / "compose.yaml"


def test_the_rust_server_is_told_the_commit_it_is_built_from():
    text = COMPOSE.read_text(encoding="utf-8")
    built = re.findall(r"gomoku-rs\.git#([0-9a-f]{40})\}", text)
    told = re.findall(r"REVISION: \$\{GOMOKU_RS_REVISION:-\$\{GOMOKU_RS_CONTEXT:-([0-9a-f]{40})\}\}", text)
    assert len(built) == 1
    assert told == built
