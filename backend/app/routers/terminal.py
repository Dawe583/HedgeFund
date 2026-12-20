"""Read-only terminal contract surface.

T0 exposes only the frozen synthetic fixture pack. That is enough to put the
canonical objects in the OpenAPI document — and therefore in the generated
browser types — without turning contracts into a premature market-data API.
"""

from __future__ import annotations

import json
from pathlib import Path

from datetime import date
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app.geospatial.catalogue import AOI, SceneCatalogue, SceneCompare, compare_scenes, get_aoi, search_scenes
from app.geospatial.render import render_scene
from app.schemas_terminal import TerminalFixturePack

router = APIRouter(tags=["terminal"])

FIXTURE_PATH = (
    Path(__file__).resolve().parents[3] / "fixtures" / "terminal" / "t0-contracts.json"
)


@router.get("/api/terminal/contracts/t0-fixture", response_model=TerminalFixturePack)
def read_t0_fixture() -> TerminalFixturePack:
    """The synthetic public-CI fixture pack, exactly as committed."""
    return TerminalFixturePack.model_validate(json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))


@router.get("/api/terminal/geospatial/places", response_model=list[AOI])
def read_places() -> list[AOI]:
    from app.geospatial.catalogue import AOIS

    return list(AOIS.values())


@router.get("/api/terminal/geospatial/scenes", response_model=SceneCatalogue)
def read_scenes(
    place_id: str = "rotterdam-port",
    date_from: date = Query(...),
    date_to: date = Query(...),
) -> SceneCatalogue:
    if date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from must not be later than date_to")
    return search_scenes(place_id, date_from, date_to)


@router.get("/api/terminal/geospatial/compare", response_model=SceneCompare)
def compare_scene_dates(
    place_id: str = "rotterdam-port",
    before: date = Query(...),
    after: date = Query(...),
) -> SceneCompare:
    if before > after:
        raise HTTPException(status_code=422, detail="before must not be later than after")
    return compare_scenes(place_id, before, after)


@router.get("/api/terminal/geospatial/render")
def render_scene_window(
    item_id: str,
    asset_key: str = "visual",
    bbox: str = Query("4.3,51.8,4.6,52.0"),
    width: int = Query(960, ge=256, le=1600),
    height: int = Query(540, ge=256, le=1200),
) -> Response:
    try:
        bounds = tuple(float(value) for value in bbox.split(","))
        if len(bounds) != 4:
            raise ValueError
        payload = render_scene(item_id, asset_key, bounds, width, height)
    except (ValueError, KeyError) as exc:
        raise HTTPException(status_code=422, detail="Invalid scene render request") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content=payload, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=300"})
