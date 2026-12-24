"""Write the OpenAPI document of one API version to a file.

gomoku-web keeps a copy and generates the page's TypeScript types from it, so
the page never needs a running server to build.  After a change of the API:

    uv run python scripts/export_openapi.py ../gomoku-web/openapi/v1.json

The contract itself is guarded here, by
packages/gomoku-fastapi/tests/test_api_contract.py.
"""

import argparse
import json
from pathlib import Path

from fastapi.testclient import TestClient
from gomoku_fastapi.main import create_app


def render(version: str) -> str:
    with TestClient(create_app()) as client:
        response = client.get(f"/{version}/openapi.json")
        response.raise_for_status()
        doc = response.json()
    # info.version is the server package version; it changes on every
    # release without changing the contract, so it is left out of the file.
    doc.get("info", {}).pop("version", None)
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="file to write")
    parser.add_argument("--version", default="v1")
    args = parser.parse_args()
    args.out.write_text(render(args.version))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
