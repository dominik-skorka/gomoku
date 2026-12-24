"""``GET /v1/brains`` — registered brains, their settings schemas and their effective settings."""

from typing import Annotated, Any, cast

from fastapi import APIRouter, HTTPException
from fastapi import Path as PathParam
from gomoku_brain import BRAINS

from gomoku_fastapi.build import engine_info
from gomoku_fastapi.deps import OverridesRefused, SettingsDep, effective_brain_settings, played_settings
from gomoku_fastapi.schemas import BrainInfo, BrainSettingsRequest, BrainSettingsResponse, BrainsResponse
from gomoku_fastapi.server_only import public_schema

router = APIRouter(tags=["brains"])


@router.get(
    "/brains",
    response_model=BrainsResponse,
    summary="List brains and their settings schemas",
)
async def list_brains() -> BrainsResponse:
    """Return one entry per brain in :data:`gomoku_brain.BRAINS`.

    Each entry includes the brain's *settings JSON Schema* so a UI can
    auto-render a configuration form without hard-coding the per-brain
    knob list (depth, ``vcf_depth``, exploration, …).  Settings only the
    server's configuration may set (file paths such as ``opening_book``)
    are not listed.
    """
    items = [
        BrainInfo(
            name=spec.name,
            settings_schema=public_schema(spec.settings_cls),
        )
        for spec in sorted(BRAINS.values(), key=lambda s: s.name)
    ]
    return BrainsResponse(brains=items)


@router.get(
    "/brains/{name}/settings",
    response_model=BrainSettingsResponse,
    summary="The settings a brain plays with on this server",
    responses={
        404: {"description": "Unknown brain name or alias."},
        422: {"description": "The server's configuration for this alias is invalid."},
    },
)
async def get_brain_settings(
    name: Annotated[str, PathParam(description="Registry name or ``[brains.<name>]`` alias.")],
    settings: SettingsDep,
) -> BrainSettingsResponse:
    """Return every setting a move with *name* uses when the request sends
    no ``brain_overrides``.

    The schema from ``GET /v1/brains`` gives each setting's built-in
    default; this server may play differently (a ``[brains.<name>]``
    alias in ``gomoku.toml``, the ``[api].max_time_limit_s`` cap).  A
    client that lets users override settings can show these values as
    the baseline the overrides change.  ``engine`` says which program and
    commit these settings belong to, e.g. for a saved game.
    """
    brain_type, values = effective_brain_settings(name, settings)
    return BrainSettingsResponse(name=name, type=brain_type, settings=values, engine=engine_info())


@router.post(
    "/brains/{name}/settings",
    response_model=BrainSettingsResponse,
    summary="Whether a brain can play with given settings",
    responses={
        404: {"description": "Unknown brain name or alias."},
        422: {
            "description": (
                "The settings are not valid here: ``detail.fields`` names them, with dots for nested ones.  "
                "Also for an invalid body or alias, without ``fields``."
            )
        },
    },
)
async def post_brain_settings(
    name: Annotated[str, PathParam(description="Registry name or ``[brains.<name>]`` alias.")],
    request: BrainSettingsRequest,
    settings: SettingsDep,
) -> BrainSettingsResponse:
    """Say what a move with these ``brain_overrides`` would be played with,
    for example with the settings of a saved game.

    No move is searched, and nothing is changed or stored on the server.
    ``settings`` are those ``POST /v1/move`` would report: unlike ``GET``,
    with the ``fallback`` of a ``threat`` brain always written out.
    """
    try:
        brain_type, _, values = played_settings(name, request.brain_overrides, settings)
    except OverridesRefused as exc:
        detail = {**cast("dict[str, Any]", exc.detail), "fields": exc.fields}
        raise HTTPException(status_code=exc.status_code, detail=detail) from exc
    return BrainSettingsResponse(name=name, type=brain_type, settings=values, engine=engine_info())
