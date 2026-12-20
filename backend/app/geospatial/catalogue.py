"""Read-only AOI and dated Sentinel-2 scene catalogue for the terminal."""
from __future__ import annotations

import datetime as dt
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

EARTH_SEARCH = "https://earth-search.aws.element84.com/v1"
ROTTERDAM_BBOX = (4.3, 51.8, 4.6, 52.0)


class CatalogueModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AOI(CatalogueModel):
    place_id: str
    name: str
    place_type: str
    geometry_version: int = Field(ge=1)
    geometry: dict[str, Any]
    bbox: tuple[float, float, float, float]
    country: str | None = None
    region: str | None = None


class SceneAsset(CatalogueModel):
    key: str
    href: str
    media_type: str | None = None
    roles: list[str] = Field(default_factory=list)


class SceneRecord(CatalogueModel):
    observation_id: str
    place_id: str
    provider: str
    catalog_url: str
    collection: str
    item_id: str
    observation_time: AwareDatetime
    publication_time: AwareDatetime | None = None
    availability_time: AwareDatetime | None = None
    ingestion_time: AwareDatetime
    first_known_time: AwareDatetime
    sensor_class: str
    measurement_class: str
    native_resolution_m: float | None = None
    cloud_fraction: float | None = Field(default=None, ge=0, le=1)
    processing_baseline: str | None = None
    license: str | None = None
    access_tier: str
    assets: list[SceneAsset]
    query: dict[str, Any]
    warnings: list[str] = Field(default_factory=list)
    unavailable_reasons: list[str] = Field(default_factory=list)


class SceneCatalogue(CatalogueModel):
    place: AOI
    date_from: dt.date
    date_to: dt.date
    scenes: list[SceneRecord]
    unavailable_reason: str | None = None


class SceneCompare(CatalogueModel):
    place: AOI
    before: SceneRecord | None = None
    after: SceneRecord | None = None
    warnings: list[str] = Field(default_factory=list)
    unavailable_reason: str | None = None


def bbox_polygon(bbox: tuple[float, float, float, float]) -> dict[str, Any]:
    west, south, east, north = bbox
    return {
        "type": "Polygon",
        "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]],
    }


def bbox_aoi(place_id: str, name: str, place_type: str, bbox: tuple[float, float, float, float], country: str, region: str, version: int = 1) -> AOI:
    return AOI(
        place_id=place_id,
        name=name,
        place_type=place_type,
        geometry_version=version,
        geometry=bbox_polygon(bbox),
        bbox=bbox,
        country=country,
        region=region,
    )


AOIS = {
    "rotterdam-port": bbox_aoi("place:rotterdam-port", "Rotterdam port", "port", ROTTERDAM_BBOX, "NL", "South Holland"),
    "rotterdam-city": bbox_aoi("place:rotterdam-city", "Rotterdam city", "city", (4.35, 51.85, 4.60, 52.05), "NL", "South Holland"),
}


def get_aoi(place_id: str) -> AOI:
    key = place_id.removeprefix("place:")
    try:
        return AOIS[key]
    except KeyError as exc:
        raise ValueError(f"Unknown place: {place_id}") from exc


def _as_datetime(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _scene(feature: dict[str, Any], aoi: AOI, query: dict[str, Any]) -> SceneRecord:
    props = feature.get("properties", {})
    observed = _as_datetime(props.get("datetime"))
    if observed is None:
        raise ValueError("STAC item has no observation datetime")
    created = _as_datetime(props.get("created"))
    updated = _as_datetime(props.get("updated"))
    assets: list[SceneAsset] = []
    for key in ("visual", "red", "green", "blue", "nir", "scl"):
        asset = feature.get("assets", {}).get(key)
        if asset and isinstance(asset.get("href"), str) and asset["href"].startswith("https://"):
            assets.append(SceneAsset(key=key, href=asset["href"], media_type=asset.get("type"), roles=asset.get("roles", [])))
    cloud = props.get("eo:cloud_cover")
    cloud_fraction = float(cloud) / 100 if cloud is not None else None
    unavailable_reasons: list[str] = []
    if cloud_fraction is not None and cloud_fraction >= 0.7:
        unavailable_reasons.append("Cloud cover obscures most of the scene.")
    if created is None:
        unavailable_reasons.append("Publication time is missing.")
    if not any(link.get("rel") == "license" for link in feature.get("links", [])):
        unavailable_reasons.append("License evidence is missing.")
    visual = feature.get("assets", {}).get("visual", {})
    resolution = visual.get("gsd") or 10
    if resolution is None or float(resolution) > 30:
        unavailable_reasons.append("Native resolution is insufficient for this AOI workflow.")
    if not any(asset.key == "visual" for asset in assets):
        unavailable_reasons.append("No anonymous visual asset is available.")
    read_time = dt.datetime.now(dt.timezone.utc)
    return SceneRecord(
        observation_id=f"geo:{aoi.place_id}:{feature['id']}",
        place_id=aoi.place_id,
        provider="earth-search-aws-v1",
        catalog_url=EARTH_SEARCH,
        collection=feature.get("collection", "sentinel-2-l2a"),
        item_id=feature["id"],
        observation_time=observed,
        publication_time=created,
        availability_time=updated,
        ingestion_time=read_time,
        first_known_time=read_time,
        sensor_class="optical",
        measurement_class="reflectance",
        native_resolution_m=10,
        cloud_fraction=cloud_fraction,
        processing_baseline=props.get("s2:processing_baseline"),
        license="Sentinel data legal notice",
        access_tier="public",
        assets=assets,
        query=query,
        warnings=["Scene footprint may exceed the AOI; rendering clips to the AOI window."],
        unavailable_reasons=unavailable_reasons,
    )


def search_scenes(place_id: str, date_from: dt.date, date_to: dt.date, limit: int = 24, max_pages: int = 1) -> SceneCatalogue:
    return search_scenes_for_aoi(get_aoi(place_id), date_from, date_to, limit, max_pages)


def search_scenes_for_aoi(aoi: AOI, date_from: dt.date, date_to: dt.date, limit: int = 24, max_pages: int = 1) -> SceneCatalogue:
    query: dict[str, Any] = {
        "collections": ["sentinel-2-l2a"],
        "bbox": list(aoi.bbox),
        "datetime": f"{date_from.isoformat()}T00:00:00Z/{date_to.isoformat()}T23:59:59Z",
        "limit": min(max(limit, 1), 50),
        "sortby": [{"field": "properties.datetime", "direction": "desc"}],
    }
    try:
        method = "POST"
        url = f"{EARTH_SEARCH}/search"
        body: dict[str, Any] | None = query
        features: list[dict[str, Any]] = []
        for _page in range(min(max(max_pages, 1), 4)):
            if method == "POST":
                response = httpx.post(url, json=body, timeout=20)
            else:
                response = httpx.get(url, timeout=20)
            response.raise_for_status()
            payload = response.json()
            features.extend(payload.get("features", []))
            if len(features) >= limit:
                break
            next_link = next((link for link in payload.get("links", []) if link.get("rel") == "next"), None)
            href = next_link.get("href") if isinstance(next_link, dict) else None
            if not isinstance(href, str) or urlparse(href).netloc != urlparse(EARTH_SEARCH).netloc:
                break
            method = str(next_link.get("method", "GET")).upper()
            body = next_link.get("body") if method == "POST" else None
            url = href
        scenes = [_scene(feature, aoi, query) for feature in features[:limit]]
        return SceneCatalogue(place=aoi, date_from=date_from, date_to=date_to, scenes=scenes, unavailable_reason=None if scenes else "No Sentinel-2 scene intersects this date range.")
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        return SceneCatalogue(place=aoi, date_from=date_from, date_to=date_to, scenes=[], unavailable_reason=f"Earth Search unavailable: {type(exc).__name__}.")


COMPARISON_CLOUD_LIMIT = 0.5


def compare_scenes(place_id: str, before: dt.date, after: dt.date, allow_nearest: bool = False) -> SceneCompare:
    return compare_scenes_for_aoi(get_aoi(place_id), before, after, allow_nearest)


def compare_scenes_for_aoi(aoi: AOI, before: dt.date, after: dt.date, allow_nearest: bool = False) -> SceneCompare:
    """Compare two explicit dates. An exact-date scene is used when one passes the cloud
    quality limit; otherwise the date is reported as missing or quality-rejected and left
    empty unless the caller opts in to nearest-date substitution."""
    if before > after:
        raise ValueError("before date must not be later than after date")
    catalogue = search_scenes_for_aoi(
        aoi,
        before - dt.timedelta(days=30),
        after + dt.timedelta(days=30),
        limit=200,
        max_pages=4,
    )
    scenes = sorted(catalogue.scenes, key=lambda item: item.observation_time)
    hit_cap = len(catalogue.scenes) >= 200

    def fill_exact(target: dt.date) -> None:
        """When the wide window hit the scene cap, older dates may be truncated away;
        confirm a missing exact date with a narrow targeted search."""
        if not hit_cap or any(scene.observation_time.date() == target for scene in scenes):
            return
        narrow = search_scenes_for_aoi(aoi, target, target + dt.timedelta(days=1), limit=50, max_pages=2)
        for scene in narrow.scenes:
            if scene.observation_time.date() == target and all(scene.item_id != existing.item_id for existing in scenes):
                scenes.append(scene)
        scenes.sort(key=lambda item: item.observation_time)

    def low_cloud(scene: SceneRecord) -> bool:
        return scene.cloud_fraction is not None and scene.cloud_fraction < COMPARISON_CLOUD_LIMIT

    def exact_pick(target: dt.date) -> tuple[SceneRecord | None, str | None]:
        exact = [scene for scene in scenes if scene.observation_time.date() == target]
        if not exact:
            return None, "missing"
        usable = [scene for scene in exact if low_cloud(scene)]
        if usable:
            return min(usable, key=lambda scene: scene.cloud_fraction or 0), None
        return None, "quality"

    def nearest_pick(target: dt.date) -> SceneRecord | None:
        other_dates = [scene for scene in scenes if scene.observation_time.date() != target]
        if not other_dates:
            return None
        def score(scene: SceneRecord) -> tuple[int, float]:
            distance = abs((scene.observation_time.date() - target).days)
            cloud = scene.cloud_fraction if scene.cloud_fraction is not None else 1.0
            return (distance, cloud)
        usable = [scene for scene in other_dates if low_cloud(scene)]
        return min(usable or other_dates, key=score)

    warnings = list(catalogue.scenes[0].warnings if catalogue.scenes else [])
    substituted: dict[str, str] = {}

    def pick(target: dt.date) -> SceneRecord | None:
        fill_exact(target)
        scene, rejection = exact_pick(target)
        if scene is not None:
            return scene
        if not allow_nearest:
            if rejection == "missing":
                warnings.append(f"No Sentinel-2 observation exists on {target.isoformat()}; the date is left empty rather than substituted.")
            else:
                warnings.append(f"Scenes on {target.isoformat()} are rejected for cloud cover above the quality limit; the date is left empty rather than substituted.")
            return None
        nearest = nearest_pick(target)
        if nearest is not None:
            substituted[target.isoformat()] = nearest.observation_time.date().isoformat()
            reason = "no observation exists" if rejection == "missing" else "the exact scenes are cloud-rejected"
            warnings.append(f"For {target.isoformat()} {reason}; the nearest observation {nearest.observation_time.date().isoformat()} is shown because nearest-date substitution is enabled.")
        return nearest

    selected_before = pick(before)
    selected_after = pick(after)
    if selected_before is None or selected_after is None:
        warnings.append("A usable scene is missing for one or both requested dates; comparison is incomplete.")
    if selected_before is not None and selected_after is not None:
        if selected_before.collection != selected_after.collection:
            warnings.append("Collections differ; compare only with explicit user acknowledgement.")
        if selected_before.observation_time >= selected_after.observation_time:
            warnings.append("Selected observations are not time-ordered; interpret the pair as a misaligned comparison.")
    return SceneCompare(place=catalogue.place, before=selected_before, after=selected_after, warnings=warnings, unavailable_reason=catalogue.unavailable_reason if not scenes else None)
