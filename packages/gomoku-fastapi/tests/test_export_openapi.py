"""``scripts/export_openapi.py`` writes the document that gomoku-web copies."""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[3] / "scripts" / "export_openapi.py"


def test_writes_the_v1_document(tmp_path: Path) -> None:
    out = tmp_path / "v1.json"
    subprocess.run([sys.executable, str(SCRIPT), str(out)], check=True, capture_output=True, timeout=120)
    doc = json.loads(out.read_text())
    assert "/v1/move" in doc["paths"]
    # Left out, so that a release alone does not change gomoku-web's copy.
    assert "version" not in doc["info"]
