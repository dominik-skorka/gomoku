"""Which build of the server is running."""

import os
from contextlib import suppress
from functools import cache
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version
from pathlib import Path

from gomoku_fastapi.schemas import EngineInfo


def package_version() -> str:
    """Version of the installed ``gomoku-fastapi`` package (its pyproject version)."""
    try:
        return installed_version("gomoku-fastapi")
    except PackageNotFoundError:  # running from a source tree that was never installed
        return "0+unknown"


def _revision() -> str:
    """The commit from ``GOMOKU_BUILD_REVISION``, else from the file that
    ``GOMOKU_BUILD_REVISION_FILE`` names (the image writes one), else
    ``unknown``."""
    revision = os.environ.get("GOMOKU_BUILD_REVISION", "").strip()
    file = os.environ.get("GOMOKU_BUILD_REVISION_FILE")
    if not revision and file:
        with suppress(OSError):
            revision = Path(file).read_text(encoding="utf-8").strip()
    return revision or "unknown"


@cache
def engine_info() -> EngineInfo:
    """The engine of this process; read once, because a build does not change."""
    return EngineInfo(name="gomoku", version=package_version(), revision=_revision())
