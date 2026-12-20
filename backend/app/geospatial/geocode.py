"""Public place search via OpenStreetMap Nominatim (free, no key, attribution required)."""
from __future__ import annotations

import httpx
from pydantic import BaseModel, ConfigDict, Field

NOMINATIM = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "HedgeFundTerminal/1.0 (public satellite viewer)"
MAX_SPAN_DEG = 1.0
PUBLIC_PLACE_TYPES = {
    "city",
    "town",
    "village",
    "hamlet",
    "suburb",
    "island",
    "administrative",
    "county",
    "state",
    "municipality",
}


class GeocodeModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlaceMatch(GeocodeModel):
    name: str
    display_name: str
    place_type: str
    bbox: tuple[float, float, float, float]
    licence: str = "Data © OpenStreetMap contributors, ODbL 1.0"


class GeocodeResult(GeocodeModel):
    query: str
    results: list[PlaceMatch] = Field(default_factory=list)
    unavailable_reason: str | None = None


def _clamped_bbox(south: float, north: float, west: float, east: float, lat: float | None = None, lon: float | None = None) -> tuple[float, float, float, float]:
    lat_mid = (south + north) / 2
    lon_mid = (west + east) / 2
    if (east - west >= 180 or east < west) and lat is not None and lon is not None:
        # antimeridian-spanning regions report near-full-world bounds; center on the place point instead
        lat_mid, lon_mid = lat, lon
    lat_half = min((north - south) / 2, MAX_SPAN_DEG / 2)
    lon_half = min((east - west) / 2, MAX_SPAN_DEG / 2)
    west_out = max(lon_mid - lon_half, -180.0)
    east_out = min(lon_mid + lon_half, 180.0)
    south_out = max(lat_mid - lat_half, -90.0)
    north_out = min(lat_mid + lat_half, 90.0)
    return (west_out, south_out, east_out, north_out)


_cache: dict[str, tuple[float, GeocodeResult]] = {}
_CACHE_TTL_S = 600
_last_request_at = 0.0
_MIN_INTERVAL_S = 1.1


def _pace() -> None:
    import time

    global _last_request_at
    wait = _MIN_INTERVAL_S - (time.monotonic() - _last_request_at)
    if wait > 0:
        time.sleep(wait)
    _last_request_at = time.monotonic()


def search_places(query: str, limit: int = 5) -> GeocodeResult:
    query = query.strip()
    if len(query) < 2:
        return GeocodeResult(query=query, results=[], unavailable_reason="Type at least two characters to search.")
    import time

    cached = _cache.get(query.lower())
    if cached and time.monotonic() - cached[0] < _CACHE_TTL_S:
        return cached[1]
    try:
        _pace()
        response = httpx.get(
            NOMINATIM,
            params={"q": query, "format": "jsonv2", "limit": min(max(limit, 1), 10)},
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        response.raise_for_status()
        matches: list[PlaceMatch] = []
        for item in response.json():
            place_type = str(item.get("type") or item.get("category") or "")
            if place_type not in PUBLIC_PLACE_TYPES and item.get("addresstype") not in PUBLIC_PLACE_TYPES:
                continue
            box = item.get("boundingbox")
            if not (isinstance(box, list) and len(box) == 4):
                continue
            try:
                south, north, west, east = (float(value) for value in box)
            except (TypeError, ValueError):
                continue
            try:
                lat = float(item.get("lat")) if item.get("lat") is not None else None
                lon = float(item.get("lon")) if item.get("lon") is not None else None
            except (TypeError, ValueError):
                lat = lon = None
            matches.append(
                PlaceMatch(
                    name=str(item.get("name") or item.get("display_name", "").split(",")[0]),
                    display_name=str(item.get("display_name", "")),
                    place_type=place_type,
                    bbox=_clamped_bbox(south, north, west, east, lat, lon),
                )
            )
        deduped: list[PlaceMatch] = []
        seen: set[str] = set()
        for match in matches:
            if match.display_name in seen:
                continue
            seen.add(match.display_name)
            deduped.append(match)
        reason = None if deduped else "No public place matches this search."
        result = GeocodeResult(query=query, results=deduped, unavailable_reason=reason)
        if len(_cache) > 200:
            _cache.clear()
        _cache[query.lower()] = (time.monotonic(), result)
        return result
    except (httpx.HTTPError, ValueError) as exc:
        return GeocodeResult(query=query, results=[], unavailable_reason=f"Place search unavailable: {type(exc).__name__}.")
