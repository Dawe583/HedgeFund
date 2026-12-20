import datetime as dt

from app.geospatial.geocode import search_places
from tests.test_geospatial_catalogue import feature, patch_search


def nominatim_item(name, box, place_type="city"):
    return {
        "name": name,
        "display_name": f"{name}, Example Country",
        "type": place_type,
        "category": "boundary",
        "addresstype": place_type,
        "boundingbox": box,
        "lat": "0",
        "lon": "0",
    }


def patch_nominatim(monkeypatch, items):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return items

    def fake_get(url, params=None, headers=None, timeout=None):
        assert headers and "User-Agent" in headers
        return Response()

    monkeypatch.setattr("app.geospatial.geocode.httpx.get", fake_get)


def test_geocode_returns_public_place_with_bbox(monkeypatch):
    patch_nominatim(monkeypatch, [nominatim_item("Rotterdam", ["51.86", "51.99", "4.37", "4.60"])])

    result = search_places("rotterdam")

    assert result.unavailable_reason is None
    assert len(result.results) == 1
    match = result.results[0]
    assert match.name == "Rotterdam"
    west, south, east, north = match.bbox
    assert west < east and south < north
    assert abs(west - 4.37) < 0.01
    assert "OpenStreetMap" in match.licence


def test_geocode_rejects_non_place_results(monkeypatch):
    patch_nominatim(monkeypatch, [nominatim_item("Some Bakery", ["51.9", "51.91", "4.4", "4.41"], place_type="bakery")])

    result = search_places("some bakery")

    assert result.results == []
    assert result.unavailable_reason == "No public place matches this search."


def test_geocode_clamps_oversized_regions(monkeypatch):
    patch_nominatim(monkeypatch, [nominatim_item("Bigland", ["-10.0", "10.0", "-20.0", "20.0"], place_type="state")])

    result = search_places("bigland")

    west, south, east, north = result.results[0].bbox
    assert east - west <= 1.0
    assert north - south <= 1.0


def test_geocode_short_query_shortcircuits():
    result = search_places("x")
    assert result.unavailable_reason is not None
    assert result.results == []


def test_geocode_provider_failure_is_reported(monkeypatch):
    import httpx

    def failing_get(url, params=None, headers=None, timeout=None):
        raise httpx.ConnectError("down")

    monkeypatch.setattr("app.geospatial.geocode.httpx.get", failing_get)
    from app.geospatial import geocode
    geocode._cache.clear()

    result = search_places("rotterdam")
    assert result.results == []
    assert "unavailable" in result.unavailable_reason.lower()


def test_geocode_dedupes_identical_display_names(monkeypatch):
    patch_nominatim(monkeypatch, [
        nominatim_item("Rotterdam", ["51.86", "51.99", "4.37", "4.60"]),
        nominatim_item("Rotterdam", ["51.86", "51.99", "4.37", "4.60"], place_type="administrative"),
    ])
    from app.geospatial import geocode
    geocode._cache.clear()

    result = search_places("rotterdam dedupe test")

    assert len(result.results) == 1


def test_geocode_centers_antimeridian_spanning_region_on_place_point(monkeypatch):
    patch_nominatim(monkeypatch, [{
        "name": "Fiji",
        "display_name": "Fiji",
        "type": "administrative",
        "category": "boundary",
        "addresstype": "country",
        "boundingbox": ["-21.5", "-12.3", "-180.0", "180.0"],
        "lat": "-17.7",
        "lon": "178.1",
    }])
    from app.geospatial import geocode
    geocode._cache.clear()

    result = search_places("fiji antimeridian test")

    west, south, east, north = result.results[0].bbox
    assert west > 170.0  # centered near 178, not at Greenwich
    assert east > west


def test_geocode_window_near_antimeridian_stays_in_range(monkeypatch):
    patch_nominatim(monkeypatch, [{
        "name": "Apia",
        "display_name": "Apia, Samoa",
        "type": "city",
        "category": "place",
        "addresstype": "city",
        "boundingbox": ["-14.1", "-13.7", "179.7", "179.9"],
        "lat": "-13.8",
        "lon": "179.8",
    }])
    from app.geospatial import geocode
    geocode._cache.clear()

    result = search_places("apia antimeridian edge test")

    west, south, east, north = result.results[0].bbox
    assert -180.0 <= west < east <= 180.0
